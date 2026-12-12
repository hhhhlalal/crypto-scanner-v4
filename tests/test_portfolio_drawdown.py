"""Equity danh mục theo sự kiện: lệnh chồng thời gian, trần vị thế, thứ tự thoát."""

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from tests._gate_fixtures import gate_metrics
from learning.backtest import (
    PORTFOLIO_METRICS_VERSION,
    CostModel,
    event_portfolio_metrics,
    evaluate_probability_signals,
)

HOUR = 3_600_000


class EventPortfolioMetricsTests(unittest.TestCase):
    def test_sequential_trades_compound_like_before_with_full_position(self):
        result = event_portfolio_metrics(
            [0, 2 * HOUR], [HOUR, 3 * HOUR], [10.0, -10.0], max_open_positions=1
        )
        # 1.0 -> 1.10 -> 0.99
        self.assertAlmostEqual(result["cumulative_return_pct"], -1.0, places=9)
        self.assertAlmostEqual(result["max_drawdown_pct"], -10.0, places=9)
        self.assertEqual(result["accepted_trades"], 2)
        self.assertEqual(result["skipped_by_capacity"], 0)
        self.assertEqual(result["max_concurrent_trades"], 1)
        self.assertEqual(result["portfolio_metrics_version"], PORTFOLIO_METRICS_VERSION)

    def test_overlapping_losses_stack_into_one_drawdown(self):
        # Ba lệnh mở chồng nhau, mỗi lệnh 1/4 equity, đều lỗ 8%.
        # Không lệnh nào thoát trước khi lệnh sau mở, nên stake đều = 0.25.
        result = event_portfolio_metrics(
            [0, HOUR, 2 * HOUR],
            [10 * HOUR, 11 * HOUR, 12 * HOUR],
            [-8.0, -8.0, -8.0],
            max_open_positions=4,
        )
        expected_equity = 1.0 - 3 * 0.25 * 0.08
        self.assertAlmostEqual(
            result["max_drawdown_pct"], (expected_equity - 1.0) * 100.0, places=9
        )
        self.assertEqual(result["max_concurrent_trades"], 3)

    def test_capacity_skips_trade_when_all_slots_are_open(self):
        result = event_portfolio_metrics(
            [0, 0, HOUR],
            [5 * HOUR, 5 * HOUR, 6 * HOUR],
            [1.0, 1.0, 50.0],
            max_open_positions=2,
            tie_break_keys=["AAA", "BBB", "CCC"],
        )
        self.assertEqual(result["accepted_trades"], 2)
        self.assertEqual(result["skipped_by_capacity"], 1)
        # Lệnh +50% bị bỏ vì hết slot, không được cộng vào equity.
        self.assertAlmostEqual(result["cumulative_return_pct"], 1.0, places=9)

    def test_exit_at_same_time_frees_slot_for_new_entry(self):
        result = event_portfolio_metrics(
            [0, HOUR], [HOUR, 2 * HOUR], [2.0, 2.0], max_open_positions=1
        )
        self.assertEqual(result["accepted_trades"], 2)
        self.assertEqual(result["skipped_by_capacity"], 0)

    def test_result_does_not_depend_on_input_order(self):
        rng = np.random.default_rng(7)
        count = 40
        entries = rng.integers(0, 30, size=count) * HOUR
        exits = entries + rng.integers(1, 10, size=count) * HOUR
        net = rng.normal(0.1, 2.0, size=count)
        symbols = [f"SYM{index:02d}" for index in range(count)]
        base = event_portfolio_metrics(
            entries, exits, net, max_open_positions=3, tie_break_keys=symbols
        )
        perm = rng.permutation(count)
        shuffled = event_portfolio_metrics(
            entries[perm], exits[perm], net[perm], max_open_positions=3,
            tie_break_keys=[symbols[index] for index in perm],
        )
        for key in ("max_drawdown_pct", "cumulative_return_pct", "accepted_trades",
                    "skipped_by_capacity", "max_concurrent_trades"):
            self.assertAlmostEqual(base[key], shuffled[key], places=9, msg=key)

    def test_drawdown_follows_exit_order_not_entry_order(self):
        # Lệnh lỗ vào sau nhưng thoát trước lệnh lãi: drawdown phải hiện ra.
        result = event_portfolio_metrics(
            [0, HOUR], [10 * HOUR, 2 * HOUR], [20.0, -20.0], max_open_positions=2
        )
        self.assertAlmostEqual(result["max_drawdown_pct"], -10.0, places=9)
        # Theo thứ tự vào lệnh (lãi trước) sẽ không có drawdown dưới mức đầu;
        # cách tính theo sự kiện thì có.
        reversed_exit = event_portfolio_metrics(
            [0, HOUR], [2 * HOUR, 10 * HOUR], [20.0, -20.0], max_open_positions=2
        )
        self.assertGreater(reversed_exit["max_drawdown_pct"], result["max_drawdown_pct"])

    def test_non_finite_rows_are_ignored(self):
        result = event_portfolio_metrics(
            [0, float("nan"), HOUR], [HOUR, HOUR, 2 * HOUR], [1.0, 5.0, float("inf")],
            max_open_positions=1,
        )
        self.assertEqual(result["candidate_trades"], 1)
        self.assertEqual(result["accepted_trades"], 1)

    def test_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            event_portfolio_metrics([0], [HOUR, 2 * HOUR], [1.0])


