"""P1.3a · stress-loss-gate-v1: two stress tests before a new paper entry, and
a check of the risk limits in force.

Both tests start from one equity snapshot at the decision time, so nothing
already inside equity is counted twice:

* **Close now.** Equity after paying the exit fee and slippage on every open
  position, as if all were closed at once at their marks. Its loss since the
  UTC day began is checked against the daily loss limit. The existing daily
  breaker counts only closed trades, so open losses could take the day past
  the limit before any of them closed.
* **All stops gapped.** Each open position's remaining quantity is closed at
  its adverse exit price, with exit costs at that price. The new trade's own
  loss at a gapped stop is added. The resulting drawdown from the peak is
  checked against the drawdown limit.

R4b (stress-loss-gate-v2) fixed how the adverse exit price is chosen:

* The stop pushed ``stress_stop_gap_bps`` further is a floor on how good the
  exit can be, never a price the position moves back to. A LONG exits at the
  lower of its mark and its gapped stop; a SHORT at the higher. Before R4b a
  mark already through the stop was moved back to the gapped stop, so the
  shock raised equity.
* Two stops are tried and both are reported: the stop in force at the time
  asked (``active_stop`` once a partial has moved it to break-even, else the
  initial stop) and the initial stop, named as its own scenario. The gate
  uses the worse of the two, so it is never looser than before R4b.
* The result is capped at close-now equity: a shock never beats closing now.
* A position without a reliable mark blocks new entries (``MARK_UNAVAILABLE``).
  Its entry price is used only to show a figure.

A position already part-closed counts only its remaining quantity, because its
closed part is in equity already.

Only new entries are blocked. Exits, stops and reductions never pass through
this gate. Rollback: ``PAPER_ACCOUNT_STRESS_LOSS_GATE=false``. The gate is also
off when the circuit breakers are off.
"""
from __future__ import annotations

import math
from dataclasses import asdict
from typing import Any, Dict, List, Mapping, Optional

from learning.portfolio import account_ledger
from learning.execution.partial_exit import applied_fraction

VERSION = "stress-loss-gate-v2"
ALL_STOPS_BASIS = "worse_of_stop_in_force_and_initial_stop"
STATUS = "BLOCKED_STRESS_LOSS"

# Mặc định của kế hoạch (mục P1.3). Đây là ngưỡng vận hành, không phải bảo đảm:
# khi giá nhảy qua stop, lỗ thật có thể vượt các ngưỡng này.
PLAN_DEFAULTS = {
    "initial_balance_usdt": 100.0,
    "risk_per_trade_pct": 1.0,
    "max_total_open_risk_pct": 4.0,
    "max_same_side_open_risk_pct": 3.0,
    "max_margin_per_trade_pct": 2.2,
    "max_daily_realized_loss_pct": 3.0,
    "max_equity_drawdown_pct": 10.0,
    "max_consecutive_losses": 4,
    "circuit_breakers_enabled": True,
    "correlation_limit_enabled": True,
    "liquidation_guard_enabled": True,
    "stress_loss_gate_enabled": True,
}


def enabled(config: Any) -> bool:
    return (bool(getattr(config, "stress_loss_gate_enabled", True))
            and bool(getattr(config, "circuit_breakers_enabled", True)))


def gap_bps(config: Any) -> float:
    return float(getattr(config, "stress_stop_gap_bps", 50.0))


def _open_rows(portfolio: Any, conn: Any, as_of_ms: int) -> List[Any]:
    return conn.execute(
        """SELECT p.paper_trade_id, p.side, p.quantity, p.entry_price, p.stop_loss,
                  t.active_stop, t.partial_time_ms, t.partial_tp_fraction, t.partial_fraction_applied
           FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id)
           WHERE p.account_id=? AND p.allocation_status='OPEN'
             AND p.opened_at_ms IS NOT NULL AND p.opened_at_ms<=?
           ORDER BY p.opened_at_ms, p.paper_trade_id""",
        (portfolio.account_id, int(as_of_ms))).fetchall()


def _exit_cost_bps(portfolio: Any) -> float:
    from config import LEARNING
    costs = getattr(portfolio, "learning_config", LEARNING)
    return float(getattr(costs, "fee_bps_per_side", 0.0)) + float(getattr(costs, "slippage_bps_per_side", 0.0))


def stop_in_force(row: Any, as_of_ms: int) -> tuple[float, str]:
    """The stop that would close the position at ``as_of_ms`` and where it comes from.

    The paper matcher moves ``active_stop`` only at a partial take-profit, so a
    read before the partial's time sees the initial stop.
    """
    keys = row.keys() if hasattr(row, "keys") else ()
    active = row["active_stop"] if "active_stop" in keys else None
    partial = row["partial_time_ms"] if "partial_time_ms" in keys else None
    if active is not None and partial is not None and int(partial) <= int(as_of_ms):
        return float(active), "active_stop_after_partial"
    return float(row["stop_loss"]), "initial_stop"


