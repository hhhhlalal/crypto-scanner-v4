"""P1.3b · risk-exposure-v1: what the open paper book is exposed to right now.

Read-only (R4a: it also writes no equity peak). It changes no gate and no position.

For each side and position it reports (R4b, risk-exposure-v2), all known at the time asked:

* the risk granted at entry (``entry_risk_usdt``);
* the notional at entry, the remaining part of it after a partial, and the open
  notional of the remaining quantity at the mark;
* the margin at entry and the margin still held (``margin_release.held_margin``),
  the same figure the account's reserved margin uses.

For the book it reports:

* the margin ratio (reserved margin over equity);
* concentration: the largest single position's share of open risk and of
  notional, and the largest correlation cluster recorded at entry;
* whether open positions lean the same way as an open BTC position;
* each position's estimated isolated liquidation price and its distance from
  the mark, at the configured maintenance rate;
* the tail loss if every stop fills ``gap_bps`` beyond the stop, from equity,
  using ``stress_loss.stress_state`` (R4b): the exit is never better than the
  mark, the worse of the stop in force and the initial stop is taken, and the
  result never beats closing now. Both scenarios are also reported.

Per-symbol maintenance tiers need an account endpoint that paper trading does
not call, so a single conservative rate is used (``maintenance_basis``). Sector
labels are not captured, so no sector grouping is claimed.
"""
from __future__ import annotations

from typing import Any, Dict, List

from learning.portfolio import margin_release, stress_loss
from learning.portfolio.perpetual_risk import isolated_liquidation_price

VERSION = "risk-exposure-v2"


def _base(symbol: Any) -> str:
    return str(symbol or "").upper().split("/", 1)[0].split(":", 1)[0]


def exposure(portfolio: Any, conn: Any, as_of_ms: int, *, gap_bps: float = 50.0,
             prefer_live: bool = True) -> Dict[str, Any]:
    from learning.portfolio.equity import equity_state

    state = equity_state(portfolio, conn, int(as_of_ms), prefer_live=prefer_live)
    marks = {m["paper_trade_id"]: m for m in state["marks"]}
    rows = conn.execute(
        """SELECT p.paper_trade_id, p.symbol, p.side, p.quantity, p.entry_price, p.stop_loss,
                  p.margin_usdt, p.notional_usdt, p.actual_risk_usdt, p.correlation_cluster_size,
                  t.partial_time_ms, t.partial_tp_fraction, t.partial_fraction_applied
           FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id)
           WHERE p.account_id=? AND p.allocation_status='OPEN'
             AND p.opened_at_ms IS NOT NULL AND p.opened_at_ms<=?
           ORDER BY p.opened_at_ms, p.paper_trade_id""",
        (portfolio.account_id, int(as_of_ms))).fetchall()
    rate = float(getattr(portfolio.config, "maintenance_margin_rate_pct", 1.0)) / 100.0
    sides: Dict[str, Dict[str, float]] = {}
    positions: List[Dict[str, Any]] = []
    for row in rows:
        trade_id = str(row["paper_trade_id"])
        side = str(row["side"]).upper()
        entry_quantity = float(row["quantity"] or 0.0)
        # R4b: one share for quantity, notional and margin, known at as_of_ms.
        remaining = 1.0 - margin_release.released_fraction(row, int(as_of_ms))
        quantity = entry_quantity * remaining
        mark = float(marks.get(trade_id, {}).get("mark_price") or row["entry_price"])
        entry_notional = float(row["notional_usdt"] or 0.0)
        held_margin = margin_release.held_margin(row, portfolio.config, int(as_of_ms))
        open_notional = quantity * mark
        # Remaining quantity against the margin still held (R4b).
        liquidation = isolated_liquidation_price(side, float(row["entry_price"]), quantity, held_margin, rate)
        bucket = sides.setdefault(side, {"positions": 0, "entry_risk_usdt": 0.0,
                                         "entry_notional_usdt": 0.0, "open_notional_usdt": 0.0,
                                         "margin_usdt": 0.0})
        bucket["positions"] += 1
        bucket["entry_risk_usdt"] += float(row["actual_risk_usdt"] or 0.0)
        bucket["entry_notional_usdt"] += entry_notional
        bucket["open_notional_usdt"] += open_notional
        bucket["margin_usdt"] += held_margin
        positions.append({
            "paper_trade_id": trade_id, "symbol": row["symbol"], "side": side,
            "remaining_quantity": quantity, "mark_price": mark,
            "liquidation_price": liquidation,
            "liquidation_distance_pct": (abs(mark - liquidation) / mark * 100.0
                                         if liquidation is not None and mark > 0 else None),
            "stop_before_liquidation": (liquidation is None or
                                        (float(row["stop_loss"]) > liquidation if side == "LONG"
                                         else float(row["stop_loss"]) < liquidation)),
            "correlation_cluster_size": row["correlation_cluster_size"],
            "entry_risk_usdt": float(row["actual_risk_usdt"] or 0.0),
            "entry_notional_usdt": entry_notional,
            "remaining_entry_notional_usdt": entry_notional * remaining,
            "open_notional_usdt": open_notional,
            "entry_margin_usdt": float(row["margin_usdt"] or 0.0),
            "held_margin_usdt": held_margin})
    total_risk = sum(p["entry_risk_usdt"] for p in positions)
    total_notional = sum(p["open_notional_usdt"] for p in positions)
    equity = float(state["equity_usdt"])
    # R4b: the same adverse exit as the stress gate (never better than the mark,
    # worse of the stop in force and the initial stop, capped at close-now).
    stress = stress_loss.stress_state(portfolio, conn, int(as_of_ms), state, stop_gap_bps=gap_bps)
    btc_sides = {p["side"] for p in positions if _base(p["symbol"]) == "BTC"}
    same_as_btc = (sum(p["side"] in btc_sides and _base(p["symbol"]) != "BTC" for p in positions)
                   if len(btc_sides) == 1 else None)
    return {
        "version": VERSION, "as_of_ms": int(as_of_ms), "equity_usdt": equity,
        "missing_marks": int(state["missing_marks"]),
        "open_positions": len(positions), "sides": sides,
        "margin_ratio": float(state["reserved_margin_usdt"]) / equity if equity > 0 else None,
        "largest_risk_share": (max(p["entry_risk_usdt"] for p in positions) / total_risk
                               if total_risk > 0 else None),
        "largest_notional_share": (max(p["open_notional_usdt"] for p in positions) / total_notional
                                   if total_notional > 0 else None),
        "largest_correlation_cluster": max((int(p["correlation_cluster_size"] or 0) for p in positions), default=0),
        "positions_same_side_as_btc": same_as_btc,
        "maintenance_rate": rate, "maintenance_basis": "single_configured_rate",
        "sector_grouping": "not_captured",
        "tail_loss_all_stops_gapped_usdt": (equity - stress["all_stops_equity_usdt"]) if positions else 0.0,
        "tail_loss_stops_in_force_usdt": (equity - stress["stops_in_force_equity_usdt"]) if positions else 0.0,
        "tail_loss_initial_stops_usdt": (equity - stress["initial_stops_equity_usdt"]) if positions else 0.0,
        "tail_basis": stress["all_stops_basis"],
        "tail_gap_bps": float(gap_bps),
        "positions": positions,
    }
