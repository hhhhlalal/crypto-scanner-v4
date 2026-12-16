"""P0.6 · ledger-reads-v1: balance, daily loss and peak are read from the ledger."""

import sqlite3
from dataclasses import replace

import pytest

from learning.portfolio import account_ledger as L
from learning.portfolio.reporting import snapshot
from learning.portfolio.risk_gates import circuit_breaker_gate
from tests.test_p05_partial_quantity import NOW, _quote, _register, _trade, _tracker


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    L.ensure_schema(conn)
    return conn


def _closed_scalp(tmp_path, side="LONG"):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    _quote(tracker, symbol, 100. + .25 * d, 3, d)
    _quote(tracker, symbol, plan.take_profit_2, 4, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED"
    return tracker, trade, pos


def test_peak_counts_settled_balances_not_gross_before_costs():
    conn = _conn()
    for kind, amount in (("PRICE_PNL", 2.5), ("COSTS", -0.5)):
        L.record(conn, account_id="a", paper_trade_id="t1", kind=kind, occurred_at_ms=10,
                 amount_usdt=amount, source="test")
    L.record(conn, account_id="a", paper_trade_id="t2", kind="PRICE_PNL", occurred_at_ms=20,
             amount_usdt=-1.0, source="test")
    assert L.peak_balance(conn, "a", 100, 30) == pytest.approx(102.0)
    assert L.peak_balance(conn, "a", 100, 5) == pytest.approx(100.0)
    assert L.balance(conn, "a", 100, as_of_ms=30) == pytest.approx(101.0)


def test_daily_trading_pnl_leaves_out_carried_balance_and_zero_rows():
    conn = _conn()
    L.record(conn, account_id="a", kind="ADJUSTMENT", leg="opening_balance", occurred_at_ms=1,
             amount_usdt=-4.0, source="pre_ledger_balance")
    L.record(conn, account_id="a", paper_trade_id="t", kind="RESERVE", occurred_at_ms=2,
             source="test")
    L.record(conn, account_id="a", paper_trade_id="t", kind="PRICE_PNL", occurred_at_ms=3,
             amount_usdt=-1.5, source="test")
    L.record(conn, account_id="a", paper_trade_id="t", kind="FUNDING", occurred_at_ms=3,
             amount_usdt=-0.1, source="test")
    L.record(conn, account_id="a", paper_trade_id="t", kind="ADJUSTMENT", leg="balance_floor",
             occurred_at_ms=3, amount_usdt=0.2, source="test")
    assert L.trading_pnl_between(conn, "a", 0, 10) == pytest.approx(-1.4)
    assert L.coverage_start_ms(conn, "a") == 1
    assert not L.covers(conn, "a", 0) and L.covers(conn, "a", 1)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_account_figures_come_from_the_ledger_and_reconcile(tmp_path, side):
    tracker, trade, pos = _closed_scalp(tmp_path, side)
    stamp = NOW + 10_000
    with tracker.store._connect() as conn:
        state = tracker.portfolio._equity_state(conn, stamp, prefer_live=True)
        booked = L.balance(conn, tracker.portfolio.account_id, 100.0, as_of_ms=stamp)
    assert state["balance_source"] == "ledger"
    assert state["realized_balance_usdt"] == pytest.approx(booked)
    assert booked == pytest.approx(100 + pos["net_pnl_usdt"], abs=1e-9)
    snap = snapshot(tracker.portfolio, now_ms=stamp)
    assert snap["balance_source"] == "ledger" and snap["ledger_reconciled"]
    assert snap["realized_balance_usdt"] == pytest.approx(booked, abs=1e-6)
    # The settled peak comes from the ledger. The account peak also counts the
    # mark-to-market equity peak that the matching step records (R4a); before R4a
    # that peak was written only when someone happened to open a report.
    with tracker.store._connect() as conn:
        settled_peak = L.peak_balance(conn, tracker.portfolio.account_id, 100.0, stamp)
        equity_peak = conn.execute("SELECT MAX(equity_usdt) FROM paper_equity_peaks "
                                   "WHERE observed_at_ms<=?", (stamp,)).fetchone()[0] or 100.0
    assert settled_peak == pytest.approx(max(100.0, booked), abs=1e-6)
    assert snap["peak_balance_usdt"] == pytest.approx(max(settled_peak, equity_peak), abs=1e-6)


def test_a_ledger_correction_moves_the_balance_and_rollback_ignores_it(tmp_path):
    tracker, trade, pos = _closed_scalp(tmp_path)
    account = tracker.portfolio.account_id
    stamp = NOW + 10_000
    with tracker.store._connect() as conn:
        L.record(conn, account_id=account, paper_trade_id=trade["paper_trade_id"],
                 kind="ADJUSTMENT", leg="test_correction", occurred_at_ms=NOW + 5_000,
                 amount_usdt=-0.3, source="test")
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=realized_balance_usdt-0.3")
    with tracker.store._connect() as conn:
        ledger_state = tracker.portfolio._equity_state(conn, stamp, prefer_live=True)
        gate = circuit_breaker_gate(tracker.portfolio, conn, stamp, ledger_state)
    expected = 100 + pos["net_pnl_usdt"] - 0.3
    assert ledger_state["realized_balance_usdt"] == pytest.approx(expected, abs=1e-9)
    day_pnl = pos["net_pnl_usdt"] - 0.3
    if day_pnl < 0:
        assert gate["daily_realized_loss_pct"] == pytest.approx(-day_pnl / (expected - day_pnl) * 100, abs=1e-4)
    assert snapshot(tracker.portfolio, now_ms=stamp)["ledger_reconciled"]

    tracker.portfolio.config = replace(tracker.portfolio.config, account_figures_from_ledger=False)
    with tracker.store._connect() as conn:
        legacy = tracker.portfolio._equity_state(conn, stamp, prefer_live=True)
    assert legacy["balance_source"] == "positions"
    assert legacy["realized_balance_usdt"] == pytest.approx(100 + pos["net_pnl_usdt"], abs=1e-9)


def test_history_before_the_ledger_existed_reads_positions(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    with tracker.store._connect() as conn:
        conn.execute("DROP TRIGGER paper_account_ledger_no_delete")
        conn.execute("DELETE FROM paper_account_ledger")
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=97.5, updated_at_ms=?",
                     (NOW,))
    tracker.portfolio.initialize()
    with tracker.store._connect() as conn:
        before = tracker.portfolio._equity_state(conn, NOW - 1)
        after = tracker.portfolio._equity_state(conn, NOW + 1)
    assert before["balance_source"] == "positions"
    assert after["balance_source"] == "ledger"
    assert after["realized_balance_usdt"] == pytest.approx(97.5)


def test_loss_in_the_ledger_trips_the_daily_breaker(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    account = tracker.portfolio.account_id
    with tracker.store._connect() as conn:
        L.record(conn, account_id=account, paper_trade_id="x", kind="PRICE_PNL",
                 occurred_at_ms=NOW + 1, amount_usdt=-3.5, source="test")
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=96.5")
        state = tracker.portfolio._equity_state(conn, NOW + 2)
        gate = circuit_breaker_gate(tracker.portfolio, conn, NOW + 2, state)
    assert state["realized_balance_usdt"] == pytest.approx(96.5)
    assert gate["daily_realized_loss_pct"] == pytest.approx(3.5, abs=1e-6)
    assert not gate["allowed"]
