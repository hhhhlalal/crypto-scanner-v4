"""Synthetic fixtures validate mechanics, never contribute real training labels."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from config import LEARNING
from learning.feature_schema import MODEL_FEATURE_ORDER, schema_metadata
from learning.store import LearningStore
from futures_demo import realtime_learning as rl

DAY=86400000
START=1800000000000


def sample(index,eligible=True):
    stamp=START+index*2*3600000
    features={k:float(index%5) for k in MODEL_FEATURE_ORDER}
    snapshot=dict(id=str(index),symbol='BTCUSDT',created_ms=stamp-100,received_ms=stamp,
        features=features,feature_contract=schema_metadata(),features_available_ms=stamp,
        features_as_of_ms=stamp-100,sample_source='forward_demo_scanner',research_only=False)
    return dict(id=str(index),snapshot=snapshot,snapshot_hash=rl.digest(snapshot),source='forward_demo_scanner',
        event_time_ms=stamp,outcome_time_ms=stamp+1000,status='closed',filled=True,
        net_usdt='.2' if index%2 else '-.1',eligible=eligible,reasons=[] if eligible else ['incomplete_quote_path'])


def write_session(root,source=rl.STREAM):
    events=[dict(type='dataset',contract_hash=rl.CONTRACT_HASH,funding_complete=False),
        dict(type='scanner_cycle',received_ms=1000)]
    raw=''.join(json.dumps(e)+'\n' for e in events).encode()
    (root/'arrival.jsonl').write_bytes(raw)
    hash_=sha256(raw).hexdigest()
    (root/'forward_checkpoint.json').write_text(json.dumps(dict(format='bounded-forward-checkpoint-v1',final=True,contract_hash=rl.CONTRACT_HASH,
        last_received_ms=START+60*DAY,segment='session-1.json',arrival_bytes=len(raw),arrival_sha256=hash_)))
    (root/'receipt.json').write_text(json.dumps(dict(input_sha256=hash_)))
    (root/'session-1.json').write_text(json.dumps(dict(format='bounded-forward-demo-v1',source=source,contract_hash=rl.CONTRACT_HASH,partition='new_forward_observation',
        ended_ms=START+60*DAY,threshold_registered_before_observation='1.0',unused_for_threshold_selection=True)))


class RealtimeLearningTests(unittest.TestCase):
    def test_default_minimums_not_lowered(self):
        self.assertEqual((LEARNING.min_training_samples,LEARNING.min_training_days,LEARNING.min_new_labels),(500,30,100))
        report,parts=rl.readiness([],{},LEARNING,START+50*DAY)
        self.assertFalse(report['ready']);self.assertEqual(report['missing_samples'],500)
        self.assertIsNone(parts)

    def test_enough_real_time_labels_split_with_purge_and_freeze(self):
        rows=[sample(i) for i in range(600)]
        report,parts=rl.readiness(rows,{},LEARNING,START+60*DAY)
        self.assertTrue(report['ready'],report)
        train,val,test=parts
        self.assertLess(train.label_available_at_ms.max(),val.event_time_ms.min())
        self.assertLess(val.label_available_at_ms.max(),test.event_time_ms.min())
        self.assertEqual(sum(report['split'].values()),sum(map(len,parts)))
        again,_=rl.readiness(list(reversed(rows)),{},LEARNING,START+60*DAY)
        self.assertEqual(report['fingerprint'],again['fingerprint'])

    def test_insufficient_new_labels_and_identical_fingerprint(self):
        rows=[sample(i) for i in range(600)]
        report,_=rl.readiness(rows,{},LEARNING,START+60*DAY)
        prev=dict(trained_labels=report['label_fingerprints'],attempted_fingerprint=report['fingerprint'])
        check,_=rl.readiness(rows,prev,LEARNING,START+60*DAY)
        self.assertIn('minimum_new_labels',check['blockers'])
        self.assertIn('duplicate_fingerprint',check['blockers'])

    def test_future_labels_do_not_count(self):
        report,_=rl.readiness([sample(i) for i in range(600)],{},LEARNING,START+100)
        self.assertEqual(report['sample_counts']['eligible_terminal'],0)

    def test_pending_setup_cannot_disappear_from_holdout_denominator(self):
        rows=[sample(i) for i in range(601)]
        rows[-1]['eligible']=False
        report,_=rl.readiness(rows,{},LEARNING,START+60*DAY)
        # An incomplete setup within the frozen test interval must block training.
        rows[-1]['event_time_ms']=rows[-2]['event_time_ms']
        report,_=rl.readiness(rows,{},LEARNING,START+60*DAY)
        self.assertIn('test_cohort_incomplete',report['blockers'])

    def test_outcomes_crossing_validation_boundary_are_purged(self):
        rows=[sample(i) for i in range(600)]
        rows[0]['outcome_time_ms']=START+59*DAY
        report,parts=rl.readiness(rows,{},LEARNING,START+60*DAY)
        self.assertTrue(report['ready'])
        self.assertNotIn('0',parts[0].sample_id.tolist())

    def test_test_window_cannot_be_reused(self):
        rows=[sample(i) for i in range(600)]
        report,parts=rl.readiness(rows,{},LEARNING,START+60*DAY)
        report,_=rl.readiness(rows,dict(test_end_ms=int(parts[2].event_time_ms.max())),LEARNING,START+60*DAY)
        self.assertIn('test_window_already_used',report['blockers'])

    def test_store_dedupes_and_rejects_conflicting_snapshot_and_label(self):
        with tempfile.TemporaryDirectory() as directory:
            store=LearningStore(str(Path(directory)/'test.db'));row=sample(0)
            rl.ingest(store,[row,row]);self.assertEqual(len(rl.load_records(store)),1)
            wrong=dict(row,snapshot_hash='different')
            with self.assertRaises(rl.bp.Reject):rl.ingest(store,[wrong])
            with self.assertRaises(rl.bp.Reject):rl.ingest(store,[dict(row,net_usdt='100')])

    def test_public_quotes_and_historical_tape_not_training_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);write_session(root)
            rows,meta=rl.read_session(root)
            self.assertEqual(rows,[]);self.assertEqual(meta['setups'],0)
            write_session(root,source='historical_ohlcv_proxy')
            with self.assertRaises(rl.bp.Reject):rl.read_session(root)

    def test_unfinalized_or_tampered_tape_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);write_session(root)
            with (root/'arrival.jsonl').open('a') as f:f.write('{}\n')
            with self.assertRaises(rl.bp.Reject):rl.read_session(root)
            write_session(root);p=root/'forward_checkpoint.json';cp=json.loads(p.read_text());cp['final']=False;p.write_text(json.dumps(cp))
            with self.assertRaises(rl.bp.Reject):rl.read_session(root)

    def test_gap_nonterminal_or_missing_features_cannot_be_labeled(self):
        row=sample(0);setup=row['snapshot']
        setup['expires_ms']=setup['received_ms']+2000
        replay=dict(setups=[dict(id=row['id'],setup=setup,status='no_quote_expired',net=0)])
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);write_session(root)
            with patch.object(rl.es,'replay',return_value=replay):
                records,_=rl.read_session(root)
            self.assertFalse(records[0]['eligible'])
            self.assertIn('incomplete_quote_path',records[0]['reasons'])
            replay['setups'][0]['status']='open'
            with patch.object(rl.es,'replay',return_value=replay):records,_=rl.read_session(root)
            self.assertIn('not_eligible_terminal',records[0]['reasons'])

    def test_daily_insufficient_never_calls_trainer(self):
        with tempfile.TemporaryDirectory() as directory,patch.object(rl,'train_candidate') as train:
            result=rl.daily_check(directory,[],allow_train=True,now_ms=START+60*DAY)
            self.assertEqual(result['status'],'not_ready');train.assert_not_called()

    def test_daily_ready_trains_once_candidate_only_and_dedupes(self):
        rows=[sample(i) for i in range(600)]
        with tempfile.TemporaryDirectory() as directory,patch.object(rl,'read_session',return_value=(rows,dict(synthetic=True))),patch.object(rl,'missing_dependencies',return_value=[]),patch.object(rl,'train_candidate',return_value=dict(status='trained_candidate_only',test_end_ms=rows[-1]['event_time_ms'],promoted=False)) as train:
            result=rl.daily_check(directory,['synthetic'],allow_train=True,now_ms=START+60*DAY)
            self.assertEqual(result['status'],'trained_candidate_only');self.assertFalse(result['promoted'])
            self.assertFalse(result['accepted_for_paper']);train.assert_called_once()
            second=rl.daily_check(directory,['synthetic'],allow_train=True,now_ms=START+62*DAY)
            self.assertFalse(second['ready']);train.assert_called_once()
            self.assertIn('duplicate_fingerprint',second['blockers'])

    def test_missing_dependencies_block_before_training_claim(self):
        rows=[sample(i) for i in range(600)]
        with tempfile.TemporaryDirectory() as directory,patch.object(rl,'read_session',return_value=(rows,{})), \
             patch.object(rl,'missing_dependencies',return_value=['lightgbm']),patch.object(rl,'train_candidate') as train:
            report=rl.daily_check(directory,['fixture'],allow_train=True,now_ms=START+60*DAY)
            self.assertFalse(report['ready']);self.assertIn('runtime_dependencies',report['blockers'])
            train.assert_not_called()
            store=LearningStore(str(Path(directory)/'realtime.db'))
            self.assertIsNone(store.get_metadata(rl.KEY))

    def test_candidate_backend_keeps_unfilled_denominator_and_never_promotes(self):
        import numpy as np
        from learning.trainer import AdaptiveTrainer
        rows=[sample(i) for i in range(600)]
        for row in rows[::3]:row.update(filled=False,net_usdt='0')
        report,parts=rl.readiness(rows,{},LEARNING,START+60*DAY)
        self.assertTrue(report['ready'])
        class Booster:
            def predict(self,X,as_2d=False):return np.full((len(X),2),.6)
            def save_model(self,path):Path(path).write_text('synthetic model, mechanism test only')
        with tempfile.TemporaryDirectory() as directory:
            store=LearningStore(str(Path(directory)/'test.db'))
            with patch.object(AdaptiveTrainer,'_imports',return_value=(None,None,None)), \
                 patch.object(AdaptiveTrainer,'_fit_ensemble',return_value=Booster()), \
                 patch.object(AdaptiveTrainer,'_fit_calibration',return_value=([.5,.5],0.)), \
                 patch.object(AdaptiveTrainer,'_apply_calibration',return_value=np.ones(len(parts[2]))):
                result=rl.train_candidate(store,parts,LEARNING,Path(directory)/'candidate',report['fingerprint'])
            self.assertEqual(result['denominator'],len(parts[2]))
            self.assertLess(result['filled_baseline'],result['denominator'])
            self.assertAlmostEqual(result['baseline']['net_per_setup'],sum(parts[2].net_usdt)/len(parts[2]))
            self.assertFalse(result['promoted']);self.assertFalse(result['accepted_for_paper'])
            self.assertEqual(result['acceptance_blocker'],'candidate_quote_lifecycle_replay_and_mtm_drawdown_required')

    def test_learning_cli_ready_entrypoint_uses_only_candidate_job(self):
        import io,sys
        from contextlib import redirect_stdout
        import learning_cli
        rows=[sample(i) for i in range(600)]
        # Give the mocked realtime rows past dates, without changing the real quota.
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(sys,'argv',['learning_cli.py','demo-realtime-check','--state-dir',directory,'--session','synthetic','--train-candidate']), \
             patch.object(rl,'read_session',return_value=(rows,dict(synthetic=True))), \
             patch.object(rl,'missing_dependencies',return_value=[]), \
             patch.object(rl.time,'time_ns',return_value=(START+60*DAY)*1000000), \
             patch.object(rl,'train_candidate',return_value=dict(status='trained_candidate_only',test_end_ms=rows[-1]['event_time_ms'],promoted=False)) as train, \
             redirect_stdout(io.StringIO()) as output:
            learning_cli.main()
            result=json.loads(output.getvalue())
            self.assertEqual(result['status'],'trained_candidate_only')
            self.assertFalse(result['accepted_for_paper']);train.assert_called_once()

    def test_failed_training_attempt_is_not_retried_on_same_snapshot(self):
        rows=[sample(i) for i in range(600)]
        with tempfile.TemporaryDirectory() as directory,patch.object(rl,'read_session',return_value=(rows,{})),patch.object(rl,'missing_dependencies',return_value=[]),patch.object(rl,'train_candidate',side_effect=RuntimeError('synthetic failure')) as train:
            failed=rl.daily_check(directory,['fixture'],allow_train=True,now_ms=START+60*DAY)
            self.assertEqual(failed['status'],'training_failed')
            result=rl.daily_check(directory,['fixture'],allow_train=True,now_ms=START+62*DAY)
            self.assertIn('duplicate_fingerprint',result['blockers']);train.assert_called_once()


if __name__=='__main__':unittest.main()
