"""paper-backtest-reconcile-v1: paper periods against the backtest, one period at a time."""
import json
import math

import numpy as np
import pandas as pd
import pytest

from learning.research.paper_backtest_reconcile import (
    RECONCILE_VERSION, _annualized, main, reconcile, trial_from_store,
)
from learning.research.rule_paper import RulePaperTrial, TrialSpec
from learning.research.rule_portfolio import Costs
from learning.store import LearningStore

DAY = 86_400_000
HOUR = 3_600_000
T0 = 1735689600000
A, B = "A/USDT:USDT", "B/USDT:USDT"
COSTS = Costs(5.0, 2.0)


def _bars(store, symbol, timeframe, step, closes):
    index = pd.to_datetime([T0 + i * step for i in range(len(closes))], unit="ms", utc=True)
    frame = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0},
                         index=index, dtype=float)
    store.append_bars("binance", symbol, timeframe, frame)


def _store(tmp_path, days=30, hours=None, funding=True):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    # Prices that wiggle, so trend weights change sign and drift is not trivial.
    _bars(store, A, "1d", DAY, [100 + i + 6 * math.sin(i) for i in range(days)])
    _bars(store, B, "1d", DAY, [200 - i + 9 * math.cos(i / 2) for i in range(days)])
    hours = days * 24 if hours is None else hours
    _bars(store, A, "1h", HOUR, [100 + i / 24 + 6 * math.sin(i / 24) for i in range(hours)])
    _bars(store, B, "1h", HOUR, [200 - i / 24 + 9 * math.cos(i / 48) for i in range(hours)])
    if funding:
        for symbol, rate in ((A, 0.0001), (B, -0.0002)):
            store.append_funding_rates("binance", symbol, [
                {"funding_time_ms": T0 + 8 * k * HOUR, "funding_rate": rate * (1 + (k % 3))}
                for k in range(-3, days * 3 + 3)])
    return store


def _trial(store, trial_id="t1"):
    spec = TrialSpec(trial_id, "tsmom", {"lookback": 5}, [A, B], "1d", T0)
    return RulePaperTrial(store, spec, costs=COSTS)


def _run(trial, days):
    for day in days:
        trial.step(T0 + day * DAY + 60_000)


def test_backtest_replayed_on_paper_fills_books_the_same_money(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12, 14, 15, 16])  # day 13 missed
    report = reconcile(trial)
    summary = report["summary"]
    assert report["version"] == RECONCILE_VERSION
    assert summary["periods_settled"] == summary["periods_compared"] == 5
    assert summary["accounting_ok"] is True
    assert summary["max_accounting_difference"] < 1e-9
    assert summary["weights_match"] is True
    assert summary["skipped_signal_bars"] == 1
    # Costs and turnover are real here, not all zero.
    assert any(p["paper"]["turnover"] > 0.05 for p in report["periods"][1:])


def test_a_wrong_paper_booking_is_flagged(tmp_path, monkeypatch):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12])
    real = trial.periods

    def off_by_one_bp():
        frame = real()
        frame.loc[1, "net"] = frame.loc[1, "net"] + 1e-4
        return frame

    monkeypatch.setattr(trial, "periods", off_by_one_bp)
    summary = reconcile(trial)["summary"]
    assert summary["accounting_ok"] is False
    assert summary["accounting_failures"] == [T0 + 10 * DAY]


def test_pending_periods_are_not_compared(tmp_path):
    # Hourly prices stop on day 12: the decision on day 13 has no fill yet.
    trial = _trial(_store(tmp_path, hours=12 * 24))
    _run(trial, [10, 11, 13])
    report = reconcile(trial)
    statuses = [p["paper_status"] for p in report["periods"]]
    assert statuses == ["settled", "price_pending"]
    assert report["periods"][1]["accounting_ok"] is None
    assert report["summary"]["periods_compared"] == 1 and report["summary"]["accounting_ok"] is True


def test_recorded_weights_are_checked_against_the_rule(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    _run(trial, [10, 11])
    with store._connect() as conn:
        conn.execute("UPDATE rule_paper_v2_decisions SET weight=0.25 WHERE signal_bar_ms=? AND symbol=?",
                     (T0 + 10 * DAY, A))
    summary = reconcile(trial)["summary"]
    assert summary["weights_match"] is False
    assert [m["signal_bar_ms"] for m in summary["weight_mismatches"]] == [T0 + 10 * DAY]


def test_timing_difference_and_costs_on_both_paths(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 11, 12])
    report = reconcile(trial)
    first = report["periods"][0]
    assert first["backtest"]["bars"] == 1
    assert first["timing_difference_net"] == pytest.approx(first["paper"]["net"] - first["backtest"]["net"])
    # Both paths start flat, so the first period pays the same opening cost.
    opening = report["summary"]["opening_cost"]
    assert opening["paper"] == pytest.approx(opening["backtest"]) and opening["paper"] > 0
    closing = report["summary"]["closing_cost"]
    weights = trial.decisions().groupby("signal_bar_ms")["weight"].apply(lambda w: w.abs().sum())
    assert closing["paper"] == pytest.approx(weights.iloc[-1] * COSTS.per_unit_turnover)


def test_a_skipped_day_lengthens_the_period_instead_of_adding_a_flat_one(tmp_path):
    trial = _trial(_store(tmp_path))
    _run(trial, [10, 13])
    report = reconcile(trial)
    period = report["periods"][0]
    assert period["skipped_signal_bars"] == 2 and period["backtest"]["bars"] == 3
    assert period["held_ms"] == 3 * DAY
    expected = _annualized([period["paper"]["net"]], 3 * DAY)
    assert report["summary"]["paper_annualized_return_pct"] == pytest.approx(expected)


def test_annualizing_uses_held_time_only():
    assert _annualized([0.01], 2 * DAY) == pytest.approx((1.01 ** (365 / 2) - 1) * 100)
    assert _annualized([], DAY) is None and _annualized([0.01], 0) is None
    assert _annualized([-1.5], DAY) == -100.0


def test_command_line_reads_the_recorded_trial(tmp_path, capsys):
    store = _store(tmp_path)
    _run(_trial(store), [10, 11, 12])
    reopened = trial_from_store(store, "t1")
    assert reopened.costs == COSTS
    with pytest.raises(KeyError):
        trial_from_store(store, "missing")
    out = tmp_path / "r.json"
    code = main(["--trial-id", "t1", "--db", str(tmp_path / "db.sqlite"), "--json", str(out)])
    assert code == 0
    saved = json.loads(out.read_text())
    assert saved["summary"]["accounting_ok"] is True
    assert '"periods_compared": 2' in capsys.readouterr().out


def test_backtest_period_with_pending_funding_is_unknown_not_zero():
    from learning.research.paper_backtest_reconcile import _backtest_period
    from learning.research.rule_portfolio import simulate

    index = [T0 + i * DAY for i in range(4)]
    close = pd.DataFrame({A: [100.0, 101, 102, 103]}, index=index)
    weights = pd.DataFrame({A: [1.0] * 4}, index=index)
    funding = pd.DataFrame({A: [0.001, np.nan, 0.001, 0.001]}, index=index)
    frame = simulate(weights, close, funding, COSTS)
    assert _backtest_period(frame, index[0], index[1], DAY) is None
    assert _backtest_period(frame, index[1], index[3], DAY)["bars"] == 2
