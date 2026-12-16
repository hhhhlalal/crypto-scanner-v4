import tempfile
import types
import unittest
import json
import sqlite3
from dataclasses import replace
import sys
import asyncio

import numpy as np
import pandas as pd


try:
    import dotenv  # noqa: F401
except ImportError:
    sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda: None)

try:
    import loguru  # noqa: F401
except ImportError:
    class _Logger:
        def bind(self, **_kwargs):
            return self

        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    sys.modules["loguru"] = types.SimpleNamespace(logger=_Logger())

try:
    import pandas_ta_classic  # noqa: F401
except ImportError:
    sys.modules["pandas_ta_classic"] = types.ModuleType("pandas_ta_classic")

try:
    import aiohttp  # noqa: F401
except ImportError:
    sys.modules["aiohttp"] = types.SimpleNamespace(
        ClientSession=object,
        ClientTimeout=lambda **_kwargs: None,
    )

try:
    import ccxt.async_support  # noqa: F401
except ImportError:
    ccxt_module = types.ModuleType("ccxt")
    ccxt_async_module = types.ModuleType("ccxt.async_support")
    ccxt_module.async_support = ccxt_async_module
    sys.modules["ccxt"] = ccxt_module
    sys.modules["ccxt.async_support"] = ccxt_async_module

try:
    import xgboost  # noqa: F401
except ImportError:
    sys.modules["xgboost"] = types.ModuleType("xgboost")

from tests._gate_fixtures import gate_metrics
from learning.backtest import CostModel, EventDrivenBacktester, evaluate_probability_signals
from learning.storage.data_quality import sanitize_closed_ohlcv, timeframe_to_milliseconds
from learning.execution.simulator import simulate_order_size
from learning.evaluation.outcome_analyzer import analyze_plan_outcomes
from learning.training.meta_label import META_FEATURE_ORDER, build_meta_label_frame
from learning.tracking.dashboard import format_paper_account_lines, format_paper_board_lines
from learning.paper_portfolio import PaperPortfolio
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.trainer import AdaptiveTrainer
from learning_cli import _fully_covered_symbols, _select_collection_symbols, _timeframe_csv
from config import LEARNING, TRADE_LIFECYCLE
import market.technical as ta_engine
from data_collector import DataCollector
from market.liquidity import analyze_order_book


def _frame(start_ms, rows):
    index = pd.to_datetime(
        [start_ms + i * 3_600_000 for i in range(len(rows))], unit="ms", utc=True
    )
    return pd.DataFrame(rows, index=index, columns=["open", "high", "low", "close", "volume"])


class DataQualityTests(unittest.TestCase):
    def test_open_candle_is_removed(self):
        now_ms = 10 * 3_600_000
        frame = _frame(
            7 * 3_600_000,
            [
                [100, 102, 99, 101, 10],
                [101, 103, 100, 102, 11],
                [102, 104, 101, 103, 12],
                [103, 105, 102, 104, 13],
            ],
        )
        clean, report = sanitize_closed_ohlcv(
            frame, "1h", now_ms=now_ms, grace_ms=0, min_rows=1
        )
        self.assertEqual(len(clean), 3)
        self.assertEqual(report.dropped_open_candles, 1)

    def test_stale_closed_frame_is_flagged(self):
        frame = _frame(0, [[100, 101, 99, 100, 10] for _ in range(3)])
        clean, report = sanitize_closed_ohlcv(
            frame, "1h", now_ms=10 * 3_600_000, grace_ms=0, min_rows=1
        )
        self.assertIsNone(clean)
        self.assertTrue(report.stale)
        self.assertFalse(report.valid)

    def test_datetime_resolutions_produce_the_same_closed_candles(self):
        frame = _frame(
            7 * 3_600_000,
            [[100, 101, 99, 100, 10] for _ in range(4)],
        )
        expected = None
        for unit in ("s", "ms", "us", "ns"):
            with self.subTest(unit=unit):
                candidate = frame.copy()
                if hasattr(candidate.index, "as_unit"):
                    candidate.index = candidate.index.as_unit(unit)
                clean, report = sanitize_closed_ohlcv(
                    candidate,
                    "1h",
                    now_ms=10 * 3_600_000,
                    grace_ms=0,
                    min_rows=1,
                )
                self.assertTrue(report.valid)
                values = [int(ts.timestamp() * 1000) for ts in clean.index]
                expected = values if expected is None else expected
                self.assertEqual(values, expected)

    def test_insufficient_rows_never_reports_valid(self):
        frame = _frame(0, [[100, 101, 99, 100, 10] for _ in range(3)])
        clean, report = sanitize_closed_ohlcv(
            frame,
            "1h",
            now_ms=4 * 3_600_000,
            grace_ms=0,
            min_rows=4,
            check_staleness=False,
        )
        self.assertIsNone(clean)
        self.assertTrue(report.insufficient_rows)
        self.assertFalse(report.valid)

    def test_numeric_index_is_rejected_instead_of_becoming_1970(self):
        frame = pd.DataFrame(
            [[100, 101, 99, 100, 10]],
            columns=["open", "high", "low", "close", "volume"],
        )
        clean, report = sanitize_closed_ohlcv(frame, "1h")
        self.assertIsNone(clean)
        self.assertIn("index_must_be_datetime", report.errors)

    def test_invalid_timestamp_is_counted(self):
        frame = _frame(0, [[100, 101, 99, 100, 10] for _ in range(2)])
        frame.index = pd.DatetimeIndex([frame.index[0], pd.NaT])
        clean, report = sanitize_closed_ohlcv(
            frame,
            "1h",
            now_ms=2 * 3_600_000,
            grace_ms=0,
            min_rows=1,
            check_staleness=False,
        )
        self.assertIsNotNone(clean)
        self.assertEqual(report.dropped_invalid_timestamps, 1)

    def test_conflicting_duplicate_candle_is_rejected(self):
        frame = _frame(0, [[100, 101, 99, 100, 10], [100, 102, 99, 101, 12]])
        frame.index = pd.DatetimeIndex([frame.index[0], frame.index[0]])
        clean, report = sanitize_closed_ohlcv(
            frame,
            "1h",
            now_ms=2 * 3_600_000,
            grace_ms=0,
            check_staleness=False,
        )
        self.assertIsNone(clean)
        self.assertEqual(report.duplicate_conflict_groups, 1)

    def test_gap_and_timestamp_misalignment_are_detected(self):
        gap = _frame(0, [[100, 101, 99, 100, 10] for _ in range(3)])
        gap = gap.drop(gap.index[1])
        clean, report = sanitize_closed_ohlcv(
            gap,
            "1h",
            now_ms=4 * 3_600_000,
            grace_ms=0,
            min_rows=1,
            check_staleness=False,
            max_gap_intervals=0,
        )
        self.assertIsNone(clean)
        self.assertEqual(report.missing_intervals, 1)
        self.assertEqual(report.largest_gap_intervals, 1)

        shifted = _frame(5 * 60_000, [[100, 101, 99, 100, 10]])
        clean, report = sanitize_closed_ohlcv(
            shifted,
            "1h",
            now_ms=2 * 3_600_000,
            grace_ms=0,
            check_staleness=False,
        )
        self.assertIsNone(clean)
        self.assertEqual(report.misaligned_timestamps, 1)

    def test_historical_mode_does_not_mark_old_frame_stale(self):
        frame = _frame(0, [[100, 101, 99, 100, 10] for _ in range(3)])
        clean, report = sanitize_closed_ohlcv(
            frame,
            "1h",
            now_ms=100 * 3_600_000,
            grace_ms=0,
            check_staleness=False,
        )
        self.assertIsNotNone(clean)
        self.assertFalse(report.stale)
        self.assertTrue(report.valid)

    def test_zero_timeframe_is_rejected(self):
        with self.assertRaises(ValueError):
            timeframe_to_milliseconds("0m")

    def test_vwap_keeps_utc_index_without_passing_timezone_to_library(self):
        frame = _frame(1_700_000_000_000, [[100, 101, 99, 100, 10] for _ in range(3)])

        def fake_vwap(high, _low, _close, _volume):
            self.assertIsNone(high.index.tz)
            return pd.Series([100.0, 100.2, 100.3], index=high.index)

        from unittest.mock import patch

        with patch.object(ta_engine.ta, "vwap", side_effect=fake_vwap, create=True):
            result = ta_engine._calculate_vwap(frame)
        self.assertIsNotNone(result.index.tz)
        self.assertEqual(list(result), [100.0, 100.2, 100.3])


