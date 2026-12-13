"""R4c edge cases: a failed equity-peak write is kept in the step's own transaction.

Appendix A (tests/test_r4c_peak_restart.py) covers the candle path across a process
restart. These cover the quote path, the pending state before it is folded, rollback,
duplicate replay, separate accounts, committed fills and events, read-only reports, and
why the peak is stored rather than recomputed after the restart.
"""
import hashlib
import sqlite3
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

import pytest

from learning._portfolio_equity import (
    UNRECONCILED_PEAK_REASON, equity_state, observe_equity, observe_step_equity,
    pending_equity_peaks,
)
from learning._portfolio_risk_gates import circuit_breaker_gate
from learning.paper_portfolio import PaperPortfolio
from tests.test_p05_partial_quantity import _quote, _register, _tracker

PEAK_WRITE = "learning._portfolio_equity.record_equity_peak"
FOLD_WRITE = "learning._portfolio_equity._upsert_peak"


def _locked(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


def _peaks(store):
    with store._connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT account_id, observed_at_ms, equity_usdt FROM paper_equity_peaks "
            "ORDER BY account_id, observed_at_ms")]


def _evidence(store):
    with store._connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT account_id, observed_at_ms, equity_usdt FROM paper_equity_peak_evidence "
            "ORDER BY account_id, observed_at_ms")]


def _ledger(store):
    """Everything the step books, except the peak tables."""
    with store._connect() as conn:
        trades = [tuple(r) for r in conn.execute(
            "SELECT paper_trade_id, status, fill_time_ms, partial_time_ms, exit_time_ms, "
            "net_r FROM paper_trades ORDER BY paper_trade_id")]
        positions = [tuple(r) for r in conn.execute(
            "SELECT paper_trade_id, allocation_status, opened_at_ms, closed_at_ms, net_pnl_usdt "
            "FROM paper_portfolio_positions ORDER BY paper_trade_id")]
        events = [tuple(r) for r in conn.execute(
            "SELECT paper_trade_id, event_type, event_time_ms FROM paper_portfolio_events "
            "ORDER BY event_time_ms, paper_trade_id, event_type")]
    return trades, positions, events


def _gate(portfolio, conn, as_of, limit=10.0):
    portfolio.config = replace(portfolio.config, circuit_breakers_enabled=True,
                               max_equity_drawdown_pct=limit)
    state = equity_state(portfolio, conn, as_of, prefer_live=True)
    return state, circuit_breaker_gate(portfolio, conn, as_of, state, record=False)


def _live(path, *, fail=None, prices=None, restart_after=None):
    """Quote steps 1..n; ``fail`` maps a step to the patch active during it."""
    tr = _tracker(path, .5)
    sym, d, plan = _register(tr, "LONG")
    prices = prices or [100.0, plan.take_profit, plan.take_profit_2]
    for step, price in enumerate(prices, start=1):
        if restart_after is not None and step == restart_after + 1:
            tr = _tracker(path, .5)  # a new tracker and portfolio: nothing kept in memory
        with (fail or {}).get(step, nullcontext()):
            _quote(tr, sym, price, step, d)
    return tr, plan


def test_quote_path_failure_is_kept_in_sqlite_and_survives_a_restart(tmp_path):
    clean, _ = _live(tmp_path / "clean")
    failed, _ = _live(tmp_path / "failed", fail={2: patch(PEAK_WRITE, _locked)})
    # stopped right after the failed step: the peak is already on disk, not in memory
    probe = _tracker(tmp_path / "stopped", .5)
    sym, d, plan = _register(probe, "LONG")
    _quote(probe, sym, 100.0, 1, d)
    with patch(PEAK_WRITE, _locked):
        _quote(probe, sym, plan.take_profit, 2, d)
    kept = _evidence(probe.store)
    assert len(kept) == 1 and kept[0][1] in [t for _, t, _ in _peaks(clean.store)]
    restarted = _tracker(tmp_path / "stopped", .5)  # new objects on the same database
    assert pending_equity_peaks(restarted.portfolio)[0]["as_of_ms"] == kept[0][1]
    _quote(restarted, sym, plan.take_profit_2, 3, d)
    assert _peaks(restarted.store) == _peaks(clean.store) == _peaks(failed.store)
    assert _evidence(restarted.store) == [] and _evidence(failed.store) == []
    assert _ledger(restarted.store) == _ledger(clean.store) == _ledger(failed.store)


