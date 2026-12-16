"""P0.6: funding from exchange settlements replaces the estimate once."""

import pytest

from learning.portfolio import funding_settlement as F
from learning.portfolio.reporting import snapshot
from tests.test_p05_partial_quantity import NOW, _quote, _register, _trade, _tracker

H = 3_600_000
SETTLEMENTS = (2, 10, 18)   # hours after NOW, inside the hold
AFTER_EXIT = 26             # proves the history was read past the exit


def _rows(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM paper_account_ledger ORDER BY occurred_at_ms, kind, leg")]


def _hold(tracker, side, *, partial=False):
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    if partial:
        _quote(tracker, symbol, plan.take_profit, 4 * 3600, d)   # partial at +4 h
    _quote(tracker, symbol, plan.take_profit_2, 20 * 3600, d)    # exit at +20 h
    return symbol


def _publish(tracker, symbol, *, mark=100., rate=.0001, hours=SETTLEMENTS + (AFTER_EXIT,)):
    tracker.store.append_funding_rates("binance", symbol, [
        {"funding_time_ms": NOW + h * H, "funding_rate": rate,
         "mark_price": mark if mark is not None else None} for h in hours])


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_settlements_replace_the_estimate_once(tmp_path, side):
    tracker = _tracker(tmp_path, 0.0)   # no partial: the whole size is held
    symbol = _hold(tracker, side)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED" and trade["funding_cost_pct"] is not None
    estimate = [r for r in _rows(tracker) if r["kind"] == "FUNDING"]
    assert [r["leg"] for r in estimate] == ["estimate"]
    with tracker.store._connect() as conn:
        balance_before = conn.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0]

    _publish(tracker, symbol, mark=101.)
    report = tracker.portfolio.sync()
    assert report["funding_settlements"]["reconciled_positions"] == 1
    assert report["ledger"]["ok"]
    rows = _rows(tracker)
    settled = [r for r in rows if r["kind"] == "FUNDING" and r["leg"].startswith("settlement:")]
    sign = 1 if side == "LONG" else -1
    base = pos["filled_contracts"]
    assert len(settled) == 3
    for row in settled:
        assert row["amount_usdt"] == pytest.approx(-sign * base * 101. * .0001)
        assert row["quantity"] == pytest.approx(base) and row["source"] == "exchange_funding_settlement"
    reversal = [r for r in rows if r["reverses_entry_id"] == estimate[0]["entry_id"]]
    assert len(reversal) == 1 and reversal[0]["amount_usdt"] == pytest.approx(-estimate[0]["amount_usdt"])
    delta = sum(r["amount_usdt"] for r in settled) - estimate[0]["amount_usdt"]
    with tracker.store._connect() as conn:
        balance_after = conn.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0]
    assert balance_after - balance_before == pytest.approx(delta, abs=1e-9)
    # The reversal is booked as known later than the estimate it replaces.
    assert reversal[0]["known_at_ms"] >= estimate[0]["known_at_ms"]

    # Re-running books nothing more.
    again = tracker.portfolio.sync()
    assert again["funding_settlements"]["reconciled_positions"] == 0
    assert _rows(tracker) == rows
    block = snapshot(tracker.portfolio)["funding"]
    assert block["settled_positions"] == 1 and block["estimated_positions"] == 0
    assert block["settled_funding_usdt"] == pytest.approx(sum(r["amount_usdt"] for r in settled), abs=1e-6)


def test_partial_pays_settlements_after_it_on_the_remainder(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol = _hold(tracker, "LONG", partial=True)
    trade, pos = _trade(tracker)
    assert trade["partial_time_ms"] == NOW + 4 * 3600 * 1000
    _publish(tracker, symbol)
    tracker.portfolio.sync()
    settled = {r["occurred_at_ms"]: r for r in _rows(tracker) if r["leg"].startswith("settlement:")}
    assert settled[NOW + 2 * H]["quantity"] == pytest.approx(pos["filled_contracts"])
    for hour in (10, 18):
        assert settled[NOW + hour * H]["quantity"] == pytest.approx(trade["remaining_quantity"])


@pytest.mark.parametrize("missing", ["mark", "after_exit", "gap"])
def test_incomplete_history_keeps_the_estimate(tmp_path, missing):
    tracker = _tracker(tmp_path, 0.0)
    symbol = _hold(tracker, "LONG")
    if missing == "mark":
        _publish(tracker, symbol, mark=None)
    elif missing == "after_exit":
        _publish(tracker, symbol, hours=SETTLEMENTS)
    else:
        _publish(tracker, symbol, hours=(2, 18, AFTER_EXIT))   # 16 h gap
    report = tracker.portfolio.sync()
    assert report["funding_settlements"]["reconciled_positions"] == 0
    assert not [r for r in _rows(tracker) if r["leg"].startswith("settlement:")]
    assert snapshot(tracker.portfolio)["funding"]["estimated_positions"] == 1


def test_rollback_books_one_cost_row(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "enabled", lambda config: False)
    tracker = _tracker(tmp_path, 0.0)
    symbol = _hold(tracker, "LONG")
    _publish(tracker, symbol)
    report = tracker.portfolio.sync()
    assert report["funding_settlements"] is None
    assert [r["kind"] for r in _rows(tracker) if r["kind"] in ("COSTS", "FUNDING")] == ["COSTS"]
