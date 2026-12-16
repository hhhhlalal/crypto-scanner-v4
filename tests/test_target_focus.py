"""target-focus-v1 ranks segments by net R per signal and refuses small samples."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from learning.research.target_focus import (
    benjamini_hochberg,
    clustered_mean,
    rank_segments,
    signal_value,
)

ROOT = Path(__file__).resolve().parents[1]
DAY = 86_400_000


def test_trades_on_one_day_count_as_one_cluster():
    mean, se = clustered_mean([1.0, 1.0, -1.0, -1.0], [0, 0, 1, 1])
    assert mean == 0.0 and se == pytest.approx(1.0)
    assert clustered_mean([1.0, 2.0], [3, 3])[1] is None


def test_benjamini_hochberg_matches_a_worked_example():
    assert benjamini_hochberg([0.01, 0.04, 0.03, 0.2]) == pytest.approx([0.04, 0.04 * 4 / 3, 0.04 * 4 / 3, 0.2])


def test_a_signal_without_a_fill_earns_zero_and_open_trades_are_left_out():
    assert signal_value({"status": "NO_FILL_EXPIRED", "net_r": None}) == 0.0
    assert signal_value({"status": "TP1", "net_r": 1.3}) == 1.3
    assert signal_value({"status": "OPEN", "net_r": None}) is None


def _rows():
    rows = []
    for day in range(24):
        for k in range(3):
            stamp = day * DAY + (k * 7 + day) % 24 * 3_600_000
            # GOOD wins two of three on most days; every fifth day it loses twice.
            good_win = k != 0 if day % 5 else k == 2
            rows.append(dict(symbol="GOOD", side="LONG", status="TP1" if good_win else "SL",
                             net_r=1.3 if good_win else -1.05, signal_time_ms=stamp, trend_regime="UP"))
            # BAD wins once every third day and is stopped otherwise.
            bad_win = k == 0 and day % 3 == 0
            rows.append(dict(symbol="BAD", side="SHORT", status="TP1" if bad_win else "SL",
                             net_r=1.3 if bad_win else -1.05, signal_time_ms=stamp, trend_regime="UP"))
            rows.append(dict(symbol="FLAT", side="LONG", status="NO_FILL_EXPIRED", net_r=None,
                             signal_time_ms=stamp, trend_regime="RANGE"))
    rows += [dict(symbol="TINY", side="LONG", status="TP1", net_r=1.3, signal_time_ms=day * DAY,
                  trend_regime="UP") for day in range(5)]
    rows.append(dict(symbol="GOOD", side="LONG", status="TP1", net_r=5.0, signal_time_ms=0, dca_count=2))
    return rows


def test_consistent_segments_are_focus_or_avoid_and_small_ones_are_not_judged():
    report = rank_segments(_rows(), min_signals=30, min_days=5)
    symbols = {r["key"]: r for r in report["segments"]["symbol"]}
    assert symbols["GOOD"]["classification"] == "focus"
    assert symbols["BAD"]["classification"] == "avoid"
    assert symbols["TINY"]["classification"] == "insufficient"
    assert symbols["FLAT"]["fill_rate"] == 0.0
    assert report["excluded"]["legacy_dca"] == 1
    assert ("symbol", "GOOD") in {(r["dimension"], r["key"]) for r in report["focus"]}
    assert ("symbol", "BAD") in {(r["dimension"], r["key"]) for r in report["avoid"]}
    # A dimension with a single value is the whole population and is not judged.
    assert all(r["classification"] == "population" for r in report["segments"]["strategy_type"])
    good = symbols["GOOD"]
    # Shrinkage pulls toward the mean of all signals, never past the raw mean.
    assert report["prior_net_r_per_signal"] < good["shrunk_net_r_per_signal"] <= good["net_r_per_signal"]
    assert good["wins_below_min_net_rr"] == 0


def test_target_focus_command_reads_without_writing(tmp_path):
    path = tmp_path / "focus.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE paper_trades (symbol, side, status, net_r, signal_time_ms, trend_regime)")
        conn.executemany("INSERT INTO paper_trades VALUES (:symbol, :side, :status, :net_r, "
                         ":signal_time_ms, :trend_regime)",
                         [{k: r.get(k) for k in ("symbol", "side", "status", "net_r", "signal_time_ms",
                                                  "trend_regime")} for r in _rows() if "dca_count" not in r])
    before = path.stat().st_mtime_ns
    result = subprocess.run(
        [sys.executable, "learning_cli.py", "target-focus", "--db", str(path), "--summary"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert '"target-focus-v1"' in result.stdout and '"GOOD"' in result.stdout
    assert path.stat().st_mtime_ns == before
