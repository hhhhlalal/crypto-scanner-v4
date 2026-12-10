"""Offline control and staged sequences around timed-out Demo metadata."""
from collections import Counter
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace as N
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import urllib.error
import urllib.parse

from futures_demo import demo_market_data as dm, execution_study as es, forward_session as fs, paper_lifecycle as pl
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW
from futures_demo.tests.test_preprocessing_refill import Response


META = {'/fapi/v1/exchangeInfo', '/fapi/v1/fundingInfo'}


class MarketFixture:
    def __init__(self):
        self.mode = 'double_timeout'
        self.native = FixtureClient()
        self.calls = []
        self.timed_out = threading.Event()
        self.cutoff = NOW

    def open(self, request, **kwargs):
        url = urllib.parse.urlsplit(request.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        for key in ('limit','endTime'):
            if key in q:
                q[key] = int(q[key])
        path = url.path
        self.calls.append((self.mode, path, q))
        if path == '/fapi/v1/exchangeInfo' and self.mode in {
                'double_timeout','mixed_http','mixed_schema','unchecked','unknown'}:
            self.timed_out.set()
            raise urllib.error.URLError(TimeoutError())
        if path == '/fapi/v1/fundingInfo' and self.mode in {'double_timeout','mixed_http','mixed_schema','unknown'}:
            if not self.timed_out.wait(2):
                raise AssertionError('Metadata fixture requires overlapping requests')
            if self.mode == 'mixed_http':
                raise urllib.error.HTTPError(request.full_url,401,'fixture',{},None)
            if self.mode == 'mixed_schema':
                return Response(b'invalid JSON')
            if self.mode == 'unknown':
                raise urllib.error.URLError(OSError('fixture'))
            raise urllib.error.URLError(TimeoutError())
        if self.mode == 'downstream_timeout' and 'endTime' in q:
            raise urllib.error.URLError(TimeoutError())
        value = self.native.get(path, **q)
        if path == '/fapi/v1/time':
            value['serverTime'] = self.cutoff
        if path == '/fapi/v1/exchangeInfo' and self.mode == 'fresh':
            for row in value['symbols']:
                for item in row['filters']:
                    if item['filterType'] == 'PRICE_FILTER':
                        item['tickSize'] = '.2'
        if path == '/fapi/v1/fundingInfo' and self.mode == 'malformed':
            value = {'missing': 'fixture'}
        if path == '/fapi/v1/depth' and self.mode == 'stale':
            value['E'] = self.cutoff - 2001
        return Response(json.dumps(value).encode())


class MetadataStagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_staged_timeout_has_no_unchecked_siblings_then_rebuilds_at_new_cutoff(self):
        fixture = MarketFixture()
        with patch.object(dm.urllib.request,'build_opener') as opener:
            opener.return_value.open.side_effect = fixture.open
            for staged in [False, True]:
                collector = dm.DemoPublicCollector(public_stats=True, metadata_first=staged)
                fixture.calls.clear()
                with self.assertRaises(dm.InputBatchError) as caught:
                    await collector.get_server_time_ms()
                error = caught.exception
                self.assertEqual(error.only_transport_timeouts, staged)
                self.assertEqual(error.unchecked_responses, 0 if staged else 16)
                self.assertFalse(collector.audit()['ready'])
                self.assertEqual(len(fixture.calls), 3 if staged else 19)
            with self.assertRaises(dm.MissingInput):
                collector.capture_rules(as_of_ms=NOW)
            fixture.mode, fixture.cutoff = 'fresh', NOW+1000
            self.assertEqual(await collector.get_server_time_ms(), NOW+1000)
            current = [x for x in fixture.calls if x[0]=='fresh']
            self.assertEqual([path for _,path,_ in current[:3]][0],'/fapi/v1/time')
            self.assertEqual({path for _,path,_ in current[1:3]},META)
            self.assertTrue(all(q['endTime']==NOW+1000 for _,_,q in current if 'endTime' in q))
            self.assertEqual({r['PRICE_FILTER']['tickSize'] for r in collector.capture_rules(as_of_ms=NOW+1000).values()},{'.2'})
            self.assertEqual(len(collector.cohort_provenance()['metadata_evidence']),2)
            with self.assertRaises(dm.MissingInput):
                collector.capture_rules(as_of_ms=NOW)
            def identity(calls):
                return Counter((path, tuple(sorted(query.items()))) for _, path, query in calls)
            fixture.calls.clear()
            control = dm.DemoPublicCollector(public_stats=True)
            self.assertEqual(await control.get_server_time_ms(), NOW+1000)
            self.assertEqual(identity(fixture.calls), identity(current))

    async def test_mixed_errors_unknown_and_downstream_failures_stay_closed(self):
        fixture = MarketFixture()
        collector = dm.DemoPublicCollector(public_stats=True, metadata_first=True)
        cases = [('mixed_http','http',0),('mixed_schema','validation',0),('unknown','transport_other',0),
                 ('unchecked','transport_timeout',1),('downstream_timeout','transport_timeout',2),
                 ('stale','validation',0)]
        with patch.object(dm.urllib.request,'build_opener') as opener:
            opener.return_value.open.side_effect = fixture.open
            for mode, category, unchecked in cases:
                with self.subTest(mode=mode):
                    fixture.mode = mode
                    fixture.timed_out.clear()
                    with self.assertRaises(dm.InputBatchError) as caught:
                        await collector.get_server_time_ms()
                    error = caught.exception
                    self.assertFalse(error.only_transport_timeouts)
                    self.assertIn(category,{f.category for f in error.failures})
                    self.assertEqual(error.unchecked_responses,unchecked)
                    self.assertFalse(collector.audit()['ready'])
            fixture.mode = 'malformed'
            with self.assertRaises(dm.MissingInput):
                await collector.get_server_time_ms()
            self.assertEqual(len([x for x in fixture.calls if x[0]=='malformed']),3)


class MetadataForwardCliTests(unittest.TestCase):
    def test_cli_recovers_next_cadence_then_stops_at_mixed_metadata_and_keeps_gap(self):
        fixture = MarketFixture()
        collector = dm.DemoPublicCollector(public_stats=True, metadata_first=True)
        modes = iter(['double_timeout','fresh','mixed_http'])
        captured = []
        async def scan(**kwargs):
            fixture.mode = next(modes)
            fixture.timed_out.clear()
            if fixture.mode == 'fresh':
                fixture.cutoff += 1000
            cutoff = await collector.get_server_time_ms()
            return N(symbols_scanned=2,symbols_failed=0,as_of_ms=cutoff)

        scanner = N(run_cycle=AsyncMock(side_effect=scan),close=AsyncMock(),collector=collector)
        def capture(recorder, cycle, scanner, tracker, rules, *, capture_quotes):
            captured.append(rules)
            recorder.counts['cycles'] += 1
            recorder.append(dict(type='scanner_cycle', as_of_ms=cycle.as_of_ms))

        original_run = fs.run_session
        async def bounded(output, **kwargs):
            return await original_run(output, **(kwargs | {'duration_seconds':2}))

        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)/'fixture'
            argv = ['forward_session','--record','--minutes','25','--output',str(dest),
                    '--public-stats','--recover-timeouts','--metadata-first']
            with patch.object(sys,'argv',argv), patch.object(fs,'run_session',bounded), patch.object(
                    fs,'LEASE_DIRECTORY',Path(directory)), patch.object(fs,'SCAN_PERIOD',.03), patch.object(
                    fs,'build_runtime',return_value=(scanner,N())) as build, patch.object(
                    fs.bp,'_get',side_effect=AssertionError('Unexpected startup GET')), patch.object(
                    fs.Recorder,'capture_cycle',capture), patch.object(fs.aiohttp,'ClientSession') as ws, patch.object(
                    dm.urllib.request,'build_opener') as http, redirect_stdout(io.StringIO()):
                client = MagicMock()
                ws.return_value.__aenter__.return_value = client
                async def silence(**kwargs):
                    await fs.asyncio.sleep(.1)
                    raise fs.asyncio.TimeoutError()
                client.ws_connect.return_value.__aenter__.return_value.receive.side_effect = silence
                http.return_value.open.side_effect = fixture.open
                self.assertEqual(fs.main(),0)
            build.assert_called_once_with(dest,public_stats=True,verify_premium_timeout=True,metadata_first=True)
            self.assertEqual(scanner.run_cycle.await_count,3)
            self.assertEqual(len(captured),1)
            self.assertEqual({r['PRICE_FILTER']['tickSize'] for r in captured[0].values()},{'.2'})
            cp = json.loads((dest/'forward_checkpoint.json').read_text())
            self.assertTrue(cp['final'])
            self.assertEqual(cp['counts']['cycles'],1)
            self.assertEqual([f['consecutive'] for f in cp['scan_failures']],[1,1])
            self.assertTrue(any(g['reason']==es.SCAN_INPUT_GAP for g in cp['gaps']))
            self.assertEqual([len(f['inputs']) for f in cp['scan_failures']],[2,2])
            self.assertEqual(Counter(x[0] for x in fixture.calls)['double_timeout'],3)
            self.assertEqual(pl.replay(pl.read_tape(dest/'arrival.jsonl')[0])['metrics']['qualifying_closed'],0)
