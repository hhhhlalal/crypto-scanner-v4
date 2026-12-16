import threading
import json
import sys
import tempfile
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

try:
    import loguru  # noqa: F401
except ImportError:
    class _Logger:
        def bind(self, **_kwargs):
            return self

        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    sys.modules["loguru"] = types.SimpleNamespace(logger=_Logger())

from config import LEARNING
from learning.backtest import CostModel
from learning.economic_learning import (
    ECONOMIC_FEATURE_ORDER,
    EconomicSetupPredictor,
    EconomicSetupTrainer,
    build_economic_learning_frame,
)
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from market.liquidity import analyze_order_book


class _ConstantModel:
    def __init__(self, value):
        self.value = float(value)

    def predict(self, matrix, **kwargs):
        return np.full(len(matrix), self.value, dtype=float)


class EconomicLearningTests(unittest.TestCase):
    start_ms = 1_700_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.tracker_config = types.SimpleNamespace(
            enabled=True,
            timeframe="1h",
            horizon_bars=8,
            max_active_per_symbol=1,
            fill_execution_audit_enabled=True,
            fill_execution_audit_max_symbols=30,
            fill_execution_audit_max_age_seconds=21_600,
            fill_execution_audit_max_attempts=3,
        )
        self.policy = types.SimpleNamespace(
            policy_version="economic-policy-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=3,
            confirmation_max_bars=1,
            partial_tp_r=0.0,
            partial_tp_fraction=0.0,
            break_even_trigger_r=0.0,
            time_stop_bars=6,
            time_stop_min_mfe_r=0.0,
        )
        self.account = types.SimpleNamespace(
            enabled=True,
            account_id="economic-test-usdt",
            initial_balance_usdt=100.0,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=1.0,
            max_total_open_risk_pct=4.0,
            max_same_side_open_risk_pct=3.0,
            fallback_max_leverage=20.0,
            hard_max_leverage=125.0,
            max_depth_participation_pct=1.0,
            include_existing_closed_trades=False,
            correlation_limit_enabled=False,
            circuit_breakers_enabled=False,
        )
        self.tracker = PaperTradeTracker(
            self.store,
            self.tracker_config,
            self.policy,
            LEARNING,
            self.account,
        )

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _score(symbol, side, *, shadow=True):
        stop, target = ((98.0, 104.0) if side == "LONG" else (102.0, 96.0))
        liquidity = analyze_order_book(
            symbol,
            {
                "timestamp": 1_700_000_000_500,
                "bids": [[99.9, 20.0], [99.5, 40.0]],
                "asks": [[100.1, 18.0], [100.5, 30.0]],
            },
            depth_range_pct=0.02,
        )
        liquidity.persistence = {
            "bid": {"confirmed": True, "matching_observations": 3},
            "ask": {"confirmed": False, "matching_observations": 1},
        }
        return types.SimpleNamespace(
            symbol=symbol,
            trade_plan=types.SimpleNamespace(
                side=side,
                entry_low=99.0,
                entry_high=101.0,
                entry=100.0,
                stop_loss=stop,
                take_profit_1=target,
                take_profit_2=None,
                current_price=101.0,
                atr=2.0,
                funding_cost_pct=0.01,
                funding_adjusted_rr1=1.9,
            ),
            ml_features={name: 0.2 for name in ECONOMIC_FEATURE_ORDER},
            setup_score=78.0,
            setup_grade="A",
            total_score=80.0 if side == "LONG" else 20.0,
            verdict="STRONG_BULLISH" if side == "LONG" else "STRONG_BEARISH",
            actionable=True,
            funding_rate=0.0001,
            funding_rate_mean=0.00008,
            funding_interval_hours=8.0,
            next_funding_time_ms=None,
            mark_index_basis_pct=0.01,
            max_leverage=20.0,
            liquidity=liquidity,
            economic_target_version="two-stage-fill-net-r-v1" if shadow else None,
            economic_model_run_id="shadow-run" if shadow else None,
            economic_fill_probability=0.7 if shadow else None,
            economic_profit_probability=0.6 if shadow else None,
            economic_expected_net_r=0.12 if shadow else None,
            economic_prediction_mode="shadow" if shadow else None,
        )

    def _register(self, score, offset_hours=0):
        signal_ms = self.start_ms + offset_hours * 3_600_000
        return self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={
                score.symbol: types.SimpleNamespace(
                    as_of_ms=signal_ms,
                    last_close=101.0,
                    atr_primary=2.0,
                )
            },
            strategy_version="economic-strategy-v1",
            timeframe="1h",
            universe={
                score.symbol: types.SimpleNamespace(
                    max_leverage=20.0,
                    execution_rules={
                        "quantity_step": 0.001,
                        "min_quantity": 0.001,
                        "min_notional": 0.01,
                        "contract_size": 1.0,
                        "source": "test",
                    },
                )
            },
        )

    def test_dataset_uses_no_fill_for_fill_head_but_not_profit_head(self):
        long_score = self._score("BTC/USDT", "LONG")
        short_score = self._score("ETH/USDT", "SHORT")
        long_id = self._register(long_score)["new_setups"][0]["paper_trade_id"]
        short_id = self._register(short_score, offset_hours=1)["new_setups"][0][
            "paper_trade_id"
        ]
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='TP1', fill_time_ms=?,
                    actual_entry_price=100, exit_time_ms=?, gross_r=1.5
                WHERE paper_trade_id=?
                """,
                (self.start_ms + 3_600_000, self.start_ms + 7_200_000, long_id),
            )
            conn.execute(
                """
                UPDATE paper_trades SET status='NO_FILL_EXPIRED', exit_time_ms=?,
                    gross_r=0
                WHERE paper_trade_id=?
                """,
                (self.start_ms + 4 * 3_600_000, short_id),
            )
        frame = build_economic_learning_frame(
            self.store,
            CostModel(0, 0, 0),
            strategy_version="economic-strategy-v1",
            policy_version="economic-policy-v1",
        ).sort_values("symbol")
        self.assertEqual(len(frame), 2)
        filled = frame.loc[frame["symbol"] == "BTC/USDT"].iloc[0]
        no_fill = frame.loc[frame["symbol"] == "ETH/USDT"].iloc[0]
        self.assertEqual(filled["fill_label"], 1)
        self.assertEqual(filled["profit_label"], 1.0)
        self.assertEqual(filled["profit_weight"], 1.0)
        self.assertEqual(no_fill["fill_label"], 0)
        self.assertTrue(pd.isna(no_fill["profit_label"]))
        self.assertEqual(no_fill["realized_utility_r"], 0.0)
        self.assertEqual(filled["book_snapshot_available"], 1.0)
        self.assertNotIn("mfe_r", ECONOMIC_FEATURE_ORDER)
        self.assertNotIn("plan_status", ECONOMIC_FEATURE_ORDER)
        self.assertNotIn("fill_time_ms", ECONOMIC_FEATURE_ORDER)

    def test_settlement_and_fill_book_do_not_replace_decision_inputs(self):
        score = self._score("BTC/USDT", "LONG")
        self._register(score)
        for realized in (0.0, 0.01, None):
            with self.store._connect() as conn:
                conn.execute("""UPDATE paper_trades SET status='SL', fill_time_ms=?, exit_time_ms=?,
                    actual_entry_price=100, gross_r=-1, funding_cost_pct=?,
                    spread_bps_at_signal=999, ask_depth_notional_at_signal=1,
                    bid_depth_notional_at_signal=1""",
                    (self.start_ms + 1, self.start_ms + 3_600_000, realized))
            row = build_economic_learning_frame(
                self.store, CostModel(0, 0, 0), strategy_version="economic-strategy-v1",
                policy_version="economic-policy-v1").iloc[0]
            self.assertEqual(row.funding_cost_pct, 0.01)
            self.assertAlmostEqual(row.spread_bps_signal, score.liquidity.spread_bps)
            self.assertAlmostEqual(row.log_bid_depth_signal, np.log1p(score.liquidity.bid_notional))

    def test_mixed_outcome_sources_do_not_emit_concat_future_warning(self):
        historical = pd.DataFrame(
            {
                "event_time_ms": [self.start_ms],
                "outcome_time_ms": [self.start_ms + 3_600_000],
                "plan_status": ["NO_FILL_EXPIRED"],
                "outcome_source": ["historical_replay"],
                "all_na_historical": [None],
            }
        )
        paper = pd.DataFrame(
            {
                "event_time_ms": [self.start_ms + 7_200_000],
                "outcome_time_ms": [self.start_ms + 10_800_000],
                "plan_status": ["TP1"],
                "outcome_source": ["paper_tracker"],
                "paper_value": [1.0],
            }
        )
        with mock.patch.object(
            self.store, "load_plan_outcomes", return_value=historical
        ), mock.patch.object(
            self.store, "load_paper_trade_outcomes", return_value=paper
        ), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", FutureWarning)
            from learning.economic_learning import _combine_terminal_outcomes

            combined = _combine_terminal_outcomes(
                self.store,
                strategy_version="economic-strategy-v1",
                policy_version="economic-policy-v1",
            )
        self.assertEqual(len(combined), 2)
        self.assertNotIn("all_na_historical", combined.columns)
        self.assertFalse(any(issubclass(item.category, FutureWarning) for item in caught))

    def test_shadow_predictor_never_changes_decision_fields(self):
        predictor = EconomicSetupPredictor.__new__(EconomicSetupPredictor)
        predictor._bundle_lock = threading.RLock()
        predictor.config = types.SimpleNamespace(target_version="two-stage-fill-net-r-v1")
        predictor.feature_order = list(ECONOMIC_FEATURE_ORDER)
        predictor.fill_model = _ConstantModel(0.70)
        predictor.profit_model = _ConstantModel(0.65)
        predictor.metadata = {
            "run_id": "shadow-test",
            "target_version": "two-stage-fill-net-r-v1",
            "calibration": {
                "fill": {"coef": 1.0, "intercept": 0.0},
                "profit": {"coef": 1.0, "intercept": 0.0},
            },
            "training_economics": {"average_win_r": 1.2, "average_loss_r": -0.8},
        }
        score = self._score("SOL/USDT", "LONG", shadow=False)
        predictor.annotate(score)
        self.assertTrue(score.actionable)
        self.assertEqual(score.setup_grade, "A")
        self.assertAlmostEqual(score.economic_fill_probability, 0.70)
        self.assertAlmostEqual(score.economic_profit_probability, 0.65)
        self.assertEqual(score.economic_prediction_mode, "shadow")

    def test_split_purges_labels_that_finish_after_next_window_starts(self):
        times = np.arange(300, dtype=np.int64) * 3_600_000
        frame = pd.DataFrame(
            {
                "event_time_ms": times,
                "outcome_time_ms": times + 8 * 3_600_000,
            }
        )
        train, calibration, test = EconomicSetupTrainer.chronological_split(frame)
        self.assertLess(train["outcome_time_ms"].max(), calibration["event_time_ms"].min())
        self.assertLess(
            calibration["outcome_time_ms"].max(), test["event_time_ms"].min()
        )

    def test_fill_execution_audit_is_persisted_without_rewriting_portfolio(self):
        score = self._score("BTC/USDT", "LONG")
        trade_id = self._register(score)["new_setups"][0]["paper_trade_id"]
        fill_ms = self.start_ms + 3_600_000
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    confirmation_time_ms=?, actual_entry_price=100,
                    last_mark_price=100, last_evaluated_ms=?
                WHERE paper_trade_id=?
                """,
                (fill_ms, fill_ms, fill_ms, trade_id),
            )
        self.tracker.portfolio.sync()
        with self.store._connect() as conn:
            before = dict(
                conn.execute(
                    """
                    SELECT allocation_status, execution_json, net_pnl_usdt
                    FROM paper_portfolio_positions WHERE paper_trade_id=?
                    """,
                    (trade_id,),
                ).fetchone()
            )

        pending = self.tracker.pending_fill_execution_audits(
            now_ms=fill_ms + 1_000
        )
        self.assertEqual(len(pending), 1)
        liquidity = analyze_order_book(
            "BTC/USDT",
            {
                "timestamp": fill_ms + 1_500,
                "bids": [[99.99, 200.0], [99.9, 300.0]],
                "asks": [[100.01, 200.0], [100.1, 300.0]],
            },
            depth_range_pct=0.02,
        )
        result = self.tracker.record_fill_execution_audits(
            pending, {"BTC/USDT": liquidity}
        )
        self.assertEqual(result["audited"], 1)
        self.assertTrue(result["audit_only"])
        with self.store._connect() as conn:
            trade = dict(
                conn.execute(
                    "SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
                ).fetchone()
            )
            after = dict(
                conn.execute(
                    """
                    SELECT allocation_status, execution_json, net_pnl_usdt
                    FROM paper_portfolio_positions WHERE paper_trade_id=?
                    """,
                    (trade_id,),
                ).fetchone()
            )
            events = conn.execute(
                """
                SELECT event_type FROM paper_trade_events
                WHERE paper_trade_id=? AND event_type='FILL_EXECUTION_AUDITED'
                """,
                (trade_id,),
            ).fetchall()
        self.assertEqual(trade["fill_audit_status"], "POST_CONFIRMATION_OBSERVED")
        self.assertEqual(trade["fill_audit_latency_ms"], 1_500)
        self.assertEqual(before, after)
        self.assertEqual(len(events), 1)
        self.assertEqual(self.tracker.pending_fill_execution_audits(now_ms=fill_ms + 2_000), [])

    def test_schema_migration_contains_shadow_and_fill_audit_columns(self):
        with self.store._connect() as conn:
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(paper_trades)")
            }
        self.assertTrue(
            {
                "economic_fill_probability",
                "economic_profit_probability",
                "economic_expected_net_r",
                "fill_audit_status",
                "fill_audit_execution_json",
            }.issubset(columns)
        )

    def test_mismatched_economic_heads_fail_closed(self):
        fill_path = Path(self.tmp.name) / "fill.txt"
        profit_path = Path(self.tmp.name) / "profit.txt"
        fill_path.write_text("fill", encoding="utf-8")
        profit_path.write_text("profit", encoding="utf-8")
        common = {
            "model_role": "economic_setup_shadow_two_stage",
            "target_version": "two-stage-fill-net-r-v1",
            "feature_schema_hash": "schema",
            "feature_order": ["x"],
            "strategy_version": "strategy",
            "plan_policy_version": "policy",
            "calibration": {},
            "training_economics": {},
        }
        Path(f"{fill_path}.meta.json").write_text(
            json.dumps({**common, "run_id": "run-a"}), encoding="utf-8"
        )
        Path(f"{profit_path}.meta.json").write_text(
            json.dumps({**common, "run_id": "run-b"}), encoding="utf-8"
        )
        self.assertEqual(
            EconomicSetupPredictor.load_pair_metadata(
                str(fill_path), str(profit_path)
            ),
            {},
        )


if __name__ == "__main__":
    unittest.main()
