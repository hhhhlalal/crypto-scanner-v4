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
