"""R1b-3 (3/3): paper against backtest, period by period, split by cause.

Plan of 13/12/2026, R1b-3: use #119 to compare each paper period with the
backtest on position, gross P&L, traded value, fee, slippage, funding and net,
and explain every difference by timing, fill price and policy.

Before this, paper-backtest-reconcile-v1 gave one number per period,
``timing_difference_net``, with no split: fee and slippage were one cost,
traded value and the per-coin fills were not shown, and a weight mismatch,
a fill away from the close and a skipped day all landed in the same number.
"""
import math

import numpy as np
import pandas as pd
import pytest

from learning.paper_backtest_reconcile import RECONCILE_VERSION, reconcile
from learning.research.rule_paper import RulePaperTrial, TrialSpec
from learning.research.rule_portfolio import Costs, load_panel
from learning.store import LearningStore

DAY = 86_400_000
HOUR = 3_600_000
T0 = 1735689600000
A, B = "A/USDT:USDT", "B/USDT:USDT"
COSTS = Costs(5.0, 2.0)
CAUSES = ("position", "fill_timing_and_price", "rebalancing", "funding", "fee", "slippage", "compounding")


def _bars(store, symbol, timeframe, step, closes):
    index = pd.to_datetime([T0 + i * step for i in range(len(closes))], unit="ms", utc=True)
    frame = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0},
                         index=index, dtype=float)
    store.append_bars("binance", symbol, timeframe, frame)


