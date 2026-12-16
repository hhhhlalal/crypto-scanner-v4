"""R4b (phần stress): giá thoát bất lợi khi giá đã xuyên stop, stop đang hiệu lực và kịch bản stop ban đầu.

Sổ P0.5: vào 0,4 hợp đồng giá 100, stop 99,8 (LONG) hoặc 100,2 (SHORT), gap 50 điểm cơ bản.
Sau khi chốt 50% ở TP1, stop chuyển về hòa vốn 100.
"""
from dataclasses import replace

import pytest

from learning.portfolio import stress_loss
from learning.portfolio.equity import equity_state
from tests.test_p05_partial_quantity import NOW, _quote, _register, _tracker

BEFORE_PARTIAL_MS = NOW + 1500
PARTIAL_MS = NOW + 2000
SIGN = {"LONG": 1.0, "SHORT": -1.0}


def book(tmp_path, side, partial=True):
    tr = _tracker(tmp_path, .5)
    sym, direction, plan = _register(tr, side)
    _quote(tr, sym, 100.0, 1, direction)
    if partial:
        _quote(tr, sym, plan.take_profit, 2, direction)
    return tr


def real_state(tr, as_of):
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        eq = equity_state(tr.portfolio, conn, as_of, prefer_live=True)
        return eq, stress_loss.stress_state(tr.portfolio, conn, as_of, eq)


def injected(tr, as_of, mark, equity=None, unavailable=False):
    """Trạng thái vốn tiêm vào: một giá đánh dấu cho vị thế duy nhất."""
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        eq = dict(equity_state(tr.portfolio, conn, as_of, prefer_live=True))
        trade_id = eq["marks"][0]["paper_trade_id"]
        eq["marks"] = [{"paper_trade_id": trade_id, "mark_price": mark, "mark_unavailable": unavailable}]
        eq["missing_marks"] = int(unavailable)
        if equity is not None:
            eq["equity_usdt"] = equity
        return eq, stress_loss.stress_state(tr.portfolio, conn, as_of, eq)


def bps(tr):
    return stress_loss._exit_cost_bps(tr.portfolio) / 10_000.0


@pytest.mark.parametrize("side,mark", [("LONG", 98.0), ("SHORT", 102.0)])
def test_a_mark_already_through_the_stop_never_raises_equity(tmp_path, side, mark):
    tr = book(tmp_path, side, partial=False)
    eq, state = injected(tr, BEFORE_PARTIAL_MS, mark, equity=99.60)
    position = state["positions"][0]
    # Giá bán được đã tệ hơn stop gap: thoát ở giá đó, không phải ở stop.
    assert position["adverse_exit_price"] == pytest.approx(mark, abs=1e-12)
    assert position["mark_through_stop"] is True
    assert state["all_stops_equity_usdt"] <= 99.60 - 0.4 * mark * bps(tr) + 1e-12
    assert state["all_stops_equity_usdt"] <= state["close_now_equity_usdt"] + 1e-12


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("partial", [False, True])
def test_a_shock_never_beats_closing_now(tmp_path, side, partial):
    tr = book(tmp_path, side, partial=partial)
    as_of = PARTIAL_MS if partial else BEFORE_PARTIAL_MS
    for step in range(-60, 61):
        mark = 100.0 + step * 0.05
        _, state = injected(tr, as_of, mark)
        assert state["all_stops_equity_usdt"] <= state["close_now_equity_usdt"] + 1e-12, mark
        assert state["stops_in_force_equity_usdt"] <= state["close_now_equity_usdt"] + 1e-12, mark
        assert state["initial_stops_equity_usdt"] <= state["close_now_equity_usdt"] + 1e-12, mark
        exit_price = state["positions"][0]["adverse_exit_price"]
        # LONG: không bán cao hơn giá đánh dấu; SHORT: không mua lại thấp hơn.
        assert SIGN[side] * (exit_price - mark) <= 1e-12, mark


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_after_the_partial_the_stop_in_force_is_break_even_and_the_initial_stop_is_named(tmp_path, side):
    tr = book(tmp_path, side)
    _, state = real_state(tr, PARTIAL_MS)
    position = state["positions"][0]
    assert position["remaining_quantity"] == pytest.approx(0.2, abs=1e-12)
    assert position["stop_in_force"] == pytest.approx(100.0, abs=1e-12)
    assert position["stop_in_force_source"] == "active_stop_after_partial"
    assert position["initial_stop"] == pytest.approx(100.0 - SIGN[side] * 0.2, abs=1e-12)
    # Kịch bản stop ban đầu xa hơn hòa vốn nên lỗ nhiều hơn.
    assert state["initial_stops_equity_usdt"] < state["stops_in_force_equity_usdt"]
    # Cổng dùng kịch bản tệ hơn, nên không lỏng hơn trước khi có R4b.
    assert state["all_stops_equity_usdt"] == pytest.approx(
        min(state["initial_stops_equity_usdt"], state["stops_in_force_equity_usdt"],
            state["close_now_equity_usdt"]), abs=1e-12)
    assert state["all_stops_basis"] == "worse_of_stop_in_force_and_initial_stop"


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_before_the_partial_the_stop_in_force_is_the_initial_stop(tmp_path, side):
    tr = book(tmp_path, side)
    _, state = real_state(tr, BEFORE_PARTIAL_MS)
    position = state["positions"][0]
    assert position["remaining_quantity"] == pytest.approx(0.4, abs=1e-12)
    assert position["stop_in_force_source"] == "initial_stop"
    assert position["stop_in_force"] == pytest.approx(position["initial_stop"], abs=1e-12)
    assert state["stops_in_force_equity_usdt"] == pytest.approx(state["initial_stops_equity_usdt"], abs=1e-12)


