"""Offline REST diagnostics and all-symbol smoke recording."""
from contextlib import redirect_stdout
from functools import partial
import io
import json
from pathlib import Path
import socket
import ssl
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import urllib.error

from futures_demo import binance_preview as bp, scanner_recorder as sr
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW
from futures_demo.tests.test_preprocessing_refill import Response


def book(symbol, **updates):
    return dict(symbol=symbol, bidPrice='99', askPrice='101', bidQty='2', askQty='3',
                time=NOW-100, lastUpdateId=1) | updates


class QuoteSmokeTests(unittest.TestCase):
    def test_request_categories_and_freshness_boundaries(self):
        class ReadTimeout(Response):
            def read(self, *args):
                raise TimeoutError()

        cases = [
            (urllib.error.URLError(TimeoutError()), 'timeout', 'open'),
            (urllib.error.URLError(socket.gaierror()), 'dns', 'open'),
            (urllib.error.URLError(ssl.SSLError()), 'tls', 'open'),
            (urllib.error.URLError('fixture'), 'transport_unknown', 'open'),
            (urllib.error.HTTPError(bp.HOST, 401, 'fixture', {}, None), 'http', 'open'),
            (ReadTimeout(b''), 'timeout', 'read'),
            (Response(b'not JSON'), 'parse', 'decode'),
            (Response(json.dumps(book('BTCUSDT')).encode()), 'schema', 'normalize'),
            (Response(json.dumps(book('ETHUSDT', lastUpdateId=1.5)).encode()), 'schema', 'normalize'),
            (Response(json.dumps(book('ETHUSDT', time=NOW-2001)).encode()), 'freshness', 'normalize'),
            (Response(json.dumps(book('ETHUSDT', time=NOW+1)).encode()), 'freshness', 'normalize'),
        ]
        for outcome, category, stage in cases:
            with self.subTest(category=category, stage=stage), patch.object(
                    bp.urllib.request, 'build_opener') as opener, patch.object(bp.time, 'time_ns', return_value=NOW*1000000):
                request = opener.return_value.open
                if isinstance(outcome, Exception):
                    request.side_effect = outcome
                else:
                    request.return_value = outcome
                with self.assertRaises(bp.PublicReadError) as caught:
                    bp.observe_quote('ETHUSDT')
                evidence = caught.exception.diagnostics
                self.assertEqual((evidence['category'], evidence['stage']), (category, stage))
                self.assertIsInstance(evidence['elapsed_ms'], int)
                if category == 'http':
                    self.assertEqual(evidence['http_status'], 401)
                if stage in {'read', 'decode', 'normalize'}:
                    self.assertEqual(evidence['http_status'], 200)
                request.assert_called_once()
                sent = request.call_args.args[0]
                self.assertEqual(sent.full_url, bp.HOST+'/fapi/v1/ticker/bookTicker?symbol=ETHUSDT')
                self.assertEqual((sent.get_method(), sent.header_items(), sent.data), ('GET', [], None))

        with patch.object(bp, '_get', return_value=book('ETHUSDT', time=NOW-2000)), patch.object(
                bp.time, 'time_ns', return_value=NOW*1000000):
            self.assertEqual(bp.observe_quote('ETHUSDT')['event_age_ms'], 2000)

    def test_cli_one_quote_never_publishes_scored_setup_or_tracker_state(self):
        cycle = SimpleNamespace(symbols_scanned=2, symbols_failed=0, trade_setups=[object()])
        scanner = SimpleNamespace(run_cycle=AsyncMock(return_value=cycle), close=AsyncMock())
        tracker = Mock()
        info = FixtureClient().get('/fapi/v1/exchangeInfo')
        def open_request(request, **kwargs):
            if request.full_url.endswith('symbol=ETHUSDT'):
                raise urllib.error.URLError(TimeoutError())
            return Response(json.dumps(book('BTCUSDT')).encode())

        with tempfile.TemporaryDirectory() as d, patch.object(bp.urllib.request, 'build_opener') as opener:
            path = Path(d) / 'fixture'
            opener.return_value.open.side_effect = open_request
            runner = partial(sr.run_recording, runtime_factory=lambda *a,**k:(scanner,tracker), info_reader=lambda:info)
            with patch.object(sr,'run_recording',runner), patch.object(bp.time,'time_ns',return_value=NOW*1000000), redirect_stdout(io.StringIO()):
                status = sr.main(['--record','--public-stats','--output',str(path)])
            self.assertEqual(status,2)
            receipt = json.loads((path/'receipt.json').read_text())
            events = [json.loads(row) for row in (path/'arrival.jsonl').read_text().splitlines()]
            self.assertEqual([e['type'] for e in events], ['dataset','capture_gap'])
            self.assertEqual(events[-1]['symbol'], 'ALL')
            self.assertEqual((receipt['cycles'],receipt['demo_quotes'],receipt['setups'],receipt['paper_states']), (0,0,0,0))
            self.assertEqual([check['category'] for check in receipt['quote_checks']], ['accepted','timeout'])
            self.assertEqual(tracker.mock_calls, [])
            self.assertEqual(opener.return_value.open.call_count, 2)