class LiquidityPersistenceTests(unittest.TestCase):
    def test_wall_requires_multiple_independent_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LearningStore(f"{directory}/learning.db")
            last = None
            for index, timestamp in enumerate((1_000_000, 1_060_000, 1_120_000), 1):
                liquidity = analyze_order_book(
                    "TEST/USDT",
                    {
                        "timestamp": timestamp,
                        "bids": [[99.2, 100], [98.5, 5]],
                        "asks": [[100.2, 10], [104.0, 80]],
                    },
                    depth_range_pct=0.08,
                )
                last = store.record_liquidity_snapshot(
                    "binance",
                    liquidity,
                    min_observations=3,
                    tolerance_bps=35,
                    max_age_seconds=600,
                )
                self.assertEqual(last["bid"]["confirmed"], index >= 3)
                self.assertEqual(last["ask"]["confirmed"], index >= 3)
            self.assertEqual(last["window_snapshots"], 3)


class FundingCollectorParsingTests(unittest.TestCase):
    def test_parses_rate_interval_basis_and_recent_history(self):
        collector = DataCollector.__new__(DataCollector)
        context = collector._funding_context(
            {
                "lastFundingRate": "-0.01125000",
                "markPrice": "0.00520",
                "indexPrice": "0.00525",
                "nextFundingTime": 1_700_000_000_000,
            },
            {
                "fundingIntervalHours": 8,
                "adjustedFundingRateCap": "0.015",
                "adjustedFundingRateFloor": "-0.015",
            },
            [
                {"funding_time_ms": 1, "funding_rate": -0.005},
                {"funding_time_ms": 2, "funding_rate": -0.010},
            ],
        )
        self.assertAlmostEqual(context["funding_rate"], -0.01125)
        self.assertEqual(context["funding_interval_hours"], 8.0)
        self.assertAlmostEqual(context["funding_rate_mean"], -0.0075)
        self.assertAlmostEqual(context["mark_index_basis_pct"], -0.95238095)
        self.assertAlmostEqual(context["funding_floor_rate"], -0.015)

    def test_intrabar_fetch_returns_only_current_candle_for_open_watchlist(self):
        now_ms = 1_700_000_300_000
        current_open_ms = 1_700_000_000_000

        class FakeLimiter:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

        class FakeExchange:
            async def fetch_ohlcv(self, symbol, timeframe, limit):
                self.request = (symbol, timeframe, limit)
                return [
                    [current_open_ms - 900_000, 99, 101, 98, 100, 1_000],
                    [current_open_ms, 100, 104, 99, 103, 2_000],
                ]

        collector = DataCollector.__new__(DataCollector)
        collector.exchange = FakeExchange()
        collector._limiter = FakeLimiter()
        result = asyncio.run(
            collector.fetch_intrabar_candles(
                [{"symbol": "BTC/USDT", "timeframe": "15m"}],
                as_of_ms=now_ms,
            )
        )
        candle = result[("BTC/USDT", "15m")]
        self.assertFalse(candle["closed"])
        self.assertEqual(candle["open_time_ms"], current_open_ms)
        self.assertEqual(candle["purpose"], "provisional_tp_sl_alert_only")
        self.assertEqual(collector.exchange.request, ("BTC/USDT", "15m", 2))


class LearningCliSelectionTests(unittest.TestCase):
    def test_powershell_decimal_suffix_is_recovered_as_daily_timeframe(self):
        self.assertEqual(_timeframe_csv("15m,1h,4h,1"), ["15m", "1h", "4h", "1d"])

    def test_dynamic_selection_skips_covered_excluded_and_duplicate_bases(self):
        selected = _select_collection_symbols(
            ["ETH/USDT"],
            ["BTC/USDT:USDT", "ETH/USDT:USDT", "BNB/USDT:USDT", "SOL/USDT:USDT", "XRP/USDT:USDT"],
            top_liquid=2,
            excluded={"SOL/USDT"},
            already_covered={"BTC/USDT"},
        )
        self.assertEqual(selected, ["ETH/USDT", "BNB/USDT:USDT", "XRP/USDT:USDT"])

    def test_new_only_tolerates_a_short_live_tail_gap(self):
        since_ms = 1_700_000_000_000
        until_ms = since_ms + 100 * 86_400_000

        class FakeStore:
            def list_series(self, _exchange):
                return [
                    {
                        "symbol": "BTC/USDT:USDT",
                        "timeframe": timeframe,
                        "first_ms": since_ms,
                        "last_ms": until_ms - 12 * 3_600_000,
                    }
                    for timeframe in ("15m", "1h", "4h", "1d")
                ]

        covered = _fully_covered_symbols(
            FakeStore(), "binance", ["15m", "1h", "4h", "1d"], since_ms, until_ms
        )
        self.assertEqual(covered, {"BTC/USDT"})

    def test_exchange_ranking_keeps_perpetual_and_filters_non_trainable_bases(self):
        class FakeExchange:
            markets = {
                "BTC/USDT:USDT": {"base": "BTC", "quote": "USDT", "active": True, "swap": True},
                "BTC/USDT-QUARTER": {"base": "BTC", "quote": "USDT", "active": True, "future": True},
                "ETH/USDT:USDT": {"base": "ETH", "quote": "USDT", "active": True, "swap": True},
                "JUP/USDT:USDT": {"base": "JUP", "quote": "USDT", "active": True, "swap": True},
                "USDC/USDT:USDT": {"base": "USDC", "quote": "USDT", "active": True, "swap": True},
                "DOGEUP/USDT": {"base": "DOGEUP", "quote": "USDT", "active": True, "spot": True},
                "XRP/USDT": {"base": "XRP", "quote": "USDT", "active": True, "spot": True},
            }

            async def load_markets(self):
                return self.markets

            async def fetch_tickers(self):
                return {
                    "BTC/USDT:USDT": {"quoteVolume": 100},
                    "BTC/USDT-QUARTER": {"quoteVolume": 500},
                    "ETH/USDT:USDT": {"quoteVolume": 90},
                    "JUP/USDT:USDT": {"quoteVolume": 95},
                    "USDC/USDT:USDT": {"quoteVolume": 1000},
                    "DOGEUP/USDT": {"quoteVolume": 900},
                    "XRP/USDT": {"quoteVolume": 800},
                }

        collector = DataCollector.__new__(DataCollector)
        collector.exchange = FakeExchange()
        symbols = asyncio.run(collector.get_top_n_usdt_pairs(n=10, min_quote_volume=1))
        self.assertEqual(symbols, ["BTC/USDT:USDT", "JUP/USDT:USDT", "ETH/USDT:USDT"])


class StoreOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.start_ms = 1_700_000_000_000

    def tearDown(self):
        self.tmp.cleanup()

    def test_connection_context_closes_sqlite_handle(self):
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT 1").fetchone()[0], 1)

        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def _write_sample(self, future_rows):
        # event_time_ms là lúc signal vừa đóng; nến outcome đầu tiên mở đúng
        # tại mốc đó.
        future = _frame(self.start_ms, future_rows)
        self.store.append_bars("binance", "TEST/USDT:USDT", "1h", future)
        plan = types.SimpleNamespace(
            side="LONG",
            entry_low=99.8,
            entry_high=100.2,
            entry=100.0,
            stop_loss=99.0,
            take_profit_1=101.0,
        )
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol="TEST/USDT:USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="test",
            features={"trend_score": 70.0, "volume_score": 80.0},
            total_score=75.0,
            verdict="STRONG_BULLISH",
            current_price=100.0,
            atr=1.0,
            trade_plan=plan,
            setup_score=80.0,
            actionable=True,
        )

    def test_resolves_label_and_retest_tp(self):
        rows = [
            [99.9, 100.2, 99.5, 100.1, 10],  # touch + bullish close xác nhận
            [100.1, 101.3, 100.0, 101.1, 10],  # TP chỉ xét từ nến kế tiếp
        ] + [[101, 101.3, 100.5, 101.1, 10] for _ in range(10)]
        self._write_sample(rows)
        result = self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        self.assertEqual(result["resolved"], 1)
        training = self.store.load_training_frame(["trend_score", "volume_score"])
        self.assertEqual(int(training.iloc[0]["label"]), 1)
        # Barrier nằm trong nến thứ hai: từ lúc signal đóng tới lúc nến đó
        # đóng là hai giờ, dù plan chỉ giữ một nến sau confirmation.
        self.assertEqual(float(training.iloc[0]["holding_hours"]), 2.0)
        plans = self.store.load_plan_outcomes()
        self.assertEqual(plans.iloc[0]["plan_status"], "TP1")
        self.assertEqual(int(plans.iloc[0]["outcome_time_ms"]), self.start_ms + 3_600_000)

    def test_same_bar_is_ambiguous_and_plan_uses_stop(self):
        rows = [
            [99.9, 100.2, 99.5, 100.1, 10],
            [100.1, 102.0, 98.0, 100.0, 10],
        ] + [[100, 100.5, 99.5, 100.0, 10] for _ in range(10)]
        self._write_sample(rows)
        result = self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        self.assertEqual(result["ambiguous"], 1)
        self.assertTrue(self.store.load_training_frame(["trend_score"]).empty)
        plans = self.store.load_plan_outcomes()
        self.assertEqual(plans.iloc[0]["plan_status"], "SL_CONSERVATIVE")

    def test_horizon_close_creates_lower_weight_label(self):
        rows = [[100, 100.4, 99.7, 100.1 + i * 0.01, 10] for i in range(12)]
        future = _frame(self.start_ms, rows)
        self.store.append_bars("binance", "TEST/USDT:USDT", "1h", future)
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol="TEST/USDT:USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="test",
            features={"trend_score": 55.0},
            total_score=55.0,
            verdict="NEUTRAL",
            current_price=100.0,
            atr=10.0,
        )
        result = self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        self.assertEqual(result["resolved"], 1)
        training = self.store.load_training_frame(["trend_score"])
        self.assertEqual(float(training.iloc[0]["sample_weight"]), 0.5)

    def test_bar_and_sample_inserts_are_idempotent(self):
        rows = [[100, 101, 99, 100.5, 10] for _ in range(12)]
        future = _frame(self.start_ms, rows)
        first = self.store.append_bars("binance", "TEST/USDT:USDT", "1h", future)
        second = self.store.append_bars("binance", "TEST/USDT:USDT", "1h", future)
        self.assertEqual(first, 12)
        self.assertEqual(second, 0)

    def test_missing_future_bar_invalidates_sample(self):
        rows = [[100, 100.5, 99.5, 100.1, 10] for _ in range(13)]
        future = _frame(self.start_ms, rows).drop(
            pd.to_datetime(self.start_ms + 4 * 3_600_000, unit="ms", utc=True)
        )
        self.store.append_bars("binance", "TEST/USDT:USDT", "1h", future)
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol="TEST/USDT:USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="test",
            features={"trend_score": 55.0},
            total_score=55.0,
            verdict="NEUTRAL",
            current_price=100.0,
            atr=10.0,
        )
        result = self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        self.assertEqual(result["invalid_gap"], 1)
        self.assertTrue(self.store.load_training_frame(["trend_score"]).empty)

    def test_strategy_versions_are_not_mixed(self):
        rows = [[100, 101.2, 99.8, 101.0, 10] for _ in range(12)]
        self.store.append_bars(
            "binance", "TEST/USDT:USDT", "1h", _frame(self.start_ms, rows)
        )
        for version in ("old", "current"):
            self.store.upsert_signal_sample(
                exchange="binance",
                symbol="TEST/USDT:USDT",
                timeframe="1h",
                event_time_ms=self.start_ms,
                strategy_version=version,
                features={"trend_score": 60.0},
                total_score=60.0,
                verdict="NEUTRAL",
                current_price=100.0,
                atr=1.0,
            )
        self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        current = self.store.load_training_frame(
            ["trend_score"], strategy_version="current"
        )
        self.assertEqual(len(current), 1)
        self.assertEqual(self.store.label_stats("current")["labeled"], 1)

    def test_one_hour_funding_gap_is_not_treated_as_zero_cost(self):
        self.store.append_funding_rates(
            "binance",
            "TEST/USDT",
            [{
                "funding_time_ms": self.start_ms + 3 * 3_600_000,
                "funding_rate": -0.01,
            }],
        )
        records = [{
            "exchange": "binance",
            "symbol": "TEST/USDT:USDT",
            "event_time_ms": self.start_ms,
            "outcome_time_ms": self.start_ms + 4 * 3_600_000,
            "funding_interval_hours": 1.0,
        }]

        self.store._attach_realized_funding(
            records, "event_time_ms", "outcome_time_ms"
        )

        self.assertIsNone(records[0]["realized_funding_rate_sum_long"])

    def test_replay_policy_is_separate_and_idempotent(self):
        rows = [
            [99.9, 100.2, 99.5, 100.1, 10],
            [100.1, 101.3, 100.0, 101.1, 10],
        ] + [[101, 101.3, 100.5, 101.1, 10] for _ in range(10)]
        self._write_sample(rows)
        self.store.resolve_pending(horizon_bars=12, barrier_atr=1.0)
        # resolve_pending đã cache policy live. Dùng một version research mới
        # để kiểm tra đúng hai nhánh: lần đầu compute, lần sau cache.
        replay_policy = replace(
            TRADE_LIFECYCLE,
            policy_version="test-replay-policy-v2",
        )
        first = self.store.replay_plan_policy(12, policy=replay_policy)
        second = self.store.replay_plan_policy(12, policy=replay_policy)
        self.assertEqual(first["evaluated"], 1)
        self.assertEqual(second["evaluated"], 1)
        self.assertEqual(first["computed"], 1)
        self.assertEqual(second["computed"], 0)
        self.assertEqual(second["cached"], 1)
        with self.store._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM plan_evaluations"
            ).fetchone()["n"]
        self.assertEqual(count, 2)
        self.assertEqual(
            len(
                self.store.load_plan_outcomes(
                    plan_policy_version=replay_policy.policy_version
                )
            ),
            1,
        )


class TradeLifecycleTests(unittest.TestCase):
    interval_ms = 3_600_000
    start_ms = 1_700_000_000_000

    @staticmethod
    def _row(target=102.3):
        return {
            "side": "LONG",
            "entry_low": 99.8,
            "entry_high": 100.2,
            "entry_price": 100.0,
            "stop_loss": 99.0,
            "take_profit_1": target,
        }

    def _future(self, rows):
        return [
            {
                "event_time_ms": self.start_ms + i * self.interval_ms,
                "open": values[0],
                "high": values[1],
                "low": values[2],
                "close": values[3],
                "volume": values[4],
            }
            for i, values in enumerate(rows)
        ]

    @staticmethod
    def _policy(**updates):
        values = {
            "require_retest_confirmation": True,
            "entry_expiry_bars": 3,
            "confirmation_max_bars": 1,
            "partial_tp_r": 0.8,
            "partial_tp_fraction": 0.5,
            "break_even_trigger_r": 1.0,
            "time_stop_bars": 12,
            "time_stop_min_mfe_r": 0.3,
        }
        values.update(updates)
        return types.SimpleNamespace(**values)

    def test_touch_without_directional_close_expires_unfilled(self):
        future = self._future([
            [100.1, 100.2, 99.7, 99.9, 10],
            [100.1, 100.2, 99.7, 99.9, 10],
            [100.1, 100.2, 99.7, 99.9, 10],
        ])
        result = simulate_retest_plan(
            self._row(), future, interval_ms=self.interval_ms, policy=self._policy()
        )
        self.assertEqual(result["plan_status"], "NO_CONFIRMATION_EXPIRED")
        self.assertIsNone(result["fill_time_ms"])

    def test_partial_then_stop_reduces_full_one_r_loss(self):
        future = self._future([
            [99.9, 100.2, 99.7, 100.1, 10],  # confirmation
            [100.1, 101.05, 99.8, 100.8, 10],  # +0.8R partial
            [100.8, 100.9, 98.8, 99.1, 10],  # stop remaining half
        ])
        result = simulate_retest_plan(
            self._row(), future, interval_ms=self.interval_ms, policy=self._policy()
        )
        self.assertEqual(result["plan_status"], "SL_AFTER_PARTIAL")
        self.assertAlmostEqual(result["plan_r_multiple"], -0.1, places=6)

    def test_research_policy_can_cap_take_profit_by_r(self):
        future = self._future([
            [99.9, 100.2, 99.7, 100.1, 10],
            [100.1, 101.50, 100.0, 101.3, 10],
        ])
        result = simulate_retest_plan(
            self._row(target=103.5),
            future,
            interval_ms=self.interval_ms,
            policy=self._policy(
                take_profit_r_cap=1.2,
                partial_tp_r=0.0,
                partial_tp_fraction=0.0,
            ),
        )
        self.assertEqual(result["plan_status"], "TP1")
        self.assertAlmostEqual(result["plan_r_multiple"], 1.2, places=6)

    def test_time_stop_closes_stagnant_setup(self):
        future = self._future([
            [99.9, 100.2, 99.7, 100.1, 10],
            [100.1, 100.2, 99.9, 100.0, 10],
            [100.0, 100.2, 99.9, 100.0, 10],
        ])
        policy = self._policy(partial_tp_r=0.0, time_stop_bars=2)
        result = simulate_retest_plan(
            self._row(), future, interval_ms=self.interval_ms, policy=policy
        )
        self.assertEqual(result["plan_status"], "TIME_STOP")
        self.assertEqual(result["holding_bars"], 2)

    def test_incremental_observation_does_not_expire_entry_early(self):
        future = self._future([[104.0, 105.0, 103.0, 104.5, 10]])
        result = simulate_retest_plan(
            self._row(),
            future,
            interval_ms=self.interval_ms,
            policy=self._policy(entry_expiry_bars=3),
            observation_complete=False,
        )
        self.assertEqual(result["plan_status"], "WAIT_ENTRY")
        self.assertEqual(result["wait_bars"], 1)

    def test_incremental_touch_and_open_states_are_preserved(self):
        touched = self._future([[100.1, 100.2, 99.7, 99.9, 10]])
        waiting = simulate_retest_plan(
            self._row(),
            touched,
            interval_ms=self.interval_ms,
            policy=self._policy(entry_expiry_bars=3),
            observation_complete=False,
        )
        self.assertEqual(waiting["plan_status"], "WAIT_CONFIRMATION")

        confirmed = self._future([[99.9, 100.2, 99.7, 100.1, 10]])
        opened = simulate_retest_plan(
            self._row(),
            confirmed,
            interval_ms=self.interval_ms,
            policy=self._policy(entry_expiry_bars=3),
            observation_complete=False,
        )
        self.assertEqual(opened["plan_status"], "OPEN")
        self.assertIsNotNone(opened["fill_time_ms"])


