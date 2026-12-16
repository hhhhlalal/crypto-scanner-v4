import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_active_learning as active_fixtures
import test_forward_trial as trial_fixtures
from learning.economic_learning import EconomicSetupPredictor, EconomicSetupTrainer
from learning.training.feedback_store import FeedbackStore
from learning.forward_trial import TRIAL_VERSION
from learning.learning_efficacy import seal_report
from learning.training.model_bundles import ModelRegistry, active_paths, freeze_bundle, publish_training_pair
from learning.governance.model_governance import ModelGovernance, governance_status
from learning.governance.policy_registry import encode
from learning.store import LearningStore
from market.live_prices import PriceStore


class GovernanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = active_fixtures.ActiveTrainingTests()
        cls.fx.setUp()
        cls.addClassCleanup(cls.fx.doCleanups)
        cls.fx.insert(n=30)
        trainer = EconomicSetupTrainer(cls.fx.store,cls.fx.learning,cls.fx.config,cls.fx.policy)
        with mock.patch.object(trainer,'dataset',return_value=cls.fx.frame):
            first = trainer.train(promote=False)
            cls.incumbent = first['learning_efficacy']['artifacts']['candidate']
            publish_training_pair(cls.fx.config,cls.incumbent['fill']['path'],cls.incumbent['profit']['path'])
            cls.result = trainer.train(promote=False)
        with cls.fx.store._connect() as conn:
            cls.source_row = dict(conn.execute('SELECT * FROM model_runs WHERE run_id=?',(cls.result['run_id'],)).fetchone())

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+'/paper.db')
        self.learning = replace(self.fx.learning,database_path=self.store.database_path,candidate_dir=self.tmp.name+'/candidates')
        self.config = replace(self.fx.config,active_fill_model_path=self.tmp.name+'/fill.txt',active_profit_model_path=self.tmp.name+'/profit.txt')
        for head,path in (('fill',self.config.active_fill_model_path),('profit',self.config.active_profit_model_path)):
            for suffix in ('','.meta.json','.xgb'):
                src = self.incumbent[head]['path']+suffix
                dst = path+suffix
                if os.path.exists(src):
                    shutil.copy2(src, dst)
        with self.store._connect() as conn:
            names = ','.join(self.source_row)
            conn.execute(f"INSERT INTO model_runs ({names}) VALUES ({','.join('?' for _ in self.source_row)})",tuple(self.source_row.values()))
        self.manager = ModelGovernance(self.store,self.learning,self.config,self.fx.policy)
        self.fixture = SimpleNamespace(store=self.store,learning=self.learning,fx=self.fx,ledger=FeedbackStore(self.store),
            clock=self.result['learning_efficacy']['generated_at_ms']+10000)
        self.fixture.label = lambda *a,**kw: trial_fixtures.ForwardTrialTests.label(self.fixture,*a,**kw)
        timer = mock.patch('learning.governance.model_governance.time.time',side_effect=lambda:self.fixture.clock/1000)
        timer.start()
        self.addCleanup(timer.stop)

    def start(self):
        result = self.manager.start(self.result['run_id'])
        trial = self.manager.trials['challenger']._trial()
        self.fixture.start_ms,self.fixture.end_ms = trial['started_at_ms'],trial['ends_at_ms']
        self.fixture.trial = self.manager.trials['challenger']
        return result

    def add(self,i=0,**kwargs):
        return trial_fixtures.ForwardTrialTests.add(self.fixture,i,**kwargs)

    def heartbeat(self):
        prices = PriceStore(self.store)
        with self.store._connect() as conn:
            rows = conn.execute('SELECT symbol FROM paper_trades').fetchall()
        prices.write('binance',[{'contract':r[0].replace('/',''),'price':100,'event_ms':self.fixture.clock,
            'received_ms':self.fixture.clock,'source':'mark_ws'} for r in rows],
            {'mode':'streaming','updated_at_ms':self.fixture.clock})

    def transition_report(self,name='challenger',rollback=False):
        """Synthetic gate result for transition tests; cohort scoring is tested separately."""
        raw = self.manager.trials[name]._trial()
        bundle = json.loads(raw['bundle_json'])
        report = seal_report({'version':TRIAL_VERSION,'purpose':name,'trial_id':raw['trial_id'],
            'run_id':raw['run_id'],'bundle_fingerprint':bundle['report_fingerprint'],'generated_at_ms':self.fixture.clock,
            'status':'regressed' if rollback else 'improved','review_ready':not rollback,'rollback_ready':rollback,
            'regime_calibration':{'passed':True}})
        with self.store._connect() as conn:
            conn.execute(f'INSERT INTO {name}_trial_reports VALUES (?,?,?,?)',
                (report['report_fingerprint'],raw['trial_id'],self.fixture.clock,encode(report)))
        return report

    def test_enrollment_uses_actual_incumbent_and_preserves_ablation_namespace(self):
        self.assertEqual(governance_status(self.store,self.config)['status'],'not_started')
        self.start()
        bundle = json.loads(self.fixture.trial._trial()['bundle_json'])
        state = self.manager.registry.read()
        self.assertEqual(bundle['arms']['control']['metadata']['run_id'],state['active']['run_id'])
        self.assertEqual(bundle['arms']['control']['metadata']['model_role'],'economic_setup_shadow_two_stage')
        self.assertNotEqual(state['active']['run_id'],state['candidate']['run_id'])
        identifier, result = self.add()
        self.assertEqual(result['captured'],1)
        self.assertEqual(self.manager.capture({'new_setups':[{'paper_trade_id':identifier}]})['captured'],0)
        self.assertEqual(self.manager.tick()['status'],'trial')
        self.assertFalse(self.manager.health()['healthy'])
        self.manager.stop('operator_test')
        with self.assertRaisesRegex(ValueError,'already enrolled'):
            self.manager.start(self.result['run_id'])

    def test_full_real_cohort_remains_prospective_and_reuses_fixed_gate(self):
        self.start()
        for i in range(64): self.add(i,label=True)
        self.assertEqual(self.fixture.trial.evaluate()['status'],'collecting')
        self.fixture.clock = self.fixture.end_ms+10*3600000
        report = self.fixture.trial.evaluate()
        self.assertEqual(report['counts']['scored'],64)
        self.assertEqual(report['coverage'],1)
        self.assertIn(report['status'],('improved','regressed','inconclusive'))
        self.assertEqual(report['purpose'],'challenger')
        self.assertFalse(report['auto_applied'])
        self.assertEqual(self.fixture.trial.evaluate(),report)

    def test_source_mutation_and_wrong_scope_cannot_enroll(self):
        self.manager = ModelGovernance(self.store,replace(self.learning,strategy_version='wrong'),self.config,self.fx.policy)
        with self.assertRaises(ValueError): self.start()
        self.assertIsNone(self.manager.registry.read())

    def test_atomic_pointer_and_audit_rollback_on_interrupted_transaction(self):
        self.start()
        before = self.manager.registry.read()
        paths = active_paths(self.config)
        with self.assertRaises(RuntimeError):
            with self.manager.registry.transaction() as conn:
                self.manager.registry.write_conn(conn,{**before,'active':before['candidate']},'test_interrupt')
                raise RuntimeError('process failure before commit')
        self.assertEqual(active_paths(self.config),paths)
        self.assertEqual(self.manager.registry.read(),before)
        with self.manager.registry.transaction() as conn, self.assertRaises(sqlite3.IntegrityError):
            conn.execute('DELETE FROM shadow_registry_events')

    def test_training_cannot_replace_a_managed_incumbent(self):
        self.start()
        before = self.manager.registry.read()
        candidate = before['candidate']['files']
        self.assertFalse(publish_training_pair(self.config,candidate['fill']['path'],candidate['profit']['path']))
        self.assertEqual(self.manager.registry.read(),before)

    def test_enrollment_recovers_commit_interruption_without_restarting_window(self):
        with mock.patch.object(self.manager.registry,'write_conn',side_effect=OSError('disk interrupted')):
            with self.assertRaises(OSError): self.start()
        original = self.manager.trials['challenger']._trial()
        self.assertIsNone(self.manager.registry.read())
        self.fixture.clock += 3600000
        self.start()
        recovered = self.manager.trials['challenger']._trial()
        self.assertEqual(recovered['trial_id'],original['trial_id'])
        self.assertEqual(recovered['started_at_ms'],original['started_at_ms'])
        self.assertEqual(self.manager.tick()['status'],'trial')

    def test_changed_historical_gate_configuration_pauses_governance(self):
        self.start()
        self.manager.economic = replace(self.config,min_fill_auc=self.config.min_fill_auc+.01)
        with self.assertRaisesRegex(ValueError,'gates changed'):
            self.manager.tick()

    def test_promotion_checks_data_and_historical_gates_then_starts_new_monitor(self):
        self.start()
        report = self.transition_report()
        old = self.manager.registry.read()['active']
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=report), \
             mock.patch.object(self.manager.trainer,'_promotion_decision',return_value=(True,'ok')) as gate:
            self.assertEqual(self.manager.tick()['status'],'promotion_blocked')
            gate.assert_called()
            self.heartbeat()
            with mock.patch.object(self.manager.trainer,'_promotion_decision',return_value=(False,'too_few_oos_selected')):
                self.assertEqual(self.manager.tick()['status'],'promotion_blocked')
            result = self.manager.tick()
        self.assertEqual(result['status'],'promoted_shadow')
        after = self.manager.registry.read()
        self.assertEqual(after['previous'],old)
        self.assertEqual(after['active']['run_id'],self.result['run_id'])
        monitor = self.manager.trials['monitor']._trial()
        self.assertEqual(monitor['started_at_ms'],self.fixture.clock)
        self.assertEqual(self.manager.trials['monitor'].evaluate()['counts']['eligible'],0)
        predictor = EconomicSetupPredictor(self.config,expected_strategy_version=self.learning.strategy_version,
            expected_policy_version=self.fx.policy.policy_version)
        self.assertTrue(predictor.is_ready)
        self.assertEqual(predictor.metadata['run_id'],after['active']['run_id'])

    def test_missing_regime_guard_blocks_otherwise_passing_promotion(self):
        self.start()
        self.heartbeat()
        before = self.manager.registry.read()['active']
        report = self.transition_report()
        report.pop('regime_calibration')
        report = seal_report(report)
        with self.store._connect() as conn:
            conn.execute('INSERT INTO challenger_trial_reports VALUES (?,?,?,?)',
                (report['report_fingerprint'],report['trial_id'],self.fixture.clock,encode(report)))
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=report), \
             mock.patch.object(self.manager.trainer,'_promotion_decision',return_value=(True,'ok')):
            result = self.manager.tick()
        self.assertEqual(result['status'],'promotion_blocked')
        self.assertFalse(result['regime_gate']['passed'])
        self.assertEqual(self.manager.registry.read()['active'],before)

    def test_corrupt_active_bundle_rolls_back_without_using_legacy_files(self):
        self.start()
        with self.manager.registry.transaction() as conn:
            state = self.manager.registry.read_conn(conn)
            self.manager.registry.write_conn(conn,{**state,'previous':state['active'],'active':state['candidate']},'test_promotion')
        state = self.manager.registry.read()
        Path(state['active']['files']['profit_meta']['path']).write_text('{}')
        self.assertTrue(active_paths(self.config)[0].endswith('.invalid'))
        self.assertEqual(self.manager.tick()['status'],'rolled_back')
        self.assertEqual(self.manager.registry.read()['active'],state['previous'])
        self.assertTrue(Path(active_paths(self.config)[0]).is_file())

    def test_monitor_rollback_requires_new_paired_evidence_and_healthy_data(self):
        self.start()
        self.heartbeat()
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=self.transition_report()), \
             mock.patch.object(self.manager.trainer,'_promotion_decision',return_value=(True,'ok')):
            self.manager.tick()
        old = self.manager.registry.read()['previous']
        self.fixture.clock += 30000
        report = self.transition_report('monitor',rollback=True)
        with mock.patch.object(self.manager.trials['monitor'],'evaluate',return_value=report):
            self.assertEqual(self.manager.tick()['status'],'monitoring')
            self.heartbeat()
            self.assertEqual(self.manager.tick()['status'],'rolled_back')
        self.assertEqual(self.manager.registry.read()['active'],old)

    def test_unbacked_report_and_unbound_historical_incumbent_cannot_promote(self):
        self.start()
        self.heartbeat()
        report = self.transition_report()
        fake = seal_report({**report,'generated_at_ms':self.fixture.clock+1})
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=fake), self.assertRaisesRegex(ValueError,'immutable'):
            self.manager.tick()
        with self.manager.registry.transaction() as conn:
            state = self.manager.registry.read_conn(conn)
            self.manager.registry.write_conn(conn,{**state,'training_incumbent_metrics':{}},'test_unbound')
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=report):
            result = self.manager.tick()
        self.assertEqual(result['status'],'promotion_blocked')
        self.assertEqual(result['historical_gate']['reason'],'historical_incumbent_identity_unavailable')

    def test_mature_feedback_and_candle_gaps_block_data_health(self):
        self.start()
        self.add()
        self.heartbeat()
        self.assertTrue(self.manager.health()['healthy'])
        self.fixture.clock += 5*3600000
        self.heartbeat()
        self.assertEqual(self.manager.health()['mature_feedback_pending'],1)
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET status='DATA_REPAIR_PENDING'")
        self.assertIn('candle_repair_pending',self.manager.health()['reasons'])

    def _audit_rows(self):
        with self.manager.registry.transaction() as conn:
            return conn.execute('SELECT * FROM shadow_registry_events ORDER BY id').fetchall()

    def _fail_audit_inserts(self):
        with self.manager.registry.transaction() as conn:
            conn.execute("""CREATE TRIGGER fail_test_audit BEFORE INSERT ON shadow_registry_events
                BEGIN SELECT RAISE(ABORT,'audit insert failed'); END""")

    def test_kernel_audit_failure_preserves_pointer_and_monitor_resume(self):
        self.start()
        self.heartbeat()
        report = self.transition_report()
        before, events = self.manager.registry.read(), self._audit_rows()
        self._fail_audit_inserts()
        with mock.patch.object(self.fixture.trial,'evaluate',return_value=report), \
             mock.patch.object(self.manager.trainer,'_promotion_decision',return_value=(True,'ok')):
            with self.assertRaisesRegex(sqlite3.IntegrityError,'audit insert failed'):
                self.manager.tick()
            self.assertEqual(self.manager.registry.read(),before)
            self.assertEqual(self._audit_rows(),events)
            # Trial ledger is a separate DB. Retry must reuse the existing window.
            monitor = self.manager.trials['monitor']._trial()
            self.assertIsNotNone(monitor)
            with self.manager.registry.transaction() as conn:
                conn.execute('DROP TRIGGER fail_test_audit')
            self.assertEqual(self.manager.tick()['status'],'promoted_shadow')
            resumed = self.manager.trials['monitor']._trial()
            self.assertEqual(resumed['trial_id'],monitor['trial_id'])
            self.assertEqual(resumed['started_at_ms'],monitor['started_at_ms'])

    def test_kernel_rollback_audit_failure_keeps_active_and_previous(self):
        self.start()
        with self.manager.registry.transaction() as conn:
            state = self.manager.registry.read_conn(conn)
            self.manager.registry.write_conn(conn,
                {**state,'previous':state['active'],'active':state['candidate']},'test_promotion')
        before, events = self.manager.registry.read(), self._audit_rows()
        self._fail_audit_inserts()
        with self.assertRaisesRegex(sqlite3.IntegrityError,'audit insert failed'):
            self.manager.rollback('test')
        self.assertEqual(self.manager.registry.read(),before)
        self.assertEqual(self._audit_rows(),events)
        self.assertEqual(self.manager.trials['challenger']._trial()['trial_id'],before['trial_id'])

    def test_kernel_invalid_rollback_target_is_rejected_before_publication(self):
        self.start()
        state = self.manager.registry.read()
        invalid = {**state,'previous':{'version':'invalid'}}
        with self.manager.registry.transaction() as conn, \
             mock.patch.object(self.manager.registry,'write_conn') as write:
            with self.assertRaisesRegex(ValueError,'Invalid shadow bundle'):
                self.manager._rollback(conn,invalid,'test')
            write.assert_not_called()
        self.assertEqual(self.manager.registry.read(),state)

    def test_kernel_registry_seal_and_rollback_return_contract(self):
        self.start()
        before = self.manager.registry.read()
        state = {**before,'previous':before['active'],'active':before['candidate']}
        with self.manager.registry.transaction() as conn:
            result = self.manager._rollback(conn,state,'test')
        expected = {**state,'active':state['previous'],'previous':None,
                    'phase':'rolled_back','last_reason':'test'}
        self.assertEqual(result,expected)
        saved = self.manager.registry.read()
        self.assertEqual(saved,seal_report({**expected,'version':'shadow-registry-v1',
                                           'updated_at_ms':int(self.fixture.clock)}))
        audit = self._audit_rows()[-1]
        self.assertEqual(json.loads(audit[3]),saved)
