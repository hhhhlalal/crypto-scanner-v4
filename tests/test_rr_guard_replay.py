"""rr-guard-replay-v1 runs each recorded signal through the candle engine twice."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from learning.research.rr_guard_replay import replay

ROOT = Path(__file__).resolve().parents[1]
STEP = 900_000
START = 1_900_000_000_000 // STEP * STEP
LEGACY = dict(require_retest_confirmation=1, entry_expiry_bars=8, confirmation_max_bars=2,
              partial_tp_r=0.8, partial_tp_fraction=0.5, break_even_trigger_r=1.0,
              time_stop_bars=12, time_stop_min_mfe_r=0.3)
COLUMNS = ("paper_trade_id", "exchange", "symbol", "timeframe", "signal_time_ms",
           "tracking_horizon_bars", "side", "entry_low", "entry_high", "planned_entry",
           "stop_loss", "take_profit_1", "strategy_type", "policy_version", *LEGACY)


def _database(tmp_path):
    path = tmp_path / "replay.db"
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE paper_trades ({', '.join(COLUMNS)})")
    conn.execute("CREATE TABLE bars (exchange, symbol, timeframe, event_time_ms, open, high, low, close)")
    trades = [
        # A: reaches 1.1R after the fill, then returns to the fill.
        ("A", "AAA/USDT:USDT", START, 99.9, 100.1, 100.0, 98.0, 103.0, [
            (100.5, 100.6, 99.95, 100.05), (99.98, 100.2, 99.95, 100.08),
            (100.1, 102.4, 100.05, 102.0), (101.5, 101.6, 99.5, 99.8),
            (99.8, 100.0, 99.7, 99.9), (99.8, 100.0, 99.7, 99.9)]),
        # B: a 0.2% stop; round-trip costs alone are about 0.7R.
        ("B", "BBB/USDT:USDT", START + 86_400_000, 99.99, 100.01, 100.0, 99.8, 100.3, [
            (100.05, 100.06, 99.995, 100.0), (99.995, 100.01, 99.99, 100.005),
            (99.99, 99.995, 99.7, 99.75), (99.75, 99.8, 99.7, 99.76),
            (99.75, 99.8, 99.7, 99.76), (99.75, 99.8, 99.7, 99.76)]),
    ]
    for trade_id, symbol, start, low, high, planned, stop, target, bars in trades:
        conn.execute(f"INSERT INTO paper_trades VALUES ({', '.join('?' * len(COLUMNS))})",
                     (trade_id, "binance", symbol, "15m", start, 6, "LONG", low, high, planned,
                      stop, target, "SWING", "confirmed-partial-v1", *LEGACY.values()))
        conn.executemany("INSERT INTO bars VALUES ('binance', ?, '15m', ?, ?, ?, ?, ?)",
                         [(symbol, start + index * STEP, *bar) for index, bar in enumerate(bars)])
    conn.commit()
    conn.close()
    return path


def test_both_arms_replay_the_same_candles(tmp_path):
    learning = SimpleNamespace(fee_bps_per_side=5.0, slippage_bps_per_side=2.0)
    lifecycle = SimpleNamespace(policy_version="confirmed-partial-v1", **LEGACY)
    with sqlite3.connect(_database(tmp_path)) as conn:
        report = replay(conn, learning=learning, lifecycle=lifecycle, min_net_rr=1.2)
    section = report["all"]
    assert section["registered"]["fills"] == 2 and section["registered"]["fills_with_partial"] == 1
    assert section["rr_guard"]["fills"] == 1 and section["rr_guard"]["refused"] == 1
    cost_a = 0.14 / (2.08 / 100.08 * 100)
    cost_b = 0.14 / (0.205 / 100.005 * 100)
    # A: the partial at 0.8R helps here (0.4R) where the full target exit scratches.
    # B: the gate refuses a trade that would have lost 1R plus costs.
    expected = ((-cost_a - (0.4 - cost_a)) + (0.0 - (-1.0 - cost_b))) / 2
    assert section["paired"]["delta_net_r_per_signal"] == pytest.approx(expected, rel=1e-6)
    assert section["registered"]["net_r_per_signal"] == pytest.approx(((0.4 - cost_a) + (-1 - cost_b)) / 2)


def test_rr_guard_replay_command_reads_without_writing(tmp_path):
    path = _database(tmp_path)
    before = path.stat().st_mtime_ns
    result = subprocess.run(
        [sys.executable, "learning_cli.py", "rr-guard-replay", "--db", str(path)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert '"rr-guard-replay-v1"' in result.stdout
    assert path.stat().st_mtime_ns == before
