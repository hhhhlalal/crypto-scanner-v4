"""
tests/test_quant_metrics.py
===========================
Unit tests for institutional quantitative performance and risk metrics in utils/quant_metrics.py.
"""

import unittest
from utils.quant_metrics import (
    calculate_calmar_ratio,
    calculate_expectancy,
    calculate_max_drawdown,
    calculate_profit_factor,
    calculate_sharpe_ratio,
    calculate_sortino_ratio,
    calculate_win_rate,
    evaluate_trade_history,
)


class QuantMetricsTests(unittest.TestCase):
    def test_sharpe_ratio_positive(self):
        # 10 periods with steady 2% return
        returns = [0.02, 0.025, 0.018, 0.022, 0.021, 0.019, 0.024]
        sharpe = calculate_sharpe_ratio(returns, risk_free_rate=0.0, periods_per_year=365.0)
        self.assertGreater(sharpe, 0.0)

    def test_sharpe_ratio_empty_or_single(self):
        self.assertEqual(calculate_sharpe_ratio([]), 0.0)
        self.assertEqual(calculate_sharpe_ratio([0.05]), 0.0)

    def test_sortino_ratio(self):
        # Only upside returns -> downside std is zero, returns max cap
        all_positive = [0.01, 0.02, 0.03, 0.015]
        sortino_pos = calculate_sortino_ratio(all_positive)
        self.assertEqual(sortino_pos, 100.0)

        mixed = [0.05, -0.02, 0.04, -0.01, 0.03]
        sortino = calculate_sortino_ratio(mixed)
        self.assertGreater(sortino, 0.0)

    def test_max_drawdown_calculation(self):
        # Equity: 100 -> 120 -> 90 -> 110 -> 80
        # Peak 120, lowest after peak 80 -> drawdown = (120 - 80) / 120 = 40 / 120 = 33.33%
        equity = [100.0, 120.0, 90.0, 110.0, 80.0]
        max_dd, peak_idx, trough_idx = calculate_max_drawdown(equity)
        self.assertAlmostEqual(max_dd, 33.333, places=2)
        self.assertEqual(peak_idx, 1)
        self.assertEqual(trough_idx, 4)

    def test_win_rate_and_profit_factor(self):
        pnls = [100.0, -50.0, 150.0, -25.0]
        # 2 wins, 2 losses -> 50%
        self.assertEqual(calculate_win_rate(pnls), 50.0)
        # Gross profit = 250, gross loss = 75 -> profit factor = 250 / 75 = 3.333
        self.assertAlmostEqual(calculate_profit_factor(pnls), 3.333, places=2)
        # Expectancy = (100 - 50 + 150 - 25) / 4 = 175 / 4 = 43.75
        self.assertEqual(calculate_expectancy(pnls), 43.75)

    def test_evaluate_trade_history_comprehensive(self):
        pnls = [20.0, 30.0, -10.0, 15.0, -5.0, 40.0]
        report = evaluate_trade_history(pnls, initial_capital=1000.0, holding_days=30.0)
        self.assertEqual(report.total_trades, 6)
        self.assertEqual(report.winning_trades, 4)
        self.assertEqual(report.losing_trades, 2)
        self.assertAlmostEqual(report.win_rate, 66.67, places=1)
        self.assertEqual(report.total_net_pnl, 90.0)
        self.assertEqual(report.total_return_pct, 9.0)
        self.assertGreater(report.sharpe_ratio, 0.0)
        self.assertGreater(report.sortino_ratio, 0.0)
        self.assertGreater(report.calmar_ratio, 0.0)


if __name__ == "__main__":
    unittest.main()