class PaperTradeTrackerTests(unittest.TestCase):
    interval_ms = 3_600_000
    start_ms = 1_700_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.tracker_config = types.SimpleNamespace(
            enabled=True,
            timeframe="1h",
            horizon_bars=4,
            max_active_per_symbol=1,
        )
        self.policy = types.SimpleNamespace(
            policy_version="paper-test-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=2,
            confirmation_max_bars=1,
            partial_tp_r=0.0,
            partial_tp_fraction=0.0,
            break_even_trigger_r=0.0,
            time_stop_bars=10,
            time_stop_min_mfe_r=0.0,
        )
        self.tracker = PaperTradeTracker(
            self.store, self.tracker_config, self.policy, LEARNING
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_v34_database_is_migrated_without_recreating_paper_tables(self):
        with self.store._connect() as conn:
            conn.execute("ALTER TABLE paper_trades DROP COLUMN live_mark_source")
            conn.execute("ALTER TABLE paper_trades DROP COLUMN live_mark_time_ms")
            conn.execute("ALTER TABLE paper_trades DROP COLUMN live_mark_price")
            conn.execute("ALTER TABLE paper_trades DROP COLUMN max_leverage_at_signal")
        self.store.initialize()
        with self.store._connect() as conn:
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(paper_trades)")
            }
        self.assertTrue(
            {
                "live_mark_price",
                "live_mark_time_ms",
                "live_mark_source",
                "max_leverage_at_signal",
            }.issubset(columns)
        )

    @staticmethod
    def _score(symbol, side):
        if side == "LONG":
            stop, tp1, tp2, verdict = 98.0, 104.0, 108.0, "STRONG_BULLISH"
        else:
            stop, tp1, tp2, verdict = 102.0, 96.0, 92.0, "STRONG_BEARISH"
        plan = types.SimpleNamespace(
            side=side,
            entry_low=99.0,
            entry_high=101.0,
            entry=100.0,
            stop_loss=stop,
            take_profit_1=tp1,
            take_profit_2=tp2,
            current_price=101.0,
        )
        return types.SimpleNamespace(
            symbol=symbol,
            trade_plan=plan,
            ml_features={
                "trend_score": 70.0,
                "volume_score": 80.0,
                "adx_1h": 30.0,
                "bb_bandwidth_pctile_1h": 80.0,
            },
            setup_score=75.0,
            setup_grade="A",
            total_score=80.0 if side == "LONG" else 20.0,
            verdict=verdict,
            funding_rate=0.0001,
            funding_rate_mean=0.0001,
            funding_interval_hours=8.0,
            next_funding_time_ms=None,
            mark_index_basis_pct=0.01,
        )

    def test_tracks_long_tp_and_short_no_fill_across_restart(self):
        long_score = self._score("BTC/USDT", "LONG")
        short_score = self._score("ETH/USDT", "SHORT")
        ta = {
            "BTC/USDT": types.SimpleNamespace(
                as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
            ),
            "ETH/USDT": types.SimpleNamespace(
                as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
            ),
        }
        registered = self.tracker.register_setups(
            exchange="binance",
            setups=[long_score, short_score],
            ta_by_symbol=ta,
            strategy_version="strategy-test-v1",
            timeframe="1h",
        )
        self.assertEqual(registered["registered"], 2)
        self.assertEqual(len(registered["new_setups"]), 2)
        self.assertEqual(registered["new_setups"][0]["status"], "WAIT_ENTRY")
        self.assertEqual(registered["new_setups"][0]["market_regime"], "TREND_UP")
        with self.store._connect() as conn:
            regime_row = conn.execute(
                """
                SELECT regime_version, market_regime, volatility_regime
                FROM paper_trades WHERE symbol='BTC/USDT'
                """
            ).fetchone()
            signal_event = conn.execute(
                """
                SELECT metadata_json FROM paper_trade_events
                WHERE paper_trade_id=(
                    SELECT paper_trade_id FROM paper_trades
                    WHERE symbol='BTC/USDT'
                ) AND event_type='SIGNAL_CREATED'
                """
            ).fetchone()
        self.assertTrue(regime_row["regime_version"])
        self.assertEqual(regime_row["market_regime"], "TREND_UP")
        self.assertEqual(regime_row["volatility_regime"], "HIGH_VOL")
        self.assertEqual(
            json.loads(signal_event["metadata_json"])["regime_snapshot"][
                "market_regime"
            ],
            "TREND_UP",
        )
        self.assertEqual(
            self.tracker.register_setups(
                exchange="binance",
                setups=[long_score, short_score],
                ta_by_symbol=ta,
                strategy_version="strategy-test-v1",
                timeframe="1h",
            )["duplicate"],
            2,
        )

        long_frame = _frame(
            self.start_ms,
            [
                [99.5, 101.0, 99.0, 100.5, 10],  # confirmation LONG
                [100.5, 104.2, 100.1, 104.0, 11],  # TP1
            ],
        )
        short_frame = _frame(
            self.start_ms,
            [
                [105.0, 106.0, 104.0, 105.0, 10],
                [106.0, 107.0, 105.0, 106.0, 11],  # entry hết hạn
            ],
        )
        synced = self.tracker.sync_active_bars(
            exchange="binance",
            universe={
                "BTC/USDT": types.SimpleNamespace(ohlcv={"1h": long_frame}),
                "ETH/USDT": types.SimpleNamespace(ohlcv={"1h": short_frame}),
            },
        )
        self.assertEqual(synced["new_bars"], 4)
        changed_policy = types.SimpleNamespace(
            **{
                **vars(self.policy),
                "policy_version": "paper-test-v2-current-config",
                "entry_expiry_bars": 99,
            }
        )
        restarted = PaperTradeTracker(
            self.store, self.tracker_config, changed_policy, LEARNING
        )
        first = restarted.update_active()
        self.assertEqual(first["evaluated"], 2)
        self.assertEqual(first["current_status"], {"NO_FILL_EXPIRED": 1, "TP1": 1})
        self.assertEqual(
            {item["event_type"] for item in first["transitions"]},
            {"NO_FILL_EXPIRED", "TP1"},
        )

        status = restarted.status()
        self.assertEqual(status["plans_total"], 2)
        self.assertEqual(status["filled_total"], 1)
        self.assertEqual(status["no_fill_total"], 1)
        self.assertEqual(status["tp_total"], 1)
        self.assertEqual(status["by_side"]["LONG"]["tp"], 1)
        self.assertEqual(status["by_side"]["SHORT"]["no_fill"], 1)
        paper_frame = self.store.load_paper_trade_outcomes(
            strategy_version="strategy-test-v1", policy_version="paper-test-v1"
        )
        self.assertEqual(len(paper_frame), 1)
        self.assertEqual(paper_frame.iloc[0]["outcome_source"], "paper_tracker")
        meta_frame = build_meta_label_frame(
            self.store,
            CostModel(0, 0, 0),
            strategy_version="strategy-test-v1",
            policy_version="paper-test-v1",
        )
        self.assertEqual(len(meta_frame), 1)
        self.assertEqual(meta_frame.iloc[0]["outcome_source"], "paper_tracker")

        # Terminal trade không được đánh giá lại và event không bị nhân đôi.
        events_before = status["events_total"]
        self.assertEqual(self.tracker.update_active()["evaluated"], 0)
        self.assertEqual(self.tracker.status()["events_total"], events_before)

    def test_one_active_trade_per_symbol_prevents_signal_spam(self):
        first = self._score("BTC/USDT", "LONG")
        second = self._score("BTC/USDT", "SHORT")
        ta = {
            "BTC/USDT": types.SimpleNamespace(
                as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
            )
        }
        self.assertEqual(
            self.tracker.register_setups(
                exchange="binance",
                setups=[first],
                ta_by_symbol=ta,
                strategy_version="strategy-test-v1",
                timeframe="1h",
            )["registered"],
            1,
        )
        ta["BTC/USDT"].as_of_ms += self.interval_ms
        result = self.tracker.register_setups(
            exchange="binance",
            setups=[second],
            ta_by_symbol=ta,
            strategy_version="strategy-test-v1",
            timeframe="1h",
        )
        self.assertEqual(result["blocked_active"], 1)

    def test_data_gap_is_retryable_and_does_not_void_open_position(self):
        score = self._score("BTC/USDT", "LONG")
        ta = {
            score.symbol: types.SimpleNamespace(
                as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
            )
        }
        registered = self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol=ta,
            strategy_version="strategy-gap-repair-v1",
            timeframe="1h",
        )
        trade_id = registered["new_setups"][0]["paper_trade_id"]

        # Nến đầu xác nhận entry và mở allocation paper.
        first_bar = _frame(
            self.start_ms,
            [[99.5, 101.0, 99.0, 100.5, 10]],
        )
        self.store.append_bars("binance", score.symbol, "1h", first_bar)
        first = self.tracker.update_active(now_ms=self.start_ms + self.interval_ms + 2000)
        self.assertEqual(first["current_status"], {"OPEN": 1})
        self.assertEqual(first["portfolio"]["opened"], 1)

        # Nhận nến thứ ba trước nến thứ hai: đây là lỗi dữ liệu có thể sửa,
        # không phải outcome và tuyệt đối không được void vị thế đã mở.
        third_bar = _frame(
            self.start_ms + 2 * self.interval_ms,
            [[100.6, 101.2, 100.0, 100.8, 11]],
        )
        self.store.append_bars("binance", score.symbol, "1h", third_bar)
        gap = self.tracker.update_active()
        self.assertEqual(gap["current_status"], {"DATA_REPAIR_PENDING": 1})
        self.assertEqual(gap["portfolio"]["voided"], 0)
        with self.store._connect() as conn:
            trade = conn.execute(
                "SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
            ).fetchone()
            allocation = conn.execute(
                """
                SELECT allocation_status FROM paper_portfolio_positions
                WHERE paper_trade_id=?
                """,
                (trade_id,),
            ).fetchone()
        self.assertEqual(trade["status"], "DATA_REPAIR_PENDING")
        self.assertIsNotNone(trade["fill_time_ms"])
        self.assertEqual(trade["data_gap_expected_ms"], self.start_ms + self.interval_ms)
        self.assertGreaterEqual(trade["data_gap_repair_attempts"], 1)
        self.assertEqual(allocation["allocation_status"], "OPEN")

        # Backfill nến thiếu: cùng trade tự replay và quay lại OPEN.
        missing_bar = _frame(
            self.start_ms + self.interval_ms,
            [[100.5, 101.0, 100.1, 100.6, 9]],
        )
        self.store.append_bars("binance", score.symbol, "1h", missing_bar)
        repaired = self.tracker.update_active(now_ms=self.start_ms + 3 * self.interval_ms + 2000)
        self.assertEqual(repaired["current_status"], {"OPEN": 1})
        self.assertIn(
            "DATA_REPAIR_RECOVERED",
            {item["event_type"] for item in repaired["transitions"]},
        )
        with self.store._connect() as conn:
            trade = conn.execute(
                "SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
            ).fetchone()
        self.assertEqual(trade["status"], "OPEN")
        self.assertIsNone(trade["data_gap_expected_ms"])
        self.assertIsNotNone(trade["data_gap_recovered_at_ms"])

    def test_active_board_separates_waiting_long_short_and_calculates_live_pnl(self):
        scores = [
            self._score("BTC/USDT:USDT", "LONG"),
            self._score("ETH/USDT:USDT", "SHORT"),
            self._score("SOL/USDT:USDT", "LONG"),
        ]
        ta = {
            score.symbol: types.SimpleNamespace(
                as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
            )
            for score in scores
        }
        self.assertEqual(
            self.tracker.register_setups(
                exchange="binance",
                setups=scores,
                ta_by_symbol=ta,
                strategy_version="strategy-test-v1",
                timeframe="1h",
            )["registered"],
            3,
        )
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', actual_entry_price=100.0,
                    fill_time_ms=?, holding_bars=3, cost_r=0.10
                WHERE symbol='BTC/USDT:USDT'
                """,
                (self.start_ms,),
            )
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', actual_entry_price=100.0,
                    fill_time_ms=?, holding_bars=2, cost_r=0.05
                WHERE symbol='ETH/USDT:USDT'
                """,
                (self.start_ms,),
            )

        mark_time_ms = self.start_ms + self.interval_ms
        universe = {
            # Canonical key kiểm tra BTC/USDT ghép đúng bản ghi :USDT.
            "BTC/USDT": types.SimpleNamespace(
                symbol="BTC/USDT:USDT", mark_price=102.0, last_price=102.5,
                as_of_ms=mark_time_ms,
            ),
            "ETH/USDT:USDT": types.SimpleNamespace(
                symbol="ETH/USDT:USDT", mark_price=None, last_price=98.0,
                as_of_ms=mark_time_ms,
            ),
            "SOL/USDT:USDT": types.SimpleNamespace(
                symbol="SOL/USDT:USDT", mark_price=None, last_price=103.0,
                as_of_ms=mark_time_ms,
            ),
        }
        refreshed = self.tracker.refresh_live_marks(universe)
        self.assertEqual(refreshed, {"active": 3, "updated": 3, "missing": 0})

        # Đọc lại không truyền universe để chứng minh terminal thứ hai lấy
        # được giá live đã persist từ scanner chính.
        board = self.tracker.active_board(now_ms=mark_time_ms + 1_000)
        self.assertEqual(board["waiting_total"], 1)
        self.assertEqual(board["long_open_total"], 1)
        self.assertEqual(board["short_open_total"], 1)
        long_position = board["long_positions"][0]
        short_position = board["short_positions"][0]
        self.assertEqual(long_position["mark_source"], "futures_mark")
        self.assertAlmostEqual(long_position["pnl_pct"], 2.0)
        self.assertAlmostEqual(long_position["gross_r_live"], 1.0)
        self.assertAlmostEqual(long_position["net_r_estimate"], 0.9)
        self.assertEqual(short_position["mark_source"], "ticker_last")
        self.assertAlmostEqual(short_position["pnl_pct"], 2.0)
        self.assertAlmostEqual(short_position["gross_r_live"], 1.0)
        self.assertGreater(short_position["funding_cashflow_next_pct"], 0)
        self.assertAlmostEqual(board["waiting"][0]["entry_distance_pct"], 1.9417)

        lines = format_paper_board_lines(board)
        rendered = "\n".join(lines)
        self.assertIn("[SETUP ĐANG CHỜ KHỚP ENTRY / XÁC NHẬN]", rendered)
        self.assertIn(
            "[VỊ THẾ PAPER ĐÃ XÁC NHẬN KHỚP / ĐANG CHẠY — LONG & SHORT]",
            rendered,
        )
        self.assertIn("PAPER ĐÃ KHỚP · LONG", rendered)
        self.assertIn("PAPER ĐÃ KHỚP · SHORT", rendered)
        self.assertIn("PnL +2.00%", rendered)
        self.assertIn("TP/SL chỉ chốt bằng nến đã đóng", rendered)
        self.assertIn("[SỰ KIỆN PAPER GẦN NHẤT", rendered)


