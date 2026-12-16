"""R2b: the partial take-profit pays its exchange fee when it happens, and the
exit-cost reserve drops by that fee, so a fee is never counted twice or not at all.

Plan case: LONG 0.4 at 100, half sold at 100.24 at hour 4, the rest at hour 20,
fee 5 bps and slippage 2 bps per side. The partial's fee is 0.2 x 100.24 x 5 bps
= 0.010024 USDT. Before R2b it was booked only when the position closed.
"""

from dataclasses import replace

import pytest

from learning.portfolio import account_ledger as L
from learning.portfolio import fill_fees
from learning.portfolio.stress_loss import stress_state
from tests.test_p05_partial_quantity import NOW, _register, _trade, _tracker

H = 3_600_000
PARTIAL_FEE = 0.2 * 100.24 * 5 / 10_000  # 0.010024


def _quote(tracker, symbol, price, at, step, first=False):
    bid = price - .01 if first else price
    tracker.update_with_live_prices({symbol: dict(
        event_ms=at, received_ms=at, update_id=step, bid=round(bid, 6), ask=round(bid + .01, 6),
        bid_qty=1000., ask_qty=1000.)}, now_ms=at)


def _ledger(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM paper_account_ledger ORDER BY rowid")]


def _fees(tracker):
    return [r for r in _ledger(tracker) if r["kind"] == "FEE"]


def _state(tracker, at):
    with tracker.store._connect() as conn:
        eq = tracker.portfolio._equity_state(conn, at, prefer_live=True)
        return eq, stress_state(tracker.portfolio, conn, at, eq)


def _book(tmp_path, *, config=None):
    tracker = _tracker(tmp_path, .5)
    if config:
        tracker.portfolio.config = replace(tracker.portfolio.config, **config)
    symbol, _, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., NOW + 1000, 1, first=True)
    _quote(tracker, symbol, 100.1, NOW + 2 * H, 2)
    return tracker, symbol, plan


def _partial(tracker, symbol, plan):
    _quote(tracker, symbol, plan.take_profit, NOW + 4 * H, 3)


def _close(tracker, symbol, plan):
    _quote(tracker, symbol, plan.take_profit_2, NOW + 20 * H, 4)


def test_the_partial_fee_is_booked_at_hour_4_not_at_the_close(tmp_path):
    tracker, symbol, plan = _book(tmp_path)
    assert _fees(tracker) == []
    _partial(tracker, symbol, plan)
    fees = _fees(tracker)
    assert [r["leg"] for r in fees] == ["fill:partial"]
    assert fees[0]["amount_usdt"] == pytest.approx(-PARTIAL_FEE, abs=1e-12)
    assert fees[0]["occurred_at_ms"] == NOW + 4 * H
    # Only the exchange fee: slippage stays in COSTS, booked at the close.
    assert fees[0]["price"] == pytest.approx(100.24) and fees[0]["quantity"] == pytest.approx(.2)
    report = tracker.portfolio.sync()
    assert report["ledger"]["ok"], report["ledger"]


def test_closing_books_the_partial_fee_once_and_the_total_is_unchanged(tmp_path):
    tracker, symbol, plan = _book(tmp_path)
    _partial(tracker, symbol, plan)
    _close(tracker, symbol, plan)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED"
    fees = _fees(tracker)
    assert [r["leg"] for r in fees] == ["fill:partial", "fill:entry", "fill:exit"]
    partial = [r for r in fees if r["leg"] == "fill:partial"]
    assert len(partial) == 1 and partial[0]["occurred_at_ms"] == NOW + 4 * H
    money = sum(r["amount_usdt"] for r in _ledger(tracker))
    assert money == pytest.approx(pos["net_pnl_usdt"], abs=1e-9)
    report = tracker.portfolio.sync()
    assert report["ledger"]["ok"] and abs(report["ledger"]["difference_usdt"]) <= 1e-6
    restarted = _tracker(tmp_path, .5)
    assert restarted.portfolio.sync()["ledger"]["ok"]
    assert _ledger(restarted) == _ledger(tracker)


