import unittest
import types
from learning.risk_engine import RiskEngine, RiskCalculationResult

class QuantRiskEngineTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "realized_balance_usdt": 100.0,
            "equity_usdt": 105.0,
            "risk_equity_usdt": 100.0,
            "reserved_margin_usdt": 0.0,
            "free_margin_usdt": 100.0,
            "remaining_total_open_risk_usdt": 4.0,
            "remaining_same_side_open_risk_usdt": 3.0,
        }
        self.rules = {
            "price_tick": 0.1,
            "quantity_step": 0.001,
            "min_quantity": 0.001,
            "max_quantity": 1000.0,
            "min_notional": 5.0,
            "max_notional": 100000.0,
            "contract_size": 1.0,
        }

    def test_fee_and_slippage_included_in_sizing(self):
        """Verify that total risk at stop (stop risk + adverse costs) never exceeds risk budget."""
        result = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="LONG",
            entry_price=100.0,
            stop_loss=98.0,  # 2 USDT stop loss distance
            account_snapshot=self.snapshot,
            risk_per_trade_pct=1.0,  # 1.0 USDT risk budget
            max_margin_per_trade_pct=10.0,
            fee_bps_per_side=4.0,
            slippage_bps_per_side=2.0,
            exchange_rules=self.rules,
        )
        self.assertEqual(result.status, "APPROVED")
        self.assertAlmostEqual(result.risk_budget_usdt, 1.0)
        # Total risk at stop MUST NOT exceed risk budget
        self.assertLessEqual(result.total_risk_at_stop_usdt, result.risk_budget_usdt + 1e-6)
        # Estimated costs must be strictly positive
        self.assertGreater(result.estimated_costs_usdt, 0.0)
        # Stop loss + costs = total risk
        self.assertAlmostEqual(
            result.total_risk_at_stop_usdt,
            result.stop_risk_usdt + result.estimated_costs_usdt,
            places=5
        )
        # Net breakeven must be strictly above entry for LONG
        self.assertGreater(result.net_breakeven_price, result.entry_price)
        self.assertEqual(result.gross_breakeven_price, result.entry_price)

    def test_short_trade_sizing_and_net_breakeven(self):
        result = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="SHORT",
            entry_price=100.0,
            stop_loss=102.0,  # 2 USDT stop loss distance
            account_snapshot=self.snapshot,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=10.0,
            fee_bps_per_side=4.0,
            slippage_bps_per_side=2.0,
            exchange_rules=self.rules,
        )
        self.assertEqual(result.status, "APPROVED")
        self.assertLessEqual(result.total_risk_at_stop_usdt, result.risk_budget_usdt + 1e-6)
        # Net breakeven must be strictly below entry for SHORT
        self.assertLess(result.net_breakeven_price, result.entry_price)

    def test_rejection_on_invalid_geometry(self):
        # LONG with stop >= entry
        res_long = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="LONG",
            entry_price=100.0,
            stop_loss=101.0,
            account_snapshot=self.snapshot,
        )
        self.assertEqual(res_long.status, "REJECTED_INVALID_GEOMETRY")

        # SHORT with stop <= entry
        res_short = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="SHORT",
            entry_price=100.0,
            stop_loss=99.0,
            account_snapshot=self.snapshot,
        )
        self.assertEqual(res_short.status, "REJECTED_INVALID_GEOMETRY")

    def test_rejection_below_min_notional(self):
        rules = dict(self.rules, min_notional=1000.0)  # Requires at least 1000 USDT notional
        result = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="LONG",
            entry_price=100.0,
            stop_loss=98.0,
            account_snapshot=self.snapshot,  # budget is 1.0 USDT -> notional ~47 USDT
            exchange_rules=rules,
        )
        self.assertEqual(result.status, "REJECTED_BELOW_MIN_NOTIONAL")

    def test_effective_leverage_is_not_defaulted_to_max(self):
        """Verify leverage is only as high as necessary, not blindly max leverage."""
        snap = dict(self.snapshot, free_margin_usdt=100.0)
        result = RiskEngine.calculate_trade_risk(
            symbol="BTC/USDT",
            side="LONG",
            entry_price=100.0,
            stop_loss=98.0,
            account_snapshot=snap,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=50.0,  # margin budget is 50 USDT
            max_leverage_allowed=20.0,
            exchange_rules=self.rules,
        )
        self.assertEqual(result.status, "APPROVED")
        # Notional is ~47 USDT, margin budget is 50 USDT -> effective leverage should be 1.0x!
        self.assertEqual(result.effective_leverage, 1.0)
        self.assertEqual(result.max_leverage_allowed, 20.0)

    def test_preview_and_execution_consistency(self):
        """Preview and execution produce identical sizing when given same inputs."""
        preview = RiskEngine.calculate_trade_risk(
            symbol="ETH/USDT",
            side="LONG",
            entry_price=2000.0,
            stop_loss=1960.0,
            account_snapshot=self.snapshot,
            is_preview=True,
            exchange_rules=self.rules,
        )
        execution = RiskEngine.calculate_trade_risk(
            symbol="ETH/USDT",
            side="LONG",
            entry_price=2000.0,
            stop_loss=1960.0,
            account_snapshot=self.snapshot,
            is_preview=False,
            exchange_rules=self.rules,
        )
        self.assertEqual(preview.status, execution.status)
        self.assertEqual(preview.quantity, execution.quantity)
        self.assertEqual(preview.notional_usdt, execution.notional_usdt)
        self.assertEqual(preview.total_risk_at_stop_usdt, execution.total_risk_at_stop_usdt)
        self.assertTrue(preview.is_preview)
        self.assertFalse(execution.is_preview)

if __name__ == "__main__":
    unittest.main()