class PaperPortfolioTests(unittest.TestCase):
    start_ms = 1_900_000_000_000
    interval_ms = 3_600_000

    def setUp(self):
        # Snapshot and fixtures share an explicit clock; live prices require timestamps.
        from unittest.mock import patch
        clock = patch('learning.portfolio.reporting._now_ms', return_value=self.start_ms + 1000)
        clock.start()
        self.addCleanup(clock.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.tracker_config = types.SimpleNamespace(
            enabled=True,
            timeframe="1h",
            horizon_bars=4,
            max_active_per_symbol=1,
        )
        self.policy = types.SimpleNamespace(
            policy_version="portfolio-test-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=2,
            confirmation_max_bars=1,
            partial_tp_r=0.0,
            partial_tp_fraction=0.0,
            break_even_trigger_r=0.0,
            time_stop_bars=10,
            time_stop_min_mfe_r=0.0,
        )
        self.account_config = types.SimpleNamespace(
            enabled=True,
            account_id="unit-test-usdt",
            initial_balance_usdt=100.0,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=1.0,
            fallback_max_leverage=20.0,
            hard_max_leverage=125.0,
            include_existing_closed_trades=False,
        )
        self.tracker = PaperTradeTracker(
            self.store,
            self.tracker_config,
            self.policy,
            LEARNING,
            self.account_config,
        )

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _score(
        *,
        side="LONG",
        symbol="BTC/USDT:USDT",
        stop_loss=None,
        take_profit_1=None,
        take_profit_2=None,
        current_price=None,
    ):
        if side == "LONG":
            stop_loss = 98.0 if stop_loss is None else stop_loss
            take_profit_1 = 104.0 if take_profit_1 is None else take_profit_1
            take_profit_2 = 108.0 if take_profit_2 is None else take_profit_2
            current_price = 101.0 if current_price is None else current_price
            verdict = "STRONG_BULLISH"
        else:
            stop_loss = 102.0 if stop_loss is None else stop_loss
            take_profit_1 = 96.0 if take_profit_1 is None else take_profit_1
            take_profit_2 = 92.0 if take_profit_2 is None else take_profit_2
            current_price = 99.0 if current_price is None else current_price
            verdict = "STRONG_BEARISH"
        plan = types.SimpleNamespace(
            side=side,
            entry_low=99.0,
            entry_high=101.0,
            entry=100.0,
            stop_loss=stop_loss,
            take_profit_1=take_profit_1,
            take_profit_2=take_profit_2,
            current_price=current_price,
        )
        return types.SimpleNamespace(
            symbol=symbol,
            trade_plan=plan,
            ml_features={},
            setup_score=80.0,
            setup_grade="A",
            total_score=82.0,
            verdict=verdict,
            funding_rate=0.0,
            funding_rate_mean=0.0,
            funding_interval_hours=8.0,
            next_funding_time_ms=None,
            mark_index_basis_pct=0.0,
        )

    def _register(self, *, side="LONG", symbol="BTC/USDT:USDT", max_leverage=50.0):
        score = self._score(side=side, symbol=symbol)
        result = self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={
                score.symbol: types.SimpleNamespace(
                    as_of_ms=self.start_ms, last_close=101.0, atr_primary=1.0
                )
            },
            strategy_version="portfolio-strategy-v1",
            timeframe="1h",
            universe={
                score.symbol: types.SimpleNamespace(
                    symbol=score.symbol, max_leverage=max_leverage
                )
            },
        )
        self.assertEqual(result["registered"], 1)
        return result["new_setups"][0]["paper_trade_id"]

    def test_one_percent_sizing_live_equity_and_idempotent_settlement(self):
        trade_id = self._register()
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0, last_mark_price=100.0,
                    live_mark_price=102.0, live_mark_source='futures_mark', live_mark_time_ms=1900000000000,
                    cost_r=0.10
                WHERE paper_trade_id=?
                """,
                (self.start_ms, trade_id),
            )

        opened = self.tracker.portfolio.sync()
        self.assertEqual(opened["opened"], 1)
        snapshot = self.tracker.portfolio.snapshot()
        position = snapshot["positions"][0]
        # Balance $100: risk cap $1, margin cap $1, coin metadata 50x.
        self.assertAlmostEqual(position["risk_budget_usdt"], 1.0)
        stop_risk = position["actual_risk_usdt"]
        self.assertLess(stop_risk, 1.0)
        self.assertAlmostEqual(stop_risk + position["estimated_costs_usdt"], 1.0)
        self.assertLessEqual(position["margin_usdt"], 1.0)
        self.assertAlmostEqual(position["quantity"] * 100, position["notional_usdt"])
        expected_unrealized = stop_risk * .9
        self.assertAlmostEqual(position["unrealized_pnl_usdt"], expected_unrealized, places=6)
        self.assertAlmostEqual(snapshot["equity_usdt"], 100 + expected_unrealized, places=6)

        board = self.tracker.active_board(now_ms=self.start_ms + 1_000)
        self.assertAlmostEqual(board["long_positions"][0]["account_unrealized_pnl_usdt"], expected_unrealized, places=6)
        rendered = "\n".join(format_paper_board_lines(board))
        self.assertIn("[TÀI KHOẢN GIẢ ĐỊNH", rendered)
        self.assertIn(f'notional {position["notional_usdt"]:.2f} USDT', rendered)

        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='TP1', exit_time_ms=?,
                    exit_price=104.0, gross_r=2.0, cost_r=0.10, net_r=1.90
                WHERE paper_trade_id=?
                """,
                (self.start_ms + 3_600_000, trade_id),
            )
            self.tracker._insert_event(
                conn,
                trade_id,
                "TP1",
                self.start_ms + 3_600_000,
                price=104.0,
                r_multiple=1.9,
            )
        closed = self.tracker.portfolio.sync()
        self.assertEqual(closed["closed"], 1)
        self.assertAlmostEqual(closed["settlements"][0]["net_pnl_usdt"], stop_risk * 1.9, places=6)
        self.assertAlmostEqual(self.tracker.portfolio.snapshot()["equity_usdt"], 100 + stop_risk * 1.9, places=6)
        closed_board = self.tracker.active_board(now_ms=self.start_ms + 3_600_001)
        tp_event = next(
            event
            for event in closed_board["recent_events"]
            if event["event_type"] == "TP1"
        )
        self.assertAlmostEqual(tp_event["account_net_pnl_usdt"], stop_risk * 1.9, places=6)
        self.assertIn(
            f"PnL tài khoản +{stop_risk * 1.9:.2f} USDT",
            "\n".join(format_paper_board_lines(closed_board)),
        )

        # Sync/restart không được cộng $1.90 lần thứ hai.
        self.assertEqual(self.tracker.portfolio.sync()["closed"], 0)
        restarted = PaperPortfolio(self.store, self.account_config)
        self.assertAlmostEqual(restarted.snapshot()["realized_balance_usdt"], 100 + stop_risk * 1.9, places=6)
        self.assertEqual(len(restarted.history()), 1)

    def test_short_uses_coin_leverage_without_double_multiplying_pnl(self):
        trade_id = self._register(
            side="SHORT", symbol="ETH/USDT:USDT", max_leverage=25.0
        )
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0, last_mark_price=100.0,
                    live_mark_price=98.0, live_mark_source='futures_mark', live_mark_time_ms=1900000000000,
                    cost_r=0.10
                WHERE paper_trade_id=?
                """,
                (self.start_ms, trade_id),
            )

        opened = self.tracker.portfolio.sync()
        self.assertEqual(opened["opened"], 1)
        snapshot = self.tracker.portfolio.snapshot()
        position = snapshot["positions"][0]
        # 1 USDT margin * 25x = 25 USDT notional. SL cách 2% nên risk = $0.50.
        self.assertAlmostEqual(position["margin_usdt"], 1.0)
        self.assertAlmostEqual(position["notional_usdt"], 25.0)
        self.assertAlmostEqual(position["quantity"], 0.25)
        self.assertAlmostEqual(position["actual_risk_usdt"], 0.5)
        # SHORT từ 100 xuống 98 lời $0.50 gross; trừ 0.1R ($0.05) còn $0.45.
        self.assertAlmostEqual(position["unrealized_pnl_usdt"], 0.45)
        self.assertAlmostEqual(snapshot["equity_usdt"], 100.45)

        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='TP1', exit_time_ms=?,
                    exit_price=96.0, gross_r=2.0, cost_r=0.10, net_r=1.90
                WHERE paper_trade_id=?
                """,
                (self.start_ms + 3_600_000, trade_id),
            )
        closed = self.tracker.portfolio.sync()
        self.assertEqual(closed["closed"], 1)
        self.assertAlmostEqual(closed["settlements"][0]["net_pnl_usdt"], 0.95)
        self.assertAlmostEqual(
            self.tracker.portfolio.snapshot()["realized_balance_usdt"], 100.95
        )

    def test_new_position_sizes_from_drawn_down_point_in_time_equity(self):
        first_id = self._register(symbol="BTC/USDT:USDT", max_leverage=50.0)
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0, last_mark_price=100.0
                WHERE paper_trade_id=?
                """,
                (self.start_ms, first_id),
            )
        self.assertEqual(self.tracker.portfolio.sync()["opened"], 1)

        # Tại lúc fill thứ hai, vị thế đầu đang lỗ $0.50. Sizing phải dùng
        # risk-equity $99.50, không tiếp tục dùng realized balance $100.
        self.store.append_bars(
            "binance",
            "BTC/USDT:USDT",
            "1h",
            _frame(self.start_ms, [[100.0, 100.2, 98.8, 99.0, 10]]),
        )
        second = self._score(symbol="ETH/USDT:USDT")
        second_signal_ms = self.start_ms + 2 * self.interval_ms
        registered = self.tracker.register_setups(
            exchange="binance",
            setups=[second],
            ta_by_symbol={
                second.symbol: types.SimpleNamespace(
                    as_of_ms=second_signal_ms, last_close=100.0, atr_primary=1.0
                )
            },
            strategy_version="portfolio-strategy-v1",
            timeframe="1h",
            universe={
                second.symbol: types.SimpleNamespace(
                    symbol=second.symbol, max_leverage=50.0
                )
            },
        )
        second_id = registered["new_setups"][0]["paper_trade_id"]
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0, last_mark_price=100.0
                WHERE paper_trade_id=?
                """,
                (second_signal_ms, second_id),
            )
        self.assertEqual(self.tracker.portfolio.sync()["opened"], 1)
        with self.store._connect() as conn:
            position = conn.execute(
                """
                SELECT equity_at_open_usdt, risk_budget_usdt
                FROM paper_portfolio_positions WHERE paper_trade_id=?
                """,
                (second_id,),
            ).fetchone()
        with self.store._connect() as conn:
            first = conn.execute("SELECT p.quantity, p.notional_usdt, t.entry_fill_model FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id) WHERE paper_trade_id=?", (first_id,)).fetchone()
        first_qty = first["quantity"]
        # P0.6: the open first position also carries its entry cost, booked at the fill.
        from learning.portfolio.account_ledger import incurred_entry_cost_usdt
        expected_equity = 100 - first_qty - incurred_entry_cost_usdt(first, self.tracker.learning_config)
        self.assertAlmostEqual(position["equity_at_open_usdt"], expected_equity, places=6)
        self.assertAlmostEqual(position["risk_budget_usdt"], expected_equity * .01, places=6)

    def test_daily_loss_circuit_breaker_blocks_funding_but_keeps_tracking(self):
        self.account_config.correlation_limit_enabled = False
        self.account_config.circuit_breakers_enabled = True
        self.account_config.max_daily_realized_loss_pct = 1.5
        self.account_config.max_equity_drawdown_pct = 100.0
        self.account_config.max_consecutive_losses = 10
        base_ms = (self.start_ms // 86_400_000) * 86_400_000 + 3_600_000

        for index, symbol in enumerate(("BTC/USDT:USDT", "ETH/USDT:USDT")):
            score = self._score(symbol=symbol)
            event_ms = base_ms + index * 2 * self.interval_ms
            registered = self.tracker.register_setups(
                exchange="binance",
                setups=[score],
                ta_by_symbol={
                    symbol: types.SimpleNamespace(
                        as_of_ms=event_ms, last_close=100.0, atr_primary=1.0
                    )
                },
                strategy_version="circuit-test-v1",
                timeframe="1h",
                universe={symbol: types.SimpleNamespace(symbol=symbol, max_leverage=50.0)},
            )
            trade_id = registered["new_setups"][0]["paper_trade_id"]
            with self.store._connect() as conn:
                conn.execute(
                    """
                    UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                        actual_entry_price=100.0, gross_r=0, cost_r=0, net_r=0
                    WHERE paper_trade_id=?
                    """,
                    (event_ms, trade_id),
                )
            self.assertEqual(self.tracker.portfolio.sync()["opened"], 1)
            with self.store._connect() as conn:
                conn.execute(
                    """
                    UPDATE paper_trades SET status='SL', exit_time_ms=?,
                        exit_price=98.0, gross_r=-1, cost_r=0, net_r=-1
                    WHERE paper_trade_id=?
                    """,
                    (event_ms + self.interval_ms, trade_id),
                )
            self.assertEqual(self.tracker.portfolio.sync()["closed"], 1)

        third_symbol = "SOL/USDT:USDT"
        third_event = base_ms + 4 * self.interval_ms
        third_score = self._score(symbol=third_symbol)
        registered = self.tracker.register_setups(
            exchange="binance",
            setups=[third_score],
            ta_by_symbol={
                third_symbol: types.SimpleNamespace(
                    as_of_ms=third_event, last_close=100.0, atr_primary=1.0
                )
            },
            strategy_version="circuit-test-v1",
            timeframe="1h",
            universe={third_symbol: types.SimpleNamespace(symbol=third_symbol, max_leverage=50.0)},
        )
        third_id = registered["new_setups"][0]["paper_trade_id"]
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0 WHERE paper_trade_id=?
                """,
                (third_event, third_id),
            )
        blocked = self.tracker.portfolio.sync()
        self.assertEqual(blocked["blocked_circuit_breaker"], 1)
        with self.store._connect() as conn:
            allocation = conn.execute(
                """
                SELECT allocation_status, circuit_breaker_status
                FROM paper_portfolio_positions WHERE paper_trade_id=?
                """,
                (third_id,),
            ).fetchone()
        self.assertEqual(allocation["allocation_status"], "BLOCKED_CIRCUIT_BREAKER")
        self.assertIn("DAILY_LOSS_LIMIT", allocation["circuit_breaker_status"])
        # Tracker lifecycle vẫn OPEN để tiếp tục thu outcome cho training.
        with self.store._connect() as conn:
            tracker_status = conn.execute(
                "SELECT status FROM paper_trades WHERE paper_trade_id=?", (third_id,)
            ).fetchone()["status"]
        self.assertEqual(tracker_status, "OPEN")

    def test_market_metadata_leverage_and_margin_percentage_fallback(self):
        collector = DataCollector.__new__(DataCollector)
        collector.exchange = types.SimpleNamespace(
            market=lambda _symbol: {"limits": {"leverage": {"max": 75}}}
        )
        self.assertEqual(collector._market_max_leverage("SOL/USDT:USDT"), 75.0)
        collector.exchange = types.SimpleNamespace(
            market=lambda _symbol: {"info": {"requiredMarginPercent": "2.5"}}
        )
        self.assertEqual(collector._market_max_leverage("TEST/USDT:USDT"), 40.0)

    def test_execution_rules_round_quantity_and_reject_exchange_minimum(self):
        rules = {
            "quantity_step": 0.01,
            "min_quantity": 0.05,
            "min_notional": 5.0,
            "contract_size": 1.0,
        }
        partial = simulate_order_size(
            requested_notional_usdt=10.09,
            reference_price=100.0,
            rules=rules,
        )
        self.assertEqual(partial.status, "PARTIAL")
        self.assertAlmostEqual(partial.filled_quantity, 0.10)
        self.assertAlmostEqual(partial.approved_notional_usdt, 10.0)

        rejected = simulate_order_size(
            requested_notional_usdt=4.9,
            reference_price=100.0,
            rules=rules,
        )
        self.assertEqual(rejected.status, "REJECTED")
        self.assertEqual(rejected.reason, "below_min_quantity")

    def test_portfolio_keeps_observing_trade_rejected_by_exchange_rules(self):
        score = self._score(symbol="MIN/USDT:USDT")
        result = self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={
                score.symbol: types.SimpleNamespace(
                    as_of_ms=self.start_ms, last_close=100.0, atr_primary=1.0
                )
            },
            strategy_version="exchange-rule-test-v1",
            timeframe="1h",
            universe={
                score.symbol: types.SimpleNamespace(
                    symbol=score.symbol,
                    max_leverage=50.0,
                    execution_rules={
                        "quantity_step": 0.001,
                        "min_quantity": 0.001,
                        "min_notional": 60.0,
                        "contract_size": 1.0,
                    },
                )
            },
        )
        trade_id = result["new_setups"][0]["paper_trade_id"]
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='OPEN', fill_time_ms=?,
                    actual_entry_price=100.0 WHERE paper_trade_id=?
                """,
                (self.start_ms, trade_id),
            )
        synced = self.tracker.portfolio.sync()
        self.assertEqual(synced["rejected_exchange_rules"], 1)
        with self.store._connect() as conn:
            row = conn.execute(
                """
                SELECT allocation_status, execution_reason
                FROM paper_portfolio_positions WHERE paper_trade_id=?
                """,
                (trade_id,),
            ).fetchone()
        self.assertEqual(row["allocation_status"], "REJECTED_EXCHANGE_RULES")
        self.assertEqual(row["execution_reason"], "below_min_notional")

    def test_binance_filters_are_snapshotted_without_private_api(self):
        collector = DataCollector.__new__(DataCollector)
        collector.exchange = types.SimpleNamespace(
            market=lambda _symbol: {
                "contractSize": 1,
                "limits": {"amount": {"min": 0.001}, "cost": {"min": 5}},
                "info": {
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                        {
                            "filterType": "MARKET_LOT_SIZE",
                            "minQty": "0.001",
                            "maxQty": "1000",
                            "stepSize": "0.001",
                        },
                        {"filterType": "MIN_NOTIONAL", "notional": "5"},
                    ]
                },
            }
        )
        rules = collector._market_execution_rules("BTC/USDT:USDT")
        self.assertEqual(rules["price_tick"], 0.1)
        self.assertEqual(rules["quantity_step"], 0.001)
        self.assertEqual(rules["min_notional"], 5.0)

    def test_account_formatter_displays_realized_and_unrealized_pnl(self):
        lines = format_paper_account_lines(
            {
                "enabled": True,
                "initial_balance_usdt": 100,
                "realized_balance_usdt": 99,
                "equity_usdt": 100.5,
                "total_pnl_usdt": 0.5,
                "total_return_pct": 0.5,
                "realized_pnl_usdt": -1,
                "unrealized_pnl_usdt": 1.5,
                "current_drawdown_pct": -0.2,
                "reserved_margin_usdt": 1,
                "free_balance_usdt": 98,
                "open_positions": 1,
                "closed_positions": 2,
                "winning_positions": 1,
                "losing_positions": 1,
                "risk_per_trade_pct": 1,
                "max_margin_per_trade_pct": 1,
            }
        )
        rendered = "\n".join(lines)
        self.assertIn("Equity~ 100.50 USDT", rendered)
        self.assertIn("Tổng PnL +0.50 USDT", rendered)
        self.assertIn("Đã chốt -1.00 USDT", rendered)


