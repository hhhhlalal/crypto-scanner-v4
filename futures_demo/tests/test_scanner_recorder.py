import asyncio
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch

import pandas as pd
from futures_demo import execution_study as es
from futures_demo import scanner_recorder as sr
from futures_demo.tests.test_binance_preview import RULES


class RecorderTests(unittest.TestCase):
    def test_default_off_has_no_runtime_or_filesystem_side_effect(self):
        with patch.object(sr,'build_runtime') as factory, patch.object(sr,'Recorder') as recorder, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sr.main([]),0)
        self.assertEqual(json.loads(out.getvalue())['status'],'disabled')
        factory.assert_not_called()
        recorder.assert_not_called()

    def test_existing_output_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(FileExistsError):
                sr.Recorder(folder)

    def tracker(self, directory):
        from config import LEARNING,PAPER_TRACKER,PAPER_PORTFOLIO,TRADE_LIFECYCLE
        from learning.store import LearningStore
        from learning.paper_trade_tracker import PaperTradeTracker
        return PaperTradeTracker(LearningStore(str(Path(directory)/'paper.db')),
            replace(PAPER_TRACKER,intrabar_alert_enabled=False,fill_execution_audit_enabled=False),
            replace(TRADE_LIFECYCLE,**es.DEFAULT_POLICY),
            replace(LEARNING,fee_bps_per_side=6.,slippage_bps_per_side=2.),
            replace(PAPER_PORTFOLIO,enabled=False))

    def test_actual_tracker_partial_be_and_native_events_stay_separate_from_quote_entry(self):
        from scoring.models import TradePlan
        created = 1776384000000
        clock = [created+5000]
        plan = TradePlan('LONG',100,98,105,110,2.5,5.,1.,entry_low=99,entry_high=101,
                         funding_cost_pct=.08,funding_applied=True)
        symbol = 'ETH/USDT:USDT'
        score = N(symbol=symbol,trade_plan=plan,setup_grade='A',ml_features={'trend_score':7.5})
        analysis = N(as_of_ms=created)
        bars = [dict(open=100,high=101,low=99,close=100,volume=10)]*2
        times = [created-2*sr.INTERVAL,created-sr.INTERVAL]
        bundle = N(ohlcv={},funding_history=[dict(funding_time_ms=created-8*3600000,funding_rate=.0001,mark_price=100)])
        scanner = N(last_universe={symbol:bundle},last_ta_by_symbol={symbol:analysis})
        cycle = N(trade_setups=[score],as_of_ms=created,symbols_scanned=1,symbols_failed=0)
        update = [0]
        def quote_reader(s):
            update[0]+=1
            return dict(type='quote',source=sr.bp.HOST,symbol=s,event_ms=clock[0]+1,
                received_ms=clock[0]+2,bid='100.2',ask='100.4',bid_qty='1',ask_qty='1',update_id=update[0])
        with tempfile.TemporaryDirectory() as root:
            recorder = sr.Recorder(Path(root)/'recording',clock=lambda:clock[0])
            tracker = self.tracker(recorder.directory)
            def capture():
                cycle.as_of_ms=clock[0]
                bundle.ohlcv['15m']=pd.DataFrame(bars,index=pd.to_datetime(times,unit='ms',utc=True))
                recorder.capture_cycle(cycle,scanner,tracker,{'ETHUSDT':RULES},quote_reader=quote_reader)
            capture()
            for index,bar in enumerate([
                dict(open=99.5,high=100.5,low=99,close=100.3,volume=10),
                dict(open=100.3,high=102.8,low=100.2,close=102.4,volume=10),
                dict(open=102.4,high=102.5,low=99,close=100,volume=10)],1):
                bars.append(bar);times.append(created+(index-1)*sr.INTERVAL)
                clock[0]=created+index*sr.INTERVAL+5000
                capture()
            recorder.close()
            events=[json.loads(x) for x in (recorder.directory/'arrival.jsonl').read_text().splitlines()]
            setups=[e for e in events if e['type']=='setup']
            self.assertEqual(len(setups),1)
            self.assertEqual(setups[0]['features']['trend_score'],7.5)
            self.assertIsNone(setups[0]['features']['rsi_1h'])
            self.assertEqual(setups[0]['features_available_ms'],setups[0]['received_ms'])
            self.assertEqual(setups[0]['sample_source'],'forward_demo_scanner')
            self.assertEqual(setups[0]['original_plan']['take_profit_2'],110)
            states=[e['state'] for e in events if e['type']=='paper_state']
            self.assertEqual(states[-1]['status'],'BREAKEVEN_AFTER_PARTIAL')
            self.assertEqual(states[-1]['active_stop'],states[-1]['actual_entry_price'])
            native=[e['event'] for e in events if e['type']=='paper_event']
            self.assertEqual(len({e['event_id'] for e in native}),len(native))
            self.assertTrue(any(e['event_type']=='PARTIAL_TP' for e in native))
            study=es.replay(events)
            self.assertEqual(study['metrics']['fills'],1)
            self.assertEqual(study['metrics']['closed'],0)
            self.assertEqual(study['metrics']['open_positions'],1)
            self.assertNotEqual(float(study['setups'][0]['entry']),states[-1]['actual_entry_price'])
            self.assertFalse(study['filter_enabled'])
            self.assertFalse(study['metrics']['funding_complete'])
            self.assertEqual(len([e for e in events if e['type']=='paper_funding_settlement']),1)

    def test_bars_for_native_blocked_setup_remain_available_to_both_arms(self):
        from scoring.models import TradePlan
        created=1776384000000;clock=[created+5000]
        plan=TradePlan('LONG',100,98,105,110,2.5,5.,1.,entry_low=99,entry_high=101)
        symbol='ETH/USDT:USDT';score=N(symbol=symbol,trade_plan=plan,setup_grade='A')
        ta=N(as_of_ms=created);bundle=N(ohlcv={},funding_history=[])
        scanner=N(last_universe={symbol:bundle},last_ta_by_symbol={symbol:ta})
        cycle=N(trade_setups=[score],as_of_ms=clock[0],symbols_scanned=1,symbols_failed=0)
        bars=[];times=[];update=[0]
        def quote(s):
            update[0]+=1
            return dict(type='quote',source=sr.bp.HOST,symbol=s,event_ms=clock[0]+1,
                received_ms=clock[0]+2,bid='100.2',ask='100.4',bid_qty='1',ask_qty='1',update_id=update[0])
        with tempfile.TemporaryDirectory() as root:
            recorder=sr.Recorder(Path(root)/'recording',clock=lambda:clock[0])
            tracker=self.tracker(recorder.directory)
            def capture():
                cycle.as_of_ms=clock[0]
                bundle.ohlcv['15m']=pd.DataFrame(bars,columns=['open','high','low','close','volume'],
                    index=pd.to_datetime(times,unit='ms',utc=True))
                recorder.capture_cycle(cycle,scanner,tracker,{'ETHUSDT':RULES},quote_reader=quote)
            capture()
            bars.append(dict(open=100.5,high=101,low=99.5,close=99.8,volume=10));times.append(created)
            clock[0]=created+sr.INTERVAL+5000;ta.as_of_ms=created+sr.INTERVAL
            capture()
            bars.append(dict(open=99.8,high=100.6,low=99.7,close=100.2,volume=10));times.append(created+sr.INTERVAL)
            clock[0]=created+2*sr.INTERVAL+5000;cycle.trade_setups=[]
            capture();recorder.close()
            events=[json.loads(x) for x in (recorder.directory/'arrival.jsonl').read_text().splitlines()]
            setups=[e for e in events if e['type']=='setup']
            self.assertEqual(len(setups),2)
            self.assertTrue(any(e['registration']['blocked_active']==1 for e in events if e['type']=='scanner_cycle'))
            self.assertTrue(any(e['type']=='candle' and e['setup_id']==setups[1]['id'] for e in events))

    def test_resume_verifies_hash_and_contract_and_never_resets_denominator(self):
        with tempfile.TemporaryDirectory() as root:
            recorder=sr.Recorder(Path(root)/'recording',clock=lambda:100)
            self.tracker(recorder.directory)
            recorder.append(dict(type='unmeasured_setup',id='s1',symbol='BTCUSDT'))
            recorder.close()
            receipt=recorder.receipt()
            (recorder.directory/'receipt.json').write_text(json.dumps(receipt))
            resumed=sr.Recorder(recorder.directory,clock=lambda:200,resume=True)
            self.assertEqual(resumed.counts['setups'],1)
            self.assertIn('s1',resumed.seen)
            resumed.close()
            path=recorder.directory/'arrival.jsonl'
            path.write_text(path.read_text()+'{}\n')
            with self.assertRaises(sr.bp.Reject):sr.Recorder(recorder.directory,resume=True)

    def test_unmeasured_setup_is_not_lost_from_study_denominator(self):
        events=[dict(type='dataset',funding_complete=False),
                dict(type='unmeasured_setup',id='expired',symbol='BTCUSDT',received_ms=10)]
        r=es.replay(events)
        self.assertEqual(r['metrics']['setups'],1)
        self.assertEqual(r['metrics']['unmeasured_setups'],1)
        self.assertEqual(r['metrics']['net_pnl_per_setup'],0)

    def test_clock_reversal_fails_instead_of_reordering(self):
        stamps=iter([100,99])
        with tempfile.TemporaryDirectory() as root:
            recorder=sr.Recorder(Path(root)/'recording',clock=lambda:next(stamps))
            recorder.append(dict(type='scanner_cycle'))
            with self.assertRaises(sr.bp.Reject):
                recorder.append(dict(type='scanner_cycle'))
            recorder.close()

    def test_public_collector_honors_runtime_proxy_without_credentials(self):
        import data_collector
        from config import EXCHANGE
        with patch.object(data_collector.ccxt_async,EXCHANGE.exchange_id) as exchange:
            public=data_collector.DataCollector(public_only=True)
            options=exchange.call_args.args[0]
            self.assertTrue(options['aiohttp_trust_env'])
            self.assertNotIn('apiKey',options)
            self.assertNotIn('secret',options)
            self.assertTrue(public.public_only)
        with patch.object(data_collector.ccxt_async,EXCHANGE.exchange_id) as exchange:
            normal=data_collector.DataCollector()
            self.assertNotIn('aiohttp_trust_env',exchange.call_args.args[0])
            self.assertFalse(normal.public_only)

    def test_build_runtime_uses_public_only_and_disables_learning(self):
        import scanner_core
        with tempfile.TemporaryDirectory() as folder, patch.object(scanner_core,'ScannerCore') as core:
            scanner,tracker=sr.build_runtime(folder)
            self.assertTrue(core.call_args.kwargs['public_only'])
            self.assertFalse(core.call_args.kwargs['learning_config'].enabled)
            self.assertFalse(tracker.portfolio.config.enabled)
            self.assertEqual(tracker.cost_model.fee_bps_per_side,6.)
            self.assertEqual(tracker.cost_model.slippage_bps_per_side,2.)
            self.assertEqual(tracker.policy.entry_expiry_bars,8)
            self.assertEqual(tracker.policy.time_stop_bars,12)


if __name__=='__main__':
    unittest.main()
