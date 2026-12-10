"""Offline network-boundary, cadence, checkpoint and gap regressions."""
import asyncio
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as N
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.error import HTTPError, URLError

from futures_demo import demo_market_data as dm, execution_study as es, forward_session as fs
from futures_demo.tests.test_binance_preview import RULES
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW
from futures_demo.tests.test_forward_session import payload


def transport_error():
    client = dm.PublicClient()
    with patch.object(dm.urllib.request, 'build_opener') as opener:
        opener.return_value.open.side_effect = URLError(TimeoutError())
        try:
            client.get('/fapi/v1/time')
        except dm.InputBatchError as exc:
            return exc
    raise AssertionError('Fixture should time out')


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_final_batch_real_transport_classification_and_snapshot_reset(self):
        client = FixtureClient()
        original = client.get
        collector = dm.DemoPublicCollector(client)
        self.assertEqual(await collector.get_server_time_ms(), NOW)
        for category in ['transport_timeout', 'http', 'validation', 'scope', 'unchecked']:
            clocks = []
            def get(path, **query):
                if path == '/fapi/v1/time':
                    clocks.append(path)
                if path == '/fapi/v1/depth' or len(clocks) == 2:
                    if query.get('symbol') == 'ETHUSDT' and category == 'unchecked':
                        return {'E': NOW}  # invalid, not yet normalized
                    if query.get('symbol') == 'ETHUSDT' and category == 'scope':
                        return dm.PublicClient().get(path, symbol='SOLUSDT', limit=100)
                    return dm.PublicClient().get(path, **query)
                return original(path, **query)

            def open_response(req, **kwargs):
                if 'ETHUSDT' in req.full_url:
                    if category == 'http':
                        raise HTTPError(req.full_url, 401, 'timeout', {}, None)
                    if category == 'validation':
                        reply = MagicMock()
                        reply.__enter__.return_value.status = 200
                        reply.__enter__.return_value.read.return_value = b'not-json'
                        return reply
                raise URLError(TimeoutError())

            client.get = get
            with patch.object(dm.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = open_response
                with self.assertRaises(dm.InputBatchError) as caught:
                    await collector.get_server_time_ms()
            exc = caught.exception
            self.assertEqual(exc.only_transport_timeouts, category == 'transport_timeout')
            self.assertEqual(exc.unchecked_responses, int(category == 'unchecked'))
            detail = collector.audit()['input_failures']
            self.assertEqual(len(detail), 3 - int(category == 'unchecked'))
            if category != 'unchecked':
                expected_symbol = 'SOLUSDT' if category == 'scope' else 'ETHUSDT'
                eth = next(f for f in detail if f['symbol'] == expected_symbol)
                self.assertEqual(eth['category'], category)
                if category == 'http':
                    self.assertEqual(eth['http_status'], 401)
            self.assertFalse(collector.audit()['ready'])
            with self.assertRaises(dm.MissingInput):
                await collector.fetch_universe(list(fs.SYMBOLS), as_of_ms=NOW)
        def stale_books(path, **query):
            value = original(path, **query)
            if path == '/fapi/v1/depth':
                value['E'] = NOW - 5913
            return value
        client.get = stale_books
        with self.assertRaises(dm.InputBatchError) as caught:
            await collector.get_server_time_ms()
        self.assertFalse(caught.exception.only_transport_timeouts)
        self.assertEqual({(f.path, f.symbol, f.stage) for f in caught.exception.failures},
                         {('/fapi/v1/depth', symbol, 'normalize') for symbol in fs.SYMBOLS})
        client.get = original
        self.assertEqual(await collector.get_server_time_ms(), NOW)
        self.assertEqual(collector.audit()['input_failures'], [])


class SessionTests(unittest.TestCase):
    def session(self, outcomes, opt_in=True):
        info = dict(symbols=[dict(symbol=s, status='TRADING', contractType='PERPETUAL',
                    quoteAsset='USDT', filters=[dict(filterType=k, **v) for k,v in RULES.items()])
                    for s in fs.SYMBOLS])
        calls = []
        async def scan(**kwargs):
            calls.append(time.monotonic())
            await asyncio.sleep(.001)
            result = outcomes[len(calls)-1]
            if isinstance(result, Exception):
                raise result
            return result

        async def receive(**kwargs):
            await asyncio.sleep(.003)
            message = payload()
            message['data'].update(E=time.time_ns()//1000000, u=time.monotonic_ns())
            return N(type=fs.aiohttp.WSMsgType.TEXT, data=json.dumps(message))

        def capture(recorder, *args, **kwargs):
            recorder.counts['cycles'] += 1
            recorder.append(dict(type='scanner_cycle'))

        scanner = N(run_cycle=scan, close=AsyncMock())
        real_run = fs.run_session
        async def bounded(output, **kw):
            return await real_run(output, **(kw | {'duration_seconds': 1}))
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            root = Path(d)/'fixture'
            args = ['forward_session', '--record', '--minutes','25', '--output', str(root)]
            if opt_in:
                args.append('--recover-timeouts')
            for obj, name, replacement in [(fs, 'run_session', bounded), (fs, 'SCAN_PERIOD', .02),
                    (fs, 'LEASE_DIRECTORY', Path(d)), (fs, 'build_runtime', lambda *a,**k:(scanner,N())),
                    (fs.bp,'_get',lambda *a:info), (fs.Recorder,'capture_cycle',capture),
                    (sys,'argv',args)]:
                stack.enter_context(patch.object(obj,name,replacement))
            mock = stack.enter_context(patch.object(fs.aiohttp,'ClientSession'))
            client = MagicMock()
            mock.return_value.__aenter__.return_value = client
            sock = client.ws_connect
            sock.return_value.__aenter__.return_value.receive.side_effect = receive
            with redirect_stdout(io.StringIO()):
                fs.main()
            checkpoint = json.loads((root/'forward_checkpoint.json').read_text())
            events = [json.loads(e) for e in (root/'arrival.jsonl').read_text().splitlines()]
            self.assertTrue(checkpoint['final'])
            self.assertEqual(checkpoint['arrival_bytes'], (root/'arrival.jsonl').stat().st_size)
            self.assertIsNone(checkpoint['pending_scan_gap_ms'])
            scanner.close.assert_awaited_once()
            return checkpoint, events, calls

    def test_timeout_next_cycle_succeeds_then_fatal_stops(self):
        error = transport_error()
        good = N(symbols_scanned=2,symbols_failed=0)
        cp, events, calls = self.session([error,good,error,dm.MissingInput('timeout text')])
        self.assertEqual(len(calls),4)
        self.assertGreaterEqual(calls[1]-calls[0],.019)
        self.assertEqual([f['consecutive'] for f in cp['scan_failures']],[1,1,2])
        self.assertEqual(cp['counts']['cycles'],1)
        self.assertGreater(cp['counts']['demo_quotes'],0)
        self.assertEqual(cp['counts']['setups'],0)
        self.assertTrue(any(e.get('reason')==es.SCAN_INPUT_GAP and e['symbol']=='ALL' for e in events))
        with self.assertRaises(fs.bp.Reject):
            es.replay(events)

    def test_cap_default_off_and_uncertain_exception(self):
        error = transport_error()
        for opt_in, outcomes, count in [(False,[error],1),(True,[error]*3,3),
                                       (True,[TimeoutError()],1)]:
            cp, events, calls = self.session(outcomes,opt_in)
            self.assertEqual(len(calls),count)
            self.assertEqual(cp['counts']['cycles'],0)
            self.assertEqual(len(cp['scan_failures']),count if opt_in else 0)
