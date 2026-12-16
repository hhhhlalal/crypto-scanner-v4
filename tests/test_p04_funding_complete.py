"""P0.4: funding is only summed when every settlement in the window is accounted for.

Review case C5: a contract on an 8h schedule held for 25 hours, with +0.0001 stored
at hours 8 and 24 and hour 16 missing, returned 0.0002 as if complete.
"""
import numpy as np
import pandas as pd
import pytest

from learning.storage.datasets import (
    FUNDING_COMPLETE, FUNDING_INCOMPLETE, FUNDING_NO_HISTORY, attach_realized_funding, funding_coverage,
    realized_funding_between,
)
from learning.store import LearningStore

H = 3_600_000
T = 1_735_689_600_000
SYMBOL = "AAA/USDT:USDT"


@pytest.fixture
def store(tmp_path):
    return LearningStore(str(tmp_path / "funding.db"))


def _seed(store, hours, rate=0.0001, symbol=SYMBOL):
    store.append_funding_rates("binance", symbol, [
        {"funding_time_ms": T + h * H, "funding_rate": rate} for h in hours])


def test_c5_internal_gap_is_incomplete_not_a_number(store):
    _seed(store, (8, 24))
    assert realized_funding_between(store, "binance", SYMBOL, T, T + 25 * H, 8.0) is None
    record = {"exchange": "binance", "symbol": SYMBOL, "start": T, "end": T + 25 * H,
              "funding_interval_hours": 8.0}
    attach_realized_funding(store, [record], "start", "end")
    assert record["realized_funding_rate_sum_long"] is None
    assert record["realized_funding_status"] == FUNDING_INCOMPLETE


def test_c5_filling_the_gap_gives_the_full_sum(store):
    _seed(store, (8, 16, 24))
    assert realized_funding_between(store, "binance", SYMBOL, T, T + 25 * H, 8.0) == pytest.approx(0.0003)


def test_window_confirmed_without_settlement_is_zero(store):
    _seed(store, (0, 8, 16))
    # Held 01:00 to 07:00 on an 8h schedule: the settlements at 00:00 and 08:00 bracket it.
    assert realized_funding_between(store, "binance", SYMBOL, T + H, T + 7 * H, 8.0) == 0.0


def test_zero_rate_is_a_settlement_not_missing_data(store):
    _seed(store, (8, 16, 24), rate=0.0)
    record = {"exchange": "binance", "symbol": SYMBOL, "start": T, "end": T + 25 * H,
              "funding_interval_hours": 8.0}
    attach_realized_funding(store, [record], "start", "end")
    assert record["realized_funding_rate_sum_long"] == 0.0
    assert record["realized_funding_status"] == FUNDING_COMPLETE


@pytest.mark.parametrize("hours", [(16, 24), (8, 16)])
def test_missing_first_or_last_settlement_is_incomplete(store, hours):
    _seed(store, hours)
    assert realized_funding_between(store, "binance", SYMBOL, T, T + 25 * H, 8.0) is None


def test_no_history_is_reported_as_such(store):
    record = {"exchange": "binance", "symbol": SYMBOL, "start": T, "end": T + 25 * H,
              "funding_interval_hours": 8.0}
    attach_realized_funding(store, [record], "start", "end")
    assert record["realized_funding_status"] == FUNDING_NO_HISTORY
    assert record["realized_funding_rate_sum_long"] is None


def test_coverage_names_the_missing_settlement():
    stamps = [T + h * H for h in (8, 24)]
    coverage = funding_coverage(stamps, T, T + 25 * H, 8.0)
    assert coverage["status"] == FUNDING_INCOMPLETE
    assert coverage["missing_ms"] == [T + 16 * H]


def test_settlement_at_the_exit_minute_is_uncertain():
    stamps = [T + h * H for h in (0, 8)]
    # Exit two minutes before the 16:00 settlement that is not stored: order unknown.
    assert funding_coverage(stamps, T + H, T + 16 * H - 2 * 60_000, 8.0)["status"] == FUNDING_INCOMPLETE
    assert funding_coverage(stamps, T + H, T + 15 * H, 8.0)["status"] == FUNDING_COMPLETE


def test_four_hour_schedule_is_checked_against_its_own_interval(store):
    _seed(store, (4, 8, 16, 20, 24))  # 12 missing
    assert realized_funding_between(store, "binance", SYMBOL, T, T + 25 * H, 4.0) is None
    assert realized_funding_between(store, "binance", SYMBOL, T + 13 * H, T + 25 * H, 4.0) == pytest.approx(0.0003)


def test_rule_paper_period_waits_on_a_funding_gap(tmp_path):
    from learning.research.rule_paper import RulePaperTrial, TrialSpec
    from learning.research.rule_portfolio import Costs

    store = LearningStore(str(tmp_path / "db.sqlite"))
    day = 24 * H
    a, b = "A/USDT:USDT", "B/USDT:USDT"
    for symbol, sign in ((a, 1), (b, -1)):
        closes = [100 + sign * i for i in range(30)]
        index = pd.to_datetime([T + i * day for i in range(30)], unit="ms", utc=True)
        store.append_bars("binance", symbol, "1d", pd.DataFrame(
            {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0}, index=index, dtype=float))
        hourly = [100 + sign * i / 24 for i in range(30 * 24)]
        index = pd.to_datetime([T + i * H for i in range(30 * 24)], unit="ms", utc=True)
        store.append_bars("binance", symbol, "1h", pd.DataFrame(
            {"open": hourly, "high": hourly, "low": hourly, "close": hourly, "volume": 1.0}, index=index, dtype=float))
    trial = RulePaperTrial(store, TrialSpec("t1", "tsmom", {"lookback": 5}, [a, b], "1d", T), costs=Costs(0, 0))
    trial.step(T + 10 * day + 30 * 60_000)
    trial.step(T + 12 * day + 30 * 60_000)
    hours = [h for h in range(10 * 24, 13 * 24, 8)]
    for symbol in (a, b):
        _seed(store, [h for h in hours if h != 11 * 24 + 8], symbol=symbol)  # one settlement missing
    assert trial.periods()["status"].tolist() == ["funding_pending"]
    for symbol in (a, b):
        _seed(store, [11 * 24 + 8], symbol=symbol)
    assert trial.periods()["status"].tolist() == ["settled"]


def test_panel_marks_funding_gaps_as_missing(store):
    day = 24 * H
    closes = [100.0] * 6
    index = pd.to_datetime([T + i * day for i in range(6)], unit="ms", utc=True)
    store.append_bars("binance", SYMBOL, "1d", pd.DataFrame(
        {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0}, index=index, dtype=float))
    hours = [h for h in range(8, 6 * 24, 8) if not (2 * 24 < h < 3 * 24)]  # day 2 has no settlements
    _seed(store, hours)
    from learning.research.rule_portfolio import load_panel

    _, funding = load_panel(store, "binance", [SYMBOL], "1d")
    column = funding[SYMBOL]
    assert np.isnan(column.iloc[2])  # unknown, not 0
    assert column.iloc[1] == pytest.approx(0.0003)
    assert column.iloc[3] == pytest.approx(0.0003)
