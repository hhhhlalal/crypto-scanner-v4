import math
import pathlib
import tempfile
import unittest
from dataclasses import replace

import numpy as np

from learning.store import LearningStore
from learning.evaluation.tp1_odds import Tp1OddsConfig, Tp1OddsWatch, bar_moves, bootstrap_tp1_first
from learning_cli import build_parser
from test_execution_replay import insert_plan, plan_fixture
from test_market_observatory import add_bar

HOUR = 3_600_000
SIGNAL = 1_780_000_000_000 - (1_780_000_000_000 % HOUR)


def flat_moves(n=200, swing=0.01):
    # every bar: close unchanged, high +swing, low -swing
    return np.tile([0.0, swing, -swing], (n, 1))


class BootstrapTests(unittest.TestCase):
    def test_same_bar_touch_counts_as_stop(self):
        odds = bootstrap_tp1_first(flat_moves(), side="LONG", entry=100, stop=99.5, tp1=100.5,
                                   horizon_bars=10, paths=200)
        self.assertEqual(odds["p_tp1_first"], 0.0)
        self.assertEqual(odds["p_sl_first"], 1.0)

    def test_drift_direction_and_short_mirror(self):
        up = np.tile([0.01, 0.012, -0.001], (200, 1))
        long_odds = bootstrap_tp1_first(up, side="LONG", entry=100, stop=95, tp1=103, horizon_bars=20, paths=300)
        short_odds = bootstrap_tp1_first(up, side="SHORT", entry=100, stop=103, tp1=95, horizon_bars=20, paths=300)
        self.assertEqual(long_odds["p_tp1_first"], 1.0)
        self.assertEqual(short_odds["p_sl_first"], 1.0)

    def test_neither_when_targets_out_of_reach_and_probabilities_sum_to_one(self):
        rng = np.random.default_rng(0)
        r = rng.normal(0, 0.004, 400)
        moves = np.column_stack([r, np.abs(r) + 0.002, -np.abs(r) - 0.002])
        odds = bootstrap_tp1_first(moves, side="LONG", entry=100, stop=99, tp1=101.2, horizon_bars=50, paths=2000)
        self.assertAlmostEqual(odds["p_tp1_first"] + odds["p_sl_first"] + odds["p_neither"], 1.0, places=9)
        self.assertGreater(odds["p_sl_first"], odds["p_tp1_first"])  # stop is closer
        far = bootstrap_tp1_first(moves, side="LONG", entry=100, stop=50, tp1=200, horizon_bars=5, paths=200)
        self.assertEqual(far["p_neither"], 1.0)
        again = bootstrap_tp1_first(moves, side="LONG", entry=100, stop=99, tp1=101.2, horizon_bars=50, paths=2000)
        self.assertEqual(odds, again)  # seeded

    def test_rejects_bad_plans(self):
        for kwargs in ({"side": "LONG", "stop": 101, "tp1": 102}, {"side": "SHORT", "stop": 99, "tp1": 98},
                       {"side": "FLAT", "stop": 99, "tp1": 101}):
            with self.assertRaises(ValueError):
                bootstrap_tp1_first(flat_moves(), entry=100, horizon_bars=5, **kwargs)

    def test_bar_moves_drop_bad_rows(self):
        o = [100, 100, 100, 100]; h = [101, 102, 101, 101]; l = [99, 98, 99, 99]; c = [100, 101, float("nan"), 100]
        moves = bar_moves((o, h, l, c))
        self.assertTrue(np.isfinite(moves).all())
        self.assertAlmostEqual(moves[0, 0], math.log(101 / 100))


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(self.tmp.name + "/learning.db")
        self.watch = Tp1OddsWatch(self.store, replace(Tp1OddsConfig(), paths=500, min_history_bars=50,
                                                      min_resolved_for_calibration=2))

    def tearDown(self):
        self.tmp.cleanup()

    def _bars(self, n, end=SIGNAL, symbol="BTC/USDT"):
        rng = np.random.default_rng(1)
        price = 100.0
        for i in range(n):
            price *= math.exp(rng.normal(0, 0.003))
            add_bar(self.store, end - (n - i) * HOUR, price, tf="1h", symbol=symbol)

    def _plan(self, trade_id, **extra):
        plan = {**plan_fixture(trade_id, SIGNAL), "timeframe": "1h", "tracking_horizon_bars": 24,
                "planned_entry": 100.0, "stop_loss": 99.0, "take_profit_1": 102.0, **extra}
        insert_plan(self.store, plan)

    def test_run_uses_only_bars_closed_before_signal_and_logs_once(self):
        self._bars(120)
        # a future bar that a leaky reader would pick up
        add_bar(self.store, SIGNAL, 1000.0, tf="1h", symbol="BTC/USDT")
        self._plan("a")
        report = self.watch.run(as_of_ms=SIGNAL)
        self.assertEqual(report["scored"], {"ok": 1})
        self.assertFalse(report["used_for_scoring"])
        with self.store._connect() as conn:
            row = dict(conn.execute("SELECT * FROM tp1_odds_watch").fetchone())
        self.assertIn('"moves": 119', row["detail_json"])
        self.assertTrue(0 <= row["p_tp1_first"] <= 1)
        self.assertEqual(self.watch.run(as_of_ms=SIGNAL)["scored"], {})

    def test_thin_history_and_future_signals_are_skipped(self):
        self._bars(20)
        self._plan("thin")
        self._plan("future", signal_time_ms=SIGNAL + 10 * HOUR)
        report = self.watch.run(as_of_ms=SIGNAL)
        self.assertEqual(report["scored"], {"thin_history": 1})

    def test_calibration_against_resolved_trades(self):
        self._bars(120)
        self._plan("win")
        self._plan("loss", signal_time_ms=SIGNAL - HOUR)
        self._plan("open", signal_time_ms=SIGNAL - 2 * HOUR)
        self.watch.run(as_of_ms=SIGNAL)
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET status='TP1', fill_time_ms=? WHERE paper_trade_id='win'", (SIGNAL,))
            conn.execute("UPDATE paper_trades SET status='SL', fill_time_ms=? WHERE paper_trade_id='loss'", (SIGNAL,))
        status = self.watch.status()
        self.assertFalse(status["used_for_scoring"])
        cal = status["calibration"]
        self.assertEqual(cal["resolved"], 2)
        self.assertEqual(cal["tp1_rate"], 0.5)
        self.assertEqual(cal["status"], "ok")
        self.assertIn("brier_base_rate", cal)

    def test_nothing_outside_cli_reads_the_odds(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        allowed = {"learning/evaluation/tp1_odds.py", "learning/cli/status.py"}
        for path in root.rglob("*.py"):
            if "tests" in path.parts or path.relative_to(root).as_posix() in allowed or ".venv" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("tp1_odds", text, f"{path} must not read TP1 odds")
        self.assertEqual(build_parser().parse_args(["tp1-odds-run"]).command, "tp1-odds-run")
        self.assertEqual(build_parser().parse_args(["tp1-odds-status"]).command, "tp1-odds-status")

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            replace(Tp1OddsConfig(), paths=10).validate()
        with self.assertRaises(ValueError):
            replace(Tp1OddsConfig(), min_history_bars=900, history_bars=500).validate()


if __name__ == "__main__":
    unittest.main()
