"""
core/queries/get_performance.py
===============================
CQRS Query and Handler for retrieving account performance, equity, and PnL metrics.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
import sqlite3

from config import LEARNING


@dataclass
class GetPerformanceQuery:
    """Query to fetch performance and equity metrics."""

    account_id: str = "default_paper_account"
    exchange: str = "binance"


class GetPerformanceHandler:
    """Read-only handler for computing high-level account performance."""

    def __init__(self, database_path: Optional[str] = None):
        self.database_path = database_path or LEARNING.database_path

    def handle(self, query: GetPerformanceQuery) -> Dict[str, Any]:
        conn = sqlite3.connect(f"file:{self.database_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            # 1. Account equity & balance
            has_acct = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_portfolio_accounts'"
            ).fetchone()
            acct_row = None
            if has_acct:
                acct_row = conn.execute(
                    """
                    SELECT account_id, initial_capital, current_balance, equity,
                           realized_pnl, unrealized_pnl, updated_at_ms
                    FROM paper_portfolio_accounts
                    WHERE account_id = ?
                    """,
                    (query.account_id,),
                ).fetchone()

            # 2. Closed trades summary
            has_trades = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_trades'"
            ).fetchone()
            trades_stats = None
            if has_trades:
                trades_stats = conn.execute(
                    """
                    SELECT COUNT(*) as total_trades,
                       SUM(CASE WHEN net_r > 0 THEN 1 ELSE 0 END) as win_count,
                       SUM(CASE WHEN net_r <= 0 THEN 1 ELSE 0 END) as loss_count,
                       SUM(net_r) as total_net_r
                    FROM paper_trades
                    WHERE exchange = ? AND status IN ('TP1', 'SL', 'CLOSED', 'TIME_STOP')
                    """,
                    (query.exchange,),
                ).fetchone()

            total_trades = (trades_stats["total_trades"] if trades_stats and trades_stats["total_trades"] else 0)
            win_count = (trades_stats["win_count"] if trades_stats and trades_stats["win_count"] else 0)
            win_rate = (win_count / total_trades) if total_trades > 0 else 0.0

            return {
                "account": dict(acct_row) if acct_row else {"account_id": query.account_id, "status": "not_initialized"},
                "performance": {
                    "total_trades": total_trades,
                    "win_count": win_count,
                    "loss_count": (trades_stats["loss_count"] or 0) if trades_stats else 0,
                    "win_rate": round(win_rate, 4),
                    "total_net_r": round(trades_stats["total_net_r"] or 0.0, 4) if trades_stats else 0.0,
                },
            }
        finally:
            conn.close()
