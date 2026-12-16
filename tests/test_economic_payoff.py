import copy
import importlib.util
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import test_economic_learning as fixtures
import test_feedback as feedback_fixtures

from config import ECONOMIC_LEARNING, LEARNING
from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor, EconomicSetupTrainer
from learning.economics.payoff import (
    PAYOFF_FEATURES, calibrate_interval, evaluate_payoff, fit_payoff, predictions, seal, validate,
)
from learning.training.feedback import forecast_snapshot
from learning.store import LearningStore


def frame_fixture(n=600):
    rng = np.random.default_rng(914)
    x = rng.uniform(0, 2, n)
    filled = rng.random(n) < 0.75
    win = rng.random(n) < 0.55
    utility = np.where(filled, np.where(win, 0.5+2*x, -0.2-0.7*x), 0.0)
    frame = pd.DataFrame(0.0, index=np.arange(n), columns=ECONOMIC_FEATURE_ORDER)
    frame["planned_rr1"] = x+1
    frame["event_time_ms"] = 1_700_000_000_000+np.arange(n)*6*3_600_000
    frame["outcome_time_ms"] = frame["event_time_ms"]+3_600_000
    frame["label_available_at_ms"] = frame["outcome_time_ms"]+900_000
    frame["outcome_source"] = "paper_tracker"
    frame["utility_provenance"] = "paper_tracker_observation"
    frame["fill_label"] = filled.astype(int)
    frame["profit_label"] = np.where(filled, win.astype(float), np.nan)
    frame["realized_utility_r"] = utility
    frame["fill_weight"] = 1.0
    frame["profit_weight"] = 1.0
    return frame


def metadata_fixture(frame, model):
    filled = frame.loc[frame["fill_label"] == 1]
    return {"training_economics": {
        "average_win_r": float(filled.loc[filled["realized_utility_r"] > 0, "realized_utility_r"].mean()),
        "average_loss_r": float(filled.loc[filled["realized_utility_r"] <= 0, "realized_utility_r"].mean())},
        "payoff": model}


