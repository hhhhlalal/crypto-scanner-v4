import threading
import copy
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd
import test_economic_learning as economic_fixtures

from config import ECONOMIC_LEARNING, FEEDBACK, LEARNING, PAPER_TRACKER
from learning.economic_learning import EconomicSetupPredictor, EconomicSetupTrainer, build_economic_learning_frame
from learning.backtest import CostModel
from learning.execution.replay import POLICY_DEFAULTS
from learning.training.feedback import FeedbackEngine, forecast_snapshot
from learning.evaluation.feedback import FeedbackEvaluator, load_latest_feedback
from learning.store import LearningStore
from test_execution_replay import INTERVAL, START, bars_fixture, insert_plan, plan_fixture


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+"/feedback.db")
        self.learning = replace(LEARNING, strategy_version="test-strategy")
        self.policy = SimpleNamespace(**{**POLICY_DEFAULTS, "policy_version": "test-policy",
            "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0})
        self.tracker = replace(PAPER_TRACKER, timeframe="15m", horizon_bars=4)
        self.config = replace(FEEDBACK, min_poll_seconds=1, max_runtime_seconds=5)
        self.engine = FeedbackEngine(self.store, self.learning, self.policy, self.tracker, self.config)
        self.evaluator = FeedbackEvaluator(self.store, self.learning, self.policy, self.config)

    def score(self, symbol="BTC/USDT", run="run-1"):
        score = economic_fixtures.EconomicLearningTests._score(symbol, "LONG")
        score.economic_model_run_id = run
        score.economic_prediction_time_ms = START+500
        score.economic_model_trained_at_ms = START-86_400_000
        score.economic_feature_schema_hash = "schema"
        score.feedback_eligible = True
        score.setup_rejection_reasons = []
        return score

    def capture(self, trade_id="plan-1", score=None, source="paper_forward", now=START+1000):
        score = score or self.score()
        registration = {"new_setups": []}
        if source == "paper_forward":
            plan = plan_fixture(trade_id)
            plan["symbol"] = score.symbol
            insert_plan(self.store, plan)
            registration["new_setups"].append({"symbol": score.symbol, "paper_trade_id": trade_id})
        else:
            score.setup_rejection_reasons = ["setup_score"]
            score.actionable = False
        return self.engine.capture(scores={score.symbol: score},
            ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=START)}, registration=registration,
            selected_symbols=[score.symbol] if source == "paper_forward" else [],
            exchange="binance", now_ms=now)

    def update(self, trade_id="plan-1", **fields):
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET "+",".join(key+"=?" for key in fields)
                         +" WHERE paper_trade_id=?", [*fields.values(), trade_id])

    def labels(self):
        with self.store._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM feedback_labels ORDER BY label_id")]

    def predictions(self):
        with self.store._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT p.*,s.status,s.reason FROM feedback_predictions p "
                                                     "JOIN feedback_progress s USING(prediction_id)")]

    def bars(self, bars=None):
        with self.store._connect() as conn:
            for bar in bars if bars is not None else bars_fixture():
                conn.execute("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)", ("binance", "BTC/USDT", "15m",
                    bar["event_time_ms"], bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"], START))

    def close(self, trade_id="plan-1", net=1.75):
        self.update(trade_id, status="TP1" if net > 0 else "SL", fill_time_ms=START+INTERVAL,
                    exit_time_ms=START+2*INTERVAL, net_r=net)

    def test_capture_is_immutable_and_does_not_change_paper(self):
        score = self.score()
        before = copy.deepcopy(vars(score))
        self.assertEqual(self.capture(score=score)["paper_forward"], 1)
        self.assertEqual(vars(score), before)
        snapshot = json.loads(self.predictions()[0]["snapshot_json"])
        self.assertEqual(snapshot["forecast"]["fill"], 0.7)
        self.assertNotIn("net_r", snapshot["features"])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM paper_trades").fetchone()[0], "WAIT_ENTRY")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE feedback_predictions SET model_run_id='new'")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM feedback_predictions")

    def test_no_historical_or_future_signal_capture(self):
        for index, now in enumerate((START-1, START+INTERVAL)):
            self.assertEqual(self.capture(str(index), self.score(str(index)+"/USDT"), now=now)["stale_or_future_signal"], 1)
        self.assertEqual(self.predictions(), [])

    def test_delayed_snapshot_write_cannot_be_backdated(self):
        with mock.patch.object(self.engine, "_now", side_effect=[START+1000, START+INTERVAL]):
            result = self.capture()
        self.assertEqual(result["stale_or_future_signal"], 1)
        self.assertEqual(self.predictions(), [])

    def test_does_not_reconstruct_a_resolved_forecast(self):
        self.capture()
        self.close()
        score = self.score()
        result = self.engine.capture(scores={score.symbol: score},
            ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=START)},
            registration={"new_setups": [{"symbol": score.symbol, "paper_trade_id": "plan-1"}]},
            selected_symbols=[score.symbol], exchange="binance", now_ms=START+2000)
        self.assertEqual(result["already_resolved_or_mismatched"], 1)
        self.assertEqual(len(self.predictions()), 1)

    def test_fill_feedback_arrives_before_terminal_profit(self):
        self.capture()
        self.update(status="OPEN", fill_time_ms=START+INTERVAL)
        report = self.engine.resolve(now_ms=START+INTERVAL)
        self.assertEqual(report["new_labels"], 1)
        self.assertEqual([(l["target"], l["value"]) for l in self.labels()], [("fill", 1)])
        self.assertEqual(self.predictions()[0]["status"], "pending")
        self.close(net=1.234)
        self.engine.resolve(now_ms=START+3*INTERVAL)
        self.assertEqual({l["target"]: l["value"] for l in self.labels()}, {"fill": 1, "profit": 1, "utility": 1.234})
        self.assertEqual(self.predictions()[0]["status"], "complete")

    def test_future_fill_and_open_exit_bar_are_not_labels(self):
        self.capture()
        self.close()
        self.engine.resolve(now_ms=START+INTERVAL-1)
        self.assertEqual(self.labels(), [])
        self.engine.resolve(now_ms=START+2*INTERVAL+1000)
        self.assertEqual([l["target"] for l in self.labels()], ["fill"])

    def test_open_trade_never_becomes_a_negative_label(self):
        self.capture()
        self.engine.resolve(now_ms=START+2*INTERVAL)
        self.assertEqual(self.labels(), [])
        self.update(status="OPEN", fill_time_ms=START+INTERVAL, net_r=-0.8)
        self.engine.resolve(now_ms=START+4*INTERVAL)
        self.assertEqual([l["target"] for l in self.labels()], ["fill"])

    def test_no_fill_is_known_only_at_expiry_and_has_no_profit_label(self):
        self.capture()
        self.update(status="NO_FILL_EXPIRED", exit_time_ms=START+2*INTERVAL)
        self.engine.resolve(now_ms=START+3*INTERVAL-1)
        self.assertEqual(self.labels(), [])
        self.engine.resolve(now_ms=START+3*INTERVAL+1000)
        self.assertEqual({l["target"]: l["value"] for l in self.labels()}, {"fill": 0, "utility": 0})

    def test_pre_capture_outcome_is_quarantined(self):
        self.capture()
        self.update(status="OPEN", fill_time_ms=START)
        self.engine.resolve(now_ms=START+INTERVAL)
        self.assertEqual(self.predictions()[0]["reason"], "outcome_precedes_capture")
        self.assertEqual(self.labels(), [])

    def test_terminal_missing_net_r_remains_incomplete(self):
        self.capture()
        self.close(net=1)
        self.update(net_r=None)
        self.engine.resolve(now_ms=START+4*INTERVAL)
        self.assertEqual([l["target"] for l in self.labels()], ["fill"])
        self.assertEqual(self.predictions()[0]["status"], "pending")

    def test_training_dataset_uses_observed_net_r_without_changing_costs(self):
        self.capture()
        self.close(net=-0.25)
        self.update(gross_r=10, actual_entry_price=100)
        frame = build_economic_learning_frame(self.store, CostModel(999, 999, 999),
            strategy_version="test-strategy", policy_version="test-policy")
        self.assertEqual(frame.iloc[0]["realized_utility_r"], -0.25)
        self.assertEqual(frame.iloc[0]["profit_label"], 0)
        self.assertEqual(frame.iloc[0]["utility_provenance"], "paper_tracker_observation")

    def test_label_journal_and_statistics_are_idempotent_after_restart(self):
        self.capture()
        self.close()
        first = self.engine.resolve(now_ms=START+4*INTERVAL)
        self.assertEqual(first["consumed_labels"], 3)
        restarted = FeedbackEngine(self.store, self.learning, self.policy, self.tracker, self.config)
        again = restarted.resolve(now_ms=START+5*INTERVAL)
        self.assertEqual(again["consumed_labels"], 0)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT SUM(n) FROM feedback_statistics").fetchone()[0], 3)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE feedback_labels SET value=0")

    def test_concurrent_consumers_do_not_double_count(self):
        self.capture()
        row = self.predictions()[0]
        self.engine.ledger.record_result(row, [("fill", 1, START+INTERVAL, "paper_tracker_observation")],
                                         "pending", "OPEN", START+INTERVAL, START+2*INTERVAL)
        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda _: self.engine.ledger.consume("test-strategy", 5), range(2)))
        self.assertEqual(sum(r["consumed_labels"] for r in reports), 1)

    def test_conflicting_reobserved_label_is_quarantined(self):
        self.capture()
        row = self.predictions()[0]
        self.engine.ledger.record_result(row, [("fill", 1, START+INTERVAL, "paper_tracker_observation")],
                                         "pending", "OPEN", START+INTERVAL, START+2*INTERVAL)
        self.update(status="NO_FILL_EXPIRED", fill_time_ms=None, exit_time_ms=START+2*INTERVAL)
        self.engine.resolve(now_ms=START+4*INTERVAL)
        self.assertEqual(self.predictions()[0]["reason"], "conflicting_label")
        self.assertEqual([l["target"] for l in self.labels()], ["fill"])

    def test_rejected_capture_has_a_cap_and_no_paper_position(self):
        scores = {str(i): self.score(str(i)+"/USDT") for i in range(10)}
        for score in scores.values():
            score.setup_rejection_reasons = ["taker_flow"]
        result = self.engine.capture(scores=scores,
            ta_by_symbol={s.symbol: SimpleNamespace(as_of_ms=START) for s in scores.values()},
            registration={}, selected_symbols=[], exchange="binance", now_ms=START+1000)
        self.assertEqual(result["rejected_shadow"], 3)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0], 0)
        self.assertTrue(all(p["source"] == "rejected_shadow" for p in self.predictions()))

    def test_rejected_overlap_is_not_sampled_again(self):
        self.capture(source="rejected_shadow")
        again = self.capture(source="rejected_shadow")
        self.assertEqual(again["overlapping_rejected_setup"], 1)
        self.assertEqual(len(self.predictions()), 1)

    def test_rejected_uses_only_contiguous_closed_bars(self):
        self.capture(source="rejected_shadow")
        self.bars()
        self.engine.resolve(now_ms=START+INTERVAL)
        self.assertEqual(self.labels(), [])  # first bar opened before capture
        self.engine.resolve(now_ms=START+2*INTERVAL)
        self.assertEqual([l["target"] for l in self.labels()], ["fill"])
        self.assertEqual(self.labels()[0]["available_at_ms"], START+2*INTERVAL)
        self.engine.resolve(now_ms=START+3*INTERVAL)
        self.assertEqual(len(self.labels()), 3)
        utility = [l for l in self.labels() if l["target"] == "utility"][0]
        self.assertLess(utility["value"], 2)
        self.assertEqual(utility["provenance"], "rejected_ohlcv_counterfactual")

    def test_rejected_gap_never_becomes_zero_utility(self):
        self.capture(source="rejected_shadow")
        self.bars(bars_fixture()[1:])
        self.engine.resolve(now_ms=START+4*INTERVAL+25*3_600_000)
        self.assertEqual(self.labels(), [])
        self.assertEqual(self.predictions()[0]["status"], "quarantined")

    def test_worker_reserves_capacity_for_both_sources(self):
        self.engine.config = replace(self.config, resolve_batch_size=2, rejected_resolve_batch=1)
        self.capture(source="rejected_shadow")
        for i in range(3):
            self.capture(str(i), self.score(str(i)+"/USDT"))
        report = self.engine.resolve(now_ms=START+INTERVAL)
        self.assertEqual(report["inspected"], 2)
        self.assertEqual(report["rejected_inspected"], 1)

    def test_expired_runtime_budget_defers_work(self):
        self.capture()
        with mock.patch("learning.training.feedback.time.monotonic", side_effect=[0, 99, 99]):
            report = self.engine.resolve(now_ms=START+INTERVAL)
        self.assertEqual(report["time_budget_exhausted"], 1)
        self.assertEqual(report.get("inspected", 0), 0)
        self.assertEqual(self.labels(), [])

    def test_mature_report_excludes_fast_exits_until_full_horizon(self):
        self.capture()
        self.close()
        self.engine.resolve(now_ms=START+3*INTERVAL)
        early = self.evaluator.run(now_ms=START+3*INTERVAL)["sources"]["paper_forward"]
        self.assertEqual(early["early_feedback"]["labels"]["utility"], 1)
        self.assertEqual(early["models"]["run-1"]["utility"]["n"], 0)
        mature = self.evaluator.run(now_ms=START+4*INTERVAL)["sources"]["paper_forward"]["models"]["run-1"]
        self.assertEqual(mature["utility"]["n"], 1)
        self.assertAlmostEqual(mature["fill"]["brier"], 0.09)
        self.assertEqual(mature["fill"]["reliability_bins"][3]["n"], 1)

    def test_missing_labels_stay_in_coverage_denominator(self):
        self.capture()
        self.capture("missing", self.score("ETH/USDT"))
        self.close()
        self.engine.resolve(now_ms=START+4*INTERVAL)
        model = self.evaluator.run(now_ms=START+4*INTERVAL)["sources"]["paper_forward"]["models"]["run-1"]
        self.assertEqual(model["terminal_coverage"], 0.5)
        self.assertEqual(model["status"], "insufficient_or_incomplete_evidence")

    def test_reports_keep_models_sources_and_policies_separate(self):
        self.capture()
        self.capture("other", self.score("ETH/USDT", "run-2"))
        self.capture(source="rejected_shadow")
        report = self.evaluator.run(now_ms=START+4*INTERVAL)
        self.assertEqual(set(report["sources"]["paper_forward"]["models"]), {"run-1", "run-2"})
        self.assertEqual(report["sources"]["rejected_shadow"]["window_predictions"], 1)
        for strategy, policy in (("different", "test-policy"), ("test-strategy", "different")):
            other = FeedbackEvaluator(self.store, replace(self.learning, strategy_version=strategy),
                                      SimpleNamespace(policy_version=policy), self.config)
            self.assertEqual(other.run(now_ms=START+4*INTERVAL)["status"], "no_data")

    def test_report_loader_is_bounded_and_missing_forecast_is_not_perfect(self):
        for i in range(3):
            score = self.score(str(i)+"/USDT")
            score.economic_model_trained_at_ms = None
            self.capture(str(i), score)
            self.close(str(i))
        self.engine.resolve(now_ms=START+4*INTERVAL)
        self.evaluator.config = replace(self.config, report_max_predictions=2)
        report = self.evaluator.run(now_ms=START+4*INTERVAL)
        paper = report["sources"]["paper_forward"]
        self.assertEqual(paper["window_predictions"], 2)
        self.assertEqual(paper["models"]["run-1"]["scored_forecasts"], 0)
        self.assertIsNone(paper["models"]["run-1"]["fill"]["brier"])
        self.assertEqual(load_latest_feedback(self.store, "test-strategy", "test-policy"), report)

    def test_prediction_provenance_rejects_future_stale_and_invalid_values(self):
        cases = [("economic_prediction_time_ms", START-1),
                 ("economic_model_trained_at_ms", START+2000),
                 ("economic_prediction_time_ms", START+2000),
                 ("economic_feature_schema_hash", None),
                 ("economic_fill_probability", float("nan")), ("economic_profit_probability", 1.01)]
        for field, value in cases:
            score = self.score()
            setattr(score, field, value)
            self.assertNotEqual(forecast_snapshot(score, START+1000, START)[1], "valid")

    def test_disabled_capture_and_resolve_do_nothing(self):
        self.engine.config = replace(self.config, enabled=False)
        self.assertEqual(self.capture()["status"], "disabled")
        self.assertEqual(self.engine.resolve()["status"], "disabled")
        self.assertEqual(self.predictions(), [])

    def test_resolver_does_not_cross_strategy_or_policy(self):
        self.capture()
        self.close()
        for strategy, policy in (("other", self.policy), ("test-strategy", SimpleNamespace(policy_version="other"))):
            engine = FeedbackEngine(self.store, replace(self.learning, strategy_version=strategy),
                                    policy, self.tracker, self.config)
            self.assertEqual(engine.resolve(now_ms=START+4*INTERVAL).get("inspected", 0), 0)
        self.assertEqual(self.labels(), [])

    def test_capture_excludes_selected_symbol_even_when_registration_was_blocked(self):
        score = self.score()
        score.setup_rejection_reasons = ["setup_score"]
        self.engine.capture(scores={score.symbol: score},
            ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=START)}, registration={},
            selected_symbols=[score.symbol], exchange="binance", now_ms=START+1000)
        self.assertEqual(self.predictions(), [])

    def test_pipeline_captures_before_tracker_outcome_and_feedback_failure_is_optional(self):
        from learning.pipeline import AdaptiveLearningCoordinator

        coordinator = AdaptiveLearningCoordinator.__new__(AdaptiveLearningCoordinator)
        coordinator.config, coordinator.store, coordinator.feedback = self.learning, self.store, self.engine
        score = self.score()
        def register(**_kwargs):
            insert_plan(self.store, plan_fixture("plan-1"))
            return {"new_setups": [{"symbol": score.symbol, "paper_trade_id": "plan-1"}]}

        coordinator.paper_tracker = SimpleNamespace(register_setups=register,
            sync_active_bars=mock.Mock(return_value={}), update_active=mock.Mock(side_effect=lambda: self.close()),
            refresh_live_marks=mock.Mock(return_value={}), active_board=mock.Mock(return_value={}))
        def paired_capture(registration):
            self.assertEqual(registration['new_setups'][0]['paper_trade_id'], 'plan-1')
            self.assertEqual(len(self.predictions()), 1)
            self.assertEqual(self.labels(), [])
            with self.store._connect() as conn:
                self.assertIsNone(conn.execute('SELECT fill_time_ms FROM paper_trades').fetchone()[0])
            return {'captured': 1}
        coordinator.forward_trial = SimpleNamespace(capture=mock.Mock(side_effect=paired_capture))
        with mock.patch.object(self.store, "record_universe", return_value=0), \
             mock.patch.object(self.store, "record_scores", return_value=0), \
             mock.patch.object(self.store, "resolve_pending", return_value={}), \
             mock.patch.object(self.engine, "_now", side_effect=[START+1000, START+1000, START+3*INTERVAL]):
            result = coordinator.record_cycle(universe={}, scores={score.symbol: score},
                ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=START)}, trade_setups=[score])
        self.assertEqual(result["feedback"]["capture"]["paper_forward"], 1)
        self.assertEqual(result['feedback']['forward_trial']['captured'], 1)
        self.assertEqual(len(self.labels()), 3)
        coordinator.paper_tracker.register_setups = mock.Mock(return_value={})
        coordinator.forward_trial.capture.side_effect = ValueError('trial unavailable')
        with mock.patch.object(self.store, "record_universe", return_value=0), \
             mock.patch.object(self.store, "record_scores", return_value=0), \
             mock.patch.object(self.store, "resolve_pending", return_value={}), \
             mock.patch.object(self.engine, "capture", side_effect=ValueError("unavailable")):
            result = coordinator.record_cycle(universe={}, scores={}, ta_by_symbol={}, trade_setups=[])
        self.assertEqual(result["feedback"]["capture"]["status"], "error")
        self.assertEqual(result['feedback']['forward_trial']['status'], 'error')
        self.assertEqual(coordinator.paper_tracker.update_active.call_count, 2)

    def test_unready_predictor_clears_stale_forecast_only(self):
        predictor = EconomicSetupPredictor.__new__(EconomicSetupPredictor)
        predictor._bundle_lock = threading.RLock()
        predictor.fill_model = predictor.profit_model = None
        score = self.score()
        predictor.annotate(score)
        self.assertIsNone(score.economic_prediction_time_ms)
        self.assertIsNone(score.economic_fill_probability)
        self.assertTrue(score.actionable)


