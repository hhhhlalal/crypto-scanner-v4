"""Persistent paper-trade tracker cho mọi setup LONG/SHORT đã qua gate.

Module này KHÔNG gọi API đặt lệnh. Nó chỉ dùng nến đã đóng trong LearningStore
để mô phỏng causal: phát tín hiệu -> chờ retest -> khớp entry -> TP/SL/hết hạn.
Mọi thay đổi quan trọng được lưu thành event idempotent để khởi động lại bot
không làm mất trạng thái hoặc đếm trùng.

PaperTradeTracker điều phối các bước từ đăng ký tới khớp và tất toán trong learning.tracking.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence

from config import (
    LEARNING,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel
from learning.paper_portfolio import PaperPortfolio
from learning.store import LearningStore

# Sub-module delegates
from learning.tracking import (
    candle_evaluation,
    intrabar_audit,
    live_matching,
    reporting,
    setup_registration,
)

# Re-export all constants and helpers for full backward compatibility
from learning.tracking.helpers import (
    ACTIVE_STATUSES,
    BREAKEVEN_STATUSES,
    DATA_REPAIR_STATUS,
    NO_FILL_STATUSES,
    OPEN_LIKE_STATUSES,
    OPEN_STATUSES,
    RESOLVED_EXIT_STATUSES,
    SL_STATUSES,
    TIME_EXIT_STATUSES,
    TP_STATUSES,
    WAITING_STATUSES,
    _canonical_symbol,
    _iso_ms,
    _json_dict,
    _now_ms,
    _number,
    _policy_for_trade,
)


class PaperTradeTracker:
    """Đăng ký và cập nhật vòng đời setup từ SQLite point-in-time."""

    def __init__(
        self,
        store: LearningStore,
        config: Any = PAPER_TRACKER,
        policy: Any = TRADE_LIFECYCLE,
        learning_config: Any = LEARNING,
        portfolio_config: Any = PAPER_PORTFOLIO,
    ):
        self.store = store
        self.config = config
        self.policy = policy
        self.learning_config = learning_config
        self.cost_model = CostModel(
            learning_config.fee_bps_per_side,
            learning_config.slippage_bps_per_side,
            learning_config.funding_bps_per_8h,
        )
        self.portfolio = PaperPortfolio(store, portfolio_config)
        self.portfolio.learning_config = learning_config

    def _universe_bundle(self, universe: Optional[Dict[str, Any]], symbol: str) -> Any:
        if universe is None:
            return None
        exact = str(symbol).strip().upper()
        canonical = _canonical_symbol(exact)
        return universe.get(exact) or universe.get(canonical)

    def _trade_id(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        signal_time_ms: int,
        strategy_version: str,
        policy_version: str,
        side: str,
    ) -> str:
        raw = f"{exchange}:{symbol}:{timeframe}:{signal_time_ms}:{strategy_version}:{policy_version}:{side}"
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def _insert_event(
        self,
        conn: Any,
        trade_id: str,
        event_type: str,
        event_time_ms: int,
        *,
        price: Optional[float] = None,
        r_multiple: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO paper_trade_events(
                paper_trade_id, event_type, event_time_ms, price,
                r_multiple, metadata_json, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_id,
                event_type,
                int(event_time_ms),
                _number(price),
                _number(r_multiple),
                json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
                _now_ms(),
            ),
        )

    @staticmethod
    def _valid_geometry(side: str, entry: float, stop: float, target: float) -> bool:
        if side == "LONG":
            return stop < entry < target
        if side == "SHORT":
            return stop > entry > target
        return False

    # =========================================================================
    # Setup Registration (→ tracking/setup_registration.py)
    # =========================================================================

    def register_setups(self, **kwargs) -> Dict[str, Any]:
        """Đăng ký setup mới; lặp scan/restart không tạo bản ghi trùng."""
        return setup_registration.register_setups(self, **kwargs)

    def register_scalp_setups(self, **kwargs) -> Dict[str, Any]:
        """Đăng ký tín hiệu Scalp chuyên gia vào paper_trades."""
        return setup_registration.register_scalp_setups(self, **kwargs)

    def log_scalp_decisions(self, **kwargs) -> int:
        """Ghi tín hiệu scalp đã tạo nhưng không đăng ký, để đo phễu."""
        return setup_registration.log_scalp_decisions(self, **kwargs)

    # =========================================================================
    # Live Price Matching (→ tracking/live_matching.py)
    # =========================================================================

    @staticmethod
    def _universe_mark_map(universe: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return live_matching.universe_mark_map(universe)

    def refresh_live_marks(self, universe: Dict[str, Any]) -> Dict[str, int]:
        """Lưu giá quan sát live riêng khỏi mark của nến đóng."""
        return live_matching.refresh_live_marks(self, universe)

    def update_with_live_prices(self, quotes: Any, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
        """Khớp lệnh và chốt lời/cắt lỗ theo đúng giá live thời gian thực."""
        return live_matching.update_with_live_prices(self, quotes, now_ms=now_ms)

    # =========================================================================
    # Closed-Candle Evaluation (→ tracking/candle_evaluation.py)
    # =========================================================================

    def _load_future_bars(self, trade: Any, now_ms: Optional[int] = None) -> List[Any]:
        return candle_evaluation.load_future_bars(self, trade, now_ms=now_ms)

    def sync_active_bars(self, *, exchange: str, universe: Dict[str, Any]) -> Dict[str, int]:
        """Lưu path đủ dài cho setup active từ frame đã fetch sẵn."""
        return candle_evaluation.sync_active_bars(self, exchange=exchange, universe=universe)

    @staticmethod
    def _policy_for_trade(trade: Any) -> Any:
        return _policy_for_trade(trade)

    def _cost_r(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
    ) -> Dict[str, Optional[float]]:
        return candle_evaluation.cost_r(self, trade, result, bars, interval_ms)

    def _realized_funding_sum(
        self, trade: Any, entry_time_ms: int, exit_time_ms: int
    ) -> Optional[float]:
        return candle_evaluation.realized_funding_sum(self, trade, entry_time_ms, exit_time_ms)

    def _write_evaluation(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
        policy: Any,
    ) -> bool:
        return candle_evaluation.write_evaluation(self, trade, result, bars, interval_ms, policy)

    def _transition_record(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
    ) -> Optional[Dict[str, Any]]:
        return candle_evaluation.transition_record(self, trade, result, bars, interval_ms)

    def update_active(self, *, now_ms: Optional[int] = None,
                      collection_cutoff_ms: Optional[int] = None) -> Dict[str, Any]:
        """Replay causal toàn bộ path đang có; an toàn khi gọi lặp/restart."""
        return candle_evaluation.update_active(
            self, now_ms=now_ms, collection_cutoff_ms=collection_cutoff_ms)

    # =========================================================================
    # Intrabar & Execution Audit (→ tracking/intrabar_audit.py)
    # =========================================================================

    def pending_fill_execution_audits(
        self, *, limit: Optional[int] = None, now_ms: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        return intrabar_audit.pending_fill_execution_audits(self, limit=limit, now_ms=now_ms)

    def record_fill_execution_audits(
        self,
        requests: Sequence[Dict[str, Any]],
        liquidity_by_symbol: Any,
        *,
        observed_at_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        return intrabar_audit.record_fill_execution_audits(
            self, requests, liquidity_by_symbol, observed_at_ms=observed_at_ms
        )

    def intrabar_watchlist(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        return intrabar_audit.intrabar_watchlist(self, limit=limit)

    @staticmethod
    def _intrabar_key(symbol: Any, timeframe: Any) -> tuple[str, str]:
        return intrabar_audit.intrabar_key(symbol, timeframe)

    def record_intrabar_extremes(
        self, candles: Any, *, observed_at_ms: Optional[int] = None
    ) -> Dict[str, Any]:
        return intrabar_audit.record_intrabar_extremes(self, candles, observed_at_ms=observed_at_ms)

    def _reconcile_intrabar_alerts(self) -> Dict[str, int]:
        return intrabar_audit.reconcile_intrabar_alerts(self)

    def intrabar_alerts(
        self, *, limit: int = 20, paper_trade_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        return intrabar_audit.intrabar_alerts(self, limit=limit, paper_trade_id=paper_trade_id)

    # =========================================================================
    # Board & Reporting (→ tracking/reporting.py)
    # =========================================================================

    def recent_events(self, limit: int = 10) -> List[Dict[str, Any]]:
        return reporting.recent_events(self, limit=limit)

    def active_board(
        self,
        *,
        universe: Optional[Dict[str, Any]] = None,
        waiting_limit: Optional[int] = None,
        position_limit: Optional[int] = None,
        now_ms: Optional[int] = None,
        lightweight: bool = False,
    ) -> Dict[str, Any]:
        return reporting.active_board(
            self,
            universe=universe,
            waiting_limit=waiting_limit,
            position_limit=position_limit,
            now_ms=now_ms,
            lightweight=lightweight,
        )

    @staticmethod
    def _direction_summary(rows: Sequence[Any], side: str) -> Dict[str, Any]:
        return reporting.direction_summary(rows, side)

    def status(self) -> Dict[str, Any]:
        return reporting.status(self)

    def list_trades(
        self, *, status: Optional[str] = None, side: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        return reporting.list_trades(self, status=status, side=side, limit=limit)

    def events(self, paper_trade_id: str) -> List[Dict[str, Any]]:
        return reporting.events(self, paper_trade_id)