class ConditionalPayoffTests(unittest.TestCase):
    def setUp(self):
        self.frame = frame_fixture()
        self.config = ECONOMIC_LEARNING
        self.model = fit_payoff(self.frame.iloc[:400], self.config)
        self.metadata = metadata_fixture(self.frame.iloc[:400], self.model)

    def predict(self, frame=None, pf=0.75, pp=0.55, metadata=None):
        frame = self.frame.iloc[400:] if frame is None else frame
        return predictions(metadata or self.metadata, frame[PAYOFF_FEATURES].to_numpy(),
                           np.full(len(frame), pf), np.full(len(frame), pp))

    def test_payoffs_change_with_setup_and_keep_expected_value_identity(self):
        result = self.predict()
        self.assertEqual(self.model["mode"], "conditional_ridge")
        self.assertGreater(np.std(result["win_r"]), 0.3)
        self.assertGreater(np.std(result["loss_r"]), 0.1)
        np.testing.assert_allclose(result["expected_r"], .75*(.55*result["win_r"]+.45*result["loss_r"]))
        self.assertTrue((result["win_r"] >= 0).all())
        self.assertTrue((result["loss_r"] <= 0).all())

    def test_conditional_head_improves_known_heterogeneous_payoff(self):
        test = self.frame.iloc[400:].copy()
        result = self.predict(test)
        report = evaluate_payoff(test, result)
        actual = test.loc[test["fill_label"] == 1, "realized_utility_r"]
        global_error = np.mean(np.abs(actual[actual > 0]-self.metadata["training_economics"]["average_win_r"]))
        self.assertLess(report["heads"]["win"]["mae_r"], global_error/2)

    def test_zero_fill_means_zero_expected_utility(self):
        np.testing.assert_array_equal(self.predict(pf=0)["expected_r"], 0)

    def test_legacy_pair_uses_exact_global_formula_without_bands(self):
        metadata = {"training_economics": {"average_win_r": 2, "average_loss_r": -1}}
        result = self.predict(metadata=metadata, pf=.8, pp=.6)
        np.testing.assert_allclose(result["expected_r"], .64)
        self.assertEqual(result["mode"], "legacy_global")
        self.assertIsNone(result["lower_r"])

    def test_small_signed_sample_falls_back_without_fabricated_heads(self):
        model = fit_payoff(self.frame.iloc[:30], self.config)
        self.assertEqual(model["mode"], "constant_fallback")
        self.assertEqual(model["heads"], {})
        validate(model)

    def test_disabled_payoff_keeps_global_predictions(self):
        model = fit_payoff(self.frame.iloc[:400], replace(self.config, payoff_enabled=False))
        result = self.predict(metadata=metadata_fixture(self.frame.iloc[:400], model))
        np.testing.assert_array_equal(result["expected_r"], result["baseline_r"])

    def test_future_test_labels_do_not_change_fit_or_interval(self):
        changed = self.frame.copy()
        changed.loc[550:, "realized_utility_r"] = 999
        changed["future_pnl"] = 12345
        fitted = fit_payoff(changed.iloc[:400], self.config)
        self.assertEqual(self.model, fitted)
        cal = self.frame.iloc[400:500]
        before = calibrate_interval(self.model, cal, self.predict(cal)["expected_r"], self.config)
        after = calibrate_interval(fitted, changed.iloc[400:500], self.predict(cal)["expected_r"], self.config)
        self.assertEqual(before, after)

    def test_nonfinite_features_fail_closed_and_extremes_stay_bounded(self):
        frame = self.frame.iloc[400:].copy()
        frame.loc[:, "planned_rr1"] = float("inf")
        with self.assertRaises(ValueError):
            self.predict(frame)
        # Missing (NaN) is imputed as 0 for the linear payoff only.
        frame.loc[:, "planned_rr1"] = float("nan")
        missing = self.predict(frame)
        frame.loc[:, "planned_rr1"] = 0.0
        zero = self.predict(frame)
        self.assertTrue(np.allclose(missing["win_r"], zero["win_r"]))
        frame.loc[:, "planned_rr1"] = 1e9
        result = self.predict(frame)
        self.assertTrue((result["win_r"] <= self.model["heads"]["win"]["upper"]).all())
        self.assertTrue((result["loss_r"] >= self.model["heads"]["loss"]["lower"]).all())

    def test_ridge_handles_constant_and_collinear_features(self):
        train = self.frame.iloc[:400].copy()
        train["trend_score"] = train["planned_rr1"]
        model = fit_payoff(train, self.config)
        validate(model)
        self.assertTrue(np.isfinite(self.predict(metadata=metadata_fixture(train, model))["expected_r"]).all())

    def test_training_outlier_handling_does_not_rewrite_real_outcomes(self):
        frame = self.frame.copy()
        frame.loc[10, ["fill_label", "realized_utility_r"]] = [1, 1000]
        before = frame.copy(deep=True)
        model = fit_payoff(frame, self.config)
        pd.testing.assert_frame_equal(frame, before)
        self.assertLess(model["heads"]["win"]["upper"], 10)

    def test_interval_uses_only_observed_paper_calibration(self):
        calibration = self.frame.iloc[400:500].copy()
        calibration.loc[400:449, "outcome_source"] = "historical_ohlcv_proxy"
        calibration.loc[450:459, "utility_provenance"] = "recomputed_cost_proxy"
        model = calibrate_interval(self.model, calibration, self.predict(calibration)["expected_r"], self.config)
        self.assertEqual(model["interval"]["samples"], 40)
        self.assertEqual(model["interval"]["status"], "calibrated")
        validate(model)
        changed = calibration.copy()
        changed.loc[400:459, "realized_utility_r"] = 1000
        self.assertEqual(model, calibrate_interval(self.model, changed, self.predict(calibration)["expected_r"], self.config))

    def test_proxy_only_calibration_cannot_create_a_band(self):
        calibration = self.frame.iloc[400:].copy()
        calibration["outcome_source"] = "historical_ohlcv_proxy"
        model = calibrate_interval(self.model, calibration, self.predict(calibration)["expected_r"], self.config)
        self.assertEqual(model["interval"]["status"], "insufficient_paper_calibration")
        self.assertIsNone(self.predict(metadata=metadata_fixture(self.frame, model))["lower_r"])

    def test_report_scores_actual_uncapped_tail_and_band_coverage(self):
        cal = self.frame.iloc[400:500]
        model = calibrate_interval(self.model, cal, self.predict(cal)["expected_r"], self.config)
        test = self.frame.iloc[500:].copy()
        pred = self.predict(test, metadata=metadata_fixture(self.frame.iloc[:400], model))
        test["realized_utility_r"] = pred["expected_r"]
        self.assertEqual(evaluate_payoff(test, pred)["interval"]["coverage"], 1)
        test["realized_utility_r"] = 1000
        report = evaluate_payoff(test, pred)
        self.assertEqual(report["interval"]["coverage"], 0)
        self.assertGreater(report["mae_r"], 900)

    def test_fingerprint_and_structure_reject_corrupt_pair(self):
        damaged = copy.deepcopy(self.model)
        damaged["heads"]["win"]["coefficients"][0] += 1
        with self.assertRaises(ValueError):
            validate(damaged)
        damaged = copy.deepcopy(self.model)
        damaged["heads"]["loss"]["upper"] = 1
        with self.assertRaises(ValueError):
            validate(seal(damaged))

    def test_serialization_preserves_predictions(self):
        metadata = json.loads(json.dumps(self.metadata, allow_nan=False))
        validate(metadata["payoff"])
        np.testing.assert_array_equal(self.predict()["expected_r"], self.predict(metadata=metadata)["expected_r"])

    def test_calibration_windows_purge_when_labels_are_known_not_exit_open(self):
        train, calibration, test = EconomicSetupTrainer.chronological_split(self.frame)
        early, late = EconomicSetupTrainer.split_payoff_calibration(calibration)
        self.assertLess(train["label_available_at_ms"].max(), early["event_time_ms"].min())
        self.assertLess(early["label_available_at_ms"].max(), late["event_time_ms"].min())
        self.assertLess(late["label_available_at_ms"].max(), test["event_time_ms"].min())
        changed = calibration.copy()
        boundary = int(late["event_time_ms"].min())
        candidate = changed.loc[changed["event_time_ms"] < boundary].index[-1]
        changed.loc[candidate, "label_available_at_ms"] = boundary+1
        new_early, _ = EconomicSetupTrainer.split_payoff_calibration(changed)
        self.assertNotIn(candidate, new_early.index)

    def test_mismatched_payoff_metadata_cannot_load_as_one_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            fill, profit = Path(folder)/"fill", Path(folder)/"profit"
            for path in (fill, profit):
                Path(str(path)+".meta.json").write_text(json.dumps(self.metadata), encoding="utf-8")
            self.assertTrue(EconomicSetupPredictor.load_pair_metadata(str(fill), str(profit)))
            other = {**self.metadata, "payoff": fit_payoff(self.frame.iloc[:300], self.config)}
            Path(str(profit)+".meta.json").write_text(json.dumps(other), encoding="utf-8")
            self.assertEqual(EconomicSetupPredictor.load_pair_metadata(str(fill), str(profit)), {})

    def test_forward_ledger_preserves_payoff_and_compares_same_mature_cohort(self):
        fixture = feedback_fixtures.FeedbackTests()
        fixture.setUp()
        try:
            score = fixture.score()
            score.economic_fill_probability, score.economic_profit_probability = .75, .55
            one = self.predict(self.frame.iloc[400:401])
            score.economic_expected_net_r = one["expected_r"][0]
            score.economic_payoff = {key: float(value[0]) if isinstance(value, np.ndarray) else value for key, value in one.items()}
            fixture.capture(score=score)
            fixture.close(net=1.1)
            fixture.engine.resolve(now_ms=feedback_fixtures.START+4*feedback_fixtures.INTERVAL)
            report = fixture.evaluator.run(now_ms=feedback_fixtures.START+4*feedback_fixtures.INTERVAL)
            payoff = report["sources"]["paper_forward"]["models"]["run-1"]["payoff"]
            self.assertEqual(payoff["samples"], 1)
            self.assertAlmostEqual(payoff["mae_r"], abs(score.economic_expected_net_r-1.1))
            self.assertAlmostEqual(payoff["global_baseline_mae_r"], abs(one["baseline_r"][0]-1.1))
            score.economic_payoff["expected_r"] += 2
            self.assertEqual(forecast_snapshot(score, feedback_fixtures.START+1000)[1], "invalid_payoff_prediction")
        finally:
            fixture.doCleanups()


