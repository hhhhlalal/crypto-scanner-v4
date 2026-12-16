"""Giá khớp khi đi qua sổ lệnh, kiểm bằng sổ lệnh tính tay."""

import math
import unittest

from learning.execution.book_fill import (
    FULL,
    PARTIAL,
    REJECT,
    mid_from_book,
    normalize_levels,
    walk_book,
    walk_order_book,
)

ASKS = [[100.0, 1.0], [101.0, 2.0], [102.0, 5.0]]
BIDS = [[99.0, 1.0], [98.0, 2.0], [97.0, 5.0]]


class WalkBookTests(unittest.TestCase):
    def test_small_long_fills_at_touch(self):
        fill = walk_book(ASKS, "LONG", quantity=0.5)
        self.assertEqual(fill.status, FULL)
        self.assertAlmostEqual(fill.average_price, 100.0)
        self.assertAlmostEqual(fill.slippage_bps_vs_touch, 0.0)
        self.assertEqual(fill.levels_used, 1)

    def test_long_walks_several_levels(self):
        # 1 @100 + 2 @101 = 302 cho 3 đơn vị => 100.666...
        fill = walk_book(ASKS, "LONG", quantity=3.0)
        self.assertEqual(fill.status, FULL)
        self.assertAlmostEqual(fill.average_price, 302.0 / 3.0)
        self.assertAlmostEqual(fill.worst_price, 101.0)
        self.assertAlmostEqual(fill.slippage_bps_vs_touch, (302.0 / 3.0 - 100.0) / 100.0 * 1e4)
        self.assertEqual(fill.levels_used, 2)

    def test_short_walks_bids_downwards_and_slippage_is_positive(self):
        # 1 @99 + 1 @98 => 98.5, xấu hơn touch 99 với lệnh bán.
        fill = walk_book(BIDS, "SHORT", quantity=2.0)
        self.assertEqual(fill.status, FULL)
        self.assertAlmostEqual(fill.average_price, 98.5)
        self.assertGreater(fill.slippage_bps_vs_touch, 0.0)
        self.assertAlmostEqual(fill.slippage_bps_vs_touch, 0.5 / 99.0 * 1e4)

    def test_notional_target(self):
        # 100 USDT ở 100 + 101 USDT ở 101 = 201 USDT cho 2 đơn vị.
        fill = walk_book(ASKS, "LONG", notional=201.0)
        self.assertEqual(fill.status, FULL)
        self.assertAlmostEqual(fill.filled_quantity, 2.0)
        self.assertAlmostEqual(fill.filled_notional, 201.0)
        self.assertAlmostEqual(fill.average_price, 100.5)

    def test_book_exhausted_is_partial(self):
        fill = walk_book(ASKS, "LONG", quantity=10.0)
        self.assertEqual(fill.status, PARTIAL)
        self.assertEqual(fill.reason, "book_exhausted")
        self.assertAlmostEqual(fill.filled_quantity, 8.0)
        self.assertAlmostEqual(fill.fill_ratio, 0.8)

    def test_slippage_limit_stops_before_far_levels(self):
        # Trần 150 bps từ 100 => tối đa 101.5, mức 102 bị bỏ.
        fill = walk_book(ASKS, "LONG", quantity=5.0, max_slippage_bps=150)
        self.assertEqual(fill.status, PARTIAL)
        self.assertEqual(fill.reason, "slippage_limit")
        self.assertAlmostEqual(fill.filled_quantity, 3.0)
        self.assertAlmostEqual(fill.limit_price, 101.5)

    def test_level_exactly_at_limit_is_allowed(self):
        fill = walk_book(ASKS, "LONG", quantity=3.0, max_slippage_bps=100)
        self.assertEqual(fill.status, FULL)

    def test_empty_or_invalid_book_rejects(self):
        self.assertEqual(walk_book([], "LONG", quantity=1.0).status, REJECT)
        self.assertEqual(
            walk_book([[0, 1], ["x", 2], [float("nan"), 1]], "LONG", quantity=1.0).reason,
            "empty_book",
        )
        self.assertEqual(walk_book(ASKS, "LONG", quantity=0.0).reason, "invalid_size")

    def test_requires_exactly_one_size(self):
        with self.assertRaises(ValueError):
            walk_book(ASKS, "LONG")
        with self.assertRaises(ValueError):
            walk_book(ASKS, "LONG", quantity=1.0, notional=100.0)
        with self.assertRaises(ValueError):
            walk_book(ASKS, "FLAT", quantity=1.0)

    def test_unsorted_and_duplicate_levels_are_normalized(self):
        levels = [[102.0, 5.0], [100.0, 0.5], [101.0, 2.0], [100.0, 0.5]]
        self.assertEqual(normalize_levels(levels, "LONG")[0], (100.0, 1.0))
        fill = walk_book(levels, "LONG", quantity=3.0)
        self.assertAlmostEqual(fill.average_price, 302.0 / 3.0)

    def test_order_ten_times_touch_fills_worse_than_ask(self):
        fill = walk_book(ASKS, "LONG", quantity=ASKS[0][1] * 10)
        self.assertGreater(fill.average_price, ASKS[0][0])


class OrderBookHelperTests(unittest.TestCase):
    def test_mid_and_ccxt_shape(self):
        book = {"bids": BIDS, "asks": ASKS}
        self.assertAlmostEqual(mid_from_book(BIDS, ASKS), 99.5)
        fill = walk_order_book(book, "LONG", quantity=1.0)
        self.assertAlmostEqual(fill.mid_price, 99.5)
        self.assertAlmostEqual(fill.slippage_bps_vs_mid, 0.5 / 99.5 * 1e4)
        sell = walk_order_book(book, "SHORT", quantity=1.0)
        self.assertAlmostEqual(sell.average_price, 99.0)

    def test_crossed_book_has_no_mid(self):
        self.assertIsNone(mid_from_book([[101, 1]], [[100, 1]]))

    def test_to_dict_is_plain(self):
        data = walk_book(ASKS, "LONG", quantity=1.0).to_dict()
        self.assertEqual(data["status"], FULL)
        self.assertTrue(all(not isinstance(v, float) or math.isfinite(v)
                            for v in data.values() if v is not None))


if __name__ == "__main__":
    unittest.main()
