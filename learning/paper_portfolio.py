"""Sổ tài sản USDT giả định cho các lệnh của :mod:`paper_trade_tracker`.

Architecture Note (v5 Consolidation)
-------------------------------------
The monolithic PaperPortfolio (~1,960 lines) has been decomposed into high-cohesion,
focused sub-modules (< 500 lines each):

  _portfolio_helpers.py     – Common constants, timestamps, math formatting & canonical symbols
  _portfolio_schema.py      – SQLite DDL tables, indexes, schema migrations & initial capital
  _portfolio_equity.py      – Position queries, reserved margin & mark-to-market equity state
  _portfolio_risk_gates.py  – Circuit breaker rules, open risk limits & pairwise correlation
  _portfolio_execution.py   – Trade sizing, leverage resolution, simulation & settlement
  _portfolio_reporting.py   – Sync reconciliation, live metrics, snapshots & board enrichers

PaperPortfolio serves as the central Facade preserving 100% backward
compatibility with existing callers, paper trackers, and test suites.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional
import pandas as pd

from config import PAPER_PORTFOLIO
from learning.store import LearningStore

# Re-export helpers & constants for backward compatibility
from learning._portfolio_helpers import (
    _now_ms,
    _number,
    _round,
    _canonical_symbol,
    TRACKER_OPEN_STATUSES,
    TRACKER_REPAIR_STATUS,
    TRUSTED_EXIT_STATUSES,
)

# Sub-module delegates
from learning import _portfolio_schema
from learning import _portfolio_equity
from learning import _portfolio_risk_gates
from learning import _portfolio_execution
from learning import _portfolio_reporting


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
        _portfolio_schema.initialize_schema(self)

    def _account(self, conn: Any) -> Optional[Any]:
        return _portfolio_schema.get_account(self, conn)

    def configure_initial_capital(self, capital: float) -> float:
        """Change only a pristine account; a restart must never erase its ledger."""
        return _portfolio_schema.configure_initial_capital(self, capital)

    # =========================================================================
    # Position, Margin & Equity State (→ _portfolio_equity.py)
    # =========================================================================

    def _position(self, conn: Any, trade_id: str) -> Optional[Any]:
        return _portfolio_equity.get_position(self, conn, trade_id)

    def _reserved_margin(self, conn: Any) -> float:
        return _portfolio_equity.get_reserved_margin(self, conn)

    def _open_risk(self, conn: Any, side: Optional[str] = None) -> float:
        """Tổng loss-at-stop đã cấp cho các vị thế đang mở."""
        return _portfolio_equity.get_open_risk(self, conn, side=side)

    def _position_mark_at(
        self, conn: Any, row: Any, as_of_ms: int, *, prefer_live: bool
    ) -> tuple[float, str, bool]:
        """Giá mark causal tại thời điểm cấp vốn; live chỉ dùng cho snapshot hiện tại."""
        return _portfolio_equity.position_mark_at(
            self, conn, row, as_of_ms, prefer_live=prefer_live
        )

    def _equity_state(
        self, conn: Any, as_of_ms: int, *, prefer_live: bool = False
    ) -> Dict[str, Any]:
        """Tái dựng balance/equity point-in-time cho sizing không nhìn tương lai."""
        return _portfolio_equity.equity_state(
            self, conn, as_of_ms, prefer_live=prefer_live
        )

    # =========================================================================
    # Risk Gates & Circuit Breakers (→ _portfolio_risk_gates.py)
    # =========================================================================

    def _circuit_breaker_gate(
        self, conn: Any, event_time_ms: int, equity_state: Dict[str, Any]
    ) -> Dict[str, Any]:
        return _portfolio_risk_gates.circuit_breaker_gate(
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
        return _portfolio_risk_gates.portfolio_risk_gate(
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
        return _portfolio_risk_gates.close_series(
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
        return _portfolio_risk_gates.correlation_gate(
            self, conn, trade, event_time_ms
        )

    # =========================================================================
    # Allocation & Execution Lifecycle (→ _portfolio_execution.py)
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
        _portfolio_execution.insert_event(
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
        return _portfolio_execution.resolve_max_leverage(self, trade)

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
        _portfolio_execution.mark_ignored(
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
        return _portfolio_execution.allocate(self, conn, trade, event_time_ms)

    def _settle(self, conn: Any, trade: Any, event_time_ms: int) -> Dict[str, Any]:
        return _portfolio_execution.settle(self, conn, trade, event_time_ms)

    # =========================================================================
    # Synchronization & Reporting (→ _portfolio_reporting.py)
    # =========================================================================

    def sync(self, observe_at_ms: Optional[int] = None, *, closes_step: bool = False) -> Dict[str, Any]:
        """Đồng bộ fill/close theo event time, gọi lặp không nhân đôi PnL.

        ``closes_step`` (R4d): bước nến đóng dấu bước của nó trong cùng giao dịch ghi đỉnh.
        """
        return _portfolio_reporting.sync(self, observe_at_ms=observe_at_ms, closes_step=closes_step)

    @staticmethod
    def _live_metrics(row: Any) -> Dict[str, Any]:
        return _portfolio_reporting.live_metrics(row)

    def snapshot(self, display_quotes=None) -> Dict[str, Any]:
        """Balance đã chốt + equity mark-to-market của các vị thế mở."""
        return _portfolio_reporting.snapshot(self, display_quotes=display_quotes)

    def enrich_board(self, board: Dict[str, Any], display_quotes=None) -> Dict[str, Any]:
        """Gắn PnL USDT/position size vào board mà không đổi lifecycle."""
        return _portfolio_reporting.enrich_board(
            self, board, display_quotes=display_quotes
        )

    def enrich_events(self, events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Thêm sizing/PnL tài khoản vào transition gửi terminal/ntfy."""
        return _portfolio_reporting.enrich_events(self, events)

    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return _portfolio_reporting.history(self, limit=limit)
