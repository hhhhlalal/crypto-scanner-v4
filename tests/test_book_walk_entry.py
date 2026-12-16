"""Giá vào lệnh PAPER đi qua sổ lệnh khi vị thế lớn hơn mức giá tốt nhất."""

import json
import tempfile
import unittest
from dataclasses import replace

from learning.tracking.book_walk_entry import BOOK_WALK_MODEL, ladder_levels, plan_book_walk_entry

LADDER = {
    "best_bid": 99.99,
    "best_ask": 100.01,
    "ask_levels": [[100.01, 1.0], [100.05, 2.0], [100.10, 5.0], [100.50, 100.0]],
    "bid_levels": [[99.99, 1.0], [99.95, 2.0], [99.90, 5.0], [99.50, 100.0]],
}


class PlanTests(unittest.TestCase):
    def plan(self, **overrides):
        values = dict(side="LONG", touch_price=100.01, touch_quantity=1.0, quantity=0.5,
                      stop_loss=99.0, ladder=LADDER, max_slippage_bps=50.0)
        values.update(overrides)
        return plan_book_walk_entry(**values)

    def test_order_within_top_quantity_keeps_touch(self):
        self.assertEqual(self.plan()["status"], "TOUCH")

    def test_order_ten_times_top_quantity_fills_worse_than_ask(self):
        result = self.plan(quantity=10.0)
        self.assertEqual(result["status"], "BOOK_WALK")
        self.assertGreater(result["average_price"], 100.01)
        self.assertTrue(result["estimated"])

    def test_second_pass_keeps_stop_risk_within_touch_budget(self):
        quantity = 10.0
        result = self.plan(quantity=quantity)
        budget = quantity * (100.01 - 99.0)
        risk = result["quantity"] * (result["average_price"] - 99.0)
        self.assertLessEqual(risk, budget + 1e-9)
        self.assertLess(result["quantity"], quantity)

    def test_short_walks_bids(self):
        result = self.plan(side="SHORT", touch_price=99.99, quantity=6.0, stop_loss=101.0)
        self.assertEqual(result["status"], "BOOK_WALK")
        self.assertLess(result["average_price"], 99.99)

    def test_missing_depth_or_touch_quantity_keeps_old_behaviour(self):
        self.assertEqual(self.plan(quantity=10.0, ladder={})["status"], "NO_DEPTH")
        self.assertEqual(self.plan(quantity=10.0, touch_quantity=None)["status"], "NO_DEPTH")

    def test_slippage_cap_limits_quantity(self):
        # Trần 5 bps từ 100.01 => tối đa ~100.06: chỉ 1 + 2 đơn vị.
        result = self.plan(quantity=10.0, max_slippage_bps=5.0)
        self.assertEqual(result["status"], "BOOK_WALK")
        self.assertEqual(result["reason"], "partial_depth")
        self.assertLessEqual(result["quantity"], 3.0 + 1e-9)

    def test_quantity_step_rounds_down(self):
        result = self.plan(quantity=10.0, quantity_step=0.1)
        self.assertAlmostEqual(round(result["quantity"] / 0.1), result["quantity"] / 0.1)

    def test_ladder_is_shifted_to_current_touch(self):
        levels = ladder_levels(LADDER, "LONG", 101.01)
        self.assertAlmostEqual(levels[0][0], 100.05 * 101.01 / 100.01)
        self.assertTrue(all(price > 101.01 for price, _ in levels))


class LiveMatchingBookWalkTests(unittest.TestCase):
    stamp = 1_900_000_000_000

    def setUp(self):
        from config import PAPER_PORTFOLIO, PAPER_TRACKER
        from learning.paper_trade_tracker import PaperTradeTracker
        from learning.store import LearningStore
        from scanner.scalp_engine import ScalpRSISnapshot, ScalpSignal, ScalpTradePlan

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name + "/paper.db")
        account = replace(PAPER_PORTFOLIO, max_margin_per_trade_pct=100.0)
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER, portfolio_config=account)
        plan = ScalpTradePlan(side="LONG", entry=100, stop_loss=99, take_profit=101.5,
                              risk_reward=1.5, basis="test", entry_low=99.9, entry_high=100.1,
                              take_profit_2=103)
        signal = ScalpSignal(symbol="BTC/USDT", tide="BULLISH", rsi=ScalpRSISnapshot(),
                             ripple_confirmed=True, trade_plan=plan)
        self.tracker.register_scalp_setups(exchange="binance", scalp_signals=[signal], now_ms=self.stamp)

    def row(self, table="paper_trades"):
        with self.store._connect() as conn:
            return dict(conn.execute("SELECT * FROM " + table).fetchone())

    def set_ladder(self, ladder, observed_offset=0):
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET depth_ladder_json=?, order_book_observed_at_ms=?",
                         (json.dumps(ladder), self.stamp + observed_offset))

    def tick(self, ask_qty):
        return self.tracker.update_with_live_prices({"BTC/USDT": {
            "bid": 99.99, "ask": 100.01, "bid_qty": 1000.0, "ask_qty": ask_qty,
            "event_ms": self.stamp + 1, "update_id": 1, "source": "book_ws"}},
            now_ms=self.stamp + 1)

    def test_large_position_walks_book_and_stays_within_risk(self):
        # Tài khoản mặc định nhỏ, nên mức giá tốt nhất chỉ có 1e-7 đơn vị.
        self.set_ladder({**LADDER, "ask_levels": [[100.01, 1e-7], [100.05, 2e-6], [100.10, 1.0]]})
        self.assertEqual(self.tick(1e-7)["filled"], 1)
        trade = self.row()
        position = self.row("paper_portfolio_positions")
        self.assertEqual(trade["entry_fill_model"], BOOK_WALK_MODEL)
        self.assertGreater(trade["actual_entry_price"], 100.01)
        self.assertAlmostEqual(position["entry_price"], trade["actual_entry_price"])
        self.assertLessEqual(position["total_risk_at_stop_usdt"], position["risk_budget_usdt"] + 1e-6)
        self.assertEqual(trade["execution_model"], "bid-ask-single-entry-v1")

    def test_without_ladder_fill_stays_at_ask(self):
        self.assertEqual(self.tick(1e-7)["filled"], 1)
        trade = self.row()
        self.assertEqual(trade["actual_entry_price"], 100.01)
        self.assertEqual(trade["entry_fill_model"], "touch")

    def test_stale_ladder_is_not_used(self):
        self.set_ladder(LADDER, observed_offset=-3_600_000)
        self.tick(1e-7)
        self.assertEqual(self.row()["actual_entry_price"], 100.01)


if __name__ == "__main__":
    unittest.main()
