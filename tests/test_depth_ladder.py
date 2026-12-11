"""Bậc độ sâu sổ lệnh theo bps và imbalance trên khoảng giá chung."""

import json
import sqlite3
import tempfile
import unittest

from liquidity_engine import (
    DEPTH_LADDER_BANDS_BPS,
    analyze_order_book,
    build_depth_ladder,
    common_range_imbalance,
)


class DepthLadderTests(unittest.TestCase):
    def test_cumulative_notional_by_band_from_touch(self):
        bids = [[100.0, 1.0], [99.95, 1.0], [99.0, 1.0]]
        asks = [[100.1, 1.0], [100.2, 2.0], [102.0, 1.0]]
        ladder = build_depth_ladder(bids, asks, bands_bps=(5, 10, 100, 200))
        # Bid: 5bps từ 100 => >= 99.95 gồm 2 mức; 100bps => >= 99 gồm cả 3.
        self.assertAlmostEqual(ladder["bid_cum_notional"][0], 100.0 + 99.95)
        self.assertAlmostEqual(ladder["bid_cum_notional"][2], 100.0 + 99.95 + 99.0)
        # Ask: 10bps từ 100.1 => <= 100.2001 gồm 100.1 và 100.2.
        self.assertAlmostEqual(ladder["ask_cum_notional"][1], 100.1 + 2 * 100.2)
        self.assertAlmostEqual(ladder["ask_cum_notional"][3], 100.1 + 2 * 100.2 + 102.0)
        self.assertAlmostEqual(ladder["bid_reach_bps"], 100.0)
        self.assertAlmostEqual(ladder["ask_reach_bps"], (102.0 - 100.1) / 100.1 * 1e4)
        self.assertEqual(ladder["bid_levels"][0], [100.0, 1.0])
        self.assertEqual(ladder["ask_levels"][0], [100.1, 1.0])

    def test_ladder_is_non_decreasing_and_json_safe(self):
        bids = [[100 - i * 0.05, 1 + i] for i in range(60)]
        asks = [[100.05 + i * 0.05, 1 + i] for i in range(60)]
        ladder = build_depth_ladder(bids, asks)
        self.assertEqual(len(ladder["bid_cum_notional"]), len(DEPTH_LADDER_BANDS_BPS))
        for side in ("bid_cum_notional", "ask_cum_notional"):
            values = ladder[side]
            self.assertEqual(values, sorted(values))
        self.assertEqual(len(ladder["bid_levels"]), 20)
        json.dumps(ladder)

    def test_crossed_or_empty_book_gives_empty_ladder(self):
        self.assertEqual(build_depth_ladder([], [[1, 1]]), {})
        self.assertEqual(build_depth_ladder([[101, 1]], [[100, 1]]), {})


class CommonRangeImbalanceTests(unittest.TestCase):
    def test_deeper_side_is_clipped_to_shared_range(self):
        mid = 100.0
        # Bid phủ tới 1%, ask chỉ phủ 0.2%. Phần bid xa hơn 0.2% bị bỏ.
        bids = [(99.9, 1.0), (99.0, 50.0)]
        asks = [(100.1, 1.0), (100.2, 1.0)]
        range_bps, imbalance = common_range_imbalance(bids, asks, mid)
        self.assertAlmostEqual(range_bps, 20.0)
        bid_total = 99.9
        ask_total = 100.1 + 100.2
        self.assertAlmostEqual(imbalance, (bid_total - ask_total) / (bid_total + ask_total))

    def test_analyze_keeps_old_imbalance_and_adds_common_one(self):
        book = {
            "bids": [[99.9, 1.0], [99.0, 50.0]],
            "asks": [[100.1, 1.0], [100.2, 1.0]],
            "timestamp": 1,
        }
        liquidity = analyze_order_book("TEST/USDT", book, depth_range_pct=0.05)
        self.assertIsNotNone(liquidity)
        # Cách cũ: bid rất dày vì phủ xa hơn.
        self.assertGreater(liquidity.imbalance, 0.8)
        # Cách mới: trên khoảng chung, ask nhiều hơn.
        self.assertLess(liquidity.imbalance_common_range, 0.0)
        self.assertAlmostEqual(liquidity.common_range_bps, 20.0)
        self.assertEqual(liquidity.depth_ladder["version"], 1)


class SchemaTests(unittest.TestCase):
    def test_paper_trades_has_ladder_columns(self):
        from learning.store import LearningStore

        with tempfile.TemporaryDirectory() as tmp:
            store = LearningStore(f"{tmp}/learning.db")
            del store
            conn = sqlite3.connect(f"{tmp}/learning.db")
            try:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
            finally:
                conn.close()
        self.assertIn("depth_ladder_json", columns)
        self.assertIn("order_book_imbalance_common_at_signal", columns)


if __name__ == "__main__":
    unittest.main()