class PayoffGateTests(unittest.TestCase):
    def setUp(self):
        fixture = feedback_fixtures.PaperEconomicGateTests()
        fixture.setUp()
        self.trainer = fixture.trainer
        self.candidate = fixture.candidate()
        self.paper = self.candidate["by_source"]["paper_tracker"]["metrics"]
        self.paper["payoff"] = {"mode": "conditional_ridge", "mae_r": .5, "baseline_mae_r": .6,
            "interval": {"status": "calibrated", "level": .8, "coverage": .8}}
        self.paper["global_payoff_baseline"] = {"selected": {"selected": 25, "average_utility_r": .3}}

    def test_conditional_candidate_must_beat_baseline_error(self):
        self.paper["payoff"]["mae_r"] = .7
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True),
                         (False, "payoff_mae_worse_than_global_baseline"))

    def test_missing_band_and_undercoverage_block_promotion(self):
        self.paper["payoff"]["interval"]["status"] = "unavailable"
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True)[1], "insufficient_paper_payoff_calibration")
        self.paper["payoff"]["interval"].update(status="calibrated", coverage=.4)
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True)[1], "payoff_interval_undercoverage")

    def test_selection_utility_cannot_be_sacrificed_for_better_mae(self):
        self.paper["global_payoff_baseline"]["selected"]["average_utility_r"] = .8
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True)[1], "payoff_utility_worse_than_global_baseline")

    def test_good_payoff_preserves_all_existing_probability_and_paper_gates(self):
        self.assertTrue(self.trainer._promotion_decision(self.candidate, None, True)[0])
        self.paper["probability"]["fill"]["auc"] = .4
        self.assertEqual(self.trainer._promotion_decision(self.candidate, None, True)[1], "fill_auc_below_minimum")


