"""Shared helper functions and constants for paper portfolio submodules."""

from __future__ import annotations

import math
import time
from typing import Any, Optional


TRACKER_OPEN_STATUSES = frozenset({"OPEN", "PARTIAL_OPEN"})
TRACKER_REPAIR_STATUS = "DATA_REPAIR_PENDING"
TRUSTED_EXIT_STATUSES = frozenset(
    {
        "TP1",
        "SL",
        "SL_CONSERVATIVE",
        "SL_AFTER_PARTIAL",
        "BREAKEVEN",
        "BREAKEVEN_AFTER_PARTIAL",
        "TIME_STOP",
        "TIME_STOP_AFTER_PARTIAL",
        "OPEN_EXPIRED",
        "OPEN_EXPIRED_PARTIAL",
    }
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _round(value: Optional[float], digits: int = 6) -> Optional[float]:
    return round(float(value), digits) if value is not None else None


def _canonical_symbol(symbol: Any) -> str:
    return str(symbol or "").strip().upper().split(":", 1)[0]


def realized_partial_r(row: Any) -> float:
    """Use the executed partial price/R; only legacy rows use the planned target."""
    row = dict(row)
    actual = _number(row.get("partial_realized_r"))
    if actual is not None:
        return actual
    price = _number(row.get("partial_exit_price"))
    entry, stop = _number(row.get("entry_price")), _number(row.get("stop_loss"))
    if price is not None and entry is not None and stop is not None and entry != stop:
        direction = 1 if row.get("side") == "LONG" else -1
        return direction * (price-entry) / abs(entry-stop)
    return _number(row.get("partial_tp_r"), 0.0) or 0.0
