"""R6 (Agent 1): margin x time held, counted per RESERVE and RELEASE.

Agent 2's handoff (docs/reviews/review-pr148-r2a.md): the entry at second 1 holds
2.2 USDT. With margin release on, half (1.1) returns at the partial at hour 4 and the
rest at the close at hour 20: 9.899389 USDT-hours at hour 5 and 26.399389 at hour 20.
With release off: 10.999389 and 43.999389. A position closed later is still cut at the
report time. On main the integral took the whole margin until the close and ignored
the report time once closed. Fixtures come from tests/test_r2b_partial_fee.py.
"""
import pytest

from learning.research import economic_portfolio as ep
from learning.research import opportunity_accounting as oa
from tests import test_r2b_partial_fee as f

H = f.H
SECOND = 1 / 3600


def _expected(hour, release):
    until = min(hour, 20)
    value = 2.2 * max(0.0, until - SECOND)
    if release:
        value -= 1.1 * max(0.0, until - 4)
    return value


def _tracker(tmp_path, release):
    tracker, symbol, plan = f._book(tmp_path, config={"release_margin_on_partial": release})
    f._partial(tracker, symbol, plan)
    tracker.portfolio.sync(observe_at_ms=f.NOW + 5 * H)
    return tracker, symbol, plan


@pytest.mark.parametrize("release", [True, False])
def test_open_position_counts_each_tranche_until_the_report_time(tmp_path, release):
    tracker, _, _ = _tracker(tmp_path, release)
    rows, _ = ep._ledger(tracker, {}, {}, {})
    for hour in (0, 4, 5):
        assert oa.capital_occupied_usdt_hours(rows, f.NOW + hour * H) == pytest.approx(
            _expected(hour, release), abs=1e-6, rel=0)


@pytest.mark.parametrize("release", [True, False])
def test_closed_position_counts_each_tranche_and_is_cut_at_the_report_time(tmp_path, release):
    tracker, symbol, plan = _tracker(tmp_path, release)
    f._close(tracker, symbol, plan)
    tracker.portfolio.sync(observe_at_ms=f.NOW + 20 * H)
    rows, _ = ep._ledger(tracker, {}, {}, {})
    for hour in (0, 4, 5, 20, 25):
        assert oa.capital_occupied_usdt_hours(rows, f.NOW + hour * H) == pytest.approx(
            _expected(hour, release), abs=1e-6, rel=0)
    assert oa.capital_occupied_usdt_hours(rows, f.NOW + 20 * H) == pytest.approx(
        26.399389 if release else 43.999389, abs=1e-6, rel=0)


def test_rows_without_ledger_tranches_are_still_cut_at_the_report_time():
    row = {"paper_trade_id": "t", "allocation_status": "CLOSED", "margin_usdt": 2.0,
           "opened_at_ms": 0, "closed_at_ms": 10 * oa.HOUR_MS}
    assert oa.capital_occupied_usdt_hours([row], 4 * oa.HOUR_MS) == pytest.approx(8.0)
    assert oa.capital_occupied_usdt_hours([row], 20 * oa.HOUR_MS) == pytest.approx(20.0)


def test_a_release_larger_than_the_reserve_is_not_counted_twice():
    row = {"paper_trade_id": "t", "allocation_status": "CLOSED", "margin_usdt": 2.0,
           "opened_at_ms": 0, "closed_at_ms": 2 * oa.HOUR_MS,
           "margin_tranches": {"reserved_at_ms": 0, "margin_usdt": 2.0,
                               "releases": [[oa.HOUR_MS, 1.5], [2 * oa.HOUR_MS, 1.5]]}}
    # 1.5 for one hour, then the 0.5 left for the second hour; the excess release adds nothing.
    assert oa.capital_occupied_usdt_hours([row], 3 * oa.HOUR_MS) == pytest.approx(2.5)
