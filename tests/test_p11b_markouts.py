"""P1.1: giá sau khớp 1/5/30/60 giây theo chiều lệnh (markout-v1)."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import learning.tracking.live_matching as live_matching
from config.execution import ExecutionConfig
from learning.execution import markout as mk
from learning.execution_tape import ExecutionTape
from scanner.scalp_execution import ScalpExecutionService
from tests.test_p05_partial_quantity import NOW, _register, _trade, _tracker


def _fill(side="LONG", leg="entry", price=100.0, at=NOW, symbol="BTC/USDT"):
    return {"paper_trade_id": "t1", "leg": leg, "fill_time_ms": at, "symbol": symbol,
            "side": side, "fill_price": price}


def _q(offset_ms, bid, ask=None, at=NOW):
    return {"event_ms": at + offset_ms, "bid": bid, "ask": bid + .02 if ask is None else ask}


# --- quy tắc tính -----------------------------------------------------------

@pytest.mark.parametrize("side,leg,direction", [
    ("LONG", "entry", 1), ("SHORT", "entry", -1), ("LONG", "exit", -1),
    ("SHORT", "exit", 1), ("LONG", "partial", -1),
])
def test_order_direction_is_buy_or_sell(side, leg, direction):
    assert mk.order_direction(side, leg) == direction


def test_each_horizon_uses_the_first_quote_at_or_after_it():
    tracker = mk.MarkoutTracker()
    tracker.register(_fill(price=100.0))
    rows = []
    for offset, bid in [(500, 120), (1000, 100.09), (1200, 50), (5300, 99.89),
                        (30_000, 100.19), (60_100, 100.0)]:
        rows += tracker.observe("BTCUSDT", _q(offset, bid))
    assert [r["horizon_ms"] for r in rows] == [1000, 5000, 30000, 60000]
    assert [r["quote_time_ms"] - NOW for r in rows] == [1000, 5300, 30_000, 60_100]
    assert [round(r["markout_bps"], 6) for r in rows] == [10.0, -10.0, 20.0, 1.0]
    assert all(r["status"] == mk.OK for r in rows) and not tracker.pending


def test_a_quote_before_the_fill_or_the_horizon_is_never_used():
    tracker = mk.MarkoutTracker()
    assert tracker.observe("BTCUSDT", _q(-10, 200)) == []
    tracker.register(_fill())
    assert tracker.observe("BTCUSDT", _q(999, 200)) == []
    assert tracker.observe("BTCUSDT", _q(1000, 100))[0]["horizon_ms"] == 1000


def test_short_and_exit_signs_follow_the_order():
    for fill, expected in [(_fill("SHORT"), -10.0), (_fill("LONG", "exit"), -10.0),
                           (_fill("SHORT", "exit"), 10.0)]:
        tracker = mk.MarkoutTracker(horizons_ms=(1000,))
        tracker.register(fill)
        assert tracker.observe("BTCUSDT", _q(1000, 100.09))[0]["markout_bps"] == pytest.approx(expected)


def test_late_and_missing_quotes_have_no_number():
    tracker = mk.MarkoutTracker(horizons_ms=(1000, 5000), max_gap_ms=2000)
    tracker.register(_fill())
    late = tracker.observe("BTCUSDT", _q(3001, 101))          # 2001 ms after the 1 s mark
    assert [(r["horizon_ms"], r["status"], r["markout_bps"]) for r in late] == [
        (1000, mk.LATE, None)]
    assert tracker.expire(NOW + 7000) == []
    missing = tracker.expire(NOW + 7001)
    assert [(r["horizon_ms"], r["status"]) for r in missing] == [(5000, mk.MISSING)]
    assert not tracker.pending


def test_other_symbols_do_not_count_and_names_are_matched():
    tracker = mk.MarkoutTracker(horizons_ms=(1000,))
    tracker.register(_fill(symbol="ETH/USDT:USDT"))
    assert tracker.observe("BTCUSDT", _q(1000, 1)) == []
    assert tracker.observe("ETHUSDT", _q(1000, 100))[0]["symbol"] == "ETH/USDT:USDT"


def test_pending_list_is_bounded():
    tracker = mk.MarkoutTracker(max_pending=1)
    tracker.register(_fill())
    tracker.register(_fill())
    assert len(tracker.pending) == 1 and tracker.dropped == 1


def test_stored_markout_is_never_overwritten(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    first = mk.MarkoutTracker(horizons_ms=(1000,))
    first.register(_fill())
    row = first.observe("BTCUSDT", _q(1000, 101))[0]
    with tracker.store._connect() as conn:
        assert mk.store(conn, [row]) == 1
        assert mk.store(conn, [{**row, "markout_bps": 0.0}]) == 0
        assert conn.execute("SELECT markout_bps FROM paper_fill_markouts").fetchone()[0] \
            == pytest.approx(row["markout_bps"])


# --- dịch vụ khớp trực tiếp -------------------------------------------------

SYMBOL = "AAA/USDT:USDT"


def _service_quote(offset_ms, bid, step):
    stamp = NOW + offset_ms
    return {"contract": "AAAUSDT", "exchange": "binance", "bid": bid, "ask": round(bid + .01, 6),
            "bid_qty": 1000., "ask_qty": 1000., "event_ms": stamp, "received_ms": stamp + 3,
            "update_id": step, "source": "book_ws"}


QUOTES = [(1000, 100.0), (1500, 100.01), (2100, 100.03), (6000, 99.99),
          (31_000, 100.05), (61_500, 100.02)]


def _run_service(tmp_path, tape=None):
    tracker = _tracker(tmp_path, 0.5)
    if tape is not None:
        tracker.execution_audit = ExecutionTape(tracker, tmp_path / "tapes",
                                                execution=ExecutionConfig(trading_mode="SCALP_ONLY"))
    _register(tracker, "LONG")
    service = ScalpExecutionService(tracker.store, SimpleNamespace(), tracker=tracker)
    for step, (offset, bid) in enumerate(QUOTES, 1):
        quote = _service_quote(offset, bid, step)
        # The service matches on its wall clock; pin it to the quote's arrival.
        with patch.object(live_matching, "_now_ms", lambda q=quote: q["received_ms"]):
            sample = service._match_batch([(quote, 0.0)])[0]
        assert len(sample) == 9
    return tracker, service


def _stored(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM paper_fill_markouts ORDER BY horizon_ms")]


def test_service_records_entry_markouts_and_the_fill_clock(tmp_path):
    tracker, service = _run_service(tmp_path)
    trade, _ = _trade(tracker)
    assert trade["status"] == "OPEN" and trade["fill_time_ms"] == NOW + 1000
    rows = _stored(tracker)
    assert [r["horizon_ms"] for r in rows] == [1000, 5000, 30000, 60000]
    assert [r["quote_time_ms"] - NOW for r in rows] == [2100, 6000, 31_000, 61_500]
    entry = trade["actual_entry_price"]
    assert rows[0]["markout_bps"] == pytest.approx((100.035 - entry) / entry * 10_000)
    assert all(r["leg"] == "entry" and r["order_direction"] == 1 for r in rows)
    assert service.metrics()["markouts"]["written"] == 4
    with tracker.store._connect() as conn:
        meta = json.loads(conn.execute("SELECT metadata_json FROM paper_trade_events "
                                       "WHERE event_type='ENTRY_FILLED'").fetchone()[0])
    assert meta["quote_received_ms"] == NOW + 1003 and meta["matched_at_ms"] == NOW + 1003
    assert "fill_event_to_commit_ms" in service.metrics()["timings"]


def test_markouts_rebuilt_from_the_recorded_tape_match_the_live_ones(tmp_path):
    tracker, _ = _run_service(tmp_path, tape=True)
    tracker.execution_audit.close()
    live = _stored(tracker)
    with tracker.store._connect() as conn:
        fills = mk.fills_from_events(conn)
    offline = mk.markouts_for(fills, mk.quotes_from_tape(tracker.execution_audit.path))
    key = lambda r: (r["leg"], r["horizon_ms"], r["quote_time_ms"], round(r["markout_bps"], 9))
    assert sorted(map(key, offline)) == sorted(map(key, live))


def test_write_failure_keeps_rows_and_matching_goes_on(tmp_path):
    import sqlite3
    tracker = _tracker(tmp_path, 0.5)
    service = ScalpExecutionService(tracker.store, SimpleNamespace(), tracker=tracker)
    service.markout_backlog = [{"x": 1}]
    with patch("learning.execution.markout.store", side_effect=sqlite3.OperationalError("database is locked")):
        service._store_markouts()
    assert service.markout_write_errors == 1 and service.markout_backlog == [{"x": 1}]


def test_summary_groups_by_leg_and_horizon(tmp_path):
    tracker, _ = _run_service(tmp_path)
    with tracker.store._connect() as conn:
        report = mk.summary(conn)
    groups = {(g["leg"], g["horizon_ms"]): g for g in report["groups"]}
    assert set(groups) == {("entry", h) for h in mk.HORIZONS_MS}
    assert groups[("entry", 1000)][mk.OK] == 1
    assert groups[("entry", 5000)]["adverse_share"] == 1.0   # mid 100.0 < fill
