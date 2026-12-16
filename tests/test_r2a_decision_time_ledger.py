"""R2a: what was known at a decision stays apart from the ledger after late adjustments.

A LONG closes at +20 h with an estimated +0.087493 USDT. Three funding
settlements (mark 101, rate 0.001) published later and reconciled at +27 h
change it to -0.023708 USDT. A decision replayed at +21 h must still see what
was known then (balance 100.087493, a winning trade, that peak); the adjusted
ledger reads 99.976292 and a losing trade. Spec: docs/reviews/agent-trao-doi.md,
"Hàng đợi của Agent 2", R2a.
"""
import pytest

from learning.portfolio import account_ledger as L
from learning.portfolio import funding_settlement as F
from tests.test_p05_partial_quantity import NOW, _trade, _tracker
from tests.test_p06c_funding_settlements import _hold, _rows

H = 3_600_000
SETTLEMENTS = (2, 10, 18)
AFTER_EXIT = 26
RECONCILED = NOW + 27 * H
DECISION = NOW + 21 * H
KNOWN_AT_CLOSE = 0.087493
ADJUSTED = -0.023708
TOL = 1e-6


def _publish(tracker, symbol, *, mark=101., rate=.001, source="binance_vision", hours=SETTLEMENTS + (AFTER_EXIT,)):
    tracker.store.append_funding_rates("binance", symbol, [
        {"funding_time_ms": NOW + h * H, "funding_rate": rate, "mark_price": mark} for h in hours], source=source)


def _reconcile(tracker, at=RECONCILED):
    with tracker.store._connect() as conn:
        return F.reconcile_closed(tracker.portfolio, conn, at)


def _closed(tmp_path, *, mark=101.):
    tracker = _tracker(tmp_path, 0.0)
    symbol = _hold(tracker, "LONG")
    trade, _ = _trade(tracker)
    assert trade["exit_time_ms"] == NOW + 20 * H
    if mark is not ...:
        _publish(tracker, symbol, mark=mark)
    return tracker, symbol, str(trade["paper_trade_id"])


def _account(tracker):
    with tracker.store._connect() as conn:
        return conn.execute("SELECT account_id, initial_balance_usdt FROM paper_accounts").fetchone()


def test_balance_known_at_the_decision_and_after_adjustment(tmp_path):
    tracker, _, _ = _closed(tmp_path)
    assert _reconcile(tracker)["reconciled_positions"] == 1
    account, initial = _account(tracker)
    with tracker.store._connect() as conn:
        known = L.balance(conn, account, initial, as_of_ms=DECISION, known_by_ms=DECISION)
        adjusted = L.balance(conn, account, initial, as_of_ms=DECISION)
    assert known == pytest.approx(100 + KNOWN_AT_CLOSE, abs=TOL)
    assert adjusted == pytest.approx(100 + ADJUSTED, abs=TOL)


def test_trade_outcome_is_a_win_when_decided_and_a_loss_after_settlement(tmp_path):
    tracker, _, trade_id = _closed(tmp_path)
    _reconcile(tracker)
    account, _ = _account(tracker)
    with tracker.store._connect() as conn:
        known = L.trade_outcomes(conn, account, as_of_ms=DECISION, known_by_ms=DECISION)
        adjusted = L.trade_outcomes(conn, account, as_of_ms=RECONCILED + H)
        never_closed = L.trade_outcomes(conn, account, as_of_ms=NOW + 19 * H)
    assert [(o["paper_trade_id"], round(o["net_usdt"], 6)) for o in known] == [(trade_id, KNOWN_AT_CLOSE)]
    assert [(o["paper_trade_id"], round(o["net_usdt"], 6)) for o in adjusted] == [(trade_id, ADJUSTED)]
    assert known[0]["closed_at_ms"] == adjusted[0]["closed_at_ms"] == NOW + 20 * H
    assert adjusted[0]["adjusted"] is True and known[0]["adjusted"] is False
    assert never_closed == []                       # the trade had not closed yet