def adverse_exit(side: str, mark: float, stop: float, gap: float) -> tuple[float, float]:
    """Adverse exit price and the gapped stop. The exit is never better than the mark."""
    sign = 1.0 if str(side).upper() == "LONG" else -1.0
    gapped = stop * (1.0 - sign * gap / 10_000.0)
    exit_price = min(mark, gapped) if sign > 0 else max(mark, gapped)
    return exit_price, gapped


def _loss_from_mark(side: str, quantity: float, mark: float, exit_price: float, exit_bps: float) -> float:
    sign = 1.0 if str(side).upper() == "LONG" else -1.0
    return quantity * sign * (exit_price - mark) - quantity * exit_price * exit_bps / 10_000.0


def stress_state(portfolio: Any, conn: Any, as_of_ms: int, eq_state: Mapping[str, Any],
                 *, stop_gap_bps: Optional[float] = None) -> Dict[str, Any]:
    """Close-now and all-stops-gapped equity from one equity snapshot."""
    gap = gap_bps(portfolio.config) if stop_gap_bps is None else float(stop_gap_bps)
    marks = {m["paper_trade_id"]: m for m in eq_state.get("marks", [])}
    equity = float(eq_state["equity_usdt"])
    close_now = equity - float(eq_state.get("open_exit_cost_reserve_usdt", 0.0))
    exit_bps = _exit_cost_bps(portfolio)
    in_force_shift = initial_shift = 0.0
    unavailable = 0
    positions = []
    for row in _open_rows(portfolio, conn, as_of_ms):
        trade_id = str(row["paper_trade_id"])
        known = marks.get(trade_id, {})
        mark = known.get("mark_price")
        missing = mark is None or bool(known.get("mark_unavailable"))
        unavailable += int(missing)
        mark = float(row["entry_price"]) if mark is None else float(mark)
        quantity = float(row["quantity"] or 0.0)
        if row["partial_time_ms"] is not None and int(row["partial_time_ms"]) <= int(as_of_ms):
            quantity *= 1.0 - applied_fraction(row)
        side = str(row["side"]).upper()
        stop, source = stop_in_force(row, as_of_ms)
        initial = float(row["stop_loss"])
        exit_price, gapped = adverse_exit(side, mark, stop, gap)
        initial_exit, initial_gapped = adverse_exit(side, mark, initial, gap)
        loss = _loss_from_mark(side, quantity, mark, exit_price, exit_bps)
        initial_loss = _loss_from_mark(side, quantity, mark, initial_exit, exit_bps)
        in_force_shift += loss
        initial_shift += initial_loss
        positions.append({"paper_trade_id": trade_id, "side": side, "remaining_quantity": quantity,
                          "mark_price": mark, "mark_unavailable": missing,
                          "stop_in_force": stop, "stop_in_force_source": source,
                          "gapped_stop_price": gapped, "adverse_exit_price": exit_price,
                          "mark_through_stop": (mark <= stop) if side == "LONG" else (mark >= stop),
                          "loss_from_mark_usdt": loss,
                          "initial_stop": initial, "initial_gapped_stop_price": initial_gapped,
                          "initial_stop_adverse_exit_price": initial_exit,
                          "initial_stop_loss_from_mark_usdt": initial_loss})
    in_force = equity + in_force_shift
    initial_equity = equity + initial_shift
    # Neither scenario may beat closing everything now (R4b).
    all_stops = min(in_force, initial_equity, close_now)
    return {"version": VERSION, "as_of_ms": int(as_of_ms), "stop_gap_bps": gap,
            "equity_usdt": equity, "close_now_equity_usdt": close_now,
            "stops_in_force_equity_usdt": min(in_force, close_now),
            "initial_stops_equity_usdt": min(initial_equity, close_now),
            "all_stops_equity_usdt": all_stops, "all_stops_shift_usdt": all_stops - equity,
            "all_stops_basis": ALL_STOPS_BASIS, "marks_unavailable": unavailable,
            "positions": positions}


def new_trade_stress_loss(trade: Mapping[str, Any], requested_risk_usdt: float, stop_gap_bps: float) -> float:
    """The new trade's loss if its stop fills ``stop_gap_bps`` beyond the stop."""
    entry, stop = float(trade["actual_entry_price"]), float(trade["stop_loss"])
    stop_bps = abs(entry - stop) / entry * 10_000.0 if entry > 0 else 0.0
    if stop_bps <= 0:
        return float(requested_risk_usdt)
    return float(requested_risk_usdt) * (1.0 + float(stop_gap_bps) / stop_bps)


def _day_start_balance(portfolio: Any, conn: Any, as_of_ms: int, eq_state: Mapping[str, Any],
                       cb_gate: Mapping[str, Any]) -> float:
    realized = float(eq_state["realized_balance_usdt"])
    daily = cb_gate.get("daily_realized_pnl_usdt")
    if daily is None:
        day_start = int(as_of_ms) // 86_400_000 * 86_400_000
        daily = account_ledger.trading_pnl_between(
            conn, portfolio.account_id, day_start, int(as_of_ms), known_by_ms=int(as_of_ms))
    return max(1e-12, realized - float(daily))


