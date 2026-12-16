"""R4a: đọc báo cáo rủi ro không được ghi đỉnh vốn; xử lý sự kiện vẫn ghi đúng đỉnh.

Đỉnh vốn (``paper_equity_peaks`` và ``paper_accounts.equity_high_water_mark_usdt``)
là mốc của cầu dao drawdown. Nó chỉ được ghi trên đường xử lý sự kiện của tài
khoản mô phỏng, không phụ thuộc ai đó có mở báo cáo hay không.
"""
from dataclasses import replace
from pathlib import Path

import pytest

from learning.tracking.execution_guard import entry_data_gate
from learning.portfolio.equity import equity_state
from learning.portfolio.reporting import snapshot
from learning.portfolio.risk_gates import circuit_breaker_gate
from learning.portfolio.risk_exposure import exposure
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import NOW, RULES, _quote, _register as _register_one, _tracker as _tracker_one
from tests.test_p11c_replay_acceptance import STEPS, Obj, _register, _state, _step, _tracker

LATE = "DDD/USDT:USDT"
LATE_STEP = len(STEPS)        # mốc của lệnh vào sau cùng, sau khi cả ba lệnh đầu đã đóng
GAINED_PEAK = 100.057         # vốn sau khi C chốt một nửa ở bước 2, chưa trừ phí phần chốt (chuỗi P1.1c)


def partial_book(tmp_path):
    tr = _tracker_one(tmp_path, .5)
    sym, direction, plan = _register_one(tr, "LONG")
    _quote(tr, sym, 100.0, 1, direction)
    _quote(tr, sym, plan.take_profit, 2, direction)
    return tr


def peaks(tracker):
    with tracker.store._connect() as conn:
        rows = conn.execute("SELECT * FROM paper_equity_peaks ORDER BY rowid")
        peak = conn.execute("SELECT equity_high_water_mark_usdt FROM paper_accounts")
        return [tuple(r) for r in rows], [tuple(r) for r in peak]


def test_exposure_works_on_read_only_connection(tmp_path):
    tr = partial_book(tmp_path)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        risk = exposure(tr.portfolio, conn, NOW + 2000)
        again = exposure(tr.portfolio, conn, NOW + 2000)
    assert risk["open_positions"] == 1
    assert again == risk


def test_reading_exposure_never_persists_a_peak(tmp_path):
    tr = partial_book(tmp_path)
    before = peaks(tr)
    with tr.store._connect() as conn:
        exposure(tr.portfolio, conn, NOW + 2000)
    after = peaks(tr)
    assert before == after, (before, after)


def test_reading_exposure_later_than_the_last_event_never_persists_a_peak(tmp_path):
    """Đọc ở mốc sau sự kiện cuối: vốn mark-to-market có thể cao hơn, vẫn không được ghi."""
    tr = partial_book(tmp_path)
    before = peaks(tr)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        for later in (2_500, 60_000, 3_600_000):
            exposure(tr.portfolio, conn, NOW + later)
            equity_state(tr.portfolio, conn, NOW + later, prefer_live=True)
    assert peaks(tr) == before


def test_account_snapshot_runs_on_a_read_only_connection(tmp_path, monkeypatch):
    """Bảng điều khiển đọc cả vốn lẫn cầu dao; cả hai phải chạy được khi SQLite chỉ cho đọc."""
    from contextlib import contextmanager
    tr = partial_book(tmp_path)
    tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                  max_equity_drawdown_pct=0.01)   # để cầu dao muốn đổi trạng thái
    before = peaks(tr)
    opened = tr.store._connect

    @contextmanager
    def read_only():
        with opened() as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    monkeypatch.setattr(tr.store, "_connect", read_only)
    views = [snapshot(tr.portfolio, now_ms=NOW + later) for later in (2000, 2500, 3_600_000)]
    monkeypatch.setattr(tr.store, "_connect", opened)
    assert all(v["enabled"] for v in views)
    assert peaks(tr) == before
    with tr.store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_circuit_breaker_audit").fetchone()[0] == 0