def _store(tmp_path, days=30, hourly_like_daily=False):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    daily_a = [100 + i + 6 * math.sin(i) for i in range(days)]
    daily_b = [200 - i + 9 * math.cos(i / 2) for i in range(days)]
    _bars(store, A, "1d", DAY, daily_a)
    _bars(store, B, "1d", DAY, daily_b)
    if hourly_like_daily:
        # Every hourly open of day d+1 equals the daily close of day d: a fill one
        # hour after the close is at the close price.
        hourly_a = [daily_a[max(0, i // 24 - 1)] for i in range(days * 24)]
        hourly_b = [daily_b[max(0, i // 24 - 1)] for i in range(days * 24)]
    else:
        hourly_a = [100 + i / 24 + 6 * math.sin(i / 24) for i in range(days * 24)]
        hourly_b = [200 - i / 24 + 9 * math.cos(i / 48) for i in range(days * 24)]
    _bars(store, A, "1h", HOUR, hourly_a)
    _bars(store, B, "1h", HOUR, hourly_b)
    for symbol, rate in ((A, 0.0001), (B, -0.0002)):
        store.append_funding_rates("binance", symbol, [
            {"funding_time_ms": T0 + 8 * k * HOUR, "funding_rate": rate * (1 + (k % 3))}
            for k in range(-3, days * 3 + 3)])
    return store


def _trial(store):
    return RulePaperTrial(store, TrialSpec("t1", "tsmom", {"lookback": 5}, [A, B], "1d", T0), costs=COSTS)


def _run(trial, days):
    for day in days:
        trial.step(T0 + day * DAY + 60_000)


def _timed(report):
    return [p for p in report["periods"] if p.get("breakdown")]


def test_version_is_v2():
    assert RECONCILE_VERSION == "paper-backtest-reconcile-v2"


def test_each_period_shows_both_sides_part_by_part(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12, 14, 15])
    report = reconcile(trial)
    timed = _timed(report)
    assert len(timed) == 4
    for period in timed:
        parts = period["breakdown"]
        for side in ("paper", "backtest"):
            book = parts[side]
            assert set(book) >= {"gross", "traded_value", "fee", "slippage", "funding", "net"}
            # Fee and slippage are split by the trial's own rates, 5 and 2 bps a side.
            assert book["fee"] == pytest.approx(book["traded_value"] * 5e-4)
            assert book["slippage"] == pytest.approx(book["traded_value"] * 2e-4)
        assert parts["paper"]["net"] == pytest.approx(period["paper"]["net"])
        assert parts["backtest"]["net"] == pytest.approx(period["backtest"]["net"])
        assert parts["paper"]["fee"] + parts["paper"]["slippage"] == pytest.approx(period["paper"]["cost"])


def test_causes_add_up_to_the_net_difference_exactly(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12, 14, 15, 16])   # day 13 skipped
    timed = _timed(reconcile(trial))
    assert len(timed) == 5
    for period in timed:
        causes = period["breakdown"]["difference_by_cause"]
        assert set(causes) == set(CAUSES)
        assert sum(causes.values()) == pytest.approx(period["timing_difference_net"], abs=1e-12)
        assert period["breakdown"]["unexplained"] == pytest.approx(0.0, abs=1e-12)


def test_positions_show_weights_fills_and_closes_per_coin(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    _run(trial, [10, 11])
    period = _timed(reconcile(trial))[0]
    close, _ = load_panel(store, "binance", [A, B], "1d")
    opened, closed = period["opened_signal_bar_ms"], period["closed_signal_bar_ms"]
    fills = trial.fills().set_index(["signal_bar_ms", "symbol"])
    for symbol in (A, B):
        row = period["breakdown"]["positions"][symbol]
        assert row["paper_weight"] == pytest.approx(fills.loc[(opened, symbol), "weight"])
        assert row["backtest_weight"] == pytest.approx(row["paper_weight"])          # same data, same rule
        assert row["entry_fill_price"] == pytest.approx(fills.loc[(opened, symbol), "fill_price"])
        assert row["exit_fill_price"] == pytest.approx(fills.loc[(closed, symbol), "fill_price"])
        assert row["signal_close"] == pytest.approx(close.loc[opened, symbol])
        assert row["exit_close"] == pytest.approx(close.loc[closed, symbol])
        # The fill comes after the signal bar closes (open + 1 day), by the trial's latency.
        assert row["entry_fill_delay_ms"] == int(fills.loc[(opened, symbol), "fill_time_ms"]) - (opened + DAY)
        assert row["entry_fill_delay_ms"] > 0


def test_fill_cause_is_the_fill_price_away_from_the_close(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    _run(trial, [10, 11])
    period = _timed(reconcile(trial))[0]
    rows = period["breakdown"]["positions"]
    expected = sum(r["paper_weight"] * ((r["exit_fill_price"] / r["entry_fill_price"] - 1.0)
                                        - (r["exit_close"] / r["signal_close"] - 1.0)) for r in rows.values())
    causes = period["breakdown"]["difference_by_cause"]
    assert causes["fill_timing_and_price"] == pytest.approx(expected)
    assert abs(expected) > 1e-4                 # the hourly path really differs from the daily close here
    assert causes["position"] == pytest.approx(0.0, abs=1e-12)
    assert causes["rebalancing"] == pytest.approx(0.0, abs=1e-12)   # one bar: nothing to rebalance


def test_fills_at_the_close_leave_no_fill_cause_control(tmp_path):
    trial = _trial(_store(tmp_path, hourly_like_daily=True))
    _run(trial, [10, 11, 12])
    timed = _timed(reconcile(trial))
    assert len(timed) == 2
    for period in timed:
        causes = period["breakdown"]["difference_by_cause"]
        assert causes["fill_timing_and_price"] == pytest.approx(0.0, abs=1e-12)
        assert causes["position"] == pytest.approx(0.0, abs=1e-12)


def test_skipped_day_shows_as_rebalancing_policy(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 13, 14])           # day 12 skipped: the period from 10 to 12 holds two bars
    report = reconcile(trial)
    by_bars = {p["breakdown"]["backtest"]["bars"]: p for p in _timed(report)}
    assert set(by_bars) == {1, 2}
    long_one = by_bars[2]["breakdown"]
    assert abs(long_one["difference_by_cause"]["rebalancing"]) > 1e-6
    assert long_one["backtest"]["traded_value"] > long_one["paper"]["traded_value"]  # it rebalanced once more
    assert by_bars[1]["breakdown"]["difference_by_cause"]["rebalancing"] == pytest.approx(0.0, abs=1e-12)


def test_weights_recorded_differently_show_as_position(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    _run(trial, [10, 11, 12])
    with store._connect() as conn:
        # The decision on day 10 reads signal bar 9.
        conn.execute("UPDATE rule_paper_v2_decisions SET weight=weight+0.25 WHERE signal_bar_ms=? AND symbol=?",
                     (T0 + 9 * DAY, A))
    report = reconcile(trial)
    first, second = _timed(report)[:2]
    row = first["breakdown"]["positions"][A]
    assert row["paper_weight"] - row["backtest_weight"] == pytest.approx(0.25)
    expected = 0.25 * (row["exit_close"] / row["signal_close"] - 1.0)
    assert first["breakdown"]["difference_by_cause"]["position"] == pytest.approx(expected)
    assert second["breakdown"]["difference_by_cause"]["position"] == pytest.approx(0.0, abs=1e-12)


def test_funding_windows_are_reported_for_both_paths(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11])
    period = _timed(reconcile(trial))[0]
    windows = period["breakdown"]["funding_windows"]
    opened, closed = period["opened_signal_bar_ms"], period["closed_signal_bar_ms"]
    assert windows["backtest"] == {"after_ms": opened + DAY, "until_ms": closed + DAY}
    fills = trial.fills().set_index(["signal_bar_ms", "symbol"])
    assert windows["paper"][A] == {"after_ms": int(fills.loc[(opened, A), "fill_time_ms"]),
                                   "until_ms": int(fills.loc[(closed, A), "fill_time_ms"])}


def test_summary_totals_by_cause_and_names_the_largest(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12, 14, 15])
    report = reconcile(trial)
    totals = report["summary"]["difference_by_cause"]
    for cause in CAUSES:
        assert totals[cause] == pytest.approx(sum(p["breakdown"]["difference_by_cause"][cause]
                                                  for p in _timed(report)))
    largest = report["summary"]["largest_cause"]
    assert largest == max(CAUSES, key=lambda c: abs(totals[c]))
    assert report["summary"]["explanations"][largest]


def test_pending_period_has_no_breakdown_and_says_why(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    _run(trial, [10, 11, 13])
    with store._connect() as conn:   # the fill of day 13 is not stored yet
        conn.execute("DELETE FROM bars WHERE timeframe='1h' AND event_time_ms >= ?", (T0 + 13 * DAY,))
    report = reconcile(trial)
    pending = [p for p in report["periods"] if p["paper_status"] != "settled"]
    assert pending and all(p["breakdown"] is None for p in pending)
    assert all(p["breakdown_missing"] == "paper_not_settled" for p in pending)
