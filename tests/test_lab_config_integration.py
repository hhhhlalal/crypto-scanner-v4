"""Config plumbing, frozen holdout resume and compatibility; no external data."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

import numpy as np
import pandas as pd

from config import MACRO_CORRELATION, SESSION_BREAKOUT_LAB, REGIME_EVALUATION
from learning.backtest import CostModel
from learning.session_breakout_lab import SessionBreakoutLab, fibonacci_filter, paired_evidence, DAY
from learning.store import LearningStore
from macro_correlation import MacroCorrelation, day_end_ms
from test_entry_policy_lab import _plan
from test_session_breakout_lab import bar, ms, HOUR

ROOT = Path(__file__).resolve().parents[1]


class LabConfigIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(str(Path(self.tmp.name) / 'learning.db'))

    def test_root_import_is_the_same_implementation(self):
        import session_breakout_lab as compat
        self.assertIs(compat.SessionBreakoutLab, SessionBreakoutLab)
        self.assertIs(compat.paired_evidence, paired_evidence)

    def test_cli_reads_environment_for_both_labs(self):
        env = dict(os.environ, SESSION_BREAKOUT_LAB_BOOTSTRAP_DRAWS='501',
                   SESSION_BREAKOUT_LAB_FIB_LOW='0.4', MACRO_CORRELATION_COINS='ETH/USDT',
                   MACRO_CORRELATION_ASSETS='DXY', NTFY_ENABLED='false',
                   LEARNING_DB_PATH=str(Path(self.tmp.name)/'cli.db'))
        for command in ('session-breakout-lab', 'macro-correlation-status'):
            result = subprocess.run([sys.executable, str(ROOT/'learning_cli.py'), command],
                                    cwd=self.tmp.name, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            if command == 'session-breakout-lab':
                self.assertEqual(report['config']['bootstrap_draws'], 501)
                self.assertEqual(report['config']['fib_low'], .4)
                self.assertFalse(report['holdout_opened'])
            else:
                self.assertEqual(report['config']['coins'], ['ETH/USDT'])
                self.assertEqual(report['missing_assets'], ['DXY'])

    def test_configured_fibonacci_band_changes_only_research_filter(self):
        t = ms('2026-03-09T10:00:00')
        prices = [100,99,98,97,96,95,94,93,92,91,90,92,95,98,101,104,108,110,108,106]
        rows = [bar(t+(i-20)*HOUR, p) for i,p in enumerate(prices)]
        args = dict(signal_ms=t, interval_ms=HOUR, side='LONG', entry=102)
        self.assertEqual(fibonacci_filter(rows, **args)['status'], 'accepted')
        narrow = replace(SESSION_BREAKOUT_LAB, fib_low=.49, fib_high=.51)
        self.assertEqual(fibonacci_filter(rows, config=narrow, **args)['status'], 'rejected')

    def test_bootstrap_uses_config_and_block_exceeds_horizon(self):
        t = ms('2025-10-01T10:00:00')
        a = pd.DataFrame([{**_plan(t+i*DAY), 'paper_trade_id':str(i),
                          'plan_status':'TP1', 'plan_r_multiple':1,
                          'fill_time_ms':t+i*DAY, 'outcome_time_ms':t+i*DAY+HOUR} for i in range(160)])
        b = a.copy()
        b['plan_r_multiple'] = 2
        cfg = replace(SESSION_BREAKOUT_LAB, bootstrap_draws=501)
        report = paired_evidence(a,b,CostModel(),horizon_ms=10*DAY,config=cfg)
        self.assertEqual(report['bootstrap_draws'],501)
        self.assertEqual(report['block_days'],11)
        self.assertTrue(report['significant'])
        # Existing callers may still override draws explicitly.
        self.assertEqual(paired_evidence(a,b,CostModel(),horizon_ms=HOUR,draws=20)['bootstrap_draws'],20)

    def test_invalid_injected_configs_fail_before_database_access(self):
        for cfg in (replace(MACRO_CORRELATION, short_window_min_pairs=31),
                    replace(MACRO_CORRELATION, assets=('UNKNOWN',)),
                    replace(MACRO_CORRELATION, lookback_days=float('nan'))):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                MacroCorrelation(None, config=cfg)
        for cfg in (replace(SESSION_BREAKOUT_LAB, min_holdout_filled=61),
                    replace(SESSION_BREAKOUT_LAB, min_research_terminal=181),
                    replace(SESSION_BREAKOUT_LAB, fib_low=float('nan')),
                    replace(SESSION_BREAKOUT_LAB, bootstrap_draws=500.5)):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                SessionBreakoutLab(None, config=cfg)

    def test_selection_survives_crash_then_uses_frozen_config_and_never_reopens(self):
        cfg = replace(SESSION_BREAKOUT_LAB, bootstrap_draws=501, fib_low=.4)
        regime = replace(REGIME_EVALUATION, min_segment_terminal=31)
        lab = SessionBreakoutLab(self.store, source='paper_plans', config=cfg, regime_config=regime)
        t = ms('2025-10-01T10:00:00')
        plans = pd.DataFrame([{**_plan(t+i*DAY), 'paper_trade_id':str(i)} for i in range(240)])
        def replay(frame, *_args):
            lab._history['during_run'] = [1]
            return frame.assign(sample_source='historical_proxy'), {}
        def comparison(*args):
            regimes = {name:{'sample_gate_passed':True,'average_utility_r_per_setup':1}
                       for name in ('TREND','RANGE')}
            base = {name:{'sample_gate_passed':True,'average_utility_r_per_setup':0}
                    for name in regimes}
            return {'paired_coverage':1, 'filtered':{'filled':40,'terminal_plans':args[2],
                    'average_net_r':1,'profit_factor_r':2},
                    'evidence':{'significant':True,'delta_net_r_per_setup':1},
                    'filtered_regimes':{'by_market_regime':regimes, 'classification_coverage':{'complete_rate':1}},
                    'baseline_regimes':{'by_market_regime':base}}
        with patch.object(lab,'_load_plans',return_value=plans), \
             patch.object(lab.entry,'_bar_cache',return_value={}), \
             patch.object(lab.entry,'_replay',side_effect=replay), \
             patch.object(lab,'_replay',return_value=plans), \
             patch.object(lab,'_comparison',side_effect=comparison), \
             patch.object(lab,'_finish',side_effect=RuntimeError('simulated crash')):
            lab._history['temporary'] = [1]
            with self.assertRaisesRegex(RuntimeError,'simulated crash'):
                lab.run()
        self.assertEqual(lab._history,{})
        with self.store._connect() as conn:
            row = conn.execute('SELECT state_json,report_json FROM session_lab_experiments').fetchone()
        frozen = json.loads(row['state_json'])
        self.assertIsNone(row['report_json'])
        self.assertEqual(frozen['config'],asdict(cfg))
        self.assertEqual(frozen['regime_config'],asdict(regime))
        changed = replace(cfg, bootstrap_draws=777, fib_low=.49, min_holdout_filled=60)
        resumed = SessionBreakoutLab(self.store, source='paper_plans', config=changed)
        self.assertEqual(resumed.key, lab.key)
        def check_frozen(*args):
            self.assertEqual(resumed.config,cfg)
            self.assertEqual(resumed.regime_config,regime)
            return comparison(*args)
        with patch.object(resumed,'_load_plans',side_effect=AssertionError('reselected')), \
             patch.object(resumed.entry,'_bar_cache',return_value={}), \
             patch.object(resumed.entry,'_replay',side_effect=replay), \
             patch.object(resumed,'_replay',return_value=plans), \
             patch.object(resumed,'_comparison',side_effect=check_frozen) as compare:
            report = resumed.run()
        self.assertEqual(compare.call_count,1)
        self.assertTrue(report['holdout_opened'])
        self.assertEqual(report['status'],'review_candidate')
        self.assertEqual(resumed.config,changed)
        with patch.object(resumed,'_finish',side_effect=AssertionError('reopened')):
            self.assertEqual(resumed.run(),report)

    def test_legacy_unfinished_selection_is_preserved_and_blocked(self):
        lab = SessionBreakoutLab(self.store)
        state = {'report':{'status':'insufficient_data','advisory_only':True},'selected':{'name':'orb_15m'}}
        with self.store._connect() as conn:
            conn.execute('INSERT INTO session_lab_experiments VALUES (?,?,?,NULL)',
                         (lab.key,1,json.dumps(state)))
        with patch.object(lab,'_load_plans',side_effect=AssertionError('reselected')), \
             patch.object(lab,'_replay',side_effect=AssertionError('opened')):
            self.assertEqual(lab.run()['status'],'blocked_missing_config_snapshot')
        with self.store._connect() as conn:
            row = conn.execute('SELECT state_json,report_json FROM session_lab_experiments').fetchone()
        self.assertEqual(json.loads(row[0]),state)
        self.assertIsNone(row[1])

    def test_incomplete_snapshot_fails_before_replay(self):
        lab = SessionBreakoutLab(self.store)
        with self.assertRaisesRegex(ValueError,'Incomplete frozen'), \
             patch.object(lab,'_replay',side_effect=AssertionError('opened')):
            lab._finish({'snapshot_version':1,'config':{}})

    def test_macro_window_matches_previous_algorithm_exactly_with_gaps(self):
        macro = MacroCorrelation(self.store)
        dates = pd.bdate_range('2023-01-01',periods=740)
        rows = [{'session_date':d.date().isoformat(), 'close':100+math.sin(i)+i*.1}
                for i,d in enumerate(dates)]
        crypto = {r['session_date']:100+math.cos(i*.7)+i*.2 for i,r in enumerate(rows)}
        for i in (2,48,350):
            rows[i]['close'] = None
        rows[270]['close'] = -1
        del crypto[rows[150]['session_date']]
        for window, minimum in ((30,20),(90,60)):
            pairs = []
            for a,b in zip(rows,rows[1:]):
                v = a['close'],b['close'],crypto.get(a['session_date']),crypto.get(b['session_date'])
                if all(x is not None and x>0 for x in v):
                    pairs.append((b['session_date'],math.log(v[1]/v[0]),math.log(v[3]/v[2])))
            expected = []
            for end,_,_ in pairs:
                start = (pd.Timestamp(end)-pd.Timedelta(days=window)).date().isoformat()
                sample = [(x,y) for d,x,y in pairs if start<d<=end]
                corr = None
                if len(sample)>=minimum:
                    array = np.asarray(sample)
                    if np.std(array[:,0])>1e-12 and np.std(array[:,1])>1e-12:
                        corr = float(np.corrcoef(array.T)[0,1])
                expected.append({'period_end':end,'pairs':len(sample),'correlation':corr})
            self.assertEqual(macro.rolling(rows,crypto,window),expected)
        with self.assertRaises(ValueError):
            macro.rolling(rows,crypto,45)

    def test_macro_asset_scope_and_config_do_not_collide_in_same_millisecond(self):
        cutoff = day_end_ms('2026-08-31')
        macro = MacroCorrelation(self.store)
        for asset in ('DXY','WTI'):
            macro.ingest(asset,[('2026-08-27',100),('2026-08-28',101)],observed_at_ms=cutoff)
        runs = []
        with patch('macro_correlation.time.time',return_value=cutoff/1000):
            for asset in ('DXY','WTI'):
                scoped = MacroCorrelation(self.store,config=replace(MACRO_CORRELATION,assets=(asset,)))
                report = scoped.run(coins=('BTC/USDT',),as_of_ms=cutoff)
                self.assertEqual({r['asset'] for r in report['measurements']},{asset})
                self.assertEqual(report['missing_assets'],[])
                runs.append(report['run_id'])
        self.assertNotEqual(*runs)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM macro_correlation_runs').fetchone()[0],2)