class OutcomeAnalyzerTests(unittest.TestCase):
    def test_reports_break_even_rr_and_waits_for_enough_samples(self):
        statuses = ["TP1", "TP1"] + ["SL"] * 8
        frame = pd.DataFrame({
            "exchange": ["binance"] * 10,
            "symbol": ["TEST/USDT:USDT"] * 10,
            "timeframe": ["1h"] * 10,
            "event_time_ms": [1_700_000_000_000 + i * 3_600_000 for i in range(10)],
            "fill_time_ms": [1_700_000_000_000 + i * 3_600_000 for i in range(10)],
            "outcome_time_ms": [1_700_003_600_000 + i * 3_600_000 for i in range(10)],
            "funding_exit_time_ms": [1_700_007_200_000 + i * 3_600_000 for i in range(10)],
            "side": ["LONG"] * 10,
            "entry_price": [100.0] * 10,
            "actual_entry_price": [100.0] * 10,
            "stop_loss": [99.0] * 10,
            "take_profit_1": [104.0] * 10,
            "setup_score": [75.0] * 10,
            "plan_status": statuses,
            "plan_r_multiple": [4.0, 4.0] + [-1.0] * 8,
            "mfe_pct": [4.0, 4.0] + [0.2] * 8,
            "mae_pct": [-0.2, -0.2] + [-1.0] * 8,
            "plan_policy_version": ["confirmed-partial-v1"] * 10,
        })
        report = analyze_plan_outcomes(
            frame, CostModel(0, 0, 0), min_group_trades=1, minimum_sample=100
        )
        self.assertFalse(report["data_sufficient"])
        self.assertAlmostEqual(report["overall"]["tp1_rate_after_fill"], 0.2)
        self.assertAlmostEqual(report["overall"]["break_even_full_tp_rr"], 4.0)
        self.assertIn("confirmed-partial-v1", report["by_plan_policy"])

    def test_meta_features_are_point_in_time_and_exclude_outcome_columns(self):
        base_features = {
            "trend_score": 70.0,
            "volume_score": 80.0,
            "rsi_1h": 55.0,
        }
        plan_frame = pd.DataFrame([{
            "exchange": "binance",
            "symbol": "TEST/USDT:USDT",
            "timeframe": "1h",
            "event_time_ms": 1_700_000_000_000,
            "fill_time_ms": 1_700_003_600_000,
            "outcome_time_ms": 1_700_007_200_000,
            "funding_exit_time_ms": 1_700_010_800_000,
            "strategy_version": LEARNING.strategy_version,
            "plan_policy_version": "confirmed-partial-v1",
            "feature_json": json.dumps(base_features),
            "total_score": 72.0,
            "current_price": 101.0,
            "atr": 1.0,
            "side": "LONG",
            "entry_price": 100.0,
            "actual_entry_price": 100.1,
            "stop_loss": 99.0,
            "take_profit_1": 102.0,
            "setup_score": 76.0,
            "plan_status": "TP1",
            "plan_r_multiple": 1.7,
            "mfe_pct": 2.0,
            "mae_pct": -0.2,
            "funding_rate": 0.0001,
            "funding_rate_mean": 0.0001,
            "funding_interval_hours": 8.0,
            "funding_cost_pct": 0.01,
            "funding_adjusted_rr1": 1.6,
            "mark_index_basis_pct": 0.02,
        }])

        class FakeStore:
            def load_plan_outcomes(self, *, plan_policy_version=None):
                self.policy = plan_policy_version
                return plan_frame

        result = build_meta_label_frame(
            FakeStore(),
            CostModel(0, 0, 0),
            policy_version="confirmed-partial-v1",
        )
        self.assertEqual(int(result.iloc[0]["meta_label"]), 1)
        self.assertNotIn("mfe_r", META_FEATURE_ORDER)
        self.assertNotIn("actual_entry_price", META_FEATURE_ORDER)
        self.assertTrue(np.isfinite(result[META_FEATURE_ORDER].to_numpy()).all())


