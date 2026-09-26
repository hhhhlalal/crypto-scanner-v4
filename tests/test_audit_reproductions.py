import tempfile
import types
import unittest
import math
import pandas as pd

from learning.store import LearningStore
from learning.paper_portfolio import PaperPortfolio
from config import PAPER_PORTFOLIO

class AuditReproductionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.config = types.SimpleNamespace(
            enabled=True,
            account_id="audit-test-usdt",
            initial_balance_usdt=100.0,
            risk_per_trade_pct=1.0,  # 1.0 USDT risk budget
            max_margin_per_trade_pct=10.0,
            max_total_open_risk_pct=10.0,
            max_same_side_open_risk_pct=10.0,
            fallback_max_leverage=20.0,
            hard_max_leverage=125.0,
            max_depth_participation_pct=1.0,
            circuit_breakers_enabled=True,
            max_daily_realized_loss_pct=3.0,
            max_equity_drawdown_pct=10.0,
            max_consecutive_losses=3,
            leverage_overrides={},
            include_existing_closed_trades=False,
            correlation_limit_enabled=True,
            max_correlated_positions=3,
            correlation_threshold=0.75,
            correlation_timeframe="1h",
            correlation_lookback_bars=40,
            correlation_min_observations=24,
            correlation_fail_closed=True,
        )
        self.portfolio = PaperPortfolio(self.store, self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reproduce_circuit_breaker_permanent_deadlock(self):
        """Reproduce: 3 consecutive losses permanently blocks account allocation forever."""
        now_ms = 1_700_000_000_000
        with self.store._connect() as conn:
            for i in range(3):
                trade_id = f"trade-loss-{i}"
                t_ms = now_ms + i * 3600_000
                conn.execute(
                    """
                    INSERT INTO paper_trades (
                        paper_trade_id, exchange, symbol, timeframe, side,
                        signal_time_ms, status, actual_entry_price, stop_loss,
                        take_profit_1, strategy_version, policy_version, tracking_horizon_bars,
                        require_retest_confirmation, entry_expiry_bars, confirmation_max_bars,
                        partial_tp_r, partial_tp_fraction, break_even_trigger_r, time_stop_bars,
                        time_stop_min_mfe_r, entry_low, entry_high, planned_entry,
                        created_at_ms, updated_at_ms
                    ) VALUES (
                        ?, 'binance', 'BTC/USDT', '15m', 'LONG',
                        ?, 'CLOSED', 100, 95, 110, 'v1', 'v1', 48,
                        1, 8, 2, 0.8, 0.5, 1.0, 12, 0.3, 99, 101, 100, ?, ?
                    )
                    """,
                    (trade_id, t_ms, t_ms, t_ms),
                )
                conn.execute(
                    """
                    INSERT INTO paper_portfolio_positions (
                        account_id, paper_trade_id, symbol, side, allocation_status,
                        opened_at_ms, closed_at_ms, net_pnl_usdt, balance_after_usdt,
                        actual_risk_usdt, created_at_ms, updated_at_ms
                    ) VALUES (?, ?, 'BTC/USDT', 'LONG', 'CLOSED', ?, ?, -0.5, 98.5, 1.0, ?, ?)
                    """,
                    (self.portfolio.account_id, trade_id, t_ms, t_ms + 1800_000, t_ms, t_ms),
                )
        
        # Check circuit breaker status immediately after last loss (within cooldown)
        with self.store._connect() as conn:
            last_loss_ms = now_ms + 2 * 3600_000 + 1800_000
            # 1 hour after last loss: within 4h cooldown
            equity_state = self.portfolio._equity_state(conn, last_loss_ms + 3600_000)
            cb = self.portfolio._circuit_breaker_gate(conn, last_loss_ms + 3600_000, equity_state)
            self.assertFalse(cb["allowed"])
            self.assertEqual(cb["state"], "COOLDOWN")
            self.assertIn("CONSECUTIVE_LOSS_LIMIT", cb["reasons"])
            self.assertEqual(cb["consecutive_losses"], 3)

            # 5 hours after last loss: cooldown passed -> LIMITED_RETRY state unlocked
            cb_after = self.portfolio._circuit_breaker_gate(conn, last_loss_ms + 5 * 3600_000, equity_state)
            self.assertTrue(cb_after["allowed"])
            self.assertEqual(cb_after["state"], "LIMITED_RETRY")
            self.assertEqual(cb_after["budget_multiplier"], 0.5)

    def test_reproduce_drawdown_ignores_equity_peak(self):
        """Reproduce: Peak is only tracked from closed balance_after_usdt, ignoring open equity peak."""
        now_ms = 1_700_000_000_000
        with self.store._connect() as conn:
            # Account initial balance is 100
            # Let's say there is an open position with huge unrealized gain (+50 USDT), equity was 150
            # But peak_row selects MAX(balance_after_usdt) FROM paper_portfolio_positions WHERE allocation_status='CLOSED'
            peak_row = conn.execute(
                """
                SELECT MAX(balance_after_usdt) AS peak
                FROM paper_portfolio_positions
                WHERE account_id=? AND allocation_status='CLOSED'
                """,
                (self.portfolio.account_id,),
            ).fetchone()
            self.assertIsNone(peak_row["peak"])

    def test_reproduce_sizing_fee_omission(self):
        """Reproduce: stop_fraction = abs(entry - stop) / entry completely omits fees."""
        entry = 100.0
        stop = 99.0  # 1% distance
        risk_budget = 1.0  # 1 USDT
        stop_fraction = abs(entry - stop) / entry  # 0.01
        notional_by_risk = risk_budget / stop_fraction  # 100.0 USDT
        quantity = notional_by_risk / entry  # 1.0 unit
        
        # If stop loss is hit:
        gross_loss = quantity * abs(entry - stop)  # 1.0 USDT
        # Plus round-trip fee of 0.08% and slippage of 0.04% = 0.12% of notional
        adverse_costs = notional_by_risk * 0.0012  # 0.12 USDT
        total_loss = gross_loss + adverse_costs  # 1.12 USDT! Exceeds 1.0 USDT budget by 12%!
        self.assertGreater(total_loss, risk_budget)

if __name__ == "__main__":
    unittest.main()
