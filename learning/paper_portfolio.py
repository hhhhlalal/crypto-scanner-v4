"""Sổ tài sản USDT giả định cho các lệnh của :mod:`paper_trade_tracker`.

PaperPortfolio quản lý vốn giả lập. Các phép tính và giao dịch SQLite nằm trong learning.portfolio.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

from config import PAPER_PORTFOLIO

# Sub-module delegates
from learning.portfolio import enrichment, equity, reporting, risk_gates, schema
from learning.portfolio import execution as allocation

# Re-export helpers & constants for backward compatibility
from learning.portfolio.helpers import (
    TRACKER_OPEN_STATUSES,
    TRACKER_REPAIR_STATUS,
    TRUSTED_EXIT_STATUSES,
    _canonical_symbol,
    _now_ms,
    _number,
    _round,
)
from learning.store import LearningStore


class PaperPortfolio:
    """Một tài khoản paper bền qua restart và gắn với ``paper_trade_id``."""

    def __init__(self, store: LearningStore, config: Any = PAPER_PORTFOLIO):
        self.store = store
        self.config = config
        self.account_id = str(getattr(config, "account_id", "default-usdt"))
        self.initialize()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.config, "enabled", True))

    def initialize(self) -> None:
        """Tạo schema/account một lần; không reset balance đã tích lũy."""
        schema.initialize_schema(self)

    def _account(self, conn: Any) -> Optional[Any]:
        return schema.get_account(self, conn)

    def configure_initial_capital(self, capital: float) -> float:
        """Change only a pristine account; a restart must never erase its ledger."""
        return schema.configure_initial_capital(self, capital)

    # =========================================================================
    # Position, Margin & Equity State (→ portfolio/equity.py)
    # =========================================================================

    def _position(self, conn: Any, trade_id: str) -> Optional[Any]:
        return equity.get_position(self, conn, trade_id)

    def _reserved_margin(self, conn: Any) -> float:
        return equity.get_reserved_margin(self, conn)

    def _open_risk(self, conn: Any, side: Optional[str] = None) -> float:
        """Tổng loss-at-stop đã cấp cho các vị thế đang mở."""
        return equity.get_open_risk(self, conn, side=side)

    def _position_mark_at(
        self, conn: Any, row: Any, as_of_ms: int, *, prefer_live: bool
    ) -> tuple[float, str, bool]:
        """Giá mark causal tại thời điểm cấp vốn; live chỉ dùng cho snapshot hiện tại."""
        return equity.position_mark_at(
            self, conn, row, as_of_ms, prefer_live=prefer_live
        )

    def _equity_state(
        self, conn: Any, as_of_ms: int, *, prefer_live: bool = False
    ) -> Dict[str, Any]:
        """Tái dựng balance/equity point-in-time cho sizing không nhìn tương lai."""
        return equity.equity_state(
            self, conn, as_of_ms, prefer_live=prefer_live
        )

    # =========================================================================
    # Risk Gates & Circuit Breakers (→ portfolio/risk_gates.py)
    # =========================================================================

    def _circuit_breaker_gate(
        self, conn: Any, event_time_ms: int, equity_state: Dict[str, Any]
    ) -> Dict[str, Any]:
        return risk_gates.circuit_breaker_gate(
            self, conn, event_time_ms, equity_state
        )

    def _portfolio_risk_gate(
        self,
        conn: Any,
        *,
        side: str,
        balance: float,
        requested_risk_usdt: float,
    ) -> Dict[str, Any]:
        """Cấp ngân sách còn lại theo trần tổng và trần cùng hướng."""
        return risk_gates.portfolio_risk_gate(
            self,
            conn,
            side=side,
            balance=balance,
            requested_risk_usdt=requested_risk_usdt,
        )

    @staticmethod
    def _canonical_symbol(symbol: Any) -> str:
        return _canonical_symbol(symbol)

    def _close_series(
        self,
        conn: Any,
        *,
        exchange: str,
        symbol: str,
        timeframe: str,
        as_of_ms: int,
        lookback: int,
    ) -> pd.Series:
        """Đọc close point-in-time; không dùng bất kỳ nến sau thời điểm fill."""
        return risk_gates.close_series(
            self,
            conn,
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            as_of_ms=as_of_ms,
            lookback=lookback,
        )

    def _correlation_gate(
        self, conn: Any, trade: Any, event_time_ms: int
    ) -> Dict[str, Any]:
        """Giới hạn cụm exposure tương quan tại đúng thời điểm fill."""
        return risk_gates.correlation_gate(
            self, conn, trade, event_time_ms
        )

    # =========================================================================
    # Allocation & Execution Lifecycle (→ portfolio/execution.py)
    # =========================================================================

    def _insert_event(
        self,
        conn: Any,
        trade_id: str,
        event_type: str,
        event_time_ms: int,
        *,
        amount_usdt: Optional[float] = None,
        balance_after_usdt: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        allocation.insert_event(
            self,
            conn,
            trade_id,
            event_type,
            event_time_ms,
            amount_usdt=amount_usdt,
            balance_after_usdt=balance_after_usdt,
            metadata=metadata,
        )

    def _resolve_max_leverage(self, trade: Any) -> tuple[float, str]:
        return allocation.resolve_max_leverage(self, trade)

    def _mark_ignored(
        self,
        conn: Any,
        trade: Any,
        reason: str,
        *,
        gate: Optional[Dict[str, Any]] = None,
        portfolio_gate: Optional[Dict[str, Any]] = None,
        execution: Optional[Dict[str, Any]] = None,
        circuit_breaker: Optional[Dict[str, Any]] = None,
        event_time_ms: Optional[int] = None,
    ) -> None:
        allocation.mark_ignored(
            self,
            conn,
            trade,
            reason,
            gate=gate,
            portfolio_gate=portfolio_gate,
            execution=execution,
            circuit_breaker=circuit_breaker,
            event_time_ms=event_time_ms,
        )

    def _allocate(self, conn: Any, trade: Any, event_time_ms: int) -> Dict[str, Any]:
        return allocation.allocate(self, conn, trade, event_time_ms)

    def _settle(self, conn: Any, trade: Any, event_time_ms: int) -> Dict[str, Any]:
        return allocation.settle(self, conn, trade, event_time_ms)

    # =========================================================================
    # Synchronization & Reporting (→ portfolio/reporting.py)
    # =========================================================================

    def sync(self, observe_at_ms: Optional[int] = None, *, closes_step: bool = False) -> Dict[str, Any]:
        """Đồng bộ fill/close theo event time, gọi lặp không nhân đôi PnL.

        ``closes_step`` (R4d): bước nến đóng dấu bước của nó trong cùng giao dịch ghi đỉnh.
        """
        return reporting.sync(self, observe_at_ms=observe_at_ms, closes_step=closes_step)

    @staticmethod
    def _live_metrics(row: Any) -> Dict[str, Any]:
        return reporting.live_metrics(row)

    def snapshot(self, display_quotes=None) -> Dict[str, Any]:
        """Balance đã chốt + equity mark-to-market của các vị thế mở."""
        return reporting.snapshot(self, display_quotes=display_quotes)

    def enrich_board(self, board: Dict[str, Any], display_quotes=None) -> Dict[str, Any]:
        """Gắn PnL USDT/position size vào board mà không đổi lifecycle."""
        return enrichment.enrich_board(
            self, board, display_quotes=display_quotes
        )

    def enrich_events(self, events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Thêm sizing/PnL tài khoản vào transition gửi terminal/ntfy."""
        return enrichment.enrich_events(self, events)

    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return reporting.history(self, limit=limit)
