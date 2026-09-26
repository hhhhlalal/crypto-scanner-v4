"""
tests/test_strategies_adapter.py
================================
Unit tests for strategies/freqtrade_adapter.py without external dependencies.
"""

import unittest
import numpy as np
import pandas as pd
from strategies.freqtrade_adapter import (
    evaluate_bin_h_and_cluc,
    evaluate_smooth_scalp,
    evaluate_supertrend,
)


class StrategiesAdapterTests(unittest.TestCase):
    def setUp(self):
        # Create synthetic OHLCV dataframe of 100 bars
        np.random.seed(42)
        n = 100
        close = 100.0 + np.cumsum(np.random.randn(n) * 0.5)
        high = close + np.random.uniform(0.1, 1.0, n)
        low = close - np.random.uniform(0.1, 1.0, n)
        open_ = (high + low) / 2.0
        volume = np.random.uniform(100.0, 1000.0, n)

        self.df = pd.DataFrame(
            {
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )

    def test_evaluate_bin_h_and_cluc(self):
        signals = evaluate_bin_h_and_cluc(self.df)
        self.assertIsInstance(signals, pd.Series)
        self.assertEqual(len(signals), len(self.df))
        self.assertEqual(signals.dtype, bool)

    def test_evaluate_supertrend(self):
        st_line, trend = evaluate_supertrend(self.df, period=10, multiplier=3.0)
        self.assertIsInstance(st_line, pd.Series)
        self.assertIsInstance(trend, pd.Series)
        self.assertEqual(len(st_line), len(self.df))
        self.assertEqual(len(trend), len(self.df))
        # Trend must only be +1 or -1
        unique_trends = set(trend.unique())
        self.assertTrue(unique_trends.issubset({-1, 1}))

    def test_evaluate_smooth_scalp(self):
        signals = evaluate_smooth_scalp(self.df)
        self.assertIsInstance(signals, pd.Series)
        self.assertEqual(len(signals), len(self.df))
        self.assertEqual(signals.dtype, bool)

    def test_empty_or_small_dataframes(self):
        empty_df = pd.DataFrame()
        self.assertEqual(len(evaluate_bin_h_and_cluc(empty_df)), 0)
        st_line, trend = evaluate_supertrend(empty_df)
        self.assertEqual(len(st_line), 0)
        self.assertEqual(len(evaluate_smooth_scalp(empty_df)), 0)


if __name__ == "__main__":
    unittest.main()
