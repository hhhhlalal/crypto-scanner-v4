"""P0.6: one append-only ledger as the source of account money."""

import sqlite3

import pytest

from learning.portfolio import account_ledger as L
from tests.test_p05_partial_quantity import RULES, _quote, _register, _trade, _tracker


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    L.ensure_schema(conn)
    return conn


def test_funding_example_from_plan():
    # LONG 3 units at mark 100, rate 0.01%; then 2 units at mark 110, rate 0.02%.
    flows = [(3, 100, .0001), (2, 110, .0002)]
    assert L.funding_total("LONG", flows) == pytest.approx(-0.074, abs=1e-6)
    assert L.funding_total("SHORT", flows) == pytest.approx(0.074, abs=1e-6)


def test_rows_cannot_be_updated_or_deleted():
    conn = _conn()
    row_id, _ = L.record(conn, account_id="a", kind="FEE", occurred_at_ms=1,
                         amount_usdt=-0.1, source="test")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE paper_account_ledger SET amount_usdt=0 WHERE entry_id=?", (row_id,))
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM paper_account_ledger")


def test_replay_books_once_and_refuses_a_changed_amount():
    conn = _conn()
    first = L.record(conn, account_id="a", paper_trade_id="t", kind="COSTS",
                     occurred_at_ms=5, amount_usdt=-0.02, source="test")
    again = L.record(conn, account_id="a", paper_trade_id="t", kind="COSTS",
                     occurred_at_ms=5, known_at_ms=99, amount_usdt=-0.02, source="test")
    assert first[1] is True and again == (first[0], False)
    assert L.balance(conn, "a", 100) == pytest.approx(99.98)
    with pytest.raises(L.LedgerConflict):
        L.record(conn, account_id="a", paper_trade_id="t", kind="COSTS",
                 occurred_at_ms=5, amount_usdt=-0.03, source="test")


def test_correction_is_a_new_row_that_keeps_the_original():
    conn = _conn()
    original, _ = L.record(conn, account_id="a", paper_trade_id="t", kind="COSTS",
                           occurred_at_ms=10, amount_usdt=-0.05, source="estimate")
    fix = L.compensate(conn, original, known_at_ms=50, reason="settled", replacement_usdt=-0.03)
    assert L.compensate(conn, original, known_at_ms=60, reason="settled",
                        replacement_usdt=-0.03) == fix
    rows = conn.execute("SELECT entry_id, amount_usdt, reverses_entry_id FROM paper_account_ledger "
                        "ORDER BY known_at_ms").fetchall()
    assert [r["amount_usdt"] for r in rows] == pytest.approx([-0.05, 0.02])
    assert rows[1]["reverses_entry_id"] == original
    assert L.balance(conn, "a", 100) == pytest.approx(99.97)
    # As known at the decision (before the correction arrived) the estimate stands.
    assert L.balance(conn, "a", 100, known_by_ms=40) == pytest.approx(99.95)


def test_arrival_order_does_not_change_the_balance():
    entries = [("PRICE_PNL", 1, .5), ("COSTS", 1, -.02), ("FUNDING", 2, -.01), ("ADJUSTMENT", 3, .001)]
    balances = []
    for order in (entries, entries[::-1], entries[1:] + entries[:1]):
        conn = _conn()
        for kind, at, amount in order:
            L.record(conn, account_id="a", paper_trade_id="t", kind=kind, occurred_at_ms=at,
                     amount_usdt=amount, source="test")
        for kind, at, amount in order:  # replayed in full
            L.record(conn, account_id="a", paper_trade_id="t", kind=kind, occurred_at_ms=at,
                     amount_usdt=amount, source="test")
        balances.append(L.balance(conn, "a", 100))
    assert balances == pytest.approx([100.471] * 3, abs=1e-9)


def _ledger(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT kind, leg, amount_usdt, quantity FROM paper_account_ledger ORDER BY rowid")]


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_scalp_lifecycle_reconciles_and_survives_restart(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    _quote(tracker, symbol, 100. + .25 * d, 3, d)  # runner stays open between the targets
    _quote(tracker, symbol, plan.take_profit_2, 4, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED"
    rows = _ledger(tracker)
    # funding-settlements-v1: the funding part of the cost estimate is its own row.
    # margin-release-v1: the partial frees its share of the margin at its own time.
    # fill-fees-v1: entry, partial and exit each book their exchange fee.
    # fill-fees-v2 (R2b): the partial's fee is booked with its margin release, not at the close.
    assert [r["kind"] for r in rows] == ["RESERVE", "FILL", "RELEASE", "FEE", "PRICE_PNL", "FEE", "FEE",
                                         "COSTS", "FUNDING", "RELEASE", "SETTLE"]
    assert [r["leg"] for r in rows if r["kind"] == "FEE"] == ["fill:partial", "fill:entry", "fill:exit"]
    assert rows[1]["quantity"] == pytest.approx(pos["filled_contracts"])
    money = sum(r["amount_usdt"] for r in rows)
    assert money == pytest.approx(pos["net_pnl_usdt"], abs=1e-9)
    report = tracker.portfolio.sync()
    assert report["ledger"]["ok"] and abs(report["ledger"]["difference_usdt"]) <= 1e-6
    restarted = _tracker(tmp_path, 0.5)
    assert restarted.portfolio.sync()["ledger"]["ok"]
    assert _ledger(restarted) == rows


def test_rejected_position_books_no_account_money(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, "LONG", rules={**RULES, "min_notional": 50})
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit_2, 2, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "REJECTED_EXCHANGE_RULES"
    assert trade["status"] == "TP1"  # the tracker still follows the setup
    rows = _ledger(tracker)
    assert [r["kind"] for r in rows] == ["REJECT"]
    assert rows[0]["amount_usdt"] == 0
    assert tracker.portfolio.sync()["ledger"]["ledger_balance_usdt"] == pytest.approx(100.0)


def test_open_position_carries_entry_cost_but_not_exit_reserve(tmp_path):
    # C6: 7 bps entry cost on the open notional is incurred at the fill.
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    trade, pos = _trade(tracker)
    stamp = 1_900_000_000_000 // 900000 * 900000 + 1000
    with tracker.store._connect() as conn:
        state = tracker.portfolio._equity_state(conn, stamp, prefer_live=True)
        row = conn.execute("SELECT * FROM paper_trades").fetchone()
    entry_cost = pos["notional_usdt"] * 7 / 10_000
    assert state["open_incurred_entry_costs_usdt"] == pytest.approx(entry_cost)
    assert state["open_exit_cost_reserve_usdt"] == pytest.approx(entry_cost)
    mark = state["marks"][0]["mark_price"]
    risk = abs(trade["actual_entry_price"] - trade["stop_loss"])
    price_pnl = pos["actual_risk_usdt"] * (mark - trade["actual_entry_price"]) / risk
    assert state["equity_usdt"] == pytest.approx(100 + price_pnl - entry_cost, abs=1e-9)


def test_balance_settled_before_the_ledger_is_carried_in_once(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    with tracker.store._connect() as conn:
        conn.execute("DROP TRIGGER paper_account_ledger_no_delete")
        conn.execute("DELETE FROM paper_account_ledger")
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=97.5")
    tracker.portfolio.initialize()
    tracker.portfolio.initialize()
    rows = _ledger(tracker)
    assert len(rows) == 1 and rows[0]["kind"] == "ADJUSTMENT"
    assert rows[0]["amount_usdt"] == pytest.approx(-2.5)
    assert tracker.portfolio.sync()["ledger"]["ok"]
