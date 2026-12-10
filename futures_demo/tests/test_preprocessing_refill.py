"""Synthetic HTTP responses only; run the opt-in recorder through its CLI."""
import asyncio
from collections import Counter
from contextlib import redirect_stdout
from functools import partial
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

from futures_demo import demo_market_data as dm, scanner_recorder as sr
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW


class Response(io.BytesIO):
    status = 200
    headers = {'Content-Type': 'application/json'}


class RefillTests(unittest.TestCase):
    def run_case(self, mode, enabled=True):
        native = FixtureClient()
        calls = Counter()
        def open_request(request, **kwargs):
            url = urllib.parse.urlsplit(request.full_url)
            path = url.path
            q = dict(urllib.parse.parse_qsl(url.query))
            for k in ('endTime', 'limit'):
                if k in q:
                    q[k] = int(q[k])
            identity = (url.netloc, path, tuple(sorted(q.items())))
            calls[identity] += 1
            count = calls[identity]
            btc = q.get('symbol') == 'BTCUSDT'
            missing = btc and (path.endswith('klines') or path in dm.PUBLIC_STATS)
            if mode == 'observed' and path.endswith(('exchangeInfo', 'fundingInfo')):
                missing = True
            if mode == 'budget' and (path.endswith('fundingRate') or (not btc and path.endswith('klines'))):
                missing = True
            if mode == 'mixed' and btc and path.endswith('fundingRate'):
                raise urllib.error.HTTPError(request.full_url,401,'fixture',{},None)
            if missing and mode != 'control' and (count == 1 or mode == 'repeat'):
                raise urllib.error.URLError(TimeoutError())
            value = native.get(path, **q)
            if mode == 'bad_body' and not btc and path.endswith('takerlongshortRatio'):
                value[-2]['buyVol'] = 'invalid'
            if mode == 'late' and path.endswith('globalLongShortAccountRatio'):
                value[0]['timestamp'] = NOW - 7200000
            if mode == 'late' and path == '/fapi/v1/time' and count == 2:
                value['serverTime'] += 150
            if mode == 'funding_boundary' and path.endswith('fundingInfo'):
                for row in value:
                    row['fundingIntervalHours'] = 1
            return Response(json.dumps(value).encode())

        with tempfile.TemporaryDirectory() as d, patch.object(dm.urllib.request,'build_opener') as op:
            op.return_value.open.side_effect = open_request
            dest = Path(d)/'fixture'
            runner = partial(sr.run_recording,
                info_reader=lambda:native.get('/fapi/v1/exchangeInfo'),
                quote_reader=lambda symbol:dict(type='quote',source=dm.bp.HOST,symbol=symbol,
                    received_ms=NOW+150,event_ms=NOW+100,update_id=1,bid='99',ask='101',bid_qty='1',ask_qty='1'))
            args = ['--record','--public-stats','--cycles','1','--output',str(dest)]
            if enabled:
                args.append('--refill-inputs')
            with patch.object(sr,'run_recording',runner), patch.object(dm.time,'time_ns',return_value=(NOW+150)*1000000), redirect_stdout(io.StringIO()):
                status = sr.main(args)
            receipt = json.loads((dest/'receipt.json').read_text())
            cycles = [x for x in map(json.loads,(dest/'arrival.jsonl').read_text().splitlines()) if x['type']=='scanner_cycle']
            return status, receipt, cycles, calls

    def test_seven_cutoff_scoped_gets_then_full_validation(self):
        clean = self.run_case('control')
        status, receipt, cycles, calls = self.run_case('recover')
        self.assertEqual((status,clean[0]),(0,0))
        self.assertEqual(cycles[0]['symbols_scanned'],2)
        self.assertEqual(cycles[0]['as_of_ms'],clean[2][0]['as_of_ms'])
        self.assertEqual(calls.keys(),clean[3].keys())
        self.assertEqual(sum((calls-clean[3]).values()),7)
        self.assertTrue(all(delta==1 for delta in (calls-clean[3]).values()))
        inputs = cycles[0]['market_data_inputs']
        self.assertEqual(len(inputs['refill_evidence']),18)
        self.assertEqual(len(inputs['preprocessing_refill']),7)
        self.assertEqual(inputs['inputs'],clean[2][0]['market_data_inputs']['inputs'])
        self.assertEqual(receipt['issues'],[])

    def test_bad_responses_budget_and_deadline_never_score(self):
        for mode,enabled,attempts in [('recover',False,0),('mixed',True,0),('budget',True,0),
                                      ('observed',True,0),('bad_body',True,7),('late',True,7),('repeat',True,3),
                                      ('funding_boundary',True,7)]:
            with self.subTest(mode=mode,enabled=enabled):
                status, receipt, cycles, _ = self.run_case(mode,enabled)
                self.assertEqual(status,2)
                self.assertFalse(cycles)
                self.assertFalse(receipt['market_data']['ready'])
                self.assertEqual(len(receipt['market_data']['preprocessing_refill']),attempts)


class WorkerDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_abandoned_workers_hold_slots_and_cannot_publish(self):
        native = FixtureClient()
        collector = dm.DemoPublicCollector(public_stats=True, refill_inputs=True)
        release = threading.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        lock = threading.Lock()
        slow_count = active = peak = requests = 0

        def open_request(request, **kwargs):
            nonlocal slow_count, active, peak, requests
            path = urllib.parse.urlsplit(request.full_url).path
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.full_url).query))
            for k in ('endTime', 'limit'):
                if k in q:
                    q[k] = int(q[k])
            with lock:
                active += 1
                requests += 1
                peak = max(peak, active)
                abandoned = requests <= 3
                if abandoned:
                    slow_count += 1
                    if slow_count == 3:
                        loop.call_soon_threadsafe(started.set)
            try:
                if abandoned:
                    if not release.wait(4):
                        raise AssertionError('Fixture did not release worker')
                    return Response(json.dumps([dict(timestamp=NOW-1, longShortRatio='999')]).encode())
                return Response(json.dumps(native.get(path, **q)).encode())
            finally:
                with lock:
                    active -= 1

        path = '/futures/data/globalLongShortAccountRatio'
        specs = [(i, path, dict(symbol='BTCUSDT', period='1h', limit=1, endTime=NOW))
                 for i in range(3)]
        with patch.object(dm.urllib.request, 'build_opener') as op, patch.object(
                dm.time, 'time_ns', return_value=(NOW+150)*1000000):
            op.return_value.open.side_effect = open_request
            old = asyncio.create_task(collector._batch(specs))
            try:
                await asyncio.wait_for(started.wait(), 2)
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(old, .005)
                fresh = asyncio.create_task(collector.get_server_time_ms())
                await asyncio.sleep(.015)
                self.assertEqual(requests, 3)
                self.assertEqual(collector.client.requests, [])
                release.set()
                self.assertEqual(await asyncio.wait_for(fresh, 3), NOW)
            finally:
                release.set()
            self.assertEqual(peak, 3)
            self.assertTrue(collector.audit()['ready'])
            ratios = [r for r in collector.client.requests if r['path'] == path]
            self.assertEqual(len(ratios), 2)
            self.assertTrue(all(identity[3] != NOW-1 for identity in collector.client.first_observed))
