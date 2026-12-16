import copy
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd
import test_feedback as feedback_fixtures
import test_economic_payoff as payoff_fixtures

from config import ACTIVE_LEARNING, ECONOMIC_LEARNING, LEARNING, TRADE_LIFECYCLE
from learning.training.active_learning import SELECTOR_VERSION, augment_probability_training, feature_hash, select_diverse
from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor, EconomicSetupTrainer
from learning.economics.payoff import fit_payoff
from learning.training.feedback import FeedbackEngine
from learning.evaluation.feedback import FeedbackEvaluator
from learning.training.feedback_store import FeedbackStore
from learning.store import LearningStore

START = 1_700_000_100_000
HOUR = 3_600_000


class ActiveSelectionTests(unittest.TestCase):
    def setUp(self):
        self.fx = feedback_fixtures.FeedbackTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def scores(self, n=8):
        scores = [self.fx.score(f"COIN{i}/USDT") for i in range(n)]
        for score in scores:
            score.setup_rejection_reasons = ["setup_score"]
            score.economic_feature_schema_hash = feature_hash(ECONOMIC_FEATURE_ORDER)
            score.ml_features.update(adx_1h=30, bb_bandwidth_pctile_1h=50, trend_score=70)
        return scores

    def capture(self, scores, **kwargs):
        return self.fx.engine.capture(scores={s.symbol: s for s in scores},
            ta_by_symbol={s.symbol: SimpleNamespace(as_of_ms=START) for s in scores},
            registration=kwargs.pop("registration", {}), selected_symbols=kwargs.pop("selected_symbols", []),
            exchange="binance", now_ms=kwargs.pop("now_ms", START+1000), **kwargs)

    @staticmethod
    def items():
        return [{"tie": str(i), "base": str(i), "group": "TREND" if i < 3 else "RANGE",
                 "uncertainty": value} for i, value in enumerate([.1, .9, .8, .7])]

    def test_priority_uses_uncertainty_and_keeps_hash_exploration(self):
        result = select_diverse(self.items(), {}, 2)
        self.assertEqual([r["tie"] for r in result], ["0", "3"])
        self.assertEqual([r["lane"] for r in result], ["exploration", "priority"])

    def test_coverage_penalty_and_group_diversity_affect_selection(self):
        items = self.items()
        items[0]["group"] = "OTHER"
        for row in items[1:]:
            row["uncertainty"] = 0
        selected = select_diverse(items, {"TREND": 100}, 2)
        self.assertEqual(selected[-1]["group"], "RANGE")

    def test_selection_is_order_independent_and_ignores_outcomes(self):
        items = self.items()
        expected = select_diverse(items, {}, 3)
        changed = copy.deepcopy(items[::-1])
        for item in changed:
            item.update(future_pnl=10000, utility=-1000, label_available_at_ms=START)
        actual = select_diverse(changed, {}, 3)
        self.assertEqual([r["tie"] for r in expected], [r["tie"] for r in actual])

    def test_duplicate_base_assets_do_not_consume_multiple_slots(self):
        items = self.items()
        items[1]["base"] = items[0]["base"]
        result = select_diverse(items, {}, 4)
        self.assertEqual(len(result), 3)

    def test_unknown_regime_does_not_receive_novelty_bonus(self):
        items = self.items()
        items[1]["group"] = "UNKNOWN"
        result = select_diverse(items, {}, 4)
        self.assertEqual(next(i["coverage_score"] for i in result if i["tie"] == "1"), 0)

    def test_no_new_api_call_or_paper_position_and_decisions_are_preserved(self):
        scores = self.scores()
        before = [(s.actionable, s.setup_grade, s.setup_score, s.trade_plan.entry) for s in scores]
        result = self.capture(scores)
        self.assertEqual(result["rejected_shadow"], 3)
        self.assertEqual(result["selected_exploration"], 1)
        self.assertEqual(result["selected_priority"], 2)
        self.assertEqual(before, [(s.actionable, s.setup_grade, s.setup_score, s.trade_plan.entry) for s in scores])
        with self.fx.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0], 0)
            batch = conn.execute("SELECT summary_json FROM feedback_selection_batches").fetchone()
        self.assertEqual(len(json.loads(batch[0])["captured_prediction_ids"]), 3)

    def test_snapshots_keep_selection_and_independent_feature_provenance(self):
        self.capture(self.scores())
        for row in self.fx.predictions():
            snap = json.loads(row["snapshot_json"])
            self.assertEqual(snap["active_learning"]["selector_version"], SELECTOR_VERSION)
            self.assertEqual(snap["feature_snapshot_schema_hash"], feature_hash(ECONOMIC_FEATURE_ORDER))
            self.assertEqual(snap["learning_target_version"], ECONOMIC_LEARNING.target_version)
            self.assertIsNone(snap["active_learning"]["selection_probability"])
            self.assertTrue(snap["active_learning"]["forecast_usable"])

    def test_uncertain_model_is_not_required_for_capture_bootstrap(self):
        scores = self.scores()
        for score in scores:
            score.economic_model_run_id = None
        self.assertEqual(self.capture(scores)["rejected_shadow"], 3)
        for row in self.fx.predictions():
            selection = json.loads(row["snapshot_json"])["active_learning"]
            self.assertFalse(selection["forecast_usable"])
            self.assertEqual(selection["uncertainty"], 0)

    def test_future_prediction_cannot_drive_uncertainty_priority(self):
        scores = self.scores()
        for score in scores:
            score.economic_prediction_time_ms = START+HOUR
        self.capture(scores)
        self.assertTrue(all(not json.loads(r["snapshot_json"])["active_learning"]["forecast_usable"] for r in self.fx.predictions()))

    def test_invalid_geometry_is_removed_before_small_budget_is_spent(self):
        scores = self.scores(4)
        scores[0].trade_plan.stop_loss = scores[0].trade_plan.entry
        result = self.capture(scores)
        self.assertEqual(result["invalid_geometry"], 1)
        self.assertEqual(result["rejected_shadow"], 3)

    def test_repeat_capture_cannot_expand_budget_with_other_candidates(self):
        scores = self.scores(10)
        self.capture(scores)
        result = self.capture(scores)
        self.assertEqual(len(self.fx.predictions()), 3)
        self.assertEqual(result["selection_batch_already_recorded"], 1)

    def test_two_processes_share_one_selection_budget(self):
        scores = self.scores(10)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.capture(scores), range(2)))
        self.assertEqual(len(self.fx.predictions()), 3)

    def test_paper_forward_keeps_capture_priority(self):
        self.fx.engine.config = replace(self.fx.config, max_capture_per_cycle=1, max_rejected_per_cycle=1)
        score = self.fx.score()
        self.fx.capture(score=score)
        self.assertEqual(self.fx.predictions()[0]["source"], "paper_forward")

    def test_capacity_is_never_exceeded_and_zero_budget_does_no_pool_queries(self):
        self.fx.engine.config = replace(self.fx.config, max_active_rejected=1)
        self.assertEqual(self.capture(self.scores())["rejected_shadow"], 1)
        result = self.capture(self.scores())
        self.assertEqual(result["rejected_capacity"], 1)
        self.assertEqual(len(self.fx.predictions()), 1)

    def test_selection_journal_cannot_be_rewritten_or_deleted(self):
        self.capture(self.scores())
        with self.fx.store._connect() as conn:
            for query in ("UPDATE feedback_selection_batches SET summary_json='{}'", "DELETE FROM feedback_selection_batches"):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(query)

    def test_candidate_pool_and_coverage_reads_have_hard_limits(self):
        self.fx.engine.sampler.config = replace(ACTIVE_LEARNING, max_candidates=20, coverage_window=50)
        self.capture(self.scores(35))
        with self.fx.store._connect() as conn:
            summary = json.loads(conn.execute("SELECT summary_json FROM feedback_selection_batches").fetchone()[0])
            plan = conn.execute("EXPLAIN QUERY PLAN SELECT snapshot_json FROM feedback_predictions WHERE strategy_version=? AND policy_version=? AND signal_time_ms<? ORDER BY signal_time_ms DESC,prediction_id DESC LIMIT 50",
                                (self.fx.learning.strategy_version, self.fx.policy.policy_version, START)).fetchall()
        self.assertEqual(summary["inspected_candidates"], 20)
        self.assertTrue(any("ix_feedback_coverage" in str(tuple(row)) for row in plan))

    def test_disabled_selector_retains_bounded_hash_fallback(self):
        self.fx.engine.sampler.config = replace(ACTIVE_LEARNING, enabled=False)
        self.capture(self.scores())
        self.assertTrue(all(json.loads(r["snapshot_json"])["active_learning"]["selector_version"] == "hash-fallback-v1" for r in self.fx.predictions()))

    def test_report_separates_sampling_lanes_within_model(self):
        self.capture(self.scores())
        report = self.fx.evaluator.run(now_ms=START+HOUR)
        learning = report["active_learning"]
        lanes = learning["models"]["run-1"]["lanes"]
        self.assertEqual(sorted(v["captured"] for v in lanes.values()), [1, 2])
        self.assertFalse(learning["promotion_evidence"])
        self.assertEqual(report["sources"]["paper_forward"]["window_predictions"], 0)

    def test_bad_budgets_fail_validation(self):
        for change in ({"max_candidates": 1001}, {"training_max_fraction": .5}, {"sample_weight": .3},
                       {"coverage_window": 50000}, {"sample_weight": float("nan")}, {"exploration_slots": 0}):
            with self.assertRaises(ValueError):
                replace(ACTIVE_LEARNING, **change).validate()


class ActiveTrainingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+"/learning.db")
        self.ledger = FeedbackStore(self.store)
        # Explicit synthetic experiment. The surrounding paper process may disable training.
        self.active_config = replace(ACTIVE_LEARNING, enabled=True, training_enabled=True)
        self.learning = replace(LEARNING, strategy_version="active-test", candidate_dir=self.tmp.name+"/candidates")
        self.policy = replace(TRADE_LIFECYCLE, policy_version="active-policy")
        self.config = replace(ECONOMIC_LEARNING, active_fill_model_path=self.tmp.name+"/fill.txt",
                              active_profit_model_path=self.tmp.name+"/profit.txt")
        self.frame = payoff_fixtures.frame_fixture()
        self.frame["symbol"], self.frame["side"] = "BASE/USDT", "LONG"
        self.frame["event_time_ms"] += START-1_700_000_000_000
        self.frame["outcome_time_ms"] += START-1_700_000_000_000
        self.frame["label_available_at_ms"] += START-1_700_000_000_000
        self.frame["shadow_prediction_mode"], self.frame["shadow_model_run_id"] = "", ""
        for k in ("shadow_fill_probability", "shadow_profit_probability", "shadow_expected_net_r"):
            self.frame[k] = np.nan
        self.train, self.calibration, self.test = EconomicSetupTrainer.chronological_split(self.frame)
        self.cutoff = int(self.calibration["event_time_ms"].min())

    def insert(self, n=120, *, first=0, source="rejected_shadow", strategy=None, policy=None,
               snapshot_changes=None, availability=None, provenance="rejected_ohlcv_counterfactual",
               status="complete", audit=True, symbol=None):
        with self.store._connect() as conn:
            for i in range(first, first+n):
                signal = START+i*HOUR
                identifier = f"{source}:{strategy}:{policy}:{i}"
                batch = "batch:"+identifier
                fill, utility = int(i % 3 != 0), (1.5 if i % 2 else -1.2)*int(i % 3 != 0)
                snap = {"features": {k: 77.0 if k == "setup_score" else 0.0 for k in ECONOMIC_FEATURE_ORDER},
                        "feature_snapshot_schema_hash": feature_hash(ECONOMIC_FEATURE_ORDER),
                        "learning_target_version": self.config.target_version,
                        "active_learning": {"selector_version": SELECTOR_VERSION, "batch_id": batch}}
                snap.update(snapshot_changes or {})
                row = {"prediction_id": identifier, "strategy_version": strategy or self.learning.strategy_version,
                    "policy_version": policy or self.policy.policy_version, "source": source, "paper_trade_id": None,
                    "exchange": "binance", "symbol": symbol or f"COIN{i}/USDT", "side": "LONG",
                    "signal_time_ms": signal, "recorded_at_ms": signal+1000, "horizon_end_ms": signal+2*HOUR,
                    "model_run_id": "capture-model", "forecast_status": "valid", "snapshot_json": json.dumps(snap)}
                self.ledger.insert_prediction(conn, row)
                conn.execute("UPDATE feedback_progress SET status=? WHERE prediction_id=?", (status, identifier))
                known = signal+2*HOUR if availability is None else availability
                labels = [("fill", fill), ("utility", utility)]+([("profit", float(utility > 0))] if fill else [])
                conn.executemany("INSERT INTO feedback_labels(prediction_id,target,value,available_at_ms,recorded_at_ms,provenance) VALUES (?,?,?,?,?,?)",
                    [(identifier, key, value, signal+2*HOUR, known, provenance) for key, value in labels])
                if audit:
                    conn.execute("INSERT INTO feedback_selection_batches VALUES (?,?,?,?,?,?,?)",
                        (batch, row["strategy_version"], row["policy_version"], "binance", signal, signal+1000,
                         json.dumps({"captured_prediction_ids": [identifier], "selector_version": SELECTOR_VERSION})))

    def make_trainer(self):
        return EconomicSetupTrainer(self.store, self.learning, self.config, self.policy,
                                    active_config=self.active_config)

    def augment(self, **kwargs):
        kwargs.setdefault("config", self.active_config)
        return augment_probability_training(self.store, self.train, self.frame,
            cutoff_ms=kwargs.pop("cutoff_ms", self.cutoff), now_ms=kwargs.pop("now_ms", self.cutoff+HOUR),
            strategy=self.learning.strategy_version, policy=self.policy.policy_version,
            target=self.config.target_version, feature_order=ECONOMIC_FEATURE_ORDER, **kwargs)

    def test_cap_weight_and_no_mutation_of_base_or_holdout(self):
        self.insert()
        before = self.frame.copy(deep=True)
        result, audit = self.augment()
        self.assertEqual(audit["added_samples"], int(len(self.train)*.25))
        np.testing.assert_allclose(result.iloc[len(self.train):]["fill_weight"], .25)
        np.testing.assert_allclose(result.iloc[len(self.train):]["profit_weight"], .25)
        pd.testing.assert_frame_equal(self.frame, before)

    def test_late_observation_at_calibration_boundary_is_excluded(self):
        self.insert(n=10, availability=self.cutoff)
        _, audit = self.augment()
        self.assertEqual(audit["added_samples"], 0)
        self.assertEqual(audit["excluded"]["noncausal_or_wrong_label_source"], 10)

    def test_unmatured_or_quarantined_rows_are_excluded(self):
        self.insert(n=10, status="quarantined")
        self.assertEqual(self.augment()[1]["added_samples"], 0)
        self.insert(first=1000, n=10)
        self.assertEqual(self.augment(now_ms=START+1000*HOUR)[1]["added_samples"], 0)

    def test_proxy_provenance_cannot_be_replaced_by_observed_paper(self):
        self.insert(n=10, provenance="paper_tracker_observation")
        self.assertEqual(self.augment()[1]["added_samples"], 0)

    def test_foreign_sources_strategies_and_policies_do_not_enter_train(self):
        for kwargs in ({"source": "paper_forward"}, {"strategy": "other"}, {"policy": "other"}):
            self.insert(n=10, **kwargs)
        self.assertEqual(self.augment()[1]["added_samples"], 0)

    def test_legacy_missing_schema_or_target_snapshots_do_not_enter_train(self):
        self.insert(n=3, snapshot_changes={"active_learning": None})
        self.insert(first=10, n=3, snapshot_changes={"feature_snapshot_schema_hash": "old-schema"})
        self.insert(first=20, n=3, snapshot_changes={"learning_target_version": "other-target"})
        self.assertEqual(self.augment()[1]["added_samples"], 0)

    def test_missing_batch_audit_blocks_tagged_rows(self):
        self.insert(n=10, audit=False)
        self.assertEqual(self.augment()[1]["added_samples"], 0)

    def test_nonfinite_features_fail_closed(self):
        self.insert(n=10, snapshot_changes={"features": {"setup_score": float("inf")}})
        self.assertEqual(self.augment()[1]["added_samples"], 0)

    def test_malformed_snapshot_objects_are_excluded_without_stopping_training(self):
        self.insert(n=3, snapshot_changes={"features": [1, 2, 3]})
        self.insert(first=10, n=3, snapshot_changes={"active_learning": [1, 2, 3]})
        result, audit = self.augment()
        self.assertEqual(audit["added_samples"], 0)
        pd.testing.assert_frame_equal(result, self.train)

    def test_proxy_signals_cannot_extend_the_base_training_window(self):
        first = int((self.train["event_time_ms"].max()-START)//HOUR)+1
        self.assertLess(START+(first+2)*HOUR, self.cutoff)
        self.insert(first=first, n=1)
        _, audit = self.augment()
        self.assertEqual(audit["added_samples"], 0)
        self.assertEqual(audit["train_end_ms"], int(self.train["event_time_ms"].max()))

    def test_actual_capture_and_resolution_produce_eligible_training_labels(self):
        fx = feedback_fixtures.FeedbackTests()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.capture(source="rejected_shadow")
        fx.bars()
        fx.engine.resolve(now_ms=START+2*HOUR)
        result, audit = augment_probability_training(fx.store, self.train, self.frame,
            cutoff_ms=self.cutoff, now_ms=self.cutoff+HOUR,
            strategy=fx.learning.strategy_version, policy=fx.policy.policy_version,
            target=self.config.target_version, feature_order=ECONOMIC_FEATURE_ORDER, config=self.active_config)
        self.assertEqual(audit["added_samples"], 1)
        self.assertEqual(len(result), len(self.train)+1)

    def test_duplicate_base_setup_is_not_counted_twice(self):
        self.insert(n=1, symbol="BASE/USDT")
        _, audit = self.augment()
        self.assertEqual(audit["excluded"]["duplicate_setup"], 1)

    def test_selection_and_training_can_be_disabled_separately(self):
        self.insert(n=10)
        for config in (replace(self.active_config, enabled=False), replace(self.active_config, training_enabled=False)):
            result, audit = self.augment(config=config)
            self.assertEqual(audit["added_samples"], 0)
            pd.testing.assert_frame_equal(result, self.train)

    def test_post_cutoff_rows_do_not_change_training_evidence(self):
        self.insert(n=10)
        before, audit = self.augment()
        self.insert(first=3000, n=10)
        after, new_audit = self.augment()
        pd.testing.assert_frame_equal(before, after)
        self.assertEqual(audit["evidence_fingerprint"], new_audit["evidence_fingerprint"])

    def test_added_labels_do_not_relax_readiness_gates(self):
        self.insert()
        trainer = self.make_trainer()
        with mock.patch.object(trainer, "dataset", return_value=self.frame.iloc[:20]), \
                mock.patch("learning.training.active_learning.augment_probability_training") as augment:
            result = trainer.train()
        self.assertEqual(result["reason"], "need_300_terminal_outcomes")
        augment.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("lightgbm") and importlib.util.find_spec("xgboost"), "LightGBM and XGBoost required for full integration")
    def test_real_training_uses_proxies_only_in_probability_fit_and_keeps_payoff_base(self):
        self.insert()
        trainer = self.make_trainer()
        with mock.patch.object(trainer, "dataset", return_value=self.frame):
            result = trainer.train(promote=False)
        self.assertEqual(result["status"], "trained_shadow")
        self.assertFalse(result["promoted"])
        meta = EconomicSetupPredictor.load_pair_metadata(result["candidate_fill_path"], result["candidate_profit_path"])
        self.assertGreater(meta["active_learning"]["added_samples"], 0)
        self.assertEqual(meta["evaluation_window"]["test_start_ms"], int(self.test["event_time_ms"].min()))
        self.assertEqual(meta["payoff"]["heads"], fit_payoff(self.train, self.config)["heads"])
        self.assertEqual(result["samples"], len(self.frame))
        self.assertFalse(Path(self.config.active_fill_model_path).exists())
        usage = json.loads(self.store.get_metadata(f"active_learning_training:{trainer.metadata_suffix}"))
        self.assertEqual(usage["run_id"], result["run_id"])


if __name__ == "__main__":
    unittest.main()
