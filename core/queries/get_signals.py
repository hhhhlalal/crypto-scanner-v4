"""
core/queries/get_signals.py
===========================
CQRS Query and Handler for retrieving recent scanner signals.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import sqlite3

from config import LEARNING


@dataclass
class GetSignalsQuery:
    """Query to fetch recent signal samples."""

    symbol: Optional[str] = None
    exchange: str = "binance"
    limit: int = 50


class GetSignalsHandler:
    """Read-only handler executing against SQLite signal_samples."""

    def __init__(self, database_path: Optional[str] = None):
        self.database_path = database_path or LEARNING.database_path

    def handle(self, query: GetSignalsQuery) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(f"file:{self.database_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='signal_samples'"
            ).fetchone()
            if not has_table:
                return []
            if query.symbol:
                rows = conn.execute(
                    """
                    SELECT sample_id, exchange, symbol, timeframe, event_time_ms,
                           strategy_version, total_score, verdict, side, entry_price,
                           stop_loss, take_profit_1, actionable
                    FROM signal_samples
                    WHERE exchange = ? AND symbol = ?
                    ORDER BY event_time_ms DESC
                    LIMIT ?
                    """,
                    (query.exchange, query.symbol, query.limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT sample_id, exchange, symbol, timeframe, event_time_ms,
                           strategy_version, total_score, verdict, side, entry_price,
                           stop_loss, take_profit_1, actionable
                    FROM signal_samples
                    WHERE exchange = ?
                    ORDER BY event_time_ms DESC
                    LIMIT ?
                    """,
                    (query.exchange, query.limit),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
