"""Partial take-profit policy for the live quote matcher (P0.5).

``partial_tp_fraction`` is the share of the position closed at TP1. Version
``partial-exit-v1`` gives it three explicit modes, the same reading the candle
engine uses for its own partial level:

* ``FULL_AT_TP1``  fraction 1 (or no TP2): close everything at TP1.
* ``PARTIAL``      0 < fraction < 1 with a TP2: close part at TP1, run the rest.
* ``FULL_AT_TP2``  fraction 0 with a TP2: hold everything to TP2 or the stop.

Trades stored before this version (``exit_policy_version`` is NULL) keep the
old matcher reading, where any fraction outside (0, 1) meant a full exit at TP1,
so history replays the same way.

The partial is sized in contracts, not as a ratio: the exit quantity is the
filled quantity times the fraction, rounded down to the quantity step. The
rounding policy is locked as ``floor_step_else_full_tp1``: when the partial or
the remainder would fall below one step or the minimum quantity, the whole
position exits at TP1 and the reason is recorded. The opening order's minimum
notional is not applied to a reduce-only exit.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, InvalidOperation
import json
from typing import Any, Callable, Dict, Mapping, Optional

PARTIAL_EXIT_POLICY_VERSION = "partial-exit-v1"
ROUNDING_POLICY = "floor_step_else_full_tp1"
# Version of the remainder accounting: funding after the partial is charged on
# the size still held, and the candle engine sizes its partial in contracts.
REMAINDER_COST_VERSION = "partial-remainder-v1"
# The candle engine's partial sits at an intermediate level, not at TP1, so a
# partial that cannot be rounded is skipped and the whole position runs on.
CANDLE_ROUNDING_POLICY = "floor_step_else_no_partial"
DEFAULT_PARTIAL_TP_FRACTION = 0.5

FULL_AT_TP1 = "FULL_AT_TP1"
PARTIAL = "PARTIAL"
FULL_AT_TP2 = "FULL_AT_TP2"


def stored_fraction(value: Any) -> float:
    """Return the fraction to store: the default only when the value is missing."""
    if value is None:
        return DEFAULT_PARTIAL_TP_FRACTION
    return max(0.0, min(1.0, float(value)))


def exit_mode(fraction: Any, has_target2: bool, version: Optional[str]) -> str:
    value = max(0.0, min(1.0, float(fraction or 0.0)))
    if version != PARTIAL_EXIT_POLICY_VERSION:
        return PARTIAL if 0 < value < 1 and has_target2 else FULL_AT_TP1
    if not has_target2 or value >= 1:
        return FULL_AT_TP1
    if value <= 0:
        return FULL_AT_TP2
    return PARTIAL


def _decimal(value: Any) -> Optional[Decimal]:
    try:
        if value is None:
            return None
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def plan_partial(fraction: float, filled_quantity: Any, rules: Mapping[str, Any]) -> Dict[str, Any]:
    """Size the TP1 partial in contracts.

    Returns ``mode`` (PARTIAL or FULL_AT_TP1), ``applied_fraction`` (exit
    quantity / filled quantity), the exit and remaining quantities and a
    ``reason``. Without a known filled quantity the ratio is kept and
    ``basis`` says so; such a fill has no contract evidence.
    """
    value = max(0.0, min(1.0, float(fraction)))
    quantity = _decimal(filled_quantity)
    if quantity is None:
        return {
            "mode": PARTIAL, "applied_fraction": value, "entry_quantity": None,
            "exit_quantity": None, "remaining_quantity": None,
            "basis": "ratio_no_quantity", "reason": "filled_quantity_unknown",
            "rounding_policy": ROUNDING_POLICY,
        }
    step = _decimal((rules or {}).get("quantity_step"))
    minimum = _decimal((rules or {}).get("min_quantity"))
    raw = quantity * Decimal(str(value))
    exit_quantity = (raw / step).to_integral_value(rounding=ROUND_DOWN) * step if step else raw
    remaining = quantity - exit_quantity
    floor = minimum or step or Decimal(0)
    full = {
        "mode": FULL_AT_TP1, "applied_fraction": 1.0, "entry_quantity": float(quantity),
        "exit_quantity": float(quantity), "remaining_quantity": 0.0,
        "basis": "contracts", "rounding_policy": ROUNDING_POLICY,
    }
    if exit_quantity <= 0 or exit_quantity < floor:
        return {**full, "reason": "partial_below_minimum_full_exit"}
    if remaining <= 0 or remaining < floor:
        return {**full, "reason": "remainder_below_minimum_full_exit"}
    return {
        "mode": PARTIAL, "applied_fraction": float(exit_quantity / quantity),
        "entry_quantity": float(quantity), "exit_quantity": float(exit_quantity),
        "remaining_quantity": float(remaining), "basis": "contracts",
        "reason": "rounded_down_to_step" if exit_quantity != raw else "exact",
        "rounding_policy": ROUNDING_POLICY,
    }


def position_quantity(conn: Any, account_id: Any, trade_id: str) -> tuple:
    """Filled contracts and exchange rules of an open portfolio position, if any."""
    row = conn.execute(
        """SELECT filled_contracts, execution_json FROM paper_portfolio_positions
           WHERE account_id=? AND paper_trade_id=? AND allocation_status='OPEN'""",
        (account_id, trade_id),
    ).fetchone()
    if row is None:
        return None, {}
    try:
        execution = json.loads(row["execution_json"] or "{}")
    except (TypeError, ValueError):
        execution = {}
    rules = execution.get("rules") if isinstance(execution, dict) else None
    return row["filled_contracts"], rules if isinstance(rules, dict) else {}


def applied_fraction(row: Any) -> float:
    """Share closed at the partial: the rounded one when stored, else the configured one."""
    keys = row.keys() if hasattr(row, "keys") else ()
    value = row["partial_fraction_applied"] if "partial_fraction_applied" in keys else None
    if value is None:
        value = row["partial_tp_fraction"] if "partial_tp_fraction" in keys else 0.0
    return max(0.0, min(1.0, float(value or 0.0)))


def remainder_costs_enabled() -> bool:
    """Whether partial-remainder-v1 is on (PLAN_PARTIAL_REMAINDER_COSTS)."""
    from config import TRADE_LIFECYCLE

    return bool(getattr(TRADE_LIFECYCLE, "partial_remainder_costs", True))


def split_funding_pct(
    funding_pct: Callable[[int, int], float],
    fraction: Any,
    fill_ms: int,
    partial_ms: Optional[int],
    exit_ms: int,
) -> float:
    """Funding percent for a position that closed ``fraction`` at ``partial_ms``.

    ``funding_pct(start, end)`` is the funding percent for the full size between
    two times, both measured from the fill so the settlement schedule is read
    once. Settlements up to the partial count in full; later ones count only
    on the remainder: ``before + (1 - fraction) * (full - before)``.
    """
    value = max(0.0, min(1.0, float(fraction or 0.0)))
    full = funding_pct(int(fill_ms), int(exit_ms))
    if partial_ms is None or value <= 0:
        return full
    split = min(max(int(partial_ms), int(fill_ms)), int(exit_ms))
    before = funding_pct(int(fill_ms), split)
    return before + (1.0 - value) * (full - before)


def candle_partial_sizing(conn: Any, account_id: Any, trade: Any, configured: float) -> Optional[Dict[str, Any]]:
    """Contract sizing of the candle engine's partial, or None to keep the ratio.

    A size stored earlier is reused, so a replay or restart keeps the same
    partial. Otherwise it is sized from the open portfolio position once that
    exists. When rounding leaves the exit or the remainder below one step or
    the minimum quantity, the partial is skipped (``applied_fraction`` 0).
    """
    keys = trade.keys() if hasattr(trade, "keys") else ()
    version = trade["exit_policy_version"] if "exit_policy_version" in keys else None
    value = max(0.0, min(1.0, float(configured or 0.0)))
    if version != PARTIAL_EXIT_POLICY_VERSION or not 0 < value < 1:
        return None
    stored = trade["partial_fraction_applied"] if "partial_fraction_applied" in keys else None
    if stored is not None:
        return {"applied_fraction": float(stored), "locked": True}
    if trade["fill_time_ms"] is None or trade["partial_time_ms"] is not None:
        # A partial already booked by ratio keeps that ratio.
        return None
    quantity, rules = position_quantity(conn, account_id, str(trade["paper_trade_id"]))
    if quantity is None:
        return None
    sized = plan_partial(value, quantity, rules)
    if sized["mode"] == PARTIAL:
        return {**sized, "locked": False, "rounding_policy": CANDLE_ROUNDING_POLICY}
    return {
        **sized, "mode": FULL_AT_TP2, "applied_fraction": 0.0, "exit_quantity": 0.0,
        "remaining_quantity": sized["entry_quantity"], "locked": False,
        "reason": str(sized["reason"]).replace("_full_exit", "_no_partial"),
        "rounding_policy": CANDLE_ROUNDING_POLICY,
    }
