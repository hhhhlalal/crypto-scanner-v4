"""Receipt-only observations from completed, mocked public scans."""
from contextlib import nullcontext, redirect_stdout
from functools import partial
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as N
import unittest
from unittest.mock import AsyncMock, Mock, patch

from futures_demo import execution_study as es, paper_lifecycle as pl, scanner_recorder as sr
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW


class CandidateDiagnosticsTests(unittest.TestCase):
    def capture(self, *, ready=True, missing=False, scores_failed=0, quote_failed=False,
                input_ready=True):
        btc, eth = sr.bp.SYMBOLS.values()
        # The private sentinel is never allowed through receipt fields.
        scores = {btc: N(symbol=btc, verdict='QUALIFIED_BULLISH', trade_plan=None,
                         setup_rejection_reasons=['private fixture text']),
                  eth: N(symbol=eth, verdict='WEAK_BEARISH', trade_plan=N(secret='private fixture text'),
                         setup_rejection_reasons=['verdict','relative_volume','verdict'])}
        if missing:
            scores[eth] = N(symbol=eth, verdict='private fixture text', setup_rejection_reasons=None)
        cycle = N(scores=scores, trade_setups=[], symbols_scanned=2, symbols_failed=scores_failed,
                  as_of_ms=NOW, setup_pipeline_complete=ready)
        scanner = N(run_cycle=AsyncMock(return_value=cycle), close=AsyncMock(),
                    collector=N(cohort_provenance=lambda:dict(ready=input_ready,input_cutoff_ms=NOW-1)),
                    last_universe={}, last_ta_by_symbol={})
        tracker = Mock()
        tracker.config.horizon_bars = 48
        tracker.register_setups.return_value = {}
        tracker.update_active.return_value = {}
        # Only read methods the recorder already calls.
        tracker.store._connect.return_value = nullcontext(N(execute=lambda *args:[]))
        def quote_reader(symbol):
            if quote_failed and symbol == 'ETHUSDT':
                raise sr.bp.PublicReadError('timeout','open')
            return dict(type='quote',source=sr.bp.HOST,symbol=symbol,received_ms=NOW+150,
                        event_ms=NOW+100,update_id=1,bid='99',ask='101',bid_qty='1',ask_qty='1')
        runner = partial(sr.run_recording,runtime_factory=lambda *a,**k:(scanner,tracker),
                         info_reader=lambda:FixtureClient().get('/fapi/v1/exchangeInfo'),quote_reader=quote_reader)
        with tempfile.TemporaryDirectory() as tmp, patch.object(sr,'run_recording',runner), patch.object(
                sr.time,'time_ns',return_value=(NOW+150)*1000000), patch.object(
                sr.bp.urllib.request,'build_opener',side_effect=AssertionError('offline only')), redirect_stdout(io.StringIO()):
            root = Path(tmp)/'fixture'
            status = sr.main(['--record','--public-stats','--output',str(root)])
            tape = (root/'arrival.jsonl').read_bytes()
            receipt = json.loads((root/'receipt.json').read_text())
        return status, tape, receipt, scanner, tracker

    def test_two_symbols_and_replay_identical_to_control(self):
        status, tape, receipt, scanner, tracker = self.capture()
        control = self.capture(ready=False)
        self.assertEqual((status,control[0]),(0,0))
        self.assertEqual(tape,control[1])
        self.assertEqual(receipt['input_sha256'],control[2]['input_sha256'])
        events = list(map(json.loads,tape.splitlines()))
        self.assertEqual(es.replay(events),es.replay(list(map(json.loads,control[1].splitlines()))))
        self.assertEqual(pl.replay(events),pl.replay(list(map(json.loads,control[1].splitlines()))))
        row, = receipt['candidate_diagnostics']['cycles']
        event = next(e for e in events if e['type']=='scanner_cycle')
        self.assertEqual((row['cycle'],row['as_of_ms'],row['received_ms'],row['input_cutoff_ms']),
                         (1,event['as_of_ms'],event['received_ms'],NOW-1))
        btc,eth = row['candidates']
        self.assertEqual((btc['symbol'],btc['trade_plan'],btc['verdict_qualifies'],btc['reported_reason_codes']),
                         ('BTCUSDT','missing',True,[]))
        self.assertEqual((eth['symbol'],eth['trade_plan'],eth['verdict_qualifies'],eth['reported_reason_codes']),
                         ('ETHUSDT','present',False,['relative_volume','verdict']))
        self.assertNotIn('private fixture text',json.dumps(receipt))
        scanner.run_cycle.assert_awaited_once()
        self.assertFalse(scanner.run_cycle.call_args.kwargs['record_learning'])
        tracker.register_setups.assert_called_once()
        self.assertEqual(tracker.register_setups.call_args.kwargs['setups'], [])

    def test_no_guessing_or_diagnostics_on_failed_cycle(self):
        _, _, receipt, *_ = self.capture(missing=True)
        eth = receipt['candidate_diagnostics']['cycles'][0]['candidates'][1]
        self.assertEqual(eth,dict(symbol='ETHUSDT',verdict=None,verdict_qualifies=None,
                                  trade_plan='unknown',reported_reason_codes=[]))
        for options in [dict(scores_failed=1),dict(quote_failed=True),dict(ready=False),dict(input_ready=False)]:
            with self.subTest(options=options):
                _, _, receipt, *_ = self.capture(**options)
                self.assertEqual(receipt['candidate_diagnostics']['cycles'],[])

    def test_forward_capture_receipt_keeps_only_bounded_cycle_history(self):
        tracker = Mock()
        tracker.config.horizon_bars = 48
        tracker.register_setups.return_value = {}
        tracker.update_active.return_value = {}
        tracker.store._connect.return_value = nullcontext(N(execute=lambda *args:[]))
        scanner = N(last_universe={},last_ta_by_symbol={},
                    collector=N(cohort_provenance=lambda:dict(ready=True,input_cutoff_ms=NOW)))
        cycle = N(as_of_ms=NOW,symbols_scanned=2,symbols_failed=0,setup_pipeline_complete=True,
                  scores={},trade_setups=[])
        with tempfile.TemporaryDirectory() as tmp:
            recorder = sr.Recorder(Path(tmp)/'fixture',clock=lambda:NOW+1)
            try:
                for _ in range(sr.CANDIDATE_RECEIPT_LIMIT + 1):
                    recorder.capture_cycle(cycle,scanner,tracker,dict.fromkeys(sr.bp.SYMBOLS),capture_quotes=False)
            finally:
                recorder.close()
            diag = recorder.receipt()['candidate_diagnostics']
            self.assertEqual((len(diag['cycles']), diag['omitted']), (sr.CANDIDATE_RECEIPT_LIMIT,1))
            self.assertEqual(diag['cycles'][0]['cycle'],2)
