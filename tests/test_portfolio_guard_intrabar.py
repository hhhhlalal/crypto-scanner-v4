import tempfile
import types
import unittest

import pandas as pd

from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from market.correlation import compute_correlation, exposure_correlation


class PortfolioGuardIntrabarTests(unittest.TestCase):
    start_ms = 1_900_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.tracker_config = types.SimpleNamespace(
            enabled=True,
            timeframe="15m",
            horizon_bars=48,
            max_active_per_symbol=1,
            board_waiting_limit=100,
            board_position_limit=100,
            board_recent_events_limit=20,
            board_mark_stale_seconds=900,
            intrabar_alert_enabled=True,
            intrabar_alert_interval_seconds=45,
            intrabar_alert_max_symbols=100,
        )
        self.policy = types.SimpleNamespace(
            policy_version="guard-test-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=8,
            confirmation_max_bars=2,
            partial_tp_r=0.8,
            partial_tp_fraction=0.5,
            break_even_trigger_r=1.0,
            time_stop_bars=12,
            time_stop_min_mfe_r=0.3,
        )
        self.learning_config = types.SimpleNamespace(
            fee_bps_per_side=4.0,
            slippage_bps_per_side=2.0,
            funding_bps_per_8h=1.0,
        )
        self.account_config = types.SimpleNamespace(
            enabled=True,
            account_id="guard-test-usdt",
            initial_balance_usdt=100.0,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=1.0,
            max_total_open_risk_pct=4.0,
            max_same_side_open_risk_pct=3.0,
            fallback_max_leverage=20.0,
            hard_max_leverage=125.0,
            include_existing_closed_trades=False,
            correlation_limit_enabled=True,
            max_correlated_positions=3,
            correlation_threshold=0.75,
            correlation_timeframe="1h",
            correlation_lookback_bars=40,
            correlation_min_observations=24,
        )
        self.tracker = PaperTradeTracker(
            self.store,
            self.tracker_config,
            self.policy,
            self.learning_config,
            self.account_config,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _score(self, symbol, side="LONG"):
        stop, target, verdict = (
            (98.0, 104.0, "STRONG_BULLISH")
            if side == "LONG"
            else (102.0, 96.0, "STRONG_BEARISH")
        )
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
                current_price=100.0,
            ),
            ml_features={"trend_score": 70.0},
            setup_score=80.0,
            setup_grade="A",
            total_score=80.0 if side == "LONG" else 20.0,
            verdict=verdict,
            funding_rate=0.0,
            funding_rate_mean=0.0,
            funding_interval_hours=8.0,
            next_funding_time_ms=None,
            mark_index_basis_pct=0.0,
            max_leverage=20.0,
        )

    def _register_open(self, symbol, side="LONG"):
        ta = types.SimpleNamespace(
            as_of_ms=self.start_ms,
            last_close=100.0,
            atr_primary=1.0,
        )
        result = self.tracker.register_setups(
            exchange="binance",
            setups=[self._score(symbol, side)],
            ta_by_symbol={symbol: ta},
            strategy_version="guard-strategy-v1",
            timeframe="15m",
        )
        trade_id = result["new_setups"][0]["paper_trade_id"]
        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades
                SET status='OPEN', fill_time_ms=?, confirmation_time_ms=?,
                    actual_entry_price=100.0, active_stop=stop_loss,
                    live_mark_price=100.0, live_mark_time_ms=?,
                    live_mark_source='ticker_last'
                WHERE paper_trade_id=?
                """,
                (self.start_ms, self.start_ms, self.start_ms, trade_id),
            )
        return trade_id

    def _append_correlated_bars(self, symbols):
        index = pd.to_datetime(
            [self.start_ms - (40 - i) * 3_600_000 for i in range(41)],
            unit="ms",
            utc=True,
        )
        close = [90.0 + i * 0.3 + (i % 3) * 0.05 for i in range(41)]
        for symbol in symbols:
            frame = pd.DataFrame(
                {
                    "open": close,
                    "high": [value + 0.2 for value in close],
                    "low": [value - 0.2 for value in close],
                    "close": close,
                    "volume": [1_000.0] * len(close),
                },
                index=index,
            )
            self.store.append_bars("binance", symbol, "1h", frame)

    def test_correlation_aligns_timestamps_and_side_adjusts_exposure(self):
        left = pd.Series(
            [100, 101, 103, 102],
            index=pd.to_datetime([1, 2, 3, 4], unit="h", utc=True),
        )
        right = pd.Series(
            [200, 202, 206, 204],
            index=pd.to_datetime([1, 2, 3, 4], unit="h", utc=True),
        )
        corr = compute_correlation(left, right, 3, min_observations=3)
        self.assertAlmostEqual(corr, 1.0)
        self.assertAlmostEqual(exposure_correlation(corr, "LONG", "LONG"), 1.0)
        self.assertAlmostEqual(exposure_correlation(corr, "LONG", "SHORT"), -1.0)

    def test_fourth_correlated_long_is_observation_only(self):
        symbols = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"]
        self._append_correlated_bars(symbols)
        for symbol in symbols:
            self._register_open(symbol)

        result = self.tracker.portfolio.sync()
        self.assertEqual(result["opened"], 3)
        self.assertEqual(result["blocked_correlation"], 1)
        snapshot = self.tracker.portfolio.snapshot()
        self.assertEqual(snapshot["open_positions"], 3)
        self.assertEqual(snapshot["correlation_blocked_positions"], 1)

        board = self.tracker.active_board(now_ms=self.start_ms)
        self.assertEqual(len(board["positions"]), 4)
        self.assertEqual(board["portfolio_allocated_open"], 3)
        self.assertEqual(board["portfolio_observation_only_open"], 1)
        blocked = [
            row
            for row in board["positions"]
            if row["account_allocation_status"] == "BLOCKED_CORRELATION"
        ]
        self.assertEqual(len(blocked), 1)
        self.assertFalse(blocked[0]["account_funded"])
        self.assertTrue(blocked[0]["entry_fill_confirmed"])

    def test_total_risk_budget_scales_then_blocks_same_side_positions(self):
        self.account_config.correlation_limit_enabled = False
        self.account_config.max_margin_per_trade_pct = 5.0
        self.account_config.max_total_open_risk_pct = 1.2
        self.account_config.max_same_side_open_risk_pct = 1.2
        for symbol in ("BTC/USDT", "ETH/USDT", "SOL/USDT"):
            self._register_open(symbol)

        result = self.tracker.portfolio.sync()
        self.assertEqual(result["opened"], 2)
        self.assertEqual(result["blocked_portfolio_risk"], 1)

        snapshot = self.tracker.portfolio.snapshot()
        # P0.6: the second position sizes from equity that already carries the
        # first position's entry cost, so the 1.2% cap is on slightly less.
        from learning.portfolio.account_ledger import incurred_entry_cost_usdt
        with self.store._connect() as conn:
            first = conn.execute(
                """SELECT p.notional_usdt, t.entry_fill_model FROM paper_portfolio_positions p
                   JOIN paper_trades t USING(paper_trade_id)
                   WHERE p.allocation_status='OPEN' ORDER BY p.created_at_ms, p.rowid LIMIT 1""").fetchone()
        equity = 100.0 - incurred_entry_cost_usdt(first, self.tracker.learning_config)
        self.assertAlmostEqual(snapshot["open_risk_usdt"], 0.012 * equity, places=6)
        self.assertEqual(snapshot["portfolio_risk_scaled_positions"], 1)
        self.assertEqual(snapshot["portfolio_risk_blocked_positions"], 1)
        risks = sorted(row["total_risk_at_stop_usdt"] for row in snapshot["positions"])
        self.assertAlmostEqual(risks[0], 0.012 * equity - 1.0, places=6)
        self.assertAlmostEqual(risks[1], 1.0, places=6)

        board = self.tracker.active_board(now_ms=self.start_ms)
        self.assertEqual(len(board["positions"]), 3)
        self.assertEqual(board["portfolio_allocated_open"], 2)
        self.assertEqual(board["portfolio_observation_only_open"], 1)
        blocked = next(
            row
            for row in board["positions"]
            if row["account_allocation_status"] == "BLOCKED_PORTFOLIO_RISK"
        )
        self.assertIn("HẾT NGÂN SÁCH", blocked["account_allocation_label"])

    def test_correlation_history_excludes_candle_not_closed_at_fill(self):
        symbol = "BTC/USDT"
        self._append_correlated_bars([symbol])
        with self.store._connect() as conn:
            series = self.tracker.portfolio._close_series(
                conn,
                exchange="binance",
                symbol=symbol,
                timeframe="1h",
                as_of_ms=self.start_ms,
                lookback=40,
            )
        self.assertNotIn(self.start_ms, series.index)
        self.assertEqual(int(series.index.max()), self.start_ms - 3_600_000)

    def test_intrabar_touch_is_idempotent_and_does_not_close_trade(self):
        symbol = "BTC/USDT"
        trade_id = self._register_open(symbol)
        candle = {
            (symbol, "15m"): {
                "symbol": symbol,
                "timeframe": "15m",
                "open_time_ms": self.start_ms,
                "observed_at_ms": self.start_ms + 60_000,
                "high": 104.2,
                "low": 99.5,
                "close": 103.8,
            }
        }
        first = self.tracker.record_intrabar_extremes(candle)
        second = self.tracker.record_intrabar_extremes(candle)
        self.assertEqual(first["alerts_created"], 1)
        self.assertEqual(second["alerts_created"], 0)
        self.assertEqual(first["alerts"][0]["alert_type"], "TP1_TOUCH")

        with self.store._connect() as conn:
            trade = conn.execute(
                "SELECT status, last_mark_price, live_mark_source FROM paper_trades WHERE paper_trade_id=?",
                (trade_id,),
            ).fetchone()
        self.assertEqual(trade["status"], "OPEN")
        self.assertIsNone(trade["last_mark_price"])
        self.assertEqual(trade["live_mark_source"], "intrabar_kline")

        board = self.tracker.active_board(now_ms=self.start_ms + 60_000)
        position = board["positions"][0]
        self.assertEqual(
            position["latest_intrabar_alert"]["state"], "PROVISIONAL"
        )

        with self.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades SET status='TP1', exit_time_ms=?, exit_price=104.0
                WHERE paper_trade_id=?
                """,
                (self.start_ms + 900_000, trade_id),
            )
        reconciled = self.tracker._reconcile_intrabar_alerts()
        self.assertEqual(reconciled["confirmed"], 1)
        alerts = self.tracker.intrabar_alerts(paper_trade_id=trade_id)
        self.assertEqual(alerts[0]["state"], "CONFIRMED")


if __name__ == "__main__":
    unittest.main()