class ProbabilitySignalPortfolioTests(unittest.TestCase):
    def test_probability_report_uses_event_portfolio(self):
        start = 1_700_000_000_000
        frame = pd.DataFrame({
            "event_time_ms": [start, start, start + HOUR],
            "symbol": ["AAA", "BBB", "CCC"],
            "label": [0, 0, 0],
            "realized_return_pct": [-5.0, -5.0, -5.0],
            "holding_hours": [4.0, 4.0, 4.0],
        })
        report = evaluate_probability_signals(
            frame,
            [0.9, 0.9, 0.9],
            long_threshold=0.58,
            short_threshold=0.42,
            cost_model=CostModel(0, 0, 0),
            horizon_hours=4.0,
            max_open_positions=2,
        )
        portfolio = report["portfolio_metrics"]
        self.assertEqual(portfolio["portfolio_metrics_version"], PORTFOLIO_METRICS_VERSION)
        self.assertEqual(portfolio["skipped_by_capacity"], 1)
        self.assertAlmostEqual(portfolio["max_drawdown_pct"], -5.0, places=9)
        # Chỉ số từng lệnh vẫn giữ nguyên, không bị trần danh mục ảnh hưởng.
        self.assertEqual(report["metrics"]["trades"], 3)

    def test_report_without_event_time_marks_version_one(self):
        frame = pd.DataFrame({"label": [1], "realized_return_pct": [1.0], "holding_hours": [1.0]})
        report = evaluate_probability_signals(
            frame, [0.9], long_threshold=0.58, short_threshold=0.42,
            cost_model=CostModel(0, 0, 0), horizon_hours=1.0,
        )
        self.assertEqual(report["portfolio_metrics"]["portfolio_metrics_version"], 1)


class MaxOpenPositionsTests(unittest.TestCase):
    def test_capacity_from_paper_risk_limits(self):
        from learning.trainer import portfolio_max_open_positions

        self.assertEqual(portfolio_max_open_positions(
            SimpleNamespace(risk_per_trade_pct=1.0, max_total_open_risk_pct=4.0)), 4)
        self.assertEqual(portfolio_max_open_positions(
            SimpleNamespace(risk_per_trade_pct=1.5, max_total_open_risk_pct=4.0)), 2)
        self.assertEqual(portfolio_max_open_positions(
            SimpleNamespace(risk_per_trade_pct=0.0, max_total_open_risk_pct=4.0)), 4)


class DrawdownGateVersionTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from dataclasses import replace

        from config import LEARNING
        from learning.store import LearningStore
        from learning.trainer import AdaptiveTrainer

        self.tmp = tempfile.TemporaryDirectory()
        self.trainer = AdaptiveTrainer(
            LearningStore(f"{self.tmp.name}/learning.db"),
            replace(LEARNING, mode="paper", min_auc_improvement=0.0, brier_tolerance=1.0),
        )

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _report(auc, drawdown, version):
        portfolio = {"max_drawdown_pct": drawdown}
        if version is not None:
            portfolio["portfolio_metrics_version"] = version
        return {
            "auc": auc,
            "brier": 0.20,
            "economic": {
                "metrics": {"trades": 40, "average_net_return_pct": 0.12, "max_drawdown_pct": -2.0},
                "portfolio_metrics": portfolio,
            },
        }

    def test_same_version_still_blocks_worse_drawdown(self):
        promoted, reason = self.trainer._promotion_decision(
            self._report(0.70, -10.0, 2), self._report(0.60, -3.0, 2), True
        )
        self.assertFalse(promoted)
        self.assertEqual(reason, "drawdown_worse_than_incumbent")

    def test_mixed_versions_skip_only_the_drawdown_gate(self):
        promoted, reason = self.trainer._promotion_decision(
            self._report(0.70, -10.0, 2), self._report(0.60, -3.0, None), True, gate_metrics()
        )
        self.assertTrue(promoted)
        self.assertEqual(reason, "all_promotion_gates_passed")
        # Without portfolio-gate evidence the same candidate is not promoted.
        promoted, reason = self.trainer._promotion_decision(
            self._report(0.70, -10.0, 2), self._report(0.60, -3.0, None), True
        )
        self.assertFalse(promoted)
        self.assertEqual(reason, "missing_portfolio_gate_evidence")


if __name__ == "__main__":
    unittest.main()
