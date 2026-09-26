"""Shared constants and helper functions for SQLite point-in-time store."""

from __future__ import annotations

import math
import time
from typing import Any, Optional


def _now_ms() -> int:
    return int(time.time() * 1000)


def _canonical_contract_symbol(symbol: str) -> str:
    """BTC/USDT và BTC/USDT:USDT dùng chung funding USD-M."""
    return str(symbol).split(":", 1)[0].upper()


def _finite(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default