@pytest.mark.parametrize("side,mark", [("LONG", 99.9), ("SHORT", 100.1)])
def test_a_mark_between_break_even_and_the_initial_stop(tmp_path, side, mark):
    tr = book(tmp_path, side)
    _, state = injected(tr, PARTIAL_MS, mark)
    position = state["positions"][0]
    gap = stress_loss.gap_bps(tr.portfolio.config) / 10_000.0
    # Stop hòa vốn đã bị xuyên; thoát ở mức tệ hơn giữa giá đánh dấu và stop gap.
    assert position["mark_through_stop"] is True
    assert position["adverse_exit_price"] == pytest.approx(
        min(SIGN[side] * mark, SIGN[side] * 100.0 * (1 - SIGN[side] * gap)) * SIGN[side], abs=1e-12)
    assert position["initial_stop_adverse_exit_price"] == pytest.approx(
        min(SIGN[side] * mark, SIGN[side] * (100.0 - SIGN[side] * 0.2) * (1 - SIGN[side] * gap)) * SIGN[side],
        abs=1e-12)


def gate(tr, eq, as_of):
    tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True, stress_loss_gate_enabled=True,
                                  max_daily_realized_loss_pct=50.0, max_equity_drawdown_pct=50.0)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        return stress_loss.stress_loss_gate(
            tr.portfolio, conn, {"actual_entry_price": 100.0, "stop_loss": 99.0}, as_of, eq,
            {"peak_balance_usdt": 100.0, "daily_realized_pnl_usdt": 0.0}, 0.1)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_an_unreliable_mark_blocks_new_entries_in_the_stress_gate(tmp_path, side):
    tr = book(tmp_path, side, partial=False)
    eq, state = injected(tr, BEFORE_PARTIAL_MS, 100.0, unavailable=True)
    assert state["marks_unavailable"] == 1
    decision = gate(tr, eq, BEFORE_PARTIAL_MS)
    assert decision["allowed"] is False
    assert "MARK_UNAVAILABLE" in decision["reasons"]
    # Đối chứng: cùng sổ, giá tin được, giới hạn rộng thì cho vào.
    eq, _ = injected(tr, BEFORE_PARTIAL_MS, 100.0)
    assert gate(tr, eq, BEFORE_PARTIAL_MS)["allowed"] is True


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_the_risk_report_tail_uses_the_same_stress_figures(tmp_path, side):
    from learning.portfolio.risk_exposure import exposure
    tr = book(tmp_path, side)
    eq, state = real_state(tr, PARTIAL_MS)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        report = exposure(tr.portfolio, conn, PARTIAL_MS, gap_bps=stress_loss.gap_bps(tr.portfolio.config))
    equity = report["equity_usdt"]
    assert report["tail_loss_all_stops_gapped_usdt"] == pytest.approx(equity - state["all_stops_equity_usdt"], abs=1e-12)
    assert report["tail_loss_stops_in_force_usdt"] == pytest.approx(equity - state["stops_in_force_equity_usdt"],
                                                                    abs=1e-12)
    assert report["tail_loss_initial_stops_usdt"] > report["tail_loss_stops_in_force_usdt"] > 0
    assert report["tail_basis"] == "worse_of_stop_in_force_and_initial_stop"
