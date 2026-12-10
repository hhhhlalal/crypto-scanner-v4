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

    def test_signed_age_rejection_uses_receive_time_and_never_copies_invalid_payload(self):
        cases = [
            (NOW-2001, NOW-100, NOW, 'event_too_old', 2001),
            (NOW+1, NOW-100, NOW, 'event_after_receive', -1),
            (NOW-1, NOW+5, NOW, 'receive_clock_reversed', 1),
            ('private invalid timestamp fixture', NOW-100, NOW, 'invalid_event_timestamp', None),
        ]
        for event_ms, sent, received, code, age in cases:
            with self.subTest(reason=code), patch.object(bp, '_get', return_value=book('ETHUSDT', time=event_ms)), patch.object(
                    bp.time, 'time_ns', side_effect=[sent*1000000,received*1000000]), patch.object(
                    bp.time, 'monotonic_ns', side_effect=[0,6463000000]):
                with self.assertRaises(bp.PublicReadError) as caught:
                    bp.observe_quote('ETHUSDT')
                diag = caught.exception.diagnostics
                self.assertEqual(diag['reason_code'], code)
                self.assertEqual(diag['reference_ms'], received)
                self.assertEqual(diag['event_age_ms'], age)
                self.assertEqual(diag['event_ms'], event_ms if type(event_ms) is int else None)
                self.assertEqual(diag['elapsed_ms'],6463)
                self.assertNotIn('private invalid timestamp fixture',json.dumps(diag))

    def test_serial_quotes_observed_after_scoring_have_separate_receive_references(self):
        # Both quote events are future relative to the earlier scoring cutoff.
        # ETH comes much later than BTC but both ages are within 2s at receipt.
        cutoff, btc_receive, eth_receive = NOW-1000, NOW, NOW+6500
        first = book('BTCUSDT', time=btc_receive-100)
        second = book('ETHUSDT', time=eth_receive-2000)
        for response, received, category in [(second,eth_receive,'accepted'),
                                              (book('ETHUSDT', time=eth_receive-2001),eth_receive,'freshness'),
                                              (book('ETHUSDT', time=eth_receive+1),eth_receive,'freshness'),
                                              (book('ETHUSDT', time=NOW-2),NOW-1,'validation')]:
            with self.subTest(category=category, received=received), patch.object(
                    bp, '_get', side_effect=[first,response]) as fetch, patch.object(
                    bp.time,'time_ns',side_effect=[(NOW-10)*1000000,NOW*1000000,
                                                 (received-5)*1000000,received*1000000]):
                recorder = SimpleNamespace(last_ms=0, issues=[])
                quotes, checks = sr.check_quote_pair(recorder,list(bp.SYMBOLS),bp.observe_quote,
                                                      scoring_cutoff_ms=cutoff)
                self.assertEqual(checks[0]['category'],'accepted')
                self.assertGreater(checks[0]['event_ms'],cutoff)
                self.assertEqual(checks[1]['category'],category)
                self.assertEqual([c['scoring_cutoff_ms'] for c in checks],[cutoff,cutoff])
                self.assertEqual([c['reference_ms'] for c in checks],[btc_receive,received])
                self.assertEqual(len(quotes),2 if category=='accepted' else 1)
                if category=='validation':
                    self.assertEqual(checks[1]['reason_code'],'arrival_clock_reversed')
                self.assertEqual(fetch.call_count,2)

    def test_cli_one_quote_never_publishes_scored_setup_or_tracker_state(self):
        cycle = SimpleNamespace(symbols_scanned=2, symbols_failed=0, trade_setups=[object()], as_of_ms=NOW-1000)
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
            missing = receipt['quote_checks'][1]
            self.assertEqual(missing['reason_code'],'timeout')
            self.assertIsNone(missing['event_ms'])
            self.assertIsNone(missing['reference_ms'])
            self.assertIsNone(missing['event_age_ms'])
            self.assertEqual(tracker.mock_calls, [])
            self.assertEqual(opener.return_value.open.call_count, 2)
