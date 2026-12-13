"""R4d edges: a candle step stopped between its writes and its sync.

Appendix A's candles (tests/test_r4c_peak_restart.py). The stop is a BaseException
raised where sync would start, so nothing of sync runs, as with a killed process; the
next tracker opens the same SQLite file.
"""
import sqlite3
from dataclasses import replace
from unittest.mock import patch

import pytest

from learning._portfolio_equity import (STEP_MARK_TABLE, UNRECONCILED_PEAK_REASON, equity_state,
                                        open_step_marks)
from learning._portfolio_risk_gates import circuit_breaker_gate
from learning.paper_portfolio import PaperPortfolio
from types import SimpleNamespace

from tests.test_r4c_peak_restart import ROWS, run_part

STEP3_MS = 1_700_014_400_000
STEP4_MS = STEP3_MS + 3_600_000
PEAK = 101.071295


class _Stop(BaseException):
    pass


def _stop_at(*clocks):
    original = PaperPortfolio.sync

    def stop(self, *args, **kwargs):
        if kwargs.get("observe_at_ms") in clocks:
            raise _Stop()
        return original(self, *args, **kwargs)
    return patch.object(PaperPortfolio, "sync", stop)


def _marks(db):
    with sqlite3.connect(db) as conn:
        return [r[0] for r in conn.execute(f"SELECT observe_at_ms FROM {STEP_MARK_TABLE} ORDER BY 1")]


def _peaks(db):
    with sqlite3.connect(db) as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT observed_at_ms, ROUND(equity_usdt, 6) FROM paper_equity_peaks ORDER BY 1")]


def _start(db, stop_clocks=(STEP3_MS,)):
    with _stop_at(*stop_clocks), pytest.raises(_Stop):
        run_part(db, "start", False)


def test_a_completed_step_leaves_no_mark(tmp_path):
    peaks, drawdown, allowed, reasons = run_part(tmp_path / "a.db", "all", False)
    assert _marks(tmp_path / "a.db") == []
    assert peaks[-1][0] == STEP3_MS and peaks[-1][1] == pytest.approx(PEAK, abs=1e-6)
    assert allowed is False and reasons == ["DRAWDOWN_LIMIT"]


def test_the_stopped_step_keeps_its_mark_and_blocks_new_entries_until_replayed(tmp_path):
    db = tmp_path / "a.db"
    _start(db)
    assert _marks(db) == [STEP3_MS]
    # Between the stop and the next candle step (a quote, a report, an entry check),
    # new entries wait with a reason; the drawdown alone would let them through.
    from tests import test_learning_pipeline as pipeline
    from learning.paper_trade_tracker import PaperTradeTracker
    from learning.store import LearningStore
    from config import LEARNING
    fx = pipeline.PaperTradeTrackerTests()
    fx.setUp()
    try:
        tr = PaperTradeTracker(LearningStore(str(db)), fx.tracker_config, fx.policy, LEARNING)
        tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                      max_equity_drawdown_pct=1.0)
        assert open_step_marks(tr.portfolio) == [STEP3_MS]
        # Candle 4 is stored but no candle step has run yet: marks are fresh, the
        # drawdown from the recorded peak is 0, and the stopped step still blocks.
        tr.sync_active_bars(exchange="binance", universe={"BTC/USDT": SimpleNamespace(
            ohlcv={"1h": pipeline._frame(fx.start_ms, ROWS[:4])})})
        with tr.store._connect() as conn:
            state = equity_state(tr.portfolio, conn, STEP4_MS, prefer_live=True)
            gate = circuit_breaker_gate(tr.portfolio, conn, STEP4_MS, state, record=False)
        assert state["missing_marks"] == 0
        assert gate["allowed"] is False and gate["reasons"] == [UNRECONCILED_PEAK_REASON]
        # A step at the stopped step's own clock is not blocked by its own mark.
        with tr.store._connect() as conn:
            gate = circuit_breaker_gate(tr.portfolio, conn, STEP3_MS, state, record=False)
        assert UNRECONCILED_PEAK_REASON not in gate["reasons"]
    finally:
        fx.tearDown()
    peaks, drawdown, allowed, reasons = run_part(db, "resume", False)
    assert _marks(db) == []
    assert dict(map(tuple, peaks))[STEP3_MS] == pytest.approx(PEAK, abs=1e-6)
    assert drawdown == pytest.approx(1.8185, abs=1e-4)
    assert allowed is False and reasons == ["DRAWDOWN_LIMIT"]