def test_pending_peak_blocks_new_entries_with_a_reason_but_not_exits(tmp_path):
    clean, plan = _live(tmp_path / "clean")
    # Step 2 (partial take-profit, a reduction) fails to write its peak; step 3 cannot fold it.
    tr, _ = _live(tmp_path / "pending", fail={2: patch(PEAK_WRITE, _locked)},
                  prices=[100.0, plan.take_profit])
    sym = "AAA/USDT:USDT"
    restarted = _tracker(tmp_path / "pending", .5)
    kept = _evidence(restarted.store)
    assert len(kept) == 1
    as_of = kept[0][1] + 500
    with restarted.store._connect() as conn:
        state, gate = _gate(restarted.portfolio, conn, as_of)
    # the kept value already counts for the drawdown, and new entries wait with a reason
    assert state["recorded_high_water_mark_usdt"] == pytest.approx(kept[0][2])
    assert gate["allowed"] is False and gate["reasons"] == [UNRECONCILED_PEAK_REASON]
    # the entry path folds first; when SQLite still refuses, the entry is blocked
    with restarted.store._connect() as conn, patch(FOLD_WRITE, _locked):
        conn.execute("BEGIN IMMEDIATE")
        state = observe_equity(restarted.portfolio, conn, as_of, prefer_live=True)
        gate = circuit_breaker_gate(restarted.portfolio, conn, as_of, state, record=False)
        assert gate["allowed"] is False and UNRECONCILED_PEAK_REASON in gate["reasons"]
        conn.rollback()
    # an exit still goes through while the peak cannot be folded
    with patch(FOLD_WRITE, _locked):
        _quote(restarted, sym, plan.take_profit_2, 3, 1)
    with restarted.store._connect() as conn:
        status = conn.execute("SELECT status FROM paper_trades").fetchone()[0]
        position = conn.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()[0]
    assert status not in {"OPEN", "PARTIAL_OPEN"} and position == "CLOSED"
    # The kept value is never lost. Since R2b pays the partial's fee at step 2, the
    # close at TP2 is a real new peak; its write is refused too, so it is kept as
    # well, with the same account, time and value as the clean run's close peak.
    after_exit = _evidence(restarted.store)
    clean_peaks = _peaks(clean.store)
    new_peaks = [p for p in clean_peaks if p[1] > kept[0][1]]
    assert after_exit[:1] == kept
    assert [(a, t) for a, t, _ in after_exit[1:]] == [(a, t) for a, t, _ in new_peaks]
    for got, want in zip(after_exit[1:], new_peaks):
        assert got[2] == pytest.approx(want[2], abs=1e-9)
    # once SQLite accepts the write, the next step folds it and the gate passes under its limit
    with restarted.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        step = observe_step_equity(restarted.portfolio, conn, as_of + 2000)
        state, gate = _gate(restarted.portfolio, conn, as_of + 2000)
    assert step["flushed"] == len(after_exit) and step["pending"] == 0
    assert gate["allowed"] is True and gate["reasons"] == []
    assert _peaks(restarted.store) == _peaks(clean.store)


def test_kept_peak_rolls_back_with_its_step(tmp_path):
    tr, plan = _live(tmp_path / "a", prices=[100.0])
    _quote(tr, "AAA/USDT:USDT", plan.take_profit, 2, 1)
    with tr.store._connect() as conn:
        as_of = conn.execute("SELECT MAX(observed_at_ms) FROM paper_equity_peaks").fetchone()[0]
        conn.execute("DELETE FROM paper_equity_peaks")  # the step's peak is new again
    before = (_peaks(tr.store), _evidence(tr.store))
    with pytest.raises(RuntimeError), tr.store._connect() as conn, patch(PEAK_WRITE, _locked):
        conn.execute("BEGIN IMMEDIATE")
        result = observe_step_equity(tr.portfolio, conn, as_of)
        assert result["reason"] == "write_failed" and result["kept"] is True
        assert conn.execute("SELECT COUNT(*) FROM paper_equity_peak_evidence").fetchone()[0] == 1
        raise RuntimeError("the step's transaction rolls back")
    # the kept peak was part of the step's transaction, so it went with it
    assert (_peaks(tr.store), _evidence(tr.store)) == before


