import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import test_active_learning as active_fixtures
from test_execution_replay import insert_plan, plan_fixture, INTERVAL
from config import FORWARD_TRIAL
from learning.economic_learning import EconomicSetupTrainer
from learning.feedback_store import FeedbackStore
from learning.feedback import FeedbackEngine
from learning.forward_trial import ForwardTrial, FEATURE_HASH, trial_status
from learning.learning_efficacy import EfficacyLedger, seal_report
from learning.policy_registry import encode
from learning.store import LearningStore


class ForwardTrialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = active_fixtures.ActiveTrainingTests()
        cls.fx.setUp()
        cls.addClassCleanup(cls.fx.doCleanups)
        cls.fx.insert(n=30)
        trainer = EconomicSetupTrainer(cls.fx.store,cls.fx.learning,cls.fx.config,cls.fx.policy)
        with mock.patch.object(trainer,'dataset',return_value=cls.fx.frame):
            cls.result = trainer.train(promote=False)
        cls.source_report = cls.result['learning_efficacy']
        assert 'control' in cls.source_report['artifacts']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+'/trial.db')
        self.learning = replace(self.fx.learning,candidate_dir=self.tmp.name+'/candidates')
        self.trial = ForwardTrial(self.store,self.learning,self.fx.policy,self.fx.config)
        self.ledger = FeedbackStore(self.store)
        EfficacyLedger(self.store).record(self.source_report)
        self.clock = self.source_report['generated_at_ms']+10000
        self.now = mock.patch('learning.forward_trial._now',side_effect=lambda:self.clock)
        self.now.start()
        self.addCleanup(self.now.stop)

    def start(self):
        self.started = self.trial.start(self.result['run_id'])
        self.start_ms = self.started['started_at_ms']
        self.end_ms = self.started['ends_at_ms']
        return self.started

    def add(self, i=0, *, signal=None, source='paper_forward', capture=True, label=False, utility=None,
            snapshot_changes=None, availability=None, strategy=None):
        signal = signal if signal is not None else self.start_ms+INTERVAL+i*3*3600000
        identifier = f'plan-{i}'
        plan = plan_fixture(identifier,start=signal)
        plan.update(strategy_version=strategy or self.learning.strategy_version,policy_version=self.fx.policy.policy_version,
                    symbol=f'COIN{i}/USDT')
        insert_plan(self.store,plan)
        feature_row = self.fx.frame.iloc[i % len(self.fx.frame)]
        snapshot = {'features':{}, 'plan':plan,
                    'feature_snapshot_schema_hash':FEATURE_HASH,'learning_target_version':self.fx.config.target_version}
        from learning.economic_learning import ECONOMIC_FEATURE_ORDER
        snapshot['features'] = {f:float(feature_row[f]) for f in ECONOMIC_FEATURE_ORDER}
        snapshot.update(snapshot_changes or {})
        forecast = {'prediction_id':identifier,'paper_trade_id':identifier,'source':source,'strategy_version':plan['strategy_version'],
            'policy_version':self.fx.policy.policy_version,'exchange':'binance','symbol':plan['symbol'],'side':'LONG',
            'signal_time_ms':signal,'recorded_at_ms':signal+1000,'horizon_end_ms':signal+4*INTERVAL,
            'model_run_id':'incumbent','forecast_status':'invalid','snapshot_json':encode(snapshot)}
        with self.store._connect() as conn:
            self.ledger.insert_prediction(conn,forecast)
        self.clock = signal+2000
        registration = {'new_setups':[{'paper_trade_id':identifier}]}
        result = self.trial.capture(registration) if capture else None
        if label:
            self.label(identifier,i,utility=utility,availability=availability)
        return identifier,result

    def label(self,identifier,i=0,*,utility=None,availability=None,provenance='paper_tracker_observation'):
        with self.store._connect() as conn:
            signal = conn.execute('SELECT signal_time_ms FROM feedback_predictions WHERE prediction_id=?',(identifier,)).fetchone()[0]
        fill = int(i%3 != 0)
        net = ((1.5 if i%2 else -1.2)*fill) if utility is None else utility
        available = signal+3*INTERVAL if availability is None else availability
        values = [('fill',float(fill)),('utility',net)]+([('profit',float(net>0))] if fill else [])
        with self.store._connect() as conn:
            conn.executemany('INSERT INTO feedback_labels(prediction_id,target,value,available_at_ms,recorded_at_ms,provenance) VALUES (?,?,?,?,?,?)',
                [(identifier,key,v,available,available+1000,provenance) for key,v in values])
            conn.execute("UPDATE feedback_progress SET status='complete' WHERE prediction_id=?",(identifier,))

    def report(self, now=None):
        self.clock = now or self.end_ms+10*INTERVAL
        return self.trial.evaluate()

    def test_real_bundle_freezes_models_and_forecasts_do_not_change_primary_model_or_trade(self):
        self.start()
        identifier,result = self.add()
        self.assertEqual(result['captured'],1)
        with self.store._connect() as conn:
            row = conn.execute('SELECT * FROM paper_trades').fetchone()
            pair = json.loads(conn.execute('SELECT pair_json FROM forward_trial_predictions').fetchone()[0])
        self.assertEqual(row['status'],'WAIT_ENTRY')
        self.assertIsNone(row['fill_time_ms'])
        self.assertEqual(set(pair['predictions']), {'candidate','control'})
        for arm in pair['predictions'].values():
            self.assertTrue(0 <= arm['fill'] <= 1)
            self.assertTrue(np.isfinite(arm['expected_r']))
        self.assertFalse(Path(self.fx.config.active_fill_model_path).exists())
        for table in ('forward_trials','forward_trial_predictions'):
            with self.store._connect() as conn, self.assertRaises(sqlite3.IntegrityError):
                conn.execute('DELETE FROM '+table)

    def test_real_feedback_snapshot_flows_into_trial_without_active_primary_model(self):
        from config import PAPER_TRACKER
        import test_feedback as fixtures
        self.start()
        signal = self.start_ms+INTERVAL
        plan = plan_fixture('real-feedback',start=signal)
        plan.update(strategy_version=self.learning.strategy_version,policy_version=self.fx.policy.policy_version)
        insert_plan(self.store,plan)
        score = fixtures.FeedbackTests().score()
        registration = {'new_setups':[{'paper_trade_id':'real-feedback','symbol':score.symbol}]}
        engine = FeedbackEngine(self.store,self.learning,self.fx.policy,replace(PAPER_TRACKER,horizon_bars=4))
        self.clock = signal+2000
        engine.capture(scores={score.symbol:score},ta_by_symbol={score.symbol:SimpleNamespace(as_of_ms=signal)},
            registration=registration,selected_symbols=[score.symbol],exchange='binance',now_ms=signal+1000)
        self.assertEqual(self.trial.capture(registration)['captured'],1)

    def test_only_one_active_trial_and_same_pair_cannot_be_restarted(self):
        self.start()
        with self.assertRaises(ValueError): self.trial.start(self.result['run_id'])
        self.trial.stop('operator stopped')
        with self.assertRaises(ValueError): self.trial.start(self.result['run_id'])
        self.assertEqual(self.report()['status'],'stopped')

    def test_no_compatible_control_is_clear_error(self):
        with self.assertRaisesRegex(ValueError,'No matched'): self.trial.start('missing')
        other = ForwardTrial(self.store,self.learning,replace(self.fx.policy,policy_version='other'),self.fx.config)
        with self.assertRaises(ValueError): other.start(self.result['run_id'])

    def test_old_future_rejected_and_wrong_target_forecasts_do_not_enter_trial(self):
        self.start()
        _,old = self.add(0,signal=self.start_ms-INTERVAL)
        _,rejected = self.add(1,source='rejected_shadow')
        _,target = self.add(2,snapshot_changes={'learning_target_version':'other'})
        self.assertEqual([r['captured'] for r in (old,rejected,target)], [0,0,0])
        report = self.report()
        self.assertEqual(report['counts']['eligible'],2)
        self.assertEqual(report['status'],'incomplete_capture')

    def test_causal_recheck_rejects_lock_delay_or_already_observed_outcome(self):
        self.start()
        identifier,_ = self.add(capture=False)
        self.clock += INTERVAL
        self.assertEqual(self.trial.capture({'new_setups':[{'paper_trade_id':identifier}]})['captured'],0)
        self.clock -= INTERVAL
        self.label(identifier)
        self.assertEqual(self.trial.capture({'new_setups':[{'paper_trade_id':identifier}]})['captured'],0)

    def test_duplicate_capture_and_restart_are_idempotent(self):
        self.start()
        identifier,_ = self.add()
        restarted = ForwardTrial(self.store,self.learning,self.fx.policy,self.fx.config)
        self.assertEqual(restarted.capture({'new_setups':[{'paper_trade_id':identifier}]})['captured'],0)
        self.assertEqual(self.report()['counts']['paired'],1)

    def test_prediction_work_crossing_candle_boundary_cannot_backdate_capture(self):
        self.start()
        identifier,_ = self.add(capture=False)
        models = self.trial._models
        def delayed(bundle):
            result = models(bundle)
            self.clock += INTERVAL
            return result
        with mock.patch.object(self.trial,'_models',side_effect=delayed):
            result = self.trial.capture({'new_setups':[{'paper_trade_id':identifier}]})
        self.assertEqual(result['captured'],0)

    def test_nonfinite_features_and_changed_runtime_cannot_create_trial_forecasts(self):
        self.start()
        _,result = self.add(snapshot_changes={'features':{}})
        self.assertEqual(result['captured'],0)
        with mock.patch('learning.forward_trial._engine',return_value={'changed':True}), self.assertRaisesRegex(ValueError,'engine/runtime changed'):
            self.add(1)

    def test_model_tampering_is_detected_even_when_boosters_are_cached(self):
        self.start()
        self.add()
        bundle = json.loads(self.trial._trial()['bundle_json'])
        path = Path(bundle['arms']['candidate']['models']['fill']['path'])
        path.write_bytes(path.read_bytes()+b'\nchanged')
        with self.assertRaisesRegex(ValueError,'Frozen model changed'): self.add(1)

    def test_cached_report_must_match_trial_identity_and_malformed_cache_is_readable(self):
        self.start()
        report = self.report()
        key = 'forward_trial_report:'+self.started['trial_id']
        self.store.set_metadata(key,encode(seal_report({**report,'trial_id':'other'})))
        self.assertEqual(self.trial.evaluate()['status'],'invalid_report')
        self.assertEqual(trial_status(self.store,*self.trial.scope)['status'],'invalid_report')
        self.store.set_metadata(key,'{bad')
        self.assertEqual(trial_status(self.store,*self.trial.scope)['status'],'invalid_report')

    def test_full_window_and_all_horizons_are_required_before_conclusion(self):
        self.start()
        self.add(label=True)
        self.assertEqual(self.report(self.start_ms+5*INTERVAL)['status'],'collecting')
        self.add(1,signal=self.end_ms-INTERVAL,label=True)
        report = self.report(self.end_ms+1000)
        self.assertEqual(report['status'],'awaiting_horizons')
        self.assertFalse(report['review_ready'])

    def test_pending_and_missing_forecasts_stay_in_all_accepted_denominator(self):
        self.start()
        self.add(0,label=True)
        self.add(1)
        self.add(2,capture=False)
        report = self.report()
        self.assertEqual(report['counts']['eligible'],3)
        self.assertEqual(report['counts']['scored'],1)
        self.assertEqual(report['coverage'],1/3)
        self.assertEqual(report['status'],'incomplete_capture')
        self.assertFalse(report['review_ready'])

    def test_proxy_provenance_blocks_review(self):
        self.start()
        identifier,_ = self.add()
        self.label(identifier,provenance='rejected_ohlcv_counterfactual')
        self.assertEqual(self.report()['status'],'invalid_evidence')

    def test_labels_cannot_precede_capture_or_be_recorded_in_the_future(self):
        self.start()
        identifier,_ = self.add()
        self.label(identifier,availability=self.clock-1)
        self.assertEqual(self.report()['status'],'invalid_evidence')

    def test_future_label_recording_blocks_review_even_after_horizon(self):
        self.start()
        identifier,_ = self.add()
        self.label(identifier,availability=self.end_ms+100*INTERVAL)
        self.assertEqual(self.report()['status'],'invalid_evidence')

    def test_comparison_uses_frozen_thresholds_and_final_report_is_idempotent(self):
        self.start()
        for i in range(64): self.add(i,label=True)
        # 64 distinct signals across >7 days, with both fill/profit classes.
        self.trial.economic = replace(self.fx.config,min_paper_holdout_samples=10000)
        report = self.report()
        self.assertIn(report['status'], {'improved','regressed','inconclusive'})
        self.assertEqual(report['counts']['scored'],64)
        self.assertFalse(report['auto_applied'])
        self.assertEqual(self.report(self.clock+10000),report)
        cached = trial_status(self.store,*self.trial.scope)
        self.assertEqual(cached['report'],report)
        with self.store._connect() as conn, self.assertRaises(sqlite3.IntegrityError):
            conn.execute('DELETE FROM forward_trial_reports')

    def test_capture_limit_is_visible_as_missing_evidence_not_a_selected_subset(self):
        self.trial.config = replace(FORWARD_TRIAL,max_capture_per_cycle=1)
        self.start()
        a,_ = self.add(0,capture=False)
        b,_ = self.add(1,signal=self.start_ms+INTERVAL,capture=False)
        result = self.trial.capture({'new_setups':[{'paper_trade_id':a},{'paper_trade_id':b}]})
        self.assertEqual((result['captured'],result['overflow']),(1,1))
        report = self.report()
        self.assertEqual(report['counts']['missing_forecasts'],1)
        self.assertFalse(report['review_ready'])
