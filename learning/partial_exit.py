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
from typing import Any, Dict, Mapping, Optional

PARTIAL_EXIT_POLICY_VERSION = "partial-exit-v1"
ROUNDING_POLICY = "floor_step_else_full_tp1"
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