def test_daily_pnl_and_peak_read_what_was_known(tmp_path):
    tracker, _, _ = _closed(tmp_path)
    _reconcile(tracker)
    account, initial = _account(tracker)
    with tracker.store._connect() as conn:
        day_known = L.trading_pnl_between(conn, account, NOW, DECISION, known_by_ms=DECISION)
        day_adjusted = L.trading_pnl_between(conn, account, NOW, DECISION)
        peak_known = L.peak_balance(conn, account, initial, DECISION, known_by_ms=DECISION)
        peak_adjusted = L.peak_balance(conn, account, initial, DECISION)
    assert day_known == pytest.approx(KNOWN_AT_CLOSE, abs=TOL)
    assert day_adjusted == pytest.approx(ADJUSTED, abs=TOL)
    # Known at +21 h the account had peaked at 100.087493; adjusted, it never rose above 100.
    assert peak_known == pytest.approx(100 + KNOWN_AT_CLOSE, abs=TOL)
    assert peak_adjusted == pytest.approx(100.0, abs=TOL)


def test_reconciliation_is_booked_at_the_replay_clock_once(tmp_path):
    tracker, _, _ = _closed(tmp_path)
    _reconcile(tracker)
    rows = _rows(tracker)
    late = [r for r in rows if r["leg"].startswith("settlement:") or r["reverses_entry_id"]]
    assert len(late) == 4 and {r["known_at_ms"] for r in late} == {RECONCILED}
    # Sent again, and from a new tracker on the same database (a restart): nothing more.
    assert _reconcile(tracker, RECONCILED + H)["reconciled_positions"] == 0
    restarted = _tracker(tmp_path, 0.0)
    assert _reconcile(restarted, RECONCILED + 2 * H)["reconciled_positions"] == 0
    assert _rows(restarted) == rows


def test_a_mark_published_later_with_its_source_completes_the_settlements(tmp_path):
    tracker, symbol, _ = _closed(tmp_path, mark=None)
    assert _reconcile(tracker)["reconciled_positions"] == 0      # rates without marks: estimate kept
    _publish(tracker, symbol, mark=101., source="binance_api")
    assert _reconcile(tracker, RECONCILED + H)["reconciled_positions"] == 1
    account, initial = _account(tracker)
    with tracker.store._connect() as conn:
        assert L.balance(conn, account, initial) == pytest.approx(100 + ADJUSTED, abs=TOL)
        marks = conn.execute(
            "SELECT funding_time_ms, source, mark_price FROM funding_mark_supplements ORDER BY funding_time_ms"
        ).fetchall()
    assert [(int(r[0]), r[1], r[2]) for r in marks] == [
        (NOW + h * H, "binance_api", 101.) for h in SETTLEMENTS + (AFTER_EXIT,)]


def test_marks_from_two_sources_that_disagree_keep_the_estimate(tmp_path):
    tracker, symbol, _ = _closed(tmp_path, mark=None)
    _publish(tracker, symbol, mark=101., source="binance_api")
    _publish(tracker, symbol, mark=105., source="other_api", hours=(10,))
    assert _reconcile(tracker)["reconciled_positions"] == 0
    with tracker.store._connect() as conn:
        kinds = [r[0] for r in conn.execute(
            "SELECT kind FROM funding_conflicts WHERE funding_time_ms=?", (NOW + 10 * H,))]
    assert kinds == ["mark_disagrees"]
    assert [r["leg"] for r in _rows(tracker) if r["kind"] == "FUNDING"] == ["estimate"]


def test_a_stored_mark_is_not_replaced_by_a_later_one(tmp_path):
    tracker, symbol, _ = _closed(tmp_path)                   # marks 101 stored with the rates
    _publish(tracker, symbol, mark=101., source="binance_api")  # agrees: nothing to add
    _reconcile(tracker)
    with tracker.store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM funding_mark_supplements").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM funding_conflicts").fetchone()[0] == 0
