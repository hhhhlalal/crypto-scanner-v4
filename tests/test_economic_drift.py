import hashlib
import importlib.util
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest import mock

import test_economic_payoff as payoff_fixtures

from config import DRIFT, ECONOMIC_LEARNING, LEARNING, TRADE_LIFECYCLE
from learning.economics.drift import EconomicDriftMonitor, FEATURES, HOUR, ks_distance, load_latest_drift
from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor, EconomicSetupTrainer
from learning.training.feedback_store import FeedbackStore
from learning.store import LearningStore
from learning.training.jobs import DailyTrainingScheduler

START = 1_700_000_000_000


class EconomicDriftTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+"/learning.db")
        self.learning = replace(LEARNING, strategy_version="drift-test", mode="paper", enabled=True,
                                candidate_dir=self.tmp.name+"/candidates")
        self.policy = replace(TRADE_LIFECYCLE, policy_version="drift-policy")
        self.economic = replace(ECONOMIC_LEARNING, enabled=True, auto_train=True,
            active_fill_model_path=self.tmp.name+"/fill.txt", active_profit_model_path=self.tmp.name+"/profit.txt")
        self.config = replace(DRIFT, window_predictions=60, min_samples=30, min_filled=10,
                              min_signal_days=2, min_signal_times=10)
        self.monitor = EconomicDriftMonitor(self.store, self.learning, self.economic, self.policy, self.config)
        self.ledger = FeedbackStore(self.store)
        self.meta = {"run_id": "forward-1", "trained_at_ms": START-HOUR,
            "model_role": "economic_setup_shadow_two_stage", "strategy_version": self.learning.strategy_version,
            "plan_policy_version": self.policy.policy_version, "target_version": self.economic.target_version,
            "feature_order": list(ECONOMIC_FEATURE_ORDER),
            "feature_schema_hash": hashlib.sha256("|".join(ECONOMIC_FEATURE_ORDER).encode()).hexdigest()[:16]}
        self.active()

    def active(self, **changes):
        self.meta.update(changes)
        for path in (self.economic.active_fill_model_path, self.economic.active_profit_model_path):
            Path(path).write_text("test model file", encoding="utf-8")
            Path(path+".meta.json").write_text(json.dumps(self.meta), encoding="utf-8")

    def add(self, first, count=60, *, bad=False, shift=False, source="paper_forward",
            model=None, strategy=None, policy=None, provenance="paper_tracker_observation",
            incomplete=False, label_delay=0, snapshot_changes=None, group_size=1, fill_override=None):
        for i in range(first, first+count):
            signal = START+(i//group_size)*HOUR
            run = model or self.meta["run_id"]
            identifier = f"{source}:{strategy or self.learning.strategy_version}:{policy or self.policy.policy_version}:{run}:{i}"
            fill = int(i % 3 != 0) if fill_override is None else fill_override
            utility = (-2.0 if bad else 1.0) if i % 2 else (2.0 if bad else -1.0)
            utility *= fill
            forecast = {"fill": .7, "profit": .5, "utility": 0.0}
            snap = {"model_run_id": run, "model_trained_at_ms": self.meta["trained_at_ms"],
                "prediction_time_ms": signal+500, "feature_schema_hash": self.meta["feature_schema_hash"],
                "target_version": self.meta["target_version"], "forecast": forecast,
                "features": {k: (10.0 if shift else float(i % 2)) for k in FEATURES},
                "regime": "trend:normal"}
            snap.update(snapshot_changes or {})
            row = {"prediction_id": identifier, "strategy_version": strategy or self.learning.strategy_version,
                "policy_version": policy or self.policy.policy_version, "source": source, "paper_trade_id": None,
                "exchange": "binance", "symbol": f"COIN{i%4}/USDT", "side": "LONG", "signal_time_ms": signal,
                "recorded_at_ms": signal+1000, "horizon_end_ms": signal+2*HOUR,
                "model_run_id": run, "forecast_status": "valid", "snapshot_json": json.dumps(snap)}
            with self.store._connect() as conn:
                self.ledger.insert_prediction(conn, row)
            if not incomplete:
                available = signal+2*HOUR
                labels = [("fill", fill, available, provenance), ("utility", utility, available, provenance)]
                if fill:
                    labels.append(("profit", float(utility > 0), available, provenance))
                self.ledger.record_result(row, labels, "complete", "test", available+label_delay, available+label_delay)

    def run_at(self, index):
        return self.monitor.run(now_ms=START+index*HOUR)

    def confirmed(self):
        self.add(0)
        self.run_at(62)
        self.add(70, bad=True)
        first = self.run_at(132)
        self.assertEqual(first["status"], "drift_watch")
        self.add(140, count=30, bad=True)
        final = self.run_at(172)
        self.assertEqual(final["status"], "drift_confirmed")
        return final

    def test_empty_db_reports_missing_reference_without_training(self):
        self.assertEqual(self.run_at(1)["status"], "insufficient_evidence")
        Path(self.economic.active_fill_model_path).unlink()
        self.assertEqual(self.run_at(2)["status"], "no_compatible_active_model")

    def test_stable_complete_disjoint_cohorts(self):
        self.add(0)
        self.run_at(62)
        self.add(70)
        report = self.run_at(132)
        self.assertEqual(report["status"], "stable")
        self.assertEqual(report["recent"]["scored"], 60)
        self.assertEqual(report["reference"]["coverage"], 1)
        self.assertFalse(report["adaptation"]["eligible"])

    def test_reference_is_frozen_and_survives_restart(self):
        self.add(0, count=30)
        before = self.run_at(32)["reference"]
        self.add(40, count=30, bad=True)
        restarted = EconomicDriftMonitor(self.store, self.learning, self.economic, self.policy, self.config)
        after = restarted.run(now_ms=START+72*HOUR)["reference"]
        self.assertEqual(before, after)

    def test_input_shift_is_reported_without_triggering_refresh(self):
        self.add(0)
        self.run_at(62)
        self.add(70, shift=True)
        report = self.run_at(132)
        self.assertEqual(report["status"], "input_shift")
        self.assertEqual(len(report["shifted_features"]), len(FEATURES))
        self.assertFalse(report["adaptation"]["eligible"])

    def test_ks_ties_and_identical_samples(self):
        self.assertEqual(ks_distance([1, 1, 2], [1, 2, 1]), 0)
        self.assertEqual(ks_distance([0, 0], [1, 1]), 1)

    def test_repeated_polling_and_insufficient_new_cohort_cannot_confirm(self):
        self.add(0)
        self.run_at(62)
        self.add(70, bad=True)
        first = self.run_at(132)
        for i in range(3):
            report = self.run_at(132+i)
            self.assertEqual(report["confirmations"], 1)
            self.assertEqual(first["evidence_id"], report["evidence_id"])
        self.add(140, count=10, bad=True)
        self.assertEqual(self.run_at(152)["confirmations"], 1)

    def test_sustained_degradation_with_new_labels_is_eligible(self):
        report = self.confirmed()
        self.assertTrue(report["adaptation"]["eligible"])
        self.assertIn("utility_mae", report["degraded_metrics"])
        self.assertEqual(report["adaptation"]["new_mature_paper_labels"], 60)

    def test_recovery_resets_confirmation_sequence(self):
        self.confirmed()
        self.add(180)
        report = self.run_at(242)
        self.assertEqual(report["status"], "stable")
        self.assertEqual(report["confirmations"], 0)

    def test_no_pooling_from_other_sources_strategies_policies_or_models(self):
        report = self.confirmed()
        for kwargs in ({"source": "rejected_shadow"}, {"model": "older"}, {"strategy": "other"}, {"policy": "other"}):
            self.add(140, count=30, bad=False, **kwargs)
        after = self.run_at(172)
        self.assertEqual(after["evidence_id"], report["evidence_id"])
        self.assertEqual(after["recent"], report["recent"])

    def test_unresolved_or_counterfactual_labels_stay_in_denominator(self):
        self.add(0)
        self.run_at(62)
        self.add(70, count=59, bad=True)
        self.add(129, count=1, provenance="historical_proxy")
        report = self.run_at(132)
        self.assertEqual(report["status"], "insufficient_evidence")
        self.assertEqual(report["recent"]["mature"], 60)
        self.assertEqual(report["recent"]["scored"], 59)
        self.assertFalse(report["adaptation"]["eligible"])

    def test_delayed_recording_is_not_available_before_observation(self):
        self.add(0)
        self.run_at(62)
        self.add(70, bad=True, label_delay=200*HOUR)
        report = self.run_at(132)
        self.assertEqual(report["recent"]["scored"], 0)
        self.assertFalse(report["adaptation"]["eligible"])

    def test_malformed_and_wrong_schema_snapshots_cannot_trigger(self):
        self.add(0)
        self.run_at(62)
        self.add(70, bad=True, snapshot_changes={"feature_schema_hash": "wrong"})
        self.assertEqual(self.run_at(132)["recent"]["scored"], 0)

    def test_stale_and_open_horizon_evidence_is_blocked(self):
        self.confirmed()
        self.assertFalse(self.run_at(300)["adaptation"]["eligible"])
        self.add(310, count=60, bad=True, incomplete=True)
        report = self.run_at(370)
        self.assertEqual(report["status"], "insufficient_evidence")
        self.assertGreater(report["recent"]["mature"], 0)

    def test_simultaneous_signals_cannot_supply_time_diversity(self):
        self.add(0, group_size=100)
        report = self.run_at(3)
        self.assertIn("insufficient_time_diversity", report["reference"]["issues"])

    def test_zero_fill_regime_still_detects_fill_error_without_inventing_profit_metrics(self):
        self.add(0)
        self.run_at(62)
        self.add(70, fill_override=0)
        report = self.run_at(132)
        self.assertEqual(report["status"], "drift_watch")
        self.assertIn("fill_brier", report["degraded_metrics"])
        self.assertIsNone(report["recent"]["profit_brier"])
        self.assertFalse(report["recent"]["profit_brier_eligible"])

    def test_window_limit_drops_whole_boundary_timestamp(self):
        self.add(0, count=70, group_size=7)
        with self.store._connect() as conn:
            first = self.monitor._load(conn, self.meta, START+20*HOUR, first=True)
            recent = self.monitor._load(conn, self.meta, START+20*HOUR, first=False)
        self.assertEqual(len(first), 56)
        self.assertEqual(len(recent), 56)
        self.assertEqual(CounterTimes(first), {7})
        self.assertEqual(CounterTimes(recent), {7})

    def test_model_change_resets_reference_and_rejects_old_claim(self):
        report = self.confirmed()
        self.active(run_id="new-model", trained_at_ms=START+171*HOUR)
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+172*HOUR))
        current = self.run_at(172)
        self.assertEqual(current["model_run_id"], "new-model")
        self.assertEqual(current["reference"]["scored"], 0)

    def test_incompatible_model_and_future_training_are_rejected(self):
        self.active(trained_at_ms=START+999*HOUR)
        self.assertEqual(self.run_at(1)["status"], "no_compatible_active_model")

    def test_cooldown_respects_recent_normal_training(self):
        self.confirmed()
        self.store.set_metadata(self.monitor.training_key, str(START+160*HOUR))
        report = self.run_at(172)
        self.assertEqual(report["adaptation"]["reason"], "refresh_cooldown")
        self.assertFalse(report["adaptation"]["eligible"])

    def test_old_labels_recorded_late_do_not_count_as_new_training_evidence(self):
        self.confirmed()
        self.store.set_metadata(self.monitor.training_key, str(START+150*HOUR))
        report = self.run_at(182)
        self.assertEqual(report["adaptation"]["reason"], "not_enough_new_mature_paper_labels")

    def test_two_process_claim_is_atomic_and_attempt_survives_crash(self):
        report = self.confirmed()
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda _: self.monitor.claim_refresh(report, now_ms=START+172*HOUR), range(2)))
        self.assertEqual(sum(x is not None for x in claims), 1)
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+173*HOUR))
        self.assertEqual(self.run_at(173)["adaptation"]["latest_attempt"]["status"], "running")

    def test_failed_attempt_retains_evidence_and_cooldown(self):
        report = self.confirmed()
        attempt = self.monitor.claim_refresh(report, now_ms=START+172*HOUR)
        self.monitor.finish_refresh(attempt, {"status": "error", "reason": "test"}, now_ms=START+172*HOUR)
        self.assertEqual(self.run_at(173)["adaptation"]["reason"], "refresh_cooldown")
        report = self.run_at(197)
        self.assertEqual(report["adaptation"]["reason"], "evidence_already_attempted")
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+197*HOUR))

    def test_stale_report_and_changed_training_timestamp_cannot_claim(self):
        report = self.confirmed()
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+174*HOUR))
        self.store.set_metadata(self.monitor.training_key, str(START+171*HOUR))
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+172*HOUR))

    def test_clock_reversal_does_not_clobber_newer_state_or_cache(self):
        report = self.confirmed()
        past = self.run_at(171)
        self.assertIn("clock_reversed", past["blocked_reasons"])
        self.assertEqual(load_latest_drift(self.store, self.learning.strategy_version, self.policy.policy_version), report)
        self.assertEqual(self.run_at(172)["confirmations"], 2)

    def test_model_trained_before_decision_within_same_bar_is_causal(self):
        self.active(trained_at_ms=START+300)
        self.add(0)
        self.assertEqual(self.run_at(62)["reference"]["scored"], 60)

    def test_failed_refresh_needs_new_labels_even_when_window_id_changes(self):
        report = self.confirmed()
        attempt = self.monitor.claim_refresh(report, now_ms=START+172*HOUR)
        self.monitor.finish_refresh(attempt, {"status": "error"}, now_ms=START+172*HOUR)
        self.add(180, count=10, bad=True)
        report = self.run_at(200)
        self.assertEqual(report["adaptation"]["new_mature_paper_labels"], 10)
        self.assertFalse(report["adaptation"]["eligible"])

    def test_normal_training_cannot_bypass_failed_refresh_cooldown(self):
        report = self.confirmed()
        attempt = self.monitor.claim_refresh(report, now_ms=START+172*HOUR)
        self.monitor.finish_refresh(attempt, {"status": "error"}, now_ms=START+172*HOUR)
        trainer = EconomicSetupTrainer(self.store, self.learning, self.economic, self.policy, replace(self.config, enabled=False))
        with mock.patch("learning.economic_learning.time.time", return_value=(START+173*HOUR)/1000), \
                mock.patch.object(trainer, "status", return_value={"ready": True, "terminal_outcomes": 300}), \
                mock.patch.object(trainer, "train") as train:
            self.assertEqual(trainer.maybe_train()["reason"], "economic_refresh_cooldown")
        train.assert_not_called()

    def test_live_mode_and_auto_refresh_off_cannot_claim(self):
        report = self.confirmed()
        self.monitor.learning = replace(self.learning, mode="live")
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+172*HOUR))
        self.monitor.learning = self.learning
        self.monitor.config = replace(self.config, auto_refresh=False)
        self.assertIsNone(self.monitor.claim_refresh(report, now_ms=START+172*HOUR))

    def test_configuration_budget_is_validated(self):
        for change in ({"window_predictions": 5001}, {"min_new_labels": 1}, {"confirmations": 1},
                       {"refresh_cooldown_hours": 1}, {"feature_ks_threshold": float("nan")},
                       {"mae_increase_r": float("inf")}):
            with self.assertRaises(ValueError):
                replace(self.config, **change).validate()

    def test_cached_status_and_scoped_migration_are_idempotent(self):
        report = self.confirmed()
        EconomicDriftMonitor(self.store, self.learning, self.economic, self.policy, self.config)
        self.assertEqual(load_latest_drift(self.store, self.learning.strategy_version, self.policy.policy_version), report)
        self.assertIsNone(load_latest_drift(self.store, self.learning.strategy_version, "wrong-policy"))

    def test_adaptive_train_calls_existing_gated_train_without_force(self):
        self.confirmed()
        trainer = EconomicSetupTrainer(self.store, self.learning, self.economic, self.policy, self.config)
        self.store.set_metadata(f"last_economic_trained_outcome_count:{trainer.metadata_suffix}", "280")
        with mock.patch("learning.economic_learning.time.time", return_value=(START+172*HOUR)/1000), \
                mock.patch.object(trainer, "status", return_value={"ready": True, "terminal_outcomes": 300}), \
                mock.patch.object(trainer, "train", return_value={"status": "trained_shadow", "promoted": False}) as train:
            result = trainer.maybe_train()
        self.assertEqual(result["adaptation"]["kind"], "drift_refresh")
        self.assertEqual(set(train.call_args.kwargs), {"adaptation_context"})
        self.assertFalse(result["promoted"])

    def test_dataset_minimum_still_blocks_adaptive_training(self):
        self.confirmed()
        trainer = EconomicSetupTrainer(self.store, self.learning, self.economic, self.policy, self.config)
        with mock.patch("learning.economic_learning.time.time", return_value=(START+172*HOUR)/1000), \
                mock.patch.object(trainer, "status", return_value={"ready": False}), \
                mock.patch.object(trainer, "train") as train:
            self.assertEqual(trainer.maybe_train()["reason"], "economic_dataset_not_ready")
        train.assert_not_called()

    def test_normal_schedule_works_with_drift_disabled(self):
        trainer = EconomicSetupTrainer(self.store, self.learning, self.economic, self.policy, replace(self.config, enabled=False))
        with mock.patch.object(trainer, "status", return_value={"ready": True, "terminal_outcomes": 300}), \
                mock.patch.object(trainer, "train", return_value={"status": "trained_shadow"}) as train:
            trainer.maybe_train()
        train.assert_called_once_with()

    def test_daily_ledger_records_economic_training_as_work(self):
        result = {"status": "skipped", "economic_setup_shadow": {"status": "trained_shadow"}}
        self.assertEqual(DailyTrainingScheduler._final_status(result), "SUCCEEDED")

    @unittest.skipUnless(importlib.util.find_spec("lightgbm") and importlib.util.find_spec("xgboost"), "lightgbm and xgboost required for real drift refresh integration")
    def test_real_adaptive_refresh_keeps_holdout_gate_and_writes_audit_bundle(self):
        self.confirmed()
        config = replace(self.economic, min_paper_holdout_days=365, auto_promote_shadow=True)
        trainer = EconomicSetupTrainer(self.store, self.learning, config, self.policy, self.config)
        self.store.set_metadata(f"last_economic_trained_outcome_count:{trainer.metadata_suffix}", "580")
        frame = payoff_fixtures.frame_fixture()
        frame["shadow_prediction_mode"] = ""
        frame["shadow_fill_probability"] = float("nan")
        frame["shadow_profit_probability"] = float("nan")
        frame["shadow_expected_net_r"] = float("nan")
        frame["shadow_model_run_id"] = ""
        shift = (START+170*HOUR)-int(frame["label_available_at_ms"].max())
        for key in ("event_time_ms", "outcome_time_ms", "label_available_at_ms"):
            frame[key] += shift
        with mock.patch("learning.economic_learning.time.time", return_value=(START+172*HOUR)/1000), \
                mock.patch.object(trainer, "dataset", return_value=frame):
            result = trainer.maybe_train()
        self.assertEqual(result["status"], "trained_shadow")
        self.assertFalse(result["promoted"])
        self.assertEqual(result["decision_reason"], "insufficient_paper_holdout_evidence")
        metadata = EconomicSetupPredictor.load_pair_metadata(result["candidate_fill_path"], result["candidate_profit_path"])
        self.assertEqual(metadata["adaptation"]["kind"], "drift_refresh")
        self.assertEqual(metadata["adaptation"]["evidence_id"], result["adaptation"]["evidence_id"])
        self.assertEqual(metadata["payoff"]["mode"], "conditional_ridge")
        for path in (config.active_fill_model_path, config.active_profit_model_path):
            self.assertEqual(Path(path).read_text(encoding="utf-8"), "test model file")
        with self.store._connect() as conn:
            attempt = conn.execute("SELECT status,result_json FROM economic_refresh_attempts").fetchone()
        self.assertEqual(attempt[0], "trained")
        self.assertEqual(json.loads(attempt[1])["run_id"], result["run_id"])


def CounterTimes(rows):
    from collections import Counter
    return set(Counter(row["signal_time_ms"] for row in rows).values())


if __name__ == "__main__":
    unittest.main()
