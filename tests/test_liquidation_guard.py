"""Giá thanh lý isolated phải nằm sau stop trong sizing PAPER."""

import unittest

from learning.portfolio.perpetual_risk import (
    isolated_liquidation_price,
    min_margin_fraction_for_stop,
    stop_before_liquidation,
)
from learning.risk_engine import RiskEngine

ACCOUNT = {"realized_balance_usdt": 1000.0, "equity_usdt": 1000.0,
           "risk_equity_usdt": 1000.0, "reserved_margin_usdt": 0.0,
           "free_margin_usdt": 1000.0}


def size(side="LONG", entry=100.0, stop=99.0, **overrides):
    values = dict(symbol="BTC/USDT", side=side, entry_price=entry, stop_loss=stop,
                  account_snapshot=dict(ACCOUNT), risk_per_trade_pct=1.0,
                  max_margin_per_trade_pct=1.0, max_leverage_allowed=125.0,
                  fee_bps_per_side=0.0, slippage_bps_per_side=0.0)
    values.update(overrides)
    return RiskEngine.calculate_trade_risk(**values)


class LiquidationMathTests(unittest.TestCase):
    def test_long_and_short_liquidation_price_by_hand(self):
        # LONG 1 đơn vị @100, margin 10, rate 0.5%:
        # P = (100 - 10) / (1 - 0.005) = 90.452...
        self.assertAlmostEqual(isolated_liquidation_price("LONG", 100, 1, 10, 0.005), 90 / 0.995)
        # SHORT: P = (10 + 100) / 1.005 = 109.45...
        self.assertAlmostEqual(isolated_liquidation_price("SHORT", 100, 1, 10, 0.005), 110 / 1.005)

    def test_fully_funded_long_has_no_liquidation(self):
        self.assertIsNone(isolated_liquidation_price("LONG", 100, 1, 100, 0.0))

    def test_min_margin_fraction(self):
        self.assertAlmostEqual(min_margin_fraction_for_stop(0.01, 0.005, 0.001), 0.01 + 0.005 * 1.01 + 0.001)
        with self.assertRaises(ValueError):
            min_margin_fraction_for_stop(-0.01, 0.005)

    def test_stop_before_liquidation(self):
        self.assertTrue(stop_before_liquidation("LONG", 99, 98))
        self.assertFalse(stop_before_liquidation("LONG", 97, 98))
        self.assertTrue(stop_before_liquidation("SHORT", 101, 102))
        self.assertTrue(stop_before_liquidation("SHORT", 101, None))


class SizingGuardTests(unittest.TestCase):
    def test_default_one_percent_risk_and_margin_would_liquidate_before_stop(self):
        # Không bật guard: 1% rủi ro với stop 1% => notional 1000, margin 10,
        # đòn bẩy 100x. Giá thanh lý nằm TRƯỚC stop 99.
        unguarded = size()
        self.assertEqual(unguarded.status, "APPROVED")
        liq = isolated_liquidation_price(
            "LONG", 100.0, unguarded.quantity, unguarded.margin_required_usdt, 0.005)
        self.assertGreater(liq, 99.0)

    def test_guard_shrinks_position_so_liquidation_is_beyond_stop(self):
        for side, stop in (("LONG", 99.0), ("SHORT", 101.0)):
            guarded = size(side=side, stop=stop, maintenance_margin_rate_pct=0.5,
                           liquidation_buffer_bps=10)
            self.assertEqual(guarded.status, "APPROVED", side)
            self.assertIsNotNone(guarded.liquidation_price)
            self.assertTrue(stop_before_liquidation(side, stop, guarded.liquidation_price), side)
            # margin/notional >= 1% + 0.5% * 1.01 + 0.1%
            self.assertGreaterEqual(
                guarded.margin_required_usdt / guarded.notional_usdt, 0.01605 - 1e-12)
            self.assertLessEqual(guarded.margin_required_usdt, 10.0 + 1e-9)
            self.assertIn("Sizing constrained so liquidation stays beyond the stop", guarded.reasons)

    def test_guard_does_not_change_sizing_when_margin_is_ample(self):
        plain = size(max_margin_per_trade_pct=100.0)
        guarded = size(max_margin_per_trade_pct=100.0, maintenance_margin_rate_pct=0.5,
                       liquidation_buffer_bps=10)
        self.assertAlmostEqual(plain.quantity, guarded.quantity)
        self.assertTrue(stop_before_liquidation("LONG", 99.0, guarded.liquidation_price))

    def test_wide_short_stop_with_small_buffer_still_liquidates_after_stop(self):
        # Với đệm 0 thì giá thanh lý trùng đúng stop và lệnh bị từ chối (an toàn).
        guarded = size(side="SHORT", stop=110.0, maintenance_margin_rate_pct=1.0,
                       liquidation_buffer_bps=1)
        self.assertEqual(guarded.status, "APPROVED")
        self.assertTrue(stop_before_liquidation("SHORT", 110.0, guarded.liquidation_price))

    def test_invalid_maintenance_rate_rejects(self):
        self.assertEqual(size(maintenance_margin_rate_pct=150).status, "REJECTED_INVALID_INPUT")

    def test_paper_config_passes_guard_settings(self):
        from types import SimpleNamespace
        from learning.portfolio.sizing import calculate_sizing

        config = SimpleNamespace(risk_per_trade_pct=1.0, max_margin_per_trade_pct=1.0,
                                 fallback_max_leverage=125.0, hard_max_leverage=125.0,
                                 max_depth_participation_pct=100.0,
                                 liquidation_guard_enabled=True,
                                 maintenance_margin_rate_pct=1.0, liquidation_buffer_bps=10.0)
        costs = SimpleNamespace(fee_bps_per_side=0.0, slippage_bps_per_side=0.0,
                                funding_bps_per_8h=0.0)
        trade = {"symbol": "BTC/USDT", "side": "LONG", "planned_entry": 100.0,
                 "stop_loss": 99.0, "tracking_horizon_bars": 0, "timeframe": "5m"}
        result, _ = calculate_sizing(config, costs, trade, dict(ACCOUNT))
        self.assertEqual(result.status, "APPROVED")
        self.assertAlmostEqual(result.maintenance_margin_rate, 0.01)
        self.assertTrue(stop_before_liquidation("LONG", 99.0, result.liquidation_price))



class DefaultMarginTests(unittest.TestCase):
    def test_default_margin_keeps_full_risk_at_one_percent_stop(self):
        from config import PAPER_PORTFOLIO

        self.assertEqual(PAPER_PORTFOLIO.max_margin_per_trade_pct, 2.2)
        result = size(
            max_margin_per_trade_pct=PAPER_PORTFOLIO.max_margin_per_trade_pct,
            maintenance_margin_rate_pct=PAPER_PORTFOLIO.maintenance_margin_rate_pct,
            liquidation_buffer_bps=PAPER_PORTFOLIO.liquidation_buffer_bps,
        )
        self.assertEqual(result.status, "APPROVED")
        self.assertAlmostEqual(result.risk_pct_of_equity, 1.0)
        self.assertLess(result.liquidation_price, 99.0)


if __name__ == "__main__":
    unittest.main()