@unittest.skipUnless(importlib.util.find_spec("lightgbm") and importlib.util.find_spec("xgboost"), "lightgbm and xgboost are needed for full training integration")
class PayoffTrainingIntegrationTests(unittest.TestCase):
    def test_real_train_writes_one_consistent_bundle_and_preserves_active_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            config = replace(ECONOMIC_LEARNING, active_fill_model_path=folder+"/active-fill.txt",
                             active_profit_model_path=folder+"/active-profit.txt")
            learning = replace(LEARNING, database_path=folder+"/test.db", candidate_dir=folder+"/candidates")
            trainer = EconomicSetupTrainer(LearningStore(learning.database_path), learning, config)
            for path in (config.active_fill_model_path, config.active_profit_model_path):
                Path(path).write_text("keep-existing-shadow", encoding="utf-8")
            frame = frame_fixture()
            with mock.patch.object(trainer, "dataset", return_value=frame):
                result = trainer.train(force=True, promote=False)
            self.assertEqual(result["status"], "trained_shadow")
            self.assertFalse(result["promoted"])
            metadata = EconomicSetupPredictor.load_pair_metadata(result["candidate_fill_path"], result["candidate_profit_path"])
            self.assertEqual(metadata["payoff"]["mode"], "conditional_ridge")
            self.assertEqual(metadata["payoff"]["interval"]["status"], "calibrated")
            active_config = replace(config, active_fill_model_path=result["candidate_fill_path"],
                                    active_profit_model_path=result["candidate_profit_path"])
            predictor = EconomicSetupPredictor(active_config)
            self.assertTrue(predictor.is_ready)
            replay = EconomicSetupTrainer(trainer.store, learning, active_config)
            with mock.patch.object(replay, "dataset", return_value=frame):
                report = replay.backtest_active()
            self.assertEqual(report["status"], "ok", report)
            self.assertEqual(report["report"]["probability"], metadata["metrics"]["probability"])
            score = fixtures.EconomicLearningTests._score("BTC/USDT", "LONG")
            predictor.annotate(score)
            self.assertEqual(score.economic_payoff["mode"], "conditional_ridge")
            self.assertLessEqual(score.economic_payoff["lower_r"], score.economic_expected_net_r)
            self.assertGreaterEqual(score.economic_payoff["upper_r"], score.economic_expected_net_r)
            self.assertTrue(score.actionable)
            self.assertEqual(score.setup_grade, "A")
            for path in (config.active_fill_model_path, config.active_profit_model_path):
                self.assertEqual(Path(path).read_text(encoding="utf-8"), "keep-existing-shadow")


if __name__ == "__main__":
    unittest.main()