class PaperEconomicGateTests(unittest.TestCase):
    def setUp(self):
        self.trainer = EconomicSetupTrainer.__new__(EconomicSetupTrainer)
        self.trainer.config = ECONOMIC_LEARNING
        self.trainer.learning = replace(LEARNING, mode="paper")
        self.metrics = {"probability": {"fill": {"auc": 0.8, "brier": 0.1},
            "profit_given_fill": {"auc": 0.8, "brier": 0.1}}, "economic": {"selected": {
            "selected": 30, "average_utility_r": 0.4, "profit_factor_r": 2, "coverage": 0.5}}}

    def candidate(self, eligible=True):
        return {**self.metrics, "by_source": {"paper_tracker": {
            "eligible_for_shadow_gate": eligible, "metrics": self.metrics}}}

    def test_good_mixed_metrics_cannot_promote_without_paper(self):
        self.assertEqual(self.trainer._promotion_decision(self.metrics, None, True),
                         (False, "insufficient_paper_holdout_evidence"))

    def test_paper_failure_cannot_be_overridden_by_profitable_proxy(self):
        candidate = self.candidate()
        candidate["by_source"]["paper_tracker"]["metrics"] = copy.deepcopy(self.metrics)
        candidate["by_source"]["paper_tracker"]["metrics"]["economic"]["selected"]["average_utility_r"] = -0.1
        self.assertEqual(self.trainer._promotion_decision(candidate, None, True), (False, "negative_oos_utility"))

    def test_comparable_paper_evidence_preserves_shadow_only_gate(self):
        self.assertTrue(self.trainer._promotion_decision(self.candidate(), None, True)[0])
        self.assertFalse(self.trainer._promotion_decision(self.candidate(), {"status": "unavailable"}, True)[0])
        self.trainer.learning = replace(LEARNING, mode="live")
        self.assertEqual(self.trainer._promotion_decision(self.candidate(), None, True), (False, "blocked_in_live_mode"))

    def test_paper_holdout_counts_only_paper_with_classes_and_days(self):
        frame = pd.DataFrame({"event_time_ms": np.arange(100)*86_400_000,
            "outcome_source": ["paper_tracker"]*60+["historical_replay"]*40,
            "utility_provenance": ["paper_tracker_observation"]*100,
            "fill_label": [i % 3 != 0 for i in range(100)],
            "profit_label": [i % 2 for i in range(100)]})
        with mock.patch.object(self.trainer, "_evaluate_pair", return_value=self.metrics) as evaluate:
            result = self.trainer._evaluate_sources(None, None, {}, frame)
        self.assertTrue(result["paper_tracker"]["eligible_for_shadow_gate"])
        self.assertFalse(result["historical_replay"]["eligible_for_shadow_gate"])
        self.assertEqual(sorted(len(c.args[3]) for c in evaluate.call_args_list), [40, 60])
        frame.loc[30:, "outcome_source"] = "historical_replay"
        with mock.patch.object(self.trainer, "_evaluate_pair", return_value=self.metrics):
            result = self.trainer._evaluate_sources(None, None, {}, frame)
        self.assertFalse(result["paper_tracker"]["eligible_for_shadow_gate"])

    def test_legacy_recomputed_paper_is_excluded_from_promotion_evidence(self):
        frame = pd.DataFrame({"event_time_ms": np.arange(100)*86_400_000,
            "outcome_source": ["paper_tracker"]*100,
            "utility_provenance": ["recomputed_cost_proxy"]*100,
            "fill_label": [i % 3 != 0 for i in range(100)],
            "profit_label": [i % 2 for i in range(100)]})
        result = self.trainer._evaluate_sources(None, None, {}, frame)
        self.assertEqual(result["paper_tracker"]["excluded_missing_observed_utility"], 100)
        self.assertFalse(result["paper_tracker"]["eligible_for_shadow_gate"])


if __name__ == "__main__":
    unittest.main()
