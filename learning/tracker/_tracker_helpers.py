"""Shared helpers and status constants for the paper trade tracker sub-modules.

This module is the single source of truth for trade status sets and small
utility functions that every tracker sub-module needs.  Keeping them in one
place eliminates circular imports between the split files.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

DATA_REPAIR_STATUS = "DATA_REPAIR_PENDING"
ACTIVE_STATUSES = frozenset(
    {"WAIT_ENTRY", "WAIT_CONFIRMATION", "OPEN", "PARTIAL_OPEN", DATA_REPAIR_STATUS}
)
WAITING_STATUSES = frozenset({"WAIT_ENTRY", "WAIT_CONFIRMATION"})
OPEN_STATUSES = frozenset({"OPEN", "PARTIAL_OPEN"})
# DATA_REPAIR_PENDING có thể là một vị thế đã fill. Nó vẫn phải được giữ mở
# trong sổ vốn và không được vô hiệu hóa cảnh báo intrabar trong lúc chờ bù nến.
OPEN_LIKE_STATUSES = OPEN_STATUSES | frozenset({DATA_REPAIR_STATUS})
NO_FILL_STATUSES = frozenset({"NO_FILL_EXPIRED", "NO_CONFIRMATION_EXPIRED"})
TP_STATUSES = frozenset({"TP1"})
SL_STATUSES = frozenset({"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"})
BREAKEVEN_STATUSES = frozenset({"BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL"})
TIME_EXIT_STATUSES = frozenset(
    {"TIME_STOP", "TIME_STOP_AFTER_PARTIAL", "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL"}
)
RESOLVED_EXIT_STATUSES = TP_STATUSES | SL_STATUSES | BREAKEVEN_STATUSES | TIME_EXIT_STATUSES


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _iso_ms(value: Any) -> Optional[str]:
    number = _number(value)
    if number is None:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(number / 1000.0, tz=timezone.utc).isoformat()


def _canonical_symbol(symbol: Any) -> str:
    """Gộp BTC/USDT và BTC/USDT:USDT khi ghép DB với universe ccxt."""
    return str(symbol or "").strip().upper().split(":", 1)[0]


def _json_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(decoded) if isinstance(decoded, dict) else {}


def _policy_for_trade(trade: Any) -> Any:
    """Khôi phục đúng policy đã snapshot khi setup được phát hiện."""
    return SimpleNamespace(
        policy_version=str(trade["policy_version"]),
        require_retest_confirmation=bool(trade["require_retest_confirmation"]),
        entry_expiry_bars=int(trade["entry_expiry_bars"]),
        confirmation_max_bars=int(trade["confirmation_max_bars"]),
        partial_tp_r=float(trade["partial_tp_r"]),
        partial_tp_fraction=float(trade["partial_tp_fraction"]),
        break_even_trigger_r=float(trade["break_even_trigger_r"]),
        time_stop_bars=int(trade["time_stop_bars"]),
        time_stop_min_mfe_r=float(trade["time_stop_min_mfe_r"]),
    )
