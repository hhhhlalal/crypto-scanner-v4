"""SQLite point-in-time store cho nến, mẫu học, outcome và model registry.

Architecture Note (v5 Consolidation)
-------------------------------------
The monolithic store (~2,350 lines) has been decomposed into high-cohesion,
focused sub-modules (< 560 lines each):

  _store_helpers.py      – Math, timestamp formatting & canonical symbols
  _store_schema.py       – Complete DDL tables, indexes & schema migrations
  _store_market_data.py  – OHLCV bars, funding rate settlements & liquidity depth
  _store_signals.py      – Signal samples, outcome factory cursors & path labeling
  _store_datasets.py     – ML training frames, policy replay outcomes & regime tags
  _store_jobs.py         – Model registry, background training jobs & metadata

LearningStore serves as the central Facade preserving 100% backward
compatibility with existing callers, training pipelines, and test suites.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

import pandas as pd
from config import TRADE_LIFECYCLE

# Re-export helpers for backward compatibility
from learning._store_helpers import (
    _now_ms,
    _canonical_contract_symbol,
    _finite,
)

# Sub-module delegates
from learning import _store_schema
from learning import _store_market_data
from learning import _store_cursors
from learning import _store_signals
from learning import _store_datasets
from learning import _store_jobs


class LearningStore:
    """Kho dữ liệu local, append-only ở tầng sự kiện và idempotent theo khóa."""

    # R8: số kết nối rỗi tối đa giữ lại cho mỗi luồng khi bật dùng lại kết nối.
    IDLE_CONNECTIONS_PER_THREAD = 4

    def __init__(self, database_path: str, *, reuse_connections: bool = False):
        self.database_path = str(database_path)
        # R8 (sqlite-reuse-v2): mở kết nối SQLite mới tốn chủ yếu ở việc đọc lại schema
        # (~0,35 ms với 78 đối tượng), hai lần mỗi sự kiện. Khi bật, mỗi luồng giữ lại
        # kết nối đã đóng transaction để dùng tiếp; mỗi lần ``_connect`` vẫn là một
        # transaction riêng, commit hoặc rollback như cũ. Mặc định tắt: kết nối giữ
        # file mở, nên phải gọi ``close`` trước khi xóa thư mục (Windows).
        # v2 (dịch vụ live, nhiều luồng): ``close`` gọi từ luồng khác chỉ đóng kết nối
        # đang rỗi; kết nối đang dùng bị đóng khi dùng xong. Kết nối của luồng đã kết
        # thúc được đóng ở lần mở kết nối mới kế tiếp.
        self._reuse = bool(reuse_connections)
        self._idle = threading.local()
        # conn -> [luồng sở hữu, thế hệ, đang dùng]
        self._opened: Dict[sqlite3.Connection, List[Any]] = {}
        self._generation = 0
        self._opened_lock = threading.Lock()
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=60,
                               check_same_thread=not self._reuse)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=60000")
            conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Mở một transaction ngắn; handle SQLite được đóng, hoặc giữ lại khi bật dùng lại."""
        if not getattr(self, "_reuse", False):
            conn = sqlite3.connect(self.database_path, timeout=60)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=60000")
                conn.execute("PRAGMA foreign_keys=ON")
                with conn:
                    yield conn
            finally:
                conn.close()
            return
        idle = getattr(self._idle, "connections", None)
        if idle is None:
            idle = self._idle.connections = []
        conn = None
        with self._opened_lock:
            while idle and conn is None:
                candidate = idle.pop()
                info = self._opened.get(candidate)
                if info is not None and info[1] == self._generation:
                    info[2] = True
                    conn = candidate
        if conn is None:
            self._close_orphans()
            conn = self._open()
            with self._opened_lock:
                self._opened[conn] = [threading.current_thread(), self._generation, True]
        clean = False
        try:
            with conn:
                yield conn
            clean = True
        finally:
            # Chỉ giữ lại kết nối đã kết thúc transaction, vẫn ở cấu hình chuẩn và
            # chưa bị ``close`` cho về thế hệ cũ.
            with self._opened_lock:
                info = self._opened.get(conn)
                keep = (info is not None and info[1] == self._generation and clean
                        and not conn.in_transaction and conn.row_factory is sqlite3.Row
                        and len(idle) < self.IDLE_CONNECTIONS_PER_THREAD)
                if keep:
                    info[2] = False
                else:
                    self._opened.pop(conn, None)
            if keep:
                idle.append(conn)
            else:
                conn.close()

    def _close_orphans(self) -> None:
        """Đóng kết nối rỗi của luồng đã kết thúc (luồng tạm của ``asyncio.to_thread``...)."""
        with self._opened_lock:
            orphans = [conn for conn, (owner, _, busy) in self._opened.items()
                       if not busy and not owner.is_alive()]
            for conn in orphans:
                del self._opened[conn]
        for conn in orphans:
            conn.close()

    def open_connection_count(self) -> int:
        """Số kết nối đang giữ (rỗi hoặc đang dùng); 0 khi tắt dùng lại."""
        with self._opened_lock:
            return len(self._opened)

    def close(self) -> None:
        """Đóng mọi kết nối đã giữ lại (chỉ có khi ``reuse_connections``).

        An toàn khi luồng khác đang dùng store: kết nối rỗi đóng ngay, kết nối đang
        dùng đóng khi transaction của nó kết thúc. Store vẫn dùng tiếp được.
        """
        with self._opened_lock:
            self._generation += 1
            idle = [conn for conn, info in self._opened.items() if not info[2]]
            for conn in idle:
                del self._opened[conn]
        for conn in idle:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def initialize(self) -> None:
        _store_schema.initialize_schema(self)

    def vacuum_old_data(self, days_retention: int = 30, *, archive_root=None) -> Dict[str, int]:
        """Archive and verify first, then prune unpinned raw history atomically."""
        return _store_schema.vacuum_old_data(self, days_retention, archive_root=archive_root)

    # =========================================================================
    # Market Data (→ _store_market_data.py)
    # =========================================================================

    def append_bars(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        df: pd.DataFrame,
        *,
        tail: Optional[int] = None,
    ) -> int:
        return _store_market_data.append_bars(
            self, exchange, symbol, timeframe, df, tail=tail
        )

    def append_mark_price_bars(
        self, exchange: str, symbol: str, timeframe: str, df: pd.DataFrame
    ) -> int:
        return _store_market_data.append_mark_price_bars(self, exchange, symbol, timeframe, df)

    def load_mark_price_bars(
        self, exchange: str, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> List[Dict[str, Any]]:
        return _store_market_data.load_mark_price_bars(
            self, exchange, symbol, timeframe, start_ms, end_ms
        )

    def record_universe(self, exchange: str, universe: Dict[str, Any], tail: int = 3) -> int:
        return _store_market_data.record_universe(self, exchange, universe, tail=tail)

    def append_funding_rates(
        self, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]],
        *, source: str = "unknown", replay_received_ms: Optional[int] = None,
    ) -> int:
        """Supply replay_received_ms only for a batch from one historical receipt."""
        return _store_market_data.append_funding_rates(
            self, exchange, symbol, rows, source=source, replay_received_ms=replay_received_ms)

    def append_derivatives_metrics(
        self, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]]
    ) -> int:
        return _store_market_data.append_derivatives_metrics(self, exchange, symbol, rows)

    def load_derivatives_metrics(
        self,
        exchange: str,
        symbol: str,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        return _store_market_data.load_derivatives_metrics(self, exchange, symbol, start_ms, end_ms)

    def record_liquidity_snapshot(
        self,
        exchange: str,
        liquidity: Any,
        *,
        min_observations: int = 3,
        tolerance_bps: float = 35.0,
        max_age_seconds: int = 600,
    ) -> Dict[str, Any]:
        return _store_market_data.record_liquidity_snapshot(
            self,
            exchange,
            liquidity,
            min_observations=min_observations,
            tolerance_bps=tolerance_bps,
            max_age_seconds=max_age_seconds,
        )

    def list_funding_series(self, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
        return _store_market_data.list_funding_series(self, exchange=exchange)

    def load_bars(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        *,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> pd.DataFrame:
        return _store_market_data.load_bars(
            self, exchange, symbol, timeframe, start_ms=start_ms, end_ms=end_ms
        )

    def load_bar_ranges(
        self,
        ranges: Dict[tuple, tuple],
    ) -> Dict[tuple, List[Dict[str, Any]]]:
        return _store_market_data.load_bar_ranges(self, ranges)

    def list_series(self, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
        return _store_market_data.list_series(self, exchange=exchange)

    # =========================================================================
    # =========================================================================
    # Outcome Factory Cursors (→ _store_cursors.py)
    # =========================================================================

    def load_outcome_factory_cursors(
        self,
        *,
        factory_version: str,
        strategy_version: str,
        exchange: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return _store_cursors.load_outcome_factory_cursors(
            self,
            factory_version=factory_version,
            strategy_version=strategy_version,
            exchange=exchange,
        )

    def upsert_outcome_factory_cursor(
        self,
        *,
        factory_version: str,
        strategy_version: str,
        exchange: str,
        symbol: str,
        label_timeframe: str,
        last_event_time_ms: Optional[int],
        examined_events: int,
        samples_upserted: int,
        plans_created: int,
        last_status: str,
    ) -> None:
        _store_cursors.upsert_outcome_factory_cursor(
            self,
            factory_version=factory_version,
            strategy_version=strategy_version,
            exchange=exchange,
            symbol=symbol,
            label_timeframe=label_timeframe,
            last_event_time_ms=last_event_time_ms,
            examined_events=examined_events,
            samples_upserted=samples_upserted,
            plans_created=plans_created,
            last_status=last_status,
        )

    def outcome_factory_counts(self, sample_source: str) -> Dict[str, Any]:
        return _store_cursors.outcome_factory_counts(self, sample_source)

    def upsert_signal_sample(
        self,
        *,
        exchange: str,
        symbol: str,
        timeframe: str,
        event_time_ms: int,
        strategy_version: str,
        features: Dict[str, float],
        total_score: float,
        verdict: str,
        current_price: float,
        atr: float,
        trade_plan: Any = None,
        funding_context: Any = None,
        setup_score: float = 0.0,
        actionable: bool = False,
        sample_source: str = "live_scanner",
        research_only: bool = False,
    ) -> int:
        return _store_signals.upsert_signal_sample(
            self,
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            event_time_ms=event_time_ms,
            strategy_version=strategy_version,
            features=features,
            total_score=total_score,
            verdict=verdict,
            current_price=current_price,
            atr=atr,
            trade_plan=trade_plan,
            funding_context=funding_context,
            setup_score=setup_score,
            actionable=actionable,
            sample_source=sample_source,
            research_only=research_only,
        )

    def record_scores(
        self,
        *,
        exchange: str,
        scores: Dict[str, Any],
        ta_by_symbol: Dict[str, Any],
        strategy_version: str,
        timeframe: str,
        sample_stride_bars: int = 1,
        notified_symbols: Optional[set] = None,
    ) -> int:
        return _store_signals.record_scores(
            self,
            exchange=exchange,
            scores=scores,
            ta_by_symbol=ta_by_symbol,
            strategy_version=strategy_version,
            timeframe=timeframe,
            sample_stride_bars=sample_stride_bars,
            notified_symbols=notified_symbols,
        )

    def _future_bars(
        self,
        row: sqlite3.Row,
        horizon_bars: int,
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> List[sqlite3.Row]:
        return _store_signals.future_bars(self, row, horizon_bars, conn=conn)

    @staticmethod
    def _label_path(row: sqlite3.Row, future: Sequence[sqlite3.Row], barrier_atr: float) -> Dict[str, Any]:
        return _store_signals.label_path(row, future, barrier_atr)

    @staticmethod
    def _plan_path(row: sqlite3.Row, future: Sequence[sqlite3.Row]) -> Dict[str, Any]:
        return _store_signals.plan_path(row, future)

    @staticmethod
    def _write_plan_evaluation(
        conn: sqlite3.Connection,
        sample_id: int,
        policy_version: str,
        plan: Dict[str, Any],
    ) -> None:
        _store_signals.write_plan_evaluation(conn, sample_id, policy_version, plan)

    def resolve_pending(
        self,
        horizon_bars: int,
        barrier_atr: float,
        *,
        sample_source: Optional[str] = None,
        max_samples: Optional[int] = None,
    ) -> Dict[str, int]:
        return _store_signals.resolve_pending(
            self,
            horizon_bars,
            barrier_atr,
            sample_source=sample_source,
            max_samples=max_samples,
        )

    def replay_plan_policy(
        self,
        horizon_bars: int,
        *,
        policy: Any = TRADE_LIFECYCLE,
        sample_source: Optional[str] = None,
        max_compute: Optional[int] = None,
    ) -> Dict[str, Any]:
        return _store_signals.replay_plan_policy(
            self,
            horizon_bars,
            policy=policy,
            sample_source=sample_source,
            max_compute=max_compute,
        )

    # =========================================================================
    # Datasets & ML Frames (→ _store_datasets.py)
    # =========================================================================

    def load_training_frame(
        self,
        feature_order: Sequence[str],
        *,
        strategy_version: Optional[str] = None,
    ) -> pd.DataFrame:
        return _store_datasets.load_training_frame(
            self, feature_order, strategy_version=strategy_version
        )

    def load_ambiguous_frame(
        self,
        feature_order: Sequence[str],
        *,
        barrier_atr: float,
        strategy_version: Optional[str] = None,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> pd.DataFrame:
        return _store_datasets.load_ambiguous_frame(
            self, feature_order, barrier_atr=barrier_atr, strategy_version=strategy_version,
            start_ms=start_ms, end_ms=end_ms,
        )

    def _attach_realized_funding(
        self,
        records: List[Dict[str, Any]],
        start_field: str,
        end_field: str,
    ) -> None:
        _store_datasets.attach_realized_funding(self, records, start_field, end_field)

    def load_plan_outcomes(
        self,
        *,
        plan_policy_version: Optional[str] = None,
        sample_source: Optional[str] = None,
        strategy_version: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        return _store_datasets.load_plan_outcomes(
            self,
            plan_policy_version=plan_policy_version,
            sample_source=sample_source,
            strategy_version=strategy_version,
            limit=limit,
        )

    def load_paper_trade_outcomes(
        self,
        *,
        strategy_version: Optional[str] = None,
        policy_version: Optional[str] = None,
        include_no_fill: bool = False,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        return _store_datasets.load_paper_trade_outcomes(
            self,
            strategy_version=strategy_version,
            policy_version=policy_version,
            include_no_fill=include_no_fill,
            limit=limit,
        )

    def load_paper_trade_plans(
        self,
        *,
        strategy_version: Optional[str] = None,
        policy_version: Optional[str] = None,
        terminal_only: bool = True,
    ) -> pd.DataFrame:
        return _store_datasets.load_paper_trade_plans(
            self,
            strategy_version=strategy_version,
            policy_version=policy_version,
            terminal_only=terminal_only,
        )

    def backfill_regime_tags(
        self,
        *,
        config: Any,
        strategy_version: Optional[str] = None,
        max_rows: int = 500,
    ) -> Dict[str, Any]:
        return _store_datasets.backfill_regime_tags(
            self, config=config, strategy_version=strategy_version, max_rows=max_rows
        )

    def label_stats(self, strategy_version: str) -> Dict[str, Optional[int]]:
        return _store_datasets.label_stats(self, strategy_version)

    def plan_evaluation_stats(
        self, strategy_version: str, policy_version: str
    ) -> Dict[str, Optional[int]]:
        return _store_datasets.plan_evaluation_stats(self, strategy_version, policy_version)

    # =========================================================================
    # Model Runs, Jobs & Metadata (→ _store_jobs.py)
    # =========================================================================

    def save_model_run(
        self,
        *,
        strategy_version: str,
        sample_count: int,
        feature_order: Sequence[str],
        metrics: Dict[str, Any],
        model_path: str,
        promoted: bool,
        decision_reason: str,
        train_end_ms: Optional[int] = None,
        test_start_ms: Optional[int] = None,
        test_end_ms: Optional[int] = None,
        run_id: Optional[str] = None,
    ) -> str:
        return _store_jobs.save_model_run(
            self,
            strategy_version=strategy_version,
            sample_count=sample_count,
            feature_order=feature_order,
            metrics=metrics,
            model_path=model_path,
            promoted=promoted,
            decision_reason=decision_reason,
            train_end_ms=train_end_ms,
            test_start_ms=test_start_ms,
            test_end_ms=test_end_ms,
            run_id=run_id,
        )

    def set_metadata(self, key: str, value: str) -> None:
        _store_jobs.set_metadata(self, key, value)

    def get_metadata(self, key: str) -> Optional[str]:
        return _store_jobs.get_metadata(self, key)

    @staticmethod
    def _decode_training_job(row: Any) -> Optional[Dict[str, Any]]:
        return _store_jobs.decode_training_job(row)

    def get_training_job(
        self, job_type: str, scheduled_for_ms: int
    ) -> Optional[Dict[str, Any]]:
        return _store_jobs.get_training_job(self, job_type, scheduled_for_ms)

    def claim_training_job(
        self,
        *,
        job_type: str,
        scheduled_for_ms: int,
        trigger_source: str,
        now_ms: Optional[int] = None,
        stale_after_ms: int = 7_200_000,
    ) -> Dict[str, Any]:
        return _store_jobs.claim_training_job(
            self,
            job_type=job_type,
            scheduled_for_ms=scheduled_for_ms,
            trigger_source=trigger_source,
            now_ms=now_ms,
            stale_after_ms=stale_after_ms,
        )

    def finish_training_job(
        self,
        job_id: str,
        *,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        return _store_jobs.finish_training_job(
            self,
            job_id,
            status=status,
            result=result,
            error_message=error_message,
            now_ms=now_ms,
        )

    def list_training_jobs(self, limit: int = 20) -> List[Dict[str, Any]]:
        return _store_jobs.list_training_jobs(self, limit=limit)

    def status(self) -> Dict[str, Any]:
        return _store_jobs.status(self)
