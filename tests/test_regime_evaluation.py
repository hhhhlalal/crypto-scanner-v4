import json
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace

import pandas as pd

from config import LEARNING, REGIME_EVALUATION, TRADE_LIFECYCLE
from learning.backtest import CostModel
from learning.regime import classify_regime, effective_regime_version
from learning.evaluation.regime import (
    RegimeAwareEvaluator,
    attach_regime_tags,
    regime_breakdown,
)
from learning.store import LearningStore
from learning_cli import build_parser


def _outcome(
    event_time_ms,
    *,
    features,
    side="LONG",
    status="TP1",
    gross_r=1.0,
    source=None,
):
    entry = 100.0
    stop = 99.0 if side == "LONG" else 101.0
    target = 102.0 if side == "LONG" else 98.0
    row = {
        "exchange": "binance",
        "symbol": "BTC/USDT",
        "timeframe": "1h",
        "event_time_ms": event_time_ms,
        "outcome_time_ms": event_time_ms + 3_600_000,
        "fill_time_ms": event_time_ms,
        "side": side,
        "entry_price": entry,
        "actual_entry_price": entry,
        "stop_loss": stop,
        "take_profit_1": target,
        "plan_status": status,
        "plan_r_multiple": gross_r,
        "feature_json": json.dumps(features),
    }
    if source is not None:
        row["sample_source"] = source
    return row


class RegimeClassifierTests(unittest.TestCase):
    def test_axes_are_point_in_time_and_outcome_fields_are_ignored(self):
        features = {
            "trend_score": 72.0,
            "adx_1h": 31.0,
            "bb_bandwidth_pctile_1h": 82.0,
        }
        first = classify_regime(features, side="LONG")
        contaminated = classify_regime(
            {
                **features,
                "future_return_pct": -99.0,
                "plan_status": "SL",
                "net_r": -10.0,
                "outcome_time_ms": 9_999_999_999_999,
            },
            side="LONG",
        )
        self.assertEqual(first, contaminated)
        self.assertEqual(first.trend_regime, "TREND_UP")
        self.assertEqual(first.volatility_regime, "HIGH_VOL")
        self.assertEqual(first.market_regime, "TREND_UP")
        self.assertEqual(first.regime_alignment, "WITH_TREND")
        self.assertEqual(first.regime_quality, "COMPLETE")

    def test_effective_version_changes_with_thresholds(self):
        changed = replace(REGIME_EVALUATION, trend_adx_min=26.0)
        self.assertNotEqual(
            effective_regime_version(REGIME_EVALUATION),
            effective_regime_version(changed),
        )

    def test_out_of_domain_features_fail_closed(self):
        snapshot = classify_regime(
            {
                "trend_score": 170,
                "adx_1h": -1,
                "bb_bandwidth_pctile_1h": 101,
            },
            side="LONG",
        )
        self.assertEqual(snapshot.market_regime, "UNKNOWN")
        self.assertEqual(snapshot.trend_regime, "UNKNOWN")
        self.assertEqual(snapshot.volatility_regime, "UNKNOWN_VOL")
        self.assertEqual(snapshot.regime_quality, "UNKNOWN")

    def test_stored_tag_is_reconstructed_when_classifier_version_is_stale(self):
        frame = pd.DataFrame(
            [
                {
                    **_outcome(
                        1_700_000_000_000,
                        features={
                            "trend_score": 30,
                            "adx_1h": 35,
                            "bb_bandwidth_pctile_1h": 10,
                        },
                        side="SHORT",
                    ),
                    "regime_version": "old-classifier",
                    "market_regime": "TREND_UP",
                    "trend_regime": "TREND_UP",
                    "volatility_regime": "HIGH_VOL",
                    "regime_quality": "COMPLETE",
                }
            ]
        )
        tagged = attach_regime_tags(frame)
        self.assertEqual(tagged.iloc[0]["regime_tag_source"], "feature_reconstruction")
        self.assertEqual(tagged.iloc[0]["market_regime"], "TREND_DOWN")
        self.assertEqual(tagged.iloc[0]["volatility_regime"], "LOW_VOL")


class RegimeReportTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(
            REGIME_EVALUATION,
            min_segment_terminal=2,
            min_segment_filled=1,
            max_outcomes_per_source=10,
            backfill_batch_size=0,
        )
        self.cost = CostModel(0.0, 0.0, 0.0)

    def test_report_keeps_orthogonal_axes_and_sample_gates(self):
        up = {"trend_score": 70, "adx_1h": 30, "bb_bandwidth_pctile_1h": 80}
        down = {"trend_score": 30, "adx_1h": 30, "bb_bandwidth_pctile_1h": 10}
        frame = pd.DataFrame(
            [
                _outcome(1, features=up, gross_r=1.0),
                _outcome(2, features=up, gross_r=1.0),
                _outcome(3, features=down, side="SHORT", gross_r=-1.0, status="SL"),
            ]
        )
        report = regime_breakdown(frame, self.cost, self.config)
        self.assertEqual(report["terminal_outcomes"], 3)
        self.assertEqual(report["classification_coverage"]["complete"], 3)
        self.assertTrue(
            report["by_market_regime"]["TREND_UP"]["sample_gate_passed"]
        )
        self.assertFalse(
            report["by_market_regime"]["TREND_DOWN"]["sample_gate_passed"]
        )
        self.assertEqual(
            report["by_market_regime"]["TREND_DOWN"]["evidence_status"],
            "descriptive_only",
        )
        self.assertIn("HIGH_VOL", report["by_volatility_regime"])
        self.assertIn("LOW_VOL", report["by_volatility_regime"])

    def test_evaluator_never_merges_paper_and_historical_evidence(self):
        up = {"trend_score": 70, "adx_1h": 30, "bb_bandwidth_pctile_1h": 50}
        down = {"trend_score": 30, "adx_1h": 30, "bb_bandwidth_pctile_1h": 50}
        paper = pd.DataFrame(
            [_outcome(index, features=up, gross_r=1.0) for index in (1, 2)]
        )
        historical = pd.DataFrame(
            [
                _outcome(
                    index,
                    features=down,
                    side="SHORT",
                    status="SL",
                    gross_r=-1.0,
                    source="historical_ohlcv_proxy",
                )
                for index in (3, 4)
            ]
        )

        class Store:
            def __init__(self):
                self.metadata = {}

            def load_paper_trade_outcomes(self, **_kwargs):
                return paper.copy()

            def load_plan_outcomes(self, **_kwargs):
                return historical.copy()

            def set_metadata(self, key, value):
                self.metadata[key] = value

        store = Store()
        report = RegimeAwareEvaluator(store, config=self.config).run(
            backfill=False, limit=999
        )
        self.assertEqual(set(report["datasets"]), {"paper_forward", "historical_proxy"})
        self.assertEqual(report["max_outcomes_per_source"], 10)
        self.assertTrue(report["limit_clamped"])
        self.assertGreater(
            report["datasets"]["paper_forward"]["overall"][
                "average_utility_r_per_setup"
            ],
            0.0,
        )
        self.assertLess(
            report["datasets"]["historical_proxy"]["overall"][
                "average_utility_r_per_setup"
            ],
            0.0,
        )
        self.assertNotIn("overall", report)
        persisted = json.loads(next(iter(store.metadata.values())))
        self.assertEqual(persisted["source_isolation"], report["source_isolation"])

    def test_low_level_report_rejects_mixed_provenance(self):
        features = {
            "trend_score": 70,
            "adx_1h": 30,
            "bb_bandwidth_pctile_1h": 50,
        }
        frame = pd.DataFrame(
            [
                _outcome(1, features=features, source="live_scanner"),
                _outcome(
                    2,
                    features=features,
                    source="historical_ohlcv_proxy",
                ),
            ]
        )
        report = regime_breakdown(frame, self.cost, self.config)
        self.assertEqual(report["status"], "mixed_provenance_rejected")
        self.assertEqual(report["terminal_outcomes"], 0)
        self.assertEqual(
            report["decision_reason"], "split_sources_before_regime_evaluation"
        )


class RegimeStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")

    def tearDown(self):
        self.tmp.cleanup()

    def _sample(self, index):
        return self.store.upsert_signal_sample(
            exchange="binance",
            symbol=f"COIN{index}/USDT",
            timeframe="1h",
            event_time_ms=1_700_000_000_000 + index * 3_600_000,
            strategy_version="regime-test-v1",
            features={
                "trend_score": 70,
                "adx_1h": 30,
                "bb_bandwidth_pctile_1h": 80,
            },
            total_score=80,
            verdict="TEST",
            current_price=100,
            atr=1,
        )

    def test_new_samples_persist_signal_time_regime(self):
        self.assertEqual(self._sample(1), 1)
        with self.store._connect() as conn:
            row = dict(
                conn.execute(
                    """
                    SELECT regime_version, market_regime, trend_regime,
                           volatility_regime, regime_quality
                    FROM signal_samples
                    """
                ).fetchone()
            )
        self.assertEqual(row["regime_version"], effective_regime_version())
        self.assertEqual(row["market_regime"], "TREND_UP")
        self.assertEqual(row["volatility_regime"], "HIGH_VOL")
        self.assertEqual(row["regime_quality"], "COMPLETE")

    def test_backfill_is_bounded_and_progressive(self):
        for index in range(3):
            self._sample(index)
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE signal_samples
                SET regime_version=NULL, market_regime=NULL, trend_regime=NULL,
                    volatility_regime=NULL, regime_quality=NULL
                """
            )
        first = self.store.backfill_regime_tags(
            config=REGIME_EVALUATION,
            strategy_version="regime-test-v1",
            max_rows=2,
        )
        self.assertEqual(first["selected"], 2)
        self.assertEqual(first["updated"], 2)
        with self.store._connect() as conn:
            tagged = conn.execute(
                "SELECT COUNT(*) AS n FROM signal_samples WHERE regime_version IS NOT NULL"
            ).fetchone()["n"]
        self.assertEqual(tagged, 2)
        second = self.store.backfill_regime_tags(
            config=REGIME_EVALUATION,
            strategy_version="regime-test-v1",
            max_rows=2,
        )
        self.assertEqual(second["selected"], 1)

    def test_schema_recreates_regime_columns_and_indexes_for_old_database(self):
        with self.store._connect() as conn:
            conn.execute("DROP INDEX idx_samples_regime_backfill")
            conn.execute("DROP INDEX idx_paper_regime_backfill")
            for table in ("signal_samples", "paper_trades"):
                for column in (
                    "regime_version",
                    "market_regime",
                    "trend_regime",
                    "volatility_regime",
                    "regime_quality",
                ):
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        self.store.initialize()
        with self.store._connect() as conn:
            sample_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(signal_samples)")
            }
            paper_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(paper_trades)")
            }
            indexes = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
        expected = {
            "regime_version",
            "market_regime",
            "trend_regime",
            "volatility_regime",
            "regime_quality",
        }
        self.assertTrue(expected.issubset(sample_columns))
        self.assertTrue(expected.issubset(paper_columns))
        self.assertIn("idx_samples_regime_backfill", indexes)
        self.assertIn("idx_paper_regime_backfill", indexes)

    def test_real_historical_loader_is_strategy_source_and_limit_scoped(self):
        for index in range(2):
            self.store.upsert_signal_sample(
                exchange="binance",
                symbol=f"REAL{index}/USDT",
                timeframe="1h",
                event_time_ms=1_700_000_000_000 + index * 3_600_000,
                strategy_version="regime-test-v1",
                features={
                    "trend_score": 70,
                    "adx_1h": 30,
                    "bb_bandwidth_pctile_1h": 50,
                },
                total_score=80,
                verdict="TEST",
                current_price=100,
                atr=1,
                trade_plan=SimpleNamespace(
                    side="LONG",
                    entry_low=99,
                    entry_high=101,
                    entry=100,
                    stop_loss=99,
                    take_profit_1=102,
                ),
                actionable=True,
                sample_source="historical_ohlcv_proxy",
                research_only=True,
            )
        with self.store._connect() as conn:
            rows = conn.execute(
                "SELECT sample_id, event_time_ms FROM signal_samples ORDER BY event_time_ms"
            ).fetchall()
            for row in rows:
                # Confirm on the first candle's close, then observe TP on the next candle.
                confirmed = row["event_time_ms"] + 3_600_000
                conn.execute(
                    """
                    INSERT INTO plan_evaluations(
                        sample_id, policy_version, plan_status,
                        plan_r_multiple, confirmation_time_ms, fill_time_ms, actual_entry_price,
                        outcome_time_ms, evaluated_at_ms
                    ) VALUES (?, ?, 'TP1', 1.0, ?, ?, 100.0, ?, ?)
                    """,
                    (
                        row["sample_id"],
                        TRADE_LIFECYCLE.policy_version,
                        confirmed,
                        confirmed,
                        confirmed,
                        confirmed + 3_600_000,
                    ),
                )
        evaluator = RegimeAwareEvaluator(
            self.store,
            learning_config=replace(
                LEARNING, strategy_version="regime-test-v1"
            ),
            config=replace(
                REGIME_EVALUATION,
                max_outcomes_per_source=100,
                backfill_batch_size=0,
            ),
        )
        report = evaluator.run(source="historical", limit=1, backfill=False)
        dataset = report["datasets"]["historical_proxy"]
        self.assertEqual(dataset["terminal_outcomes"], 1)
        self.assertEqual(
            dataset["provenance_values"], ["historical_ohlcv_proxy"]
        )
        self.assertEqual(dataset["classification_coverage"]["stored_snapshot"], 1)


class RegimeCliTests(unittest.TestCase):
    def test_cli_contract(self):
        args = build_parser().parse_args(
            ["regime-evaluation", "--source", "paper", "--limit", "123", "--no-backfill"]
        )
        self.assertEqual(args.command, "regime-evaluation")
        self.assertEqual(args.source, "paper")
        self.assertEqual(args.limit, 123)
        self.assertTrue(args.no_backfill)


if __name__ == "__main__":
    unittest.main()
