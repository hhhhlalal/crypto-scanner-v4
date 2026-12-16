"""fill-fees-v1: the exchange fee of each fill is its own ledger row (P0.6, Agent 2 item 4)."""
from dataclasses import replace

import pytest

from learning.portfolio import account_ledger, fill_fees
from tests.test_p05_partial_quantity import _quote, _register, _trade, _tracker

FEE_BPS = 5.0


def _rows(tracker, kind=None):
    with tracker.store._connect() as conn:
        sql = "SELECT * FROM paper_account_ledger"
        rows = [dict(r) for r in conn.execute(sql + (" WHERE kind=?" if kind else "") + " ORDER BY rowid",
                                              (kind,) if kind else ())]
    return rows


def _close_with_partial(tracker, side):
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    _quote(tracker, symbol, 100. + .25 * d, 3, d)
    _quote(tracker, symbol, plan.take_profit_2, 4, d)
    return _trade(tracker)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_each_fill_pays_its_own_fee_on_its_own_notional(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    trade, pos = _close_with_partial(tracker, side)
    # fill-fees-v2 (R2b): the partial's fee is booked at its own step, before the
    # close books the others, so read the fees in fill order.
    fees = sorted(_rows(tracker, "FEE"),
                  key=lambda r: __import__("json").loads(r["metadata_json"])["fill_time_ms"])
    assert [r["leg"] for r in fees] == ["fill:entry", "fill:partial", "fill:exit"]
    quantity = pos["filled_contracts"]  # contract size 1
    partial_qty = quantity - trade["remaining_quantity"]
    expected = [
        (quantity, trade["actual_entry_price"], trade["fill_time_ms"]),
        (partial_qty, trade["partial_exit_price"], trade["partial_time_ms"]),
        (trade["remaining_quantity"], trade["exit_price"], trade["exit_time_ms"]),
    ]
    for row, (qty, price, at) in zip(fees, expected):
        assert row["quantity"] == pytest.approx(qty) and row["price"] == pytest.approx(price)
        assert row["amount_usdt"] == pytest.approx(-qty * price * FEE_BPS / 10_000, abs=1e-12)
        meta = __import__("json").loads(row["metadata_json"])
        assert meta["fill_time_ms"] == at and meta["liquidity"] == "taker_assumed"
        assert meta["version"] == "fill-fees-v2"
        assert row["source"] == "fee_schedule_config"


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_fees_are_not_charged_twice(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    trade, pos = _close_with_partial(tracker, side)
    rows = _rows(tracker)
    fees = sum(r["amount_usdt"] for r in rows if r["kind"] == "FEE")
    costs = [r for r in rows if r["kind"] == "COSTS"]
    funding = sum(r["amount_usdt"] for r in rows if r["kind"] == "FUNDING")
    # FEE + COSTS + FUNDING together are exactly the position's cost.
    assert fees + costs[0]["amount_usdt"] + funding == pytest.approx(-pos["cost_usdt"], abs=1e-12)
    assert __import__("json").loads(costs[0]["metadata_json"])["fees_usdt"] == pytest.approx(fees)
    assert sum(r["amount_usdt"] for r in rows) == pytest.approx(pos["net_pnl_usdt"], abs=1e-9)
    assert tracker.portfolio.sync()["ledger"]["ok"]


def test_restart_books_no_fee_twice(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    _close_with_partial(tracker, "LONG")
    before = _rows(tracker)
    restarted = _tracker(tmp_path, 0.5)
    assert restarted.portfolio.sync()["ledger"]["ok"]
    assert _rows(restarted) == before


def test_full_exit_without_partial_has_two_fees(tmp_path):
    tracker = _tracker(tmp_path, 0.0)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit_2, 2, d)
    assert [r["leg"] for r in _rows(tracker, "FEE")] == ["fill:entry", "fill:exit"]


def test_rollback_books_one_costs_row(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    tracker.portfolio.config = replace(tracker.portfolio.config, ledger_fee_per_fill=False)
    trade, pos = _close_with_partial(tracker, "LONG")
    rows = _rows(tracker)
    assert not [r for r in rows if r["kind"] == "FEE"]
    assert "fees_usdt" not in __import__("json").loads(
        [r for r in rows if r["kind"] == "COSTS"][0]["metadata_json"])
    assert tracker.portfolio.sync()["ledger"]["ok"]


def test_unknown_exit_or_quantity_books_no_fee():
    position = {"filled_contracts": 2.0, "entry_price": 100.0, "execution_json": "{}"}
    trade = {"actual_entry_price": 100.0, "fill_time_ms": 1, "exit_price": None, "exit_time_ms": None,
             "partial_time_ms": None, "partial_exit_price": None}
    assert fill_fees.fee_rows(position, trade, FEE_BPS, 10) == []
    assert fill_fees.fee_rows({"execution_json": "{}"}, {**trade, "exit_price": 101.0}, FEE_BPS, 10) == []


def test_contract_size_scales_the_fee():
    position = {"filled_contracts": 3.0, "execution_json": '{"rules": {"contract_size": 10}}'}
    trade = {"actual_entry_price": 2.0, "fill_time_ms": 1, "exit_price": 2.5, "exit_time_ms": 9,
             "partial_time_ms": None, "partial_exit_price": None}
    rows = fill_fees.fee_rows(position, trade, 4.0, 10)
    assert [r["amount_usdt"] for r in rows] == pytest.approx([-30 * 2.0 * 4e-4, -30 * 2.5 * 4e-4])
    assert rows[1]["metadata"]["fill_time_ms"] == 9


def test_fee_rows_are_trading_money_for_daily_loss():
    assert "FEE" in account_ledger.TRADING_KINDS
