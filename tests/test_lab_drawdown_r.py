"""Drawdown theo R cho entry/exit policy lab: cộng R theo thứ tự thoát."""

import unittest

import pandas as pd

from learning.backtest import event_drawdown_r

HOUR = 3_600_000


class EventDrawdownRTests(unittest.TestCase):
    def test_same_signal_time_losses_add_instead_of_averaging(self):
        frame = pd.DataFrame({
            "event_time_ms": [0, 0, 0],
            "outcome_time_ms": [HOUR, HOUR, HOUR],
            "net_r": [-1.0, -1.0, -1.0],
        })
        # Cách cũ lấy trung bình theo mốc tín hiệu => -1R. Ba lệnh 1R cùng
        # thua là -3R trên tài khoản.
        self.assertAlmostEqual(event_drawdown_r(frame, "net_r"), -3.0)

    def test_order_follows_exit_time_not_signal_time(self):
        frame = pd.DataFrame({
            "event_time_ms": [0, HOUR],
            "outcome_time_ms": [10 * HOUR, 2 * HOUR],
            "net_r": [2.0, -1.0],
        })
        # Lệnh thua thoát trước lệnh thắng => có drawdown -1R.
        self.assertAlmostEqual(event_drawdown_r(frame, "net_r"), -1.0)

    def test_missing_exit_time_falls_back_to_signal_time(self):
        frame = pd.DataFrame({
            "event_time_ms": [0, HOUR],
            "outcome_time_ms": [None, None],
            "net_r": [1.0, -0.5],
        })
        self.assertAlmostEqual(event_drawdown_r(frame, "net_r"), -0.5)

    def test_empty_or_missing_column(self):
        self.assertEqual(event_drawdown_r(pd.DataFrame(), "net_r"), 0.0)
        self.assertEqual(event_drawdown_r(pd.DataFrame({"x": [1]}), "net_r"), 0.0)

    def test_order_invariant(self):
        frame = pd.DataFrame({
            "event_time_ms": [0, 0, HOUR, 2 * HOUR],
            "outcome_time_ms": [3 * HOUR, HOUR, 4 * HOUR, 2 * HOUR],
            "net_r": [-1.0, 0.5, 1.5, -2.0],
        })
        shuffled = frame.sample(frac=1.0, random_state=3)
        self.assertAlmostEqual(event_drawdown_r(frame, "net_r"), event_drawdown_r(shuffled, "net_r"))


class LabMetricsUseEventDrawdownTests(unittest.TestCase):
    def test_exit_and_entry_lab_report_version(self):
        from learning.backtest import R_DRAWDOWN_VERSION
        from learning.labs import entry_policy as entry_policy_lab, exit_policy as exit_policy_lab

        self.assertIs(entry_policy_lab.event_drawdown_r, event_drawdown_r)
        self.assertIs(exit_policy_lab.event_drawdown_r, event_drawdown_r)
        self.assertEqual(R_DRAWDOWN_VERSION, 2)


if __name__ == "__main__":
    unittest.main()
