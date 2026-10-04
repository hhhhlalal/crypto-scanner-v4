import copy
import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import test_active_learning as active_fixtures
import test_economic_payoff as payoff_fixtures
import test_feedback as feedback_fixtures

from config import ECONOMIC_LEARNING, LEARNING_EFFICACY, TRADE_LIFECYCLE
from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor, EconomicSetupTrainer
from learning.learning_efficacy import (EFFICACY_VERSION, EfficacyLedger, compare_predictions,
    evidence_ready, initial_report, load_efficacy_report, paper_holdout, passes_efficacy_gate, seal_report)
from learning.store import LearningStore


def holdout_fixture(n=90):
    frame = payoff_fixtures.frame_fixture(n)
    frame["symbol"], frame["side"] = "COIN/USDT", "LONG"
    return frame


def prediction_fixture(frame, *, accurate=False):
    filled = frame["fill_label"].to_numpy() == 1
    win = frame["profit_label"].fillna(0).to_numpy() == 1
    return {"fill": np.where(filled, .9, .1) if accurate else np.full(len(frame), .55),
        "profit": np.where(win, .9, .1) if accurate else np.full(len(frame), .55),
        "expected_r": frame["realized_utility_r"].to_numpy().copy() if accurate else np.zeros(len(frame))}


def report_fixture(run="run-1", *, now=1000):
    return initial_report(run, "strategy", "policy", "target", {"added_samples": 10}, now_ms=now)


class HoldoutEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.frame = holdout_fixture()
        self.now = int(self.frame["label_available_at_ms"].max())+1000

    def cohort(self, frame=None, **kwargs):
        return paper_holdout(self.frame if frame is None else frame, ECONOMIC_FEATURE_ORDER,
            now_ms=kwargs.pop("now_ms", self.now), **kwargs)

    def test_only_observed_paper_can_enter_matched_comparison(self):
        historical = self.frame.copy()
        historical["outcome_source"] = "historical_replay"
        rejected = self.frame.copy()
        rejected["outcome_source"] = "rejected_shadow"
        cohort, info = self.cohort(pd.concat([self.frame, historical, rejected], ignore_index=True))
        self.assertEqual(len(cohort), 90)
        self.assertTrue(evidence_ready(cohort, info, ECONOMIC_LEARNING))
        self.assertEqual(info["input_rows"], 270)

    def test_any_invalid_observed_paper_row_blocks_comparison(self):
        changes = {"utility_provenance": "recomputed_cost_proxy", "fill_label": 2,
                   "side": "INVALID", "symbol": "", "planned_rr1": float("nan")}
        for field, value in changes.items():
            with self.subTest(field=field):
                frame = self.frame.copy()
                frame.loc[0, field] = value
                cohort, info = self.cohort(frame)
                self.assertTrue(cohort.empty)
                self.assertEqual(info["status"], "invalid_paper_holdout")

    def test_future_labels_and_noncausal_timestamps_are_blocked(self):
        for field, value in (("label_available_at_ms", self.now+1),
                             ("outcome_time_ms", self.frame.loc[0, "event_time_ms"]-1)):
            frame = self.frame.copy()
            frame.loc[0, field] = value
            self.assertEqual(self.cohort(frame)[1]["status"], "invalid_paper_holdout")

    def test_duplicate_identity_including_case_variants_is_blocked(self):
        duplicate = self.frame.iloc[:1].copy()
        duplicate["symbol"] = "coin/usdt"
        cohort, info = self.cohort(pd.concat([self.frame, duplicate], ignore_index=True))
        self.assertTrue(cohort.empty)
        self.assertEqual(info["invalid_rows"], 2)

    def test_nonfinite_timestamp_cannot_escape_the_bounded_window(self):
        frame = self.frame.copy()
        frame.loc[0, "event_time_ms"] = float("nan")
        self.assertEqual(self.cohort(frame, config=replace(LEARNING_EFFICACY, max_holdout_rows=60))[1]["status"],
                         "invalid_paper_holdout")

    def test_row_limit_never_splits_a_signal_group(self):
        frame = holdout_fixture(91)
        frame["symbol"] = [f"COIN{i}/USDT" for i in range(91)]
        frame["event_time_ms"] = 1_700_000_000_000+(np.arange(91)//3)*6*3_600_000
        cohort, info = self.cohort(frame, now_ms=int(frame["label_available_at_ms"].max())+1,
                                  config=replace(LEARNING_EFFICACY, max_holdout_rows=60))
        self.assertLess(len(cohort), 60)
        original_sizes = frame.groupby("event_time_ms").size()
        for timestamp, group in cohort.groupby("event_time_ms"):
            self.assertEqual(len(group), original_sizes[timestamp])
        self.assertEqual(info["omitted_by_limit"], len(frame)-len(cohort))

    def test_one_oversized_latest_group_fails_closed(self):
        frame = self.frame.copy()
        frame["symbol"] = [f"COIN{i}/USDT" for i in range(90)]
        frame["event_time_ms"] = frame["event_time_ms"].min()
        self.assertEqual(self.cohort(frame, config=replace(LEARNING_EFFICACY, max_holdout_rows=60))[1]["status"],
                         "oversized_signal_group")

    def test_missing_columns_small_samples_and_class_collapse_are_not_evidence(self):
        self.assertEqual(self.cohort(self.frame.drop(columns="symbol"))[1]["status"], "missing_holdout_columns")
        small, info = self.cohort(self.frame.iloc[:20])
        self.assertFalse(evidence_ready(small, info, ECONOMIC_LEARNING))
        frame = self.frame.copy()
        frame["fill_label"], frame["profit_label"], frame["realized_utility_r"] = 0, np.nan, 0
        cohort, info = self.cohort(frame)
        self.assertFalse(evidence_ready(cohort, info, ECONOMIC_LEARNING))

    def test_unrelated_future_fields_and_row_order_do_not_change_evidence(self):
        _, before = self.cohort()
        frame = self.frame.iloc[::-1].copy()
        frame["future_pnl"] = 99999
        _, after = self.cohort(frame)
        self.assertEqual(before["evidence_fingerprint"], after["evidence_fingerprint"])

    def test_inconsistent_profit_or_nonzero_no_fill_utility_is_blocked(self):
        frame = self.frame.copy()
        index = frame.loc[frame["fill_label"] == 1].index[0]
        frame.loc[index, "profit_label"] = 1-frame.loc[index, "profit_label"]
        self.assertEqual(self.cohort(frame)[1]["status"], "invalid_paper_holdout")
        frame = self.frame.copy()
        index = frame.loc[frame["fill_label"] == 0].index[0]
        frame.loc[index, "realized_utility_r"] = .5
        self.assertEqual(self.cohort(frame)[1]["status"], "invalid_paper_holdout")


class PairedMetricsTests(unittest.TestCase):
    def setUp(self):
        self.frame = holdout_fixture()
        self.good = prediction_fixture(self.frame, accurate=True)
        self.base = prediction_fixture(self.frame)

    def compare(self, candidate=None, control=None):
        return compare_predictions(self.frame, candidate or self.good, control or self.base, ECONOMIC_LEARNING)

    def test_clear_improvement_passes_primary_and_secondary_checks(self):
        result = self.compare()
        self.assertEqual(result["status"], "improved")
        self.assertTrue(all(result["checks"].values()))
        self.assertGreater(result["paired_joint_brier"]["gain_after_deduction"], .002)

    def test_identical_models_do_not_establish_augmentation_benefit(self):
        result = self.compare(self.base, self.base)
        self.assertEqual(result["status"], "inconclusive")
        self.assertFalse(result["gate_passed"])

    def test_worse_probabilities_block_the_gate(self):
        self.assertEqual(self.compare(self.base, self.good)["status"], "regressed")

    def test_better_brier_cannot_cover_worse_utility_error(self):
        candidate = copy.deepcopy(self.good)
        candidate["expected_r"] += 10
        result = self.compare(candidate)
        self.assertTrue(result["checks"]["joint_brier_gain"])
        self.assertFalse(result["checks"]["utility_mae"])
        self.assertFalse(result["gate_passed"])

    def test_opportunity_utility_uses_every_signal_in_the_denominator(self):
        result = self.compare()
        selected = (self.good["fill"] >= ECONOMIC_LEARNING.min_fill_probability) & \
            (self.good["profit"] >= ECONOMIC_LEARNING.min_profit_probability) & \
            (self.good["expected_r"] >= ECONOMIC_LEARNING.min_expected_net_r)
        expected = np.where(selected, self.frame["realized_utility_r"], 0).mean()
        self.assertAlmostEqual(result["metrics"]["candidate"]["opportunity_utility_r"], expected)

    def test_one_busy_timestamp_cannot_outvote_other_timestamps(self):
        before = self.compare()
        extra = self.frame.iloc[[0]*500].copy()
        frame = pd.concat([self.frame, extra], ignore_index=True)
        candidate = {k: np.concatenate([v, np.repeat(v[0], 500)]) for k, v in self.good.items()}
        control = {k: np.concatenate([v, np.repeat(v[0], 500)]) for k, v in self.base.items()}
        after = compare_predictions(frame, candidate, control, ECONOMIC_LEARNING)
        self.assertAlmostEqual(before["paired_joint_brier"]["mean_gain"], after["paired_joint_brier"]["mean_gain"])
        self.assertAlmostEqual(before["paired_joint_brier"]["dispersion_deduction"], after["paired_joint_brier"]["dispersion_deduction"])

    def test_prediction_shape_range_and_nonfinite_values_fail_closed(self):
        for key, values in (("fill", np.full(90, 2.0)), ("profit", np.full(90, np.nan)), ("expected_r", np.zeros(89))):
            candidate = {**self.good, key: values}
            with self.assertRaises(ValueError):
                self.compare(candidate)

    def test_report_tampering_or_old_version_cannot_pass(self):
        report = seal_report({**report_fixture(), **self.compare()})
        self.assertTrue(passes_efficacy_gate(report))
        report["reason"] = "modified"
        self.assertFalse(passes_efficacy_gate(report))
        report = seal_report({**report, "version": "old"})
        self.assertFalse(passes_efficacy_gate(report))


class EfficacyGateAndLedgerTests(unittest.TestCase):
    def setUp(self):
        self.fx = feedback_fixtures.PaperEconomicGateTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.trainer = self.fx.trainer
        self.trainer.lifecycle = TRADE_LIFECYCLE
        self.candidate = self.fx.candidate()
        frame = holdout_fixture()
        self.report = seal_report({**report_fixture(), **compare_predictions(frame,
            prediction_fixture(frame, accurate=True), prediction_fixture(frame), ECONOMIC_LEARNING),
            "strategy_version": self.trainer.learning.strategy_version,
            "policy_version": self.trainer.lifecycle.policy_version,
            "target_version": self.trainer.config.target_version,
            "augmentation": {"added_samples": 10, "evidence_fingerprint": "active-proxies"}})

    def attach_efficacy(self):
        self.candidate.update(run_id="run-1", active_learning=self.report["augmentation"].copy(),
                              learning_efficacy=self.report)

    def test_augmented_candidate_needs_sealed_improvement_even_if_old_gates_pass(self):
        self.attach_efficacy()
        self.candidate.pop("learning_efficacy")
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True),
                         (False, "active_learning_benefit_not_established"))
        self.candidate["learning_efficacy"] = self.report
        self.assertTrue(self.trainer._promotion_decision(self.candidate, None, True)[0])

    def test_improvement_does_not_bypass_existing_gate_or_candidate_only(self):
        self.attach_efficacy()
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, False)[1], "candidate_only")
        self.candidate["by_source"]["paper_tracker"]["metrics"]["probability"]["fill"]["auc"] = .2
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True)[1], "fill_auc_below_minimum")

    def test_another_run_or_proxy_batch_cannot_reuse_a_passing_report(self):
        self.attach_efficacy()
        self.candidate["run_id"] = "run-2"
        self.assertFalse(self.trainer._promotion_decision(self.candidate, None, True)[0])
        self.candidate["run_id"] = "run-1"
        self.candidate["active_learning"]["evidence_fingerprint"] = "other-proxies"
        self.assertFalse(self.trainer._promotion_decision(self.candidate, None, True)[0])

    def test_no_augmentation_preserves_legacy_promotion_behavior(self):
        self.assertTrue(self.trainer._promotion_decision(self.candidate, None, True)[0])

    def test_ledger_is_immutable_scoped_and_bounded(self):
        with tempfile.TemporaryDirectory() as folder:
            store = LearningStore(folder+"/ledger.db")
            ledger = EfficacyLedger(store)
            reports = [seal_report({**report_fixture(), "run_id": f"run-{i}", "generated_at_ms": i}) for i in range(25)]
            with store._connect() as conn:
                conn.executemany("INSERT INTO learning_efficacy_runs VALUES (?,?,?,?,?,?)", [
                    (r["run_id"], "strategy", "policy", "target", r["generated_at_ms"], json.dumps(r)) for r in reports])
                for query in ("UPDATE learning_efficacy_runs SET report_json='{}'", "DELETE FROM learning_efficacy_runs"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute(query)
            latest = load_efficacy_report(store, "strategy", "policy", "target")
            self.assertEqual(latest["run_id"], "run-24")
            history = load_efficacy_report(store, "strategy", "policy", "target", history=True)
            self.assertEqual(len(history["recent_runs"]), 20)
            self.assertEqual(history["latest"], latest)
            self.assertIsNone(load_efficacy_report(store, "strategy", "other", "target"))
            self.assertIsNone(load_efficacy_report(store, "strategy", "policy", "other"))
            with self.assertRaises(ValueError):
                ledger.record({**self.report, "reason": "changed"})

    def test_invalid_efficacy_config_fails_validation(self):
        for changes in ({"max_training_rows": 100001}, {"max_holdout_rows": 59},
                        {"min_joint_brier_gain": 0}, {"dispersion_multiplier": float("nan")},
                        {"max_head_brier_increase": .1}):
            with self.assertRaises(ValueError):
                replace(LEARNING_EFFICACY, **changes).validate()


@unittest.skipUnless(importlib.util.find_spec("lightgbm") and importlib.util.find_spec("xgboost"), "LightGBM and XGBoost required for matched integration")
class EfficacyTrainingTests(unittest.TestCase):
    def setUp(self):
        self.fx = active_fixtures.ActiveTrainingTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.fx.insert(n=30)
        self.trainer = EconomicSetupTrainer(self.fx.store, self.fx.learning, self.fx.config, self.fx.policy)

    def train(self):
        with mock.patch.object(self.trainer, "dataset", return_value=self.fx.frame):
            return self.trainer.train(promote=False)

    def test_real_control_uses_only_base_train_and_preserves_shared_calibration_and_payoff(self):
        with mock.patch.object(self.trainer, "_fit_head", wraps=self.trainer._fit_head) as fit:
            result = self.train()
        self.assertEqual(fit.call_count, 4)
        candidate_fill, candidate_profit, control_fill, control_profit = fit.call_args_list
        self.assertGreater(len(candidate_fill.args[0]), len(control_fill.args[0]))
        pd.testing.assert_frame_equal(control_fill.args[0], self.fx.train)
        pd.testing.assert_frame_equal(candidate_fill.args[1], control_fill.args[1])
        pd.testing.assert_frame_equal(candidate_profit.args[1], control_profit.args[1])
        report = result["learning_efficacy"]
        self.assertIn(report["status"], ("improved", "inconclusive", "regressed"))
        self.assertEqual(report["holdout"]["samples"], len(self.fx.test))
        self.assertFalse(result["promoted"])
        self.assertFalse(Path(self.fx.config.active_fill_model_path).exists())
        control = report["artifacts"]["control"]
        meta = EconomicSetupPredictor.load_pair_metadata(control["fill"]["path"], control["profit"]["path"])
        candidate = EconomicSetupPredictor.load_pair_metadata(result["candidate_fill_path"], result["candidate_profit_path"])
        self.assertEqual(meta["active_learning"]["added_samples"], 0)
        self.assertEqual(meta["payoff"]["heads"], candidate["payoff"]["heads"])
        self.assertEqual(meta["evaluation_window"], candidate["evaluation_window"])
        self.assertEqual(meta["learning_efficacy"], candidate["learning_efficacy"])
        self.assertEqual(load_efficacy_report(self.fx.store, self.fx.learning.strategy_version,
            self.fx.policy.policy_version, self.fx.config.target_version), report)
        for artifact in (report["artifacts"]["candidate"], control):
            for entry in artifact.values():
                self.assertEqual(hashlib.sha256(Path(entry["path"]).read_bytes()).hexdigest(), entry["sha256"])

    def test_test_labels_do_not_change_either_fitted_probability_model(self):
        first = self.train()["learning_efficacy"]
        mask = self.fx.frame["event_time_ms"] >= self.fx.test["event_time_ms"].min()
        self.fx.frame.loc[mask, "realized_utility_r"] *= -1
        filled = mask & (self.fx.frame["fill_label"] == 1)
        self.fx.frame.loc[filled, "profit_label"] = 1-self.fx.frame.loc[filled, "profit_label"]
        second = self.train()["learning_efficacy"]
        self.assertEqual(first["base_data"], second["base_data"])
        self.assertNotEqual(first["holdout"]["evidence_fingerprint"], second["holdout"]["evidence_fingerprint"])
        for arm in ("candidate", "control"):
            for head in ("fill", "profit"):
                self.assertEqual(first["artifacts"][arm][head]["sha256"], second["artifacts"][arm][head]["sha256"])

    def test_control_fit_failure_keeps_candidate_and_blocks_comparison(self):
        fit = self.trainer._fit_head
        calls = 0
        def fail_control(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 2:
                raise RuntimeError("control unavailable")
            return fit(*args, **kwargs)
        with mock.patch.object(self.trainer, "_fit_head", side_effect=fail_control):
            result = self.train()
        self.assertEqual(result["status"], "trained_shadow")
        self.assertEqual(result["learning_efficacy"]["status"], "comparison_error")
        self.assertFalse(result["learning_efficacy"]["gate_passed"])
        self.assertNotIn("control", result["learning_efficacy"]["artifacts"])

    def test_disabling_efficacy_disables_augmentation_and_does_no_extra_fit(self):
        self.trainer.efficacy_config = replace(LEARNING_EFFICACY, enabled=False)
        with mock.patch.object(self.trainer, "_fit_head", wraps=self.trainer._fit_head) as fit:
            result = self.train()
        self.assertEqual(fit.call_count, 2)
        self.assertEqual(result["learning_efficacy"]["status"], "disabled")
        self.assertEqual(result["learning_efficacy"]["augmentation"]["added_samples"], 0)
        self.assertFalse(result["learning_efficacy"]["gate_required"])

    def test_control_metadata_write_failure_cannot_leave_a_passing_candidate(self):
        write = Path.write_text
        def fail_control(path, *args, **kwargs):
            if "economic_control_" in path.name:
                raise OSError("control metadata unavailable")
            return write(path, *args, **kwargs)
        with mock.patch.object(Path, "write_text", new=fail_control):
            result = self.train()
        self.assertEqual(result["learning_efficacy"]["reason"], "control_metadata_write_failed")
        self.assertFalse(result["learning_efficacy"]["gate_passed"])
        metadata = EconomicSetupPredictor.load_pair_metadata(result["candidate_fill_path"], result["candidate_profit_path"])
        self.assertEqual(metadata["learning_efficacy"]["status"], "comparison_error")
        self.assertFalse(Path(self.fx.config.active_fill_model_path).exists())

    def test_insufficient_paper_and_over_budget_runs_do_no_control_fit(self):
        for config, source, expected in (
            (LEARNING_EFFICACY, "historical_replay", "insufficient_evidence"),
            (replace(LEARNING_EFFICACY, max_training_rows=300), "paper_tracker", "comparison_budget_exceeded")):
            with self.subTest(expected=expected):
                self.fx.frame["outcome_source"] = source
                self.trainer.efficacy_config = config
                with mock.patch.object(self.trainer, "_fit_head", wraps=self.trainer._fit_head) as fit:
                    result = self.train()
                self.assertEqual(fit.call_count, 2)
                self.assertEqual(result["learning_efficacy"]["status"], expected)
                self.assertFalse(result["learning_efficacy"]["gate_passed"])


if __name__ == "__main__":
    unittest.main()