def test_booked_fee_plus_remaining_reserve_is_the_whole_reserve_at_the_same_price():
    row = {"notional_usdt": 40., "partial_time_ms": 4, "partial_fraction_applied": .5,
           "partial_tp_fraction": .5}
    config = type("C", (), {"fee_bps_per_side": 5., "slippage_bps_per_side": 2.})()
    whole = L.exit_cost_reserve_usdt(row, config)
    assert whole == pytest.approx(.028)
    booked_fee = .2 * 100. * 5 / 10_000
    before = L.exit_cost_reserve_usdt(row, config, as_of_ms=3, partial_fee_booked=True)
    after = L.exit_cost_reserve_usdt(row, config, as_of_ms=4, partial_fee_booked=True)
    assert before == pytest.approx(whole)
    # The slippage of the half already sold is still only an estimate, booked at the close.
    assert after == pytest.approx(20. * 5 / 10_000 + 40. * 2 / 10_000)
    assert booked_fee + after == pytest.approx(whole)
    assert L.exit_cost_reserve_usdt(row, config, as_of_ms=4) == pytest.approx(whole)


def test_close_now_does_not_take_the_partial_fee_twice(tmp_path):
    tracker, symbol, plan = _book(tmp_path)
    eq0, st0 = _state(tracker, NOW + 3 * H)
    assert eq0["open_exit_cost_reserve_usdt"] == pytest.approx(40 * 7 / 10_000)
    _partial(tracker, symbol, plan)
    eq, st = _state(tracker, NOW + 5 * H)
    assert eq["realized_balance_usdt"] == pytest.approx(100 - PARTIAL_FEE, abs=1e-12)
    remaining = 20 * 5 / 10_000 + 40 * 2 / 10_000
    assert eq["open_exit_cost_reserve_usdt"] == pytest.approx(remaining)
    # Cash after closing now: every exit cost counted exactly once. Before R2b the
    # fee sat in the reserve only; R2b moves it to the balance, so the total keeps
    # the old figure apart from the fee on 100.24 instead of 100.
    old_close_now = eq["equity_usdt"] + PARTIAL_FEE - 40 * 7 / 10_000
    assert st["close_now_equity_usdt"] == pytest.approx(old_close_now - (PARTIAL_FEE - .01), abs=1e-9)


def test_restart_after_the_partial_books_nothing_twice(tmp_path):
    tracker, symbol, plan = _book(tmp_path)
    _partial(tracker, symbol, plan)
    rows = _ledger(tracker)
    restarted = _tracker(tmp_path, .5)
    report = restarted.portfolio.sync()
    assert report["ledger"]["ok"]
    assert _ledger(restarted) == rows
    _close(restarted, symbol, plan)
    assert [r["leg"] for r in _fees(restarted)].count("fill:partial") == 1


def test_rollback_books_the_partial_fee_at_the_close(tmp_path):
    tracker, symbol, plan = _book(tmp_path, config={"ledger_fee_at_partial": False})
    _partial(tracker, symbol, plan)
    assert _fees(tracker) == []
    _close(tracker, symbol, plan)
    partial = [r for r in _fees(tracker) if r["leg"] == "fill:partial"]
    assert len(partial) == 1 and partial[0]["occurred_at_ms"] == NOW + 20 * H
    eq, _ = _state(tracker, NOW + 20 * H - 1)
    assert eq["open_exit_cost_reserve_usdt"] == pytest.approx(40 * 7 / 10_000)


def test_a_position_closed_without_a_partial_keeps_two_fees(tmp_path):
    tracker, symbol, plan = _book(tmp_path)
    _quote(tracker, symbol, plan.stop_loss, NOW + 6 * H, 3)
    assert [r["leg"] for r in _fees(tracker)] == ["fill:entry", "fill:exit"]
    assert fill_fees.partial_fee_enabled(tracker.portfolio.config)