class EventBacktestTests(unittest.TestCase):
    def test_funding_cost_has_correct_long_short_sign_and_settlement_gate(self):
        cost = CostModel(0, 0, 1)
        self.assertAlmostEqual(
            cost.funding_cost_pct(
                8, side="LONG", realized_funding_rate_sum_long=-0.01125
            ),
            -1.125,
        )
        self.assertAlmostEqual(
            cost.funding_cost_pct(
                8, side="SHORT", realized_funding_rate_sum_long=-0.01125
            ),
            1.125,
        )
        # Đóng trước countdown: không trả và cũng không nhận funding.
        self.assertEqual(
            cost.funding_cost_pct(
                1,
                side="SHORT",
                funding_rate=-0.01125,
                funding_interval_hours=8,
                next_funding_time_ms=2_000,
                entry_time_ms=0,
                exit_time_ms=1_000,
            ),
            0.0,
        )

    def test_entry_is_next_bar_and_costs_are_subtracted(self):
        frame = pd.DataFrame(
            {
                "open": [100, 100, 101, 101],
                "high": [100.5, 102, 102, 102],
                "low": [99.5, 99.8, 100, 100],
                "close": [100, 101.5, 101, 101],
                "atr": [1, 1, 1, 1],
                "probability": [0.9, 0.5, 0.5, 0.5],
            }
        )
        engine = EventDrivenBacktester(
            cost_model=CostModel(4, 2, 0), stop_atr=1.0, take_profit_r=1.0, horizon_bars=2
        )
        result = engine.run(frame)
        trade = result["trades"].iloc[0]
        self.assertEqual(trade["entry_index"], 1)
        self.assertEqual(trade["outcome"], "TP")
        self.assertLess(trade["net_return_pct"], trade["gross_return_pct"])

    def test_probability_backtest_uses_barrier_return_and_actual_holding(self):
        frame = pd.DataFrame({
            "event_time_ms": [1_700_000_000_000],
            "label": [1],
            "future_return_pct": [5.0],
            "realized_return_pct": [1.0],
            "holding_hours": [0.25],
        })
        report = evaluate_probability_signals(
            frame,
            [0.9],
            long_threshold=0.58,
            short_threshold=0.42,
            cost_model=CostModel(4, 2, 1),
            horizon_hours=12.0,
        )
        net = report["metrics"]["average_net_return_pct"]
        self.assertGreater(net, 0.85)
        self.assertLess(net, 1.0)


class PromotionGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _candidate():
        return {
            "auc": 0.61,
            "brier": 0.20,
            "economic": {"metrics": {
                "trades": 40,
                "average_net_return_pct": 0.12,
                "max_drawdown_pct": -2.0,
            }},
        }

    def test_paper_candidate_can_pass_but_live_is_blocked(self):
        paper = AdaptiveTrainer(self.store, replace(LEARNING, mode="paper"))
        promoted, reason = paper._promotion_decision(self._candidate(), None, True, gate_metrics())
        self.assertTrue(promoted)
        self.assertEqual(reason, "all_promotion_gates_passed")
        # No incumbent and no portfolio evidence: still blocked.
        self.assertEqual(paper._promotion_decision(self._candidate(), None, True),
                         (False, "missing_portfolio_gate_evidence"))
        losing = gate_metrics(portfolio_return=-10.26)
        promoted, reason = paper._promotion_decision(self._candidate(), None, True, losing)
        self.assertFalse(promoted)
        self.assertEqual(reason, "portfolio_gate_no_go:holdout_portfolio_return_pct")
        unlocked = gate_metrics(lock=False)
        self.assertEqual(paper._promotion_decision(self._candidate(), None, True, unlocked),
                         (False, "portfolio_gate_insufficient_data:evidence_lock_complete"))

        live = AdaptiveTrainer(self.store, replace(LEARNING, mode="live"))
        promoted, reason = live._promotion_decision(self._candidate(), None, True)
        self.assertFalse(promoted)
        self.assertEqual(reason, "blocked_in_live_mode")

    def test_chronological_split_has_purge_gap(self):
        trainer = AdaptiveTrainer(self.store, replace(LEARNING, label_timeframe="1h", label_horizon_bars=12))
        start = 1_700_000_000_000
        frame = pd.DataFrame({
            "event_time_ms": [start + i * 3_600_000 for i in range(1000)],
            "label": [i % 2 for i in range(1000)],
        })
        train, calibration, test = trainer._chronological_split(frame)
        purge_ms = 12 * 3_600_000
        self.assertLess(int(train.event_time_ms.max()), int(calibration.event_time_ms.min()) - purge_ms)
        self.assertLess(int(calibration.event_time_ms.max()), int(test.event_time_ms.min()) - purge_ms)


if __name__ == "__main__":
    unittest.main()