def stress_loss_gate(portfolio: Any, conn: Any, trade: Mapping[str, Any], event_time_ms: int,
                     eq_state: Mapping[str, Any], cb_gate: Mapping[str, Any],
                     requested_risk_usdt: float) -> Dict[str, Any]:
    config = portfolio.config
    base = {"version": VERSION, "enabled": enabled(config), "as_of_ms": int(event_time_ms)}
    if not base["enabled"]:
        return {**base, "allowed": True, "status": "DISABLED", "reasons": []}
    daily_limit = float(getattr(config, "max_daily_realized_loss_pct", 3.0))
    drawdown_limit = float(getattr(config, "max_equity_drawdown_pct", 10.0))
    state = stress_state(portfolio, conn, int(event_time_ms), eq_state)
    day_start = _day_start_balance(portfolio, conn, int(event_time_ms), eq_state, cb_gate)
    close_now_loss_pct = max(0.0, (day_start - state["close_now_equity_usdt"]) / day_start * 100.0)
    peak = max(float(cb_gate.get("peak_balance_usdt") or 0.0),
               float(cb_gate.get("equity_high_water_mark_usdt") or 0.0),
               float(eq_state.get("equity_high_water_mark_usdt") or 0.0),
               float(eq_state["realized_balance_usdt"]))
    new_loss = new_trade_stress_loss(trade, requested_risk_usdt, state["stop_gap_bps"])
    stressed = state["all_stops_equity_usdt"] - new_loss
    drawdown_pct = max(0.0, (peak - stressed) / peak * 100.0) if peak > 0 else 100.0
    reasons = []
    if state["marks_unavailable"]:
        # No reliable price for an open position: no stress figure to trust.
        reasons.append("MARK_UNAVAILABLE")
    if close_now_loss_pct >= daily_limit:
        reasons.append("CLOSE_NOW_DAILY_LOSS")
    if drawdown_pct >= drawdown_limit:
        reasons.append("ALL_STOPS_DRAWDOWN")
    return {**base, "allowed": not reasons,
            "status": STATUS if reasons else "PASSED", "reasons": reasons,
            "day_start_balance_usdt": day_start,
            "close_now_equity_usdt": state["close_now_equity_usdt"],
            "close_now_daily_loss_pct": close_now_loss_pct,
            "max_daily_realized_loss_pct": daily_limit,
            "all_stops_equity_usdt": state["all_stops_equity_usdt"],
            "stops_in_force_equity_usdt": state["stops_in_force_equity_usdt"],
            "initial_stops_equity_usdt": state["initial_stops_equity_usdt"],
            "all_stops_basis": state["all_stops_basis"],
            "marks_unavailable": state["marks_unavailable"],
            "new_trade_stress_loss_usdt": new_loss,
            "peak_usdt": peak,
            "all_stops_drawdown_pct": drawdown_pct,
            "max_equity_drawdown_pct": drawdown_limit,
            "stop_gap_bps": state["stop_gap_bps"],
            "open_positions": len(state["positions"])}


def risk_config_check(config: Any) -> Dict[str, Any]:
    """The risk limits in force, set against the plan's defaults.

    ``deviations`` lists every limit that differs from the plan. ``invalid``
    lists settings that cannot work: non-finite or non-positive limits, a
    per-trade risk above the total cap, a same-side cap above the total cap.
    """
    values = asdict(config) if hasattr(config, "__dataclass_fields__") else dict(vars(config))
    effective = {key: values.get(key) for key in PLAN_DEFAULTS}
    effective["stress_stop_gap_bps"] = values.get("stress_stop_gap_bps")
    deviations = [{"key": key, "plan": default, "effective": effective[key]}
                  for key, default in PLAN_DEFAULTS.items() if effective[key] != default]
    invalid = []
    for key in ("risk_per_trade_pct", "max_total_open_risk_pct", "max_same_side_open_risk_pct",
                "max_margin_per_trade_pct", "max_daily_realized_loss_pct", "max_equity_drawdown_pct",
                "initial_balance_usdt"):
        value = effective.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            invalid.append(key)
    gap = effective.get("stress_stop_gap_bps")
    if gap is not None and (not isinstance(gap, (int, float)) or not math.isfinite(gap) or gap < 0):
        invalid.append("stress_stop_gap_bps")
    numbers_ok = not invalid
    if numbers_ok and effective["risk_per_trade_pct"] > effective["max_total_open_risk_pct"]:
        invalid.append("risk_per_trade_pct_above_total_cap")
    if numbers_ok and effective["max_same_side_open_risk_pct"] > effective["max_total_open_risk_pct"]:
        invalid.append("same_side_cap_above_total_cap")
    hard = values.get("hard_max_leverage")
    overrides = values.get("leverage_overrides") or {}
    above = sorted(symbol for symbol, value in overrides.items()
                   if hard is not None and float(value) > float(hard))
    if above:
        invalid.append("leverage_override_above_hard_max")
    return {"version": VERSION, "effective": effective, "plan_defaults": dict(PLAN_DEFAULTS),
            "deviations": deviations, "invalid": invalid,
            "leverage_overrides_above_hard_max": above,
            "note": "Operating limits, not guarantees: a gap through a stop can lose more."}