def test_pure_equity_state_still_reports_the_current_high_water_mark(tmp_path):
    """Hàm đọc vẫn trả mốc đỉnh gồm vốn hiện tại để cầu dao tính đúng, chỉ không ghi."""
    tr = partial_book(tmp_path)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        state = equity_state(tr.portfolio, conn, NOW + 2000, prefer_live=True)
    assert state["equity_high_water_mark_usdt"] == pytest.approx(
        max(100.0, state["equity_usdt"]), abs=1e-12)


# --- ba cách xem, cùng chuỗi sự kiện -----------------------------------------

def _register_late(tracker):
    plan = Obj(side="LONG", entry=100., entry_low=99.9375, entry_high=100.025, stop_loss=99.8,
               take_profit=100.24, take_profit_2=100.384, risk_reward=1.2, basis="synthetic")
    signal = Obj(symbol=LATE, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)
    tracker.register_scalp_setups(
        exchange="binance", scalp_signals=[signal],
        universe={LATE: Obj(execution_rules=for_contract(RULES, LATE), max_leverage=20, ohlcv={})},
        ta_by_symbol={LATE: Obj(as_of_ms=NOW + LATE_STEP * 1000)}, now_ms=NOW + LATE_STEP * 1000)


def _late_quote(tracker):
    stamp = NOW + (LATE_STEP + 1) * 1000
    tracker.update_with_live_prices({LATE: dict(
        event_ms=stamp, received_ms=stamp, update_id=1, bid=99.99, ask=100.0,
        bid_qty=1000., ask_qty=1000.)}, now_ms=stamp)


def _strict(tracker):
    # Chỉ cho lệnh vào cuối: ngưỡng drawdown nhỏ để mốc đỉnh là thứ quyết định lệnh này.
    # Tắt cổng stress ở bước này để nó không chặn trước vì cùng ngưỡng; ba lệnh đầu chạy cấu hình gốc.
    tracker.portfolio.config = replace(tracker.portfolio.config, circuit_breakers_enabled=True,
                                       max_equity_drawdown_pct=0.1, stress_loss_gate_enabled=False)
    return tracker


def _look(tracker, index):
    stamp = NOW + (index + 1) * 1000
    with tracker.store._connect() as conn:
        exposure(tracker.portfolio, conn, stamp)
    snapshot(tracker.portfolio, now_ms=stamp)


def _book(tracker):
    with tracker.store._connect() as conn:
        rows = lambda sql: [tuple(r) for r in conn.execute(sql)]
        late = conn.execute("SELECT allocation_status, portfolio_risk_status FROM paper_portfolio_positions "
                            "WHERE paper_trade_id IN (SELECT paper_trade_id FROM paper_trades WHERE symbol=?)",
                            (LATE,)).fetchone()
        stamp = NOW + (LATE_STEP + 1) * 1000
        gate = circuit_breaker_gate(tracker.portfolio, conn, stamp,
                                    equity_state(tracker.portfolio, conn, stamp, prefer_live=True),
                                    record=False)
        return {
            **_state(tracker),
            "peaks": rows("SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms"),
            "hwm": rows("SELECT equity_high_water_mark_usdt FROM paper_accounts"),
            # created_at_ms là giờ máy lúc ghi, không phải quyết định; so mọi cột còn lại.
            "breaker": rows("SELECT account_id, event_time_ms, old_state, new_state, reasons_json, "
                            "equity_usdt, drawdown_pct, consecutive_losses, details_json "
                            "FROM paper_circuit_breaker_audit ORDER BY rowid"),
            "late_entry": tuple(late) if late else None,
            "gate": (gate["allowed"], gate.get("reasons"), round(gate.get("drawdown_pct", 0.0), 9)),
        }


def _replay(path, view, *, at_partial=True):
    tracker = _tracker(path)
    tracker.portfolio.config = replace(tracker.portfolio.config, ledger_fee_at_partial=at_partial)
    _register(tracker)
    for index in range(len(STEPS)):
        if view == "restart" and index == 2:
            tracker = _tracker(path)                 # tiến trình mới, cùng cơ sở dữ liệu
        _step(tracker, index)
        if view == "each" or (view == "once" and index == 1):
            _look(tracker, index)
    tracker.portfolio.sync()
    _strict(tracker)
    _register_late(tracker)
    _late_quote(tracker)
    if view == "each":
        _look(tracker, LATE_STEP)
    tracker.portfolio.sync()
    return _book(tracker)