def test_duplicate_replay_keeps_one_peak_and_one_evidence_row(tmp_path):
    clean, plan = _live(tmp_path / "clean", prices=[100.0, 100.24])
    tr, _ = _live(tmp_path / "a", fail={2: patch(PEAK_WRITE, _locked)}, prices=[100.0, 100.24])
    kept = _evidence(tr.store)
    as_of = kept[0][1]
    for _ in range(2):  # the same failed step replayed: still one kept row, same value
        with tr.store._connect() as conn, patch(PEAK_WRITE, _locked), patch(FOLD_WRITE, _locked):
            conn.execute("BEGIN IMMEDIATE")
            observe_step_equity(tr.portfolio, conn, as_of)
    assert _evidence(tr.store) == kept
    for _ in range(2):  # folding twice writes the peak once
        with tr.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            observe_step_equity(tr.portfolio, conn, as_of)
    assert _evidence(tr.store) == [] and _peaks(tr.store) == _peaks(clean.store)
    # replaying the same quote books nothing twice
    ledger = _ledger(tr.store)
    _quote(tr, "AAA/USDT:USDT", 100.24, 2, 1)
    assert _ledger(tr.store) == ledger and _peaks(tr.store) == _peaks(clean.store)


def test_kept_peak_belongs_to_its_account_only(tmp_path):
    tr, plan = _live(tmp_path / "a", prices=[100.0, 100.24])
    other = PaperPortfolio(tr.store, replace(tr.portfolio.config, account_id="other-usdt"))
    as_of = max(t for _, t, _ in _peaks(tr.store)) + 1
    with tr.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO paper_equity_peak_evidence(account_id, observed_at_ms, "
                     "equity_usdt, reason, created_at_ms) VALUES (?,?,?,?,?)",
                     (tr.portfolio.account_id, as_of, 150.0, "test", 0))
    with tr.store._connect() as conn:
        _, mine = _gate(tr.portfolio, conn, as_of + 1)
        theirs_state, theirs = _gate(other, conn, as_of + 1)
    assert UNRECONCILED_PEAK_REASON in mine["reasons"]
    assert theirs["reasons"] == [] and theirs_state["recorded_high_water_mark_usdt"] < 150.0
    assert pending_equity_peaks(other) == []
    with tr.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        observe_step_equity(other, conn, as_of + 2)
    assert _evidence(tr.store) == [(tr.portfolio.account_id, as_of, 150.0)]


def test_read_only_reports_write_nothing_while_a_peak_is_pending(tmp_path):
    tr, plan = _live(tmp_path / "a", fail={2: patch(PEAK_WRITE, _locked)},
                     prices=[100.0, 100.24])

    def digest():
        with tr.store._connect() as conn:
            h = hashlib.sha256()
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                        "ORDER BY name"):
                for row in conn.execute(f"SELECT * FROM {name} ORDER BY 1"):
                    h.update(repr(tuple(row)).encode())
            return h.hexdigest()

    before = digest()
    assert pending_equity_peaks(tr.portfolio)
    tr.portfolio.snapshot()
    tr.active_board(now_ms=max(t for _, t, _ in _evidence(tr.store)) + 500)
    assert digest() == before


def test_the_missed_peak_cannot_be_recomputed_from_later_prices(tmp_path):
    """Why R4c stores the step's value: after candle 4 the step-3 clock reads a lower equity."""
    from tests.test_r4c_peak_restart import run_part
    from tests import test_learning_pipeline as fixtures
    peaks, drawdown, allowed, reasons = run_part(tmp_path / "a.db", "all", True)
    assert peaks[-1] == (1700014400000, pytest.approx(101.0712953125, abs=1e-9))
    assert (drawdown, allowed, reasons) == (1.8185, False, ["DRAWDOWN_LIMIT"])
    fx = fixtures.PaperTradeTrackerTests()
    fx.setUp()
    try:
        from learning.paper_trade_tracker import PaperTradeTracker
        from learning.store import LearningStore
        from config import LEARNING
        tr = PaperTradeTracker(LearningStore(str(tmp_path / "a.db")), fx.tracker_config,
                               fx.policy, LEARNING)
        with tr.store._connect() as conn:
            recomputed = equity_state(tr.portfolio, conn, 1700014400000, prefer_live=True)
        assert recomputed["equity_usdt"] < 100.0 < 101.0712953125
    finally:
        fx.tearDown()
