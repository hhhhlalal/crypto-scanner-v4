"""Exchange fee per fill in the account ledger (P0.6, fill-fees-v1).

Before this, a settled paper position booked its trading costs as one
``COSTS`` row from the tracker's cost model (fee, slippage not in the fill
price, and funding as its own row). The exchange fee is now booked as one
``FEE`` row per fill: the entry, the partial take-profit (if any) and the final
exit. Each fee is the fill's own notional (base quantity x fill price) times the
fee rate per side; the configured rate is a taker rate, so every fill is
treated as taker (``liquidity = "taker_assumed"``).

``COSTS`` keeps what is left of the tracker's estimate after the fees and the
funding row: slippage not already in the fill prices, plus the gap between the
model's fee (charged on the entry notional on both sides) and the fees on the
real fill notionals. The position's total is unchanged, so the ledger still
agrees with the account balance.

Fees are booked when the position settles, like the other costs; each row
carries its fill's time in ``metadata.fill_time_ms``. Rows are keyed by leg, so
a replay or restart books nothing twice.

Rollback: ``PAPER_LEDGER_FEE_PER_FILL=false`` books the single ``COSTS`` row as
before.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

FILL_FEES_VERSION = "fill-fees-v1"
LIQUIDITY = "taker_assumed"


def enabled(config: Any) -> bool:
    return bool(getattr(config, "ledger_fee_per_fill", True))


def _get(row: Any, key: str) -> Any:
    if row is None:
        return None
    keys = row.keys() if hasattr(row, "keys") else ()
    return row[key] if key in keys else None


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _contract_size(position: Any) -> float:
    try:
        execution = json.loads(_get(position, "execution_json") or "{}")
    except (TypeError, ValueError):
        execution = {}
    rules = execution.get("rules") if isinstance(execution, dict) else None
    size = _number((rules or {}).get("contract_size")) if isinstance(rules, dict) else None
    return size if size and size > 0 else 1.0


def base_quantity(position: Any, entry_price: float) -> Optional[float]:
    """Filled base quantity: contracts x contract size, else quantity, else notional / entry."""
    contracts = _number(_get(position, "filled_contracts"))
    if contracts is not None and contracts > 0:
        return contracts * _contract_size(position)
    quantity = _number(_get(position, "quantity"))
    if quantity is not None and quantity > 0:
        return quantity
    notional = _number(_get(position, "notional_usdt"))
    if notional is not None and notional > 0 and entry_price > 0:
        return notional / entry_price
    return None


def fills(position: Any, trade: Any, settled_at_ms: int) -> List[Dict[str, Any]]:
    """The fills of a closed position: entry, partial take-profit, exit.

    Returns [] when the entry price or quantity is unknown; the costs then stay
    in one ``COSTS`` row.
    """
    entry = _number(_get(trade, "actual_entry_price")) or _number(_get(position, "entry_price"))
    if entry is None or entry <= 0:
        return []
    quantity = base_quantity(position, entry)
    if quantity is None:
        return []
    entry_time = _number(_get(trade, "fill_time_ms")) or _number(_get(position, "opened_at_ms"))
    out = [{"leg": "entry", "fill_time_ms": None if entry_time is None else int(entry_time),
            "price": entry, "base_quantity": quantity}]
    remaining = quantity
    partial_time = _number(_get(trade, "partial_time_ms"))
    partial_price = _number(_get(trade, "partial_exit_price"))
    if partial_time is not None and partial_price is not None and partial_price > 0:
        left = _number(_get(trade, "remaining_quantity"))
        if left is not None and _number(_get(position, "filled_contracts")) is not None:
            left *= _contract_size(position)
        if left is None:
            fraction = _number(_get(trade, "partial_fraction_applied"))
            if fraction is None:
                fraction = _number(_get(trade, "partial_tp_fraction")) or 0.0
            left = quantity * (1.0 - max(0.0, min(1.0, fraction)))
        closed = max(0.0, quantity - max(0.0, left))
        if closed > 0:
            out.append({"leg": "partial", "fill_time_ms": int(partial_time), "price": partial_price,
                        "base_quantity": closed})
            remaining = quantity - closed
    exit_price = _number(_get(trade, "exit_price"))
    if remaining > 0 and exit_price is not None and exit_price > 0:
        exit_time = _number(_get(trade, "exit_time_ms"))
        out.append({"leg": "exit", "fill_time_ms": int(exit_time if exit_time is not None else settled_at_ms),
                    "price": exit_price, "base_quantity": remaining})
    elif remaining > 0:
        return []  # the exit fill is unknown, so its fee is too
    for fill in out:
        fill["notional_usdt"] = fill["base_quantity"] * fill["price"]
    return out


def fee_rows(position: Any, trade: Any, fee_bps_per_side: float, settled_at_ms: int) -> List[Dict[str, Any]]:
    """One fee per fill, as negative USDT amounts with what they were computed from."""
    rate = float(fee_bps_per_side) / 10_000.0
    rows = []
    for fill in fills(position, trade, settled_at_ms):
        rows.append({"leg": f"fill:{fill['leg']}", "amount_usdt": -fill["notional_usdt"] * rate,
                     "price": fill["price"], "quantity": fill["base_quantity"],
                     "metadata": {"fill_time_ms": fill["fill_time_ms"], "notional_usdt": fill["notional_usdt"],
                                  "fee_bps": float(fee_bps_per_side), "liquidity": LIQUIDITY,
                                  "version": FILL_FEES_VERSION}})
    return rows
