"""R4b (phần ký quỹ): báo cáo rủi ro dùng khối lượng còn lại và ký quỹ thực giữ sau chốt một phần.

Sổ P0.5 ở đây: vào 0,4 hợp đồng giá 100 (danh nghĩa 40 USDT, ký quỹ 2,2), chốt 50% ở TP1.
"""
import pytest

from learning.portfolio.equity import equity_state
from learning.portfolio.risk_exposure import exposure
from learning.portfolio.stress_loss import stress_state
from tests.test_p05_partial_quantity import NOW, _quote, _register, _tracker

PARTIAL_MS = NOW + 2000


def book(tmp_path, side, fraction=.5):
    tr = _tracker(tmp_path, fraction)
    sym, direction, plan = _register(tr, side)
    _quote(tr, sym, 100.0, 1, direction)
    _quote(tr, sym, plan.take_profit, 2, direction)
    return tr, sym, direction, plan


def report(tr, as_of=PARTIAL_MS):
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        return exposure(tr.portfolio, conn, as_of), equity_state(tr.portfolio, conn, as_of, prefer_live=True)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_half_closed_position_reports_the_margin_it_still_holds(tmp_path, side):
    tr, *_ = book(tmp_path, side)
    risk, state = report(tr)
    bucket = risk["sides"][side]
    assert bucket["margin_usdt"] == pytest.approx(1.1, abs=1e-9)
    assert bucket["margin_usdt"] == pytest.approx(state["reserved_margin_usdt"], abs=1e-12)
    position = risk["positions"][0]
    assert position["entry_margin_usdt"] == pytest.approx(2.2, abs=1e-9)
    assert position["held_margin_usdt"] == pytest.approx(1.1, abs=1e-9)
    # Tỷ lệ ký quỹ và tổng ký quỹ theo chiều giờ cùng một nguồn.
    assert risk["margin_ratio"] == pytest.approx(bucket["margin_usdt"] / risk["equity_usdt"], abs=1e-12)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_half_closed_position_splits_entry_and_open_notional(tmp_path, side):
    tr, *_ = book(tmp_path, side)
    risk, _ = report(tr)
    position = risk["positions"][0]
    assert position["remaining_quantity"] == pytest.approx(0.2, abs=1e-12)
    assert position["entry_notional_usdt"] == pytest.approx(40.0, abs=1e-9)
    assert position["remaining_entry_notional_usdt"] == pytest.approx(20.0, abs=1e-9)
    assert position["open_notional_usdt"] == pytest.approx(0.2 * position["mark_price"], abs=1e-9)
    assert position["entry_risk_usdt"] == pytest.approx(0.08, abs=1e-9)
    bucket = risk["sides"][side]
    assert bucket["entry_notional_usdt"] == pytest.approx(40.0, abs=1e-9)
    assert bucket["open_notional_usdt"] == pytest.approx(position["open_notional_usdt"], abs=1e-12)
    assert bucket["entry_risk_usdt"] == pytest.approx(0.08, abs=1e-9)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_a_read_before_the_partial_sees_the_whole_position(tmp_path, side):
    """Không nhìn trước: trước mốc chốt, báo cáo vẫn thấy cả vị thế và cả ký quỹ."""
    tr, *_ = book(tmp_path, side)
    risk, state = report(tr, NOW + 1500)
    position = risk["positions"][0]
    assert position["remaining_quantity"] == pytest.approx(0.4, abs=1e-12)
    assert position["held_margin_usdt"] == pytest.approx(2.2, abs=1e-9)
    assert risk["sides"][side]["margin_usdt"] == pytest.approx(state["reserved_margin_usdt"], abs=1e-12)


def test_without_a_partial_every_figure_is_the_entry_figure(tmp_path):
    tr = _tracker(tmp_path, .5)
    sym, direction, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, direction)
    risk, state = report(tr, NOW + 1000)
    position = risk["positions"][0]
    assert position["held_margin_usdt"] == position["entry_margin_usdt"] == pytest.approx(2.2, abs=1e-9)
    assert position["remaining_entry_notional_usdt"] == pytest.approx(position["entry_notional_usdt"], abs=1e-9)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_close_now_after_a_partial_matches_closing_the_rest_at_that_price(tmp_path, side):
    """Phí phần đã chốt không bị trừ hai lần, cũng không bị bỏ sót.

    Vốn "đóng ngay" sau chốt một phần phải bằng số dư thật khi phần còn lại đóng ở đúng giá
    đánh dấu. Phí vào, phí thoát phần đã chốt và phí thoát phần còn lại, mỗi khoản đúng một lần.
    """
    tr, sym, direction, plan = book(tmp_path, side)
    with tr.store._connect() as conn:
        state = equity_state(tr.portfolio, conn, PARTIAL_MS, prefer_live=True)
        close_now = stress_state(tr.portfolio, conn, PARTIAL_MS, state)["close_now_equity_usdt"]
    # Đóng phần còn lại ở đúng giá đánh dấu bằng cách chạm stop hòa vốn tại đó.
    mark = state["marks"][0]["mark_price"]
    with tr.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET active_stop=?", (mark,))
    _quote(tr, sym, mark, 3, -direction)
    tr.portfolio.sync()
    with tr.store._connect() as conn:
        status, exit_price = conn.execute("SELECT status, exit_price FROM paper_trades").fetchone()
        settled = conn.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0]
    assert status not in ("OPEN", "PARTIAL_OPEN"), status
    assert exit_price == pytest.approx(mark, abs=0.011)          # một bước giá bid/ask
    assert close_now == pytest.approx(settled, abs=0.2 * 0.011 + 1e-9)


# --- trường hợp biên -------------------------------------------------------

@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_with_margin_release_off_the_report_keeps_the_whole_margin(tmp_path, side):
    from dataclasses import replace
    tr, *_ = book(tmp_path, side)
    tr.portfolio.config = replace(tr.portfolio.config, release_margin_on_partial=False)
    risk, state = report(tr)
    bucket = risk["sides"][side]
    # Quy tắc cũ: ký quỹ giữ nguyên tới khi đóng hẳn; báo cáo vẫn khớp số tài khoản giữ.
    assert bucket["margin_usdt"] == pytest.approx(2.2, abs=1e-9)
    assert bucket["margin_usdt"] == pytest.approx(state["reserved_margin_usdt"], abs=1e-12)
    assert risk["positions"][0]["remaining_quantity"] == pytest.approx(0.2, abs=1e-12)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_a_quarter_partial_holds_three_quarters_of_the_margin(tmp_path, side):
    tr, *_ = book(tmp_path, side, fraction=.25)
    risk, state = report(tr)
    position = risk["positions"][0]
    assert position["remaining_quantity"] == pytest.approx(0.3, abs=1e-12)
    assert position["held_margin_usdt"] == pytest.approx(1.65, abs=1e-9)
    assert risk["sides"][side]["margin_usdt"] == pytest.approx(state["reserved_margin_usdt"], abs=1e-12)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_liquidation_estimate_uses_what_is_left_and_does_not_move(tmp_path, side):
    tr, *_ = book(tmp_path, side)
    before, _ = report(tr, NOW + 1500)
    after, _ = report(tr)
    # Khối lượng và ký quỹ cùng giảm một nửa nên giá thanh lý ước tính không đổi (không có phần cố định).
    assert after["positions"][0]["liquidation_price"] == pytest.approx(before["positions"][0]["liquidation_price"],
                                                                         rel=1e-12)
