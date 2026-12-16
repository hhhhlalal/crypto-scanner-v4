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

fill-fees-v2 (R2b): the partial take-profit's fee is booked when the partial
happens (``book_partial_fee``, run by ``sync``), at the partial's time, and the
stored balance moves with it. Settlement books the entry and exit fees and finds
the partial's row already there, so it is never charged twice. Only the exchange
fee moves: slippage stays in ``COSTS`` at the close. Rollback:
``PAPER_LEDGER_FEE_AT_PARTIAL=false`` books the partial's fee at the close.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

FILL_FEES_VERSION = "fill-fees-v2"
PARTIAL_LEG = "fill:partial"
LIQUIDITY = "taker_assumed"


def enabled(config: Any) -> bool:
    return bool(getattr(config, "ledger_fee_per_fill", True))


def partial_fee_enabled(config: Any) -> bool:
    """R2b: book the partial's fee when it happens. Needs fee rows per fill."""
    return enabled(config) and bool(getattr(config, "ledger_fee_at_partial", True))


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


def _opening_fills(position: Any, trade: Any) -> Optional[List[Dict[str, Any]]]:
    """Entry fill, then the partial take-profit fill if there was one; None when unknown."""
    entry = _number(_get(trade, "actual_entry_price")) or _number(_get(position, "entry_price"))
    if entry is None or entry <= 0:
        return None
    quantity = base_quantity(position, entry)
    if quantity is None:
        return None
    entry_time = _number(_get(trade, "fill_time_ms")) or _number(_get(position, "opened_at_ms"))
    out = [{"leg": "entry", "fill_time_ms": None if entry_time is None else int(entry_time),
            "price": entry, "base_quantity": quantity}]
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
    return out


def fills(position: Any, trade: Any, settled_at_ms: int) -> List[Dict[str, Any]]:
    """The fills of a closed position: entry, partial take-profit, exit.

    Returns [] when the entry price or quantity is unknown; the costs then stay
    in one ``COSTS`` row.
    """
    out = _opening_fills(position, trade)
    if out is None:
        return []
    remaining = out[0]["base_quantity"] - sum(f["base_quantity"] for f in out[1:])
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
    return [_fee_row(fill, fee_bps_per_side) for fill in fills(position, trade, settled_at_ms)]


def _fee_row(fill: Dict[str, Any], fee_bps_per_side: float) -> Dict[str, Any]:
    notional = fill["base_quantity"] * fill["price"]
    return {"leg": f"fill:{fill['leg']}", "amount_usdt": -notional * float(fee_bps_per_side) / 10_000.0,
            "price": fill["price"], "quantity": fill["base_quantity"],
            "metadata": {"fill_time_ms": fill["fill_time_ms"], "notional_usdt": notional,
                         "fee_bps": float(fee_bps_per_side), "liquidity": LIQUIDITY,
                         "version": FILL_FEES_VERSION}}


def partial_fee_row(position: Any, trade: Any, fee_bps_per_side: float) -> Optional[Dict[str, Any]]:
    """The partial take-profit's fee, known as soon as the partial filled."""
    out = _opening_fills(position, trade)
    if not out or len(out) < 2:
        return None
    return _fee_row(out[1], fee_bps_per_side)


def fee_bps(portfolio: Any) -> float:
    from config import LEARNING

    return float(getattr(getattr(portfolio, "learning_config", LEARNING), "fee_bps_per_side", 0.0))


def partial_fee_booked(conn: Any, account_id: Any, paper_trade_id: Any, as_of_ms: int) -> bool:
    """Whether the partial's fee is in the ledger at or before ``as_of_ms``."""
    row = conn.execute(
        "SELECT 1 FROM paper_account_ledger WHERE account_id=? AND paper_trade_id=? "
        "AND kind='FEE' AND leg=? AND occurred_at_ms<=? AND known_at_ms<=? LIMIT 1",
        (str(account_id), str(paper_trade_id), PARTIAL_LEG, int(as_of_ms), int(as_of_ms))).fetchone()
    return row is not None


def book_partial_fee(portfolio: Any, conn: Any, position: Any, trade: Any, now_ms: int,
                     strategy: Optional[str] = None) -> bool:
    """R2b: write the partial's FEE row once, at the partial's time, and move the stored
    balance by it. Returns whether it was new."""
    from learning.portfolio import account_ledger

    if not partial_fee_enabled(portfolio.config) or _get(trade, "partial_time_ms") is None:
        return False
    if partial_fee_booked(conn, portfolio.account_id, trade["paper_trade_id"], 2**62):
        return False
    row = partial_fee_row(position, trade, fee_bps(portfolio))
    if row is None:
        return False
    _, new = account_ledger.record(
        conn, account_id=portfolio.account_id, paper_trade_id=str(trade["paper_trade_id"]),
        kind="FEE", leg=row["leg"], occurred_at_ms=int(row["metadata"]["fill_time_ms"]),
        known_at_ms=int(now_ms), side=str(trade["side"]), strategy=strategy,
        source="fee_schedule_config", price=row["price"], quantity=row["quantity"],
        amount_usdt=row["amount_usdt"], metadata=row["metadata"])
    if new:
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=realized_balance_usdt+?, "
                     "updated_at_ms=? WHERE account_id=?",
                     (row["amount_usdt"], int(now_ms), portfolio.account_id))
    return new