@pytest.mark.parametrize("view", ["once", "each", "restart"])
def test_looking_at_the_report_changes_no_book_peak_breaker_or_entry(tmp_path, view):
    unseen = _replay(tmp_path / "unseen", "none")
    seen = _replay(tmp_path / view, view)
    assert seen == unseen


def test_event_path_records_the_peak_when_equity_really_rises(tmp_path):
    """Đối chứng dương: không ai xem, chốt một phần làm vốn tăng thì sự kiện vẫn ghi đỉnh."""
    book = _replay(tmp_path, "none")
    # R2b: phí sàn của phần chốt được ghi ngay ở bước 2 (một dòng FEE fill:partial),
    # nên đỉnh thấp hơn GAINED_PEAK đúng bằng khoản phí đó. Tính phí độc lập từ
    # lượng, giá chốt và 5 bps rồi đối chiếu với sổ, không lấy số đo lại.
    with _tracker(tmp_path).store._connect() as conn:
        fees = [dict(r) for r in conn.execute(
            "SELECT occurred_at_ms, quantity, price, amount_usdt FROM paper_account_ledger "
            "WHERE kind='FEE' AND leg='fill:partial'")]
    assert len(fees) == 1 and fees[0]["occurred_at_ms"] == NOW + 2000
    assert fees[0]["quantity"] == pytest.approx(0.2)
    assert fees[0]["price"] == pytest.approx(100.25)
    fee = fees[0]["quantity"] * fees[0]["price"] * 5 / 10_000
    assert fees[0]["amount_usdt"] == pytest.approx(-fee, abs=1e-9)
    peak = GAINED_PEAK - fee
    assert book["peaks"] == [(NOW + 2000, pytest.approx(peak, abs=1e-9))]
    assert book["hwm"] == [(pytest.approx(peak, abs=1e-9),)]
    # Đỉnh này là mốc của cầu dao: vốn sau đó 99,916 cách đỉnh hơn 0,1% nên lệnh vào cuối bị chặn.
    assert book["gate"][0] is False and "DRAWDOWN_LIMIT" in book["gate"][1]
    assert book["late_entry"] is None or book["late_entry"][0] != "OPEN"


def test_deferred_fee_preserves_the_pre_fee_peak(tmp_path):
    book = _replay(tmp_path, "none", at_partial=False)
    assert book["peaks"] == [(NOW + 2000, pytest.approx(GAINED_PEAK, abs=1e-9))]
    assert book["hwm"] == [(pytest.approx(GAINED_PEAK, abs=1e-9),)]


def test_event_path_writes_no_peak_while_a_mark_is_missing(tmp_path):
    """Thiếu giá đánh dấu thì vốn không đáng tin, đường sự kiện không ghi đỉnh."""
    tr = partial_book(tmp_path)
    with tr.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET live_mark_price=NULL, last_mark_price=NULL, "
                     "last_evaluated_ms=NULL")
        conn.execute("DELETE FROM paper_equity_peaks")
        conn.execute("UPDATE paper_accounts SET equity_high_water_mark_usdt=initial_balance_usdt")
    with tr.store._connect() as conn:
        gate = entry_data_gate(tr.portfolio, conn, NOW + 2500, 10**9)
    assert gate["allowed"] is False
    assert peaks(tr)[0] == []


def test_event_path_never_lowers_a_recorded_peak(tmp_path):
    """Phát lại một sự kiện cũ có vốn thấp hơn không kéo đỉnh đã ghi xuống."""
    tr = partial_book(tmp_path)
    recorded = peaks(tr)
    assert recorded[0], "partial gain must have been recorded by the event path"
    _quote(tr, "AAA/USDT:USDT", 99.95, 3, 1)       # vốn giảm sau đỉnh
    after = peaks(tr)
    assert after[1] == recorded[1]
    assert set(recorded[0]) <= set(after[0])