def test_replay_matches_the_run_that_never_stopped(tmp_path):
    run_part(tmp_path / "clean.db", "all", False)
    _start(tmp_path / "stopped.db")
    run_part(tmp_path / "stopped.db", "resume", False)
    assert _peaks(tmp_path / "stopped.db") == _peaks(tmp_path / "clean.db")
    with sqlite3.connect(tmp_path / "clean.db") as a, sqlite3.connect(tmp_path / "stopped.db") as b:
        query = ("SELECT kind, leg, occurred_at_ms, ROUND(amount_usdt, 9) FROM paper_account_ledger "
                 "ORDER BY occurred_at_ms, kind, leg, amount_usdt")
        assert a.execute(query).fetchall() == b.execute(query).fetchall()  # nothing booked twice
        query = "SELECT status, exit_time_ms, ROUND(net_r, 9) FROM paper_trades ORDER BY paper_trade_id"
        assert a.execute(query).fetchall() == b.execute(query).fetchall()


def test_two_stops_in_a_row_are_both_replayed_in_order(tmp_path):
    db = tmp_path / "a.db"
    _start(db)
    with _stop_at(STEP4_MS), pytest.raises(_Stop):
        run_part(db, "resume", False)       # replays step 3, then stops before step 4's sync
    assert _marks(db) == [STEP4_MS]
    assert dict(_peaks(db))[STEP3_MS] == pytest.approx(PEAK, abs=1e-6)
    peaks, drawdown, allowed, reasons = run_part(db, "resume", False)
    assert _marks(db) == []
    assert drawdown == pytest.approx(1.8185, abs=1e-4) and allowed is False


def test_the_replay_itself_stopping_keeps_the_mark(tmp_path):
    db = tmp_path / "a.db"
    _start(db)
    with _stop_at(STEP3_MS), pytest.raises(_Stop):
        run_part(db, "resume", False)        # the restart stops again in the replay of step 3
    assert _marks(db) == [STEP3_MS]
    run_part(db, "resume", False)
    assert dict(_peaks(db))[STEP3_MS] == pytest.approx(PEAK, abs=1e-6)


def test_a_locked_begin_stops_the_step_before_it_writes(tmp_path):
    db = tmp_path / "a.db"
    run_part(db, "start", False)
    with sqlite3.connect(db) as conn:
        before = conn.execute("SELECT status, last_mark_price, last_evaluated_ms FROM paper_trades").fetchall()
    locked = sqlite3.OperationalError("database is locked")
    with patch("learning._portfolio_equity.open_step_mark", side_effect=locked), \
            pytest.raises(sqlite3.OperationalError):
        run_part(db, "resume", False)
    with sqlite3.connect(db) as conn:
        after = conn.execute("SELECT status, last_mark_price, last_evaluated_ms FROM paper_trades").fetchall()
    assert after == before and _marks(db) == []


def test_another_accounts_mark_does_not_block_this_account(tmp_path):
    db = tmp_path / "a.db"
    run_part(db, "all", False)
    with sqlite3.connect(db) as conn:
        conn.execute(f"INSERT INTO {STEP_MARK_TABLE} VALUES ('other-account', ?, 0)", (STEP3_MS,))
    peaks, drawdown, allowed, reasons = run_part(db, "resume", False)
    assert UNRECONCILED_PEAK_REASON not in reasons
    assert _marks(db) == [STEP3_MS]          # the other account's mark is left for its own step
