"""
core/queries/get_positions.py
=============================
CQRS Query and Handler for retrieving active positions without write contention.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import sqlite3

from config import LEARNING


@dataclass
class GetPositionsQuery:
    """Query to fetch current open paper positions."""

    exchange: str = "binance"
    account_id: str = "default_paper_account"
    limit: int = 50


class GetPositionsHandler:
    """Read-only handler executing against SQLite paper_portfolio_positions."""

    def __init__(self, database_path: Optional[str] = None):
        self.database_path = database_path or LEARNING.database_path

    def handle(self, query: GetPositionsQuery) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(f"file:{self.database_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_portfolio_positions'"
            ).fetchone()
            if not has_table:
                return []
            rows = conn.execute(
                """
                SELECT account_id, exchange, symbol, side, status, entry_price, size,
                       allocated_margin, unrealized_pnl, created_at_ms, updated_at_ms
                FROM paper_portfolio_positions
                WHERE account_id = ? AND exchange = ? AND status = 'OPEN'
                ORDER BY updated_at_ms DESC
                LIMIT ?
                """,
                (query.account_id, query.exchange, query.limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
