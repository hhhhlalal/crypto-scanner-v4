"""SQLite point-in-time store cho nến, mẫu học, outcome và model registry."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
import uuid
from bisect import bisect_right
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

import pandas as pd

from config import TRADE_LIFECYCLE
from learning.data_quality import timestamp_to_milliseconds, timeframe_to_milliseconds
from learning.regime import classify_regime, effective_regime_version
from learning.trade_lifecycle import simulate_retest_plan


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


class LearningStore:
    """Kho dữ liệu local, append-only ở tầng sự kiện và idempotent theo khóa."""

    def __init__(self, database_path: str):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Mở một transaction ngắn và luôn đóng handle SQLite.

        ``sqlite3.Connection`` tự commit/rollback khi dùng làm context manager
        nhưng *không tự close*. Trên Linux lỗi này thường bị che vì file đang
        mở vẫn unlink được; Windows giữ lock và làm cleanup/test thất bại với
        ``WinError 32``. Mọi caller của store dùng ``with _connect()`` nên
        đóng connection tại đây là nguồn sửa duy nhất và an toàn nhất.
        """
        conn = sqlite3.connect(self.database_path, timeout=60)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS bars (
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            event_time_ms INTEGER NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            ingested_at_ms INTEGER NOT NULL,
            PRIMARY KEY (exchange, symbol, timeframe, event_time_ms)
        );

        CREATE TABLE IF NOT EXISTS signal_samples (
            sample_id INTEGER PRIMARY KEY AUTOINCREMENT,
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            event_time_ms INTEGER NOT NULL,
            strategy_version TEXT NOT NULL,
            sample_source TEXT NOT NULL DEFAULT 'live_scanner',
            research_only INTEGER NOT NULL DEFAULT 0,
            plan_policy_version TEXT NOT NULL DEFAULT 'legacy-touch-v1',
            feature_json TEXT NOT NULL,
            regime_version TEXT,
            market_regime TEXT,
            trend_regime TEXT,
            volatility_regime TEXT,
            regime_quality TEXT,
            total_score REAL,
            verdict TEXT,
            current_price REAL NOT NULL,
            atr REAL NOT NULL,
            side TEXT,
            entry_low REAL,
            entry_high REAL,
            entry_price REAL,
            stop_loss REAL,
            take_profit_1 REAL,
            setup_score REAL,
            actionable INTEGER NOT NULL DEFAULT 0,
            funding_rate REAL,
            funding_rate_mean REAL,
            funding_interval_hours REAL,
            next_funding_time_ms INTEGER,
            mark_index_basis_pct REAL,
            funding_cost_pct REAL,
            funding_adjusted_rr1 REAL,
            label INTEGER,
            label_quality TEXT,
            label_status TEXT NOT NULL DEFAULT 'PENDING',
            label_resolved_at_ms INTEGER,
            sample_weight REAL NOT NULL DEFAULT 1.0,
            future_return_pct REAL,
            realized_return_pct REAL,
            mfe_pct REAL,
            mae_pct REAL,
            plan_status TEXT NOT NULL DEFAULT 'PENDING',
            plan_r_multiple REAL,
            fill_time_ms INTEGER,
            actual_entry_price REAL,
            entry_touch_time_ms INTEGER,
            confirmation_time_ms INTEGER,
            partial_time_ms INTEGER,
            wait_bars INTEGER,
            holding_bars INTEGER,
            mfe_r REAL,
            mae_r REAL,
            outcome_time_ms INTEGER,
            plan_outcome_time_ms INTEGER,
            created_at_ms INTEGER NOT NULL,
            UNIQUE(exchange, symbol, timeframe, event_time_ms, strategy_version)
        );

        CREATE TABLE IF NOT EXISTS funding_rates (
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            funding_time_ms INTEGER NOT NULL,
            funding_rate REAL NOT NULL,
            mark_price REAL,
            ingested_at_ms INTEGER NOT NULL,
            PRIMARY KEY (exchange, symbol, funding_time_ms)
        );

        CREATE TABLE IF NOT EXISTS plan_evaluations (
            sample_id INTEGER NOT NULL,
            policy_version TEXT NOT NULL,
            plan_status TEXT NOT NULL,
            plan_r_multiple REAL,
            fill_time_ms INTEGER,
            actual_entry_price REAL,
            entry_touch_time_ms INTEGER,
            confirmation_time_ms INTEGER,
            partial_time_ms INTEGER,
            wait_bars INTEGER,
            holding_bars INTEGER,
            mfe_pct REAL,
            mae_pct REAL,
            mfe_r REAL,
            mae_r REAL,
            outcome_time_ms INTEGER,
            evaluated_at_ms INTEGER NOT NULL,
            PRIMARY KEY (sample_id, policy_version),
            FOREIGN KEY (sample_id) REFERENCES signal_samples(sample_id)
        );

        CREATE TABLE IF NOT EXISTS paper_trades (
            paper_trade_id TEXT PRIMARY KEY,
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            signal_time_ms INTEGER NOT NULL,
            strategy_version TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            tracking_horizon_bars INTEGER NOT NULL,
            require_retest_confirmation INTEGER NOT NULL,
            entry_expiry_bars INTEGER NOT NULL,
            confirmation_max_bars INTEGER NOT NULL,
            partial_tp_r REAL NOT NULL,
            partial_tp_fraction REAL NOT NULL,
            break_even_trigger_r REAL NOT NULL,
            time_stop_bars INTEGER NOT NULL,
            time_stop_min_mfe_r REAL NOT NULL,
            side TEXT NOT NULL CHECK(side IN ('LONG', 'SHORT')),
            entry_low REAL NOT NULL,
            entry_high REAL NOT NULL,
            planned_entry REAL NOT NULL,
            stop_loss REAL NOT NULL,
            take_profit_1 REAL NOT NULL,
            take_profit_2 REAL,
            current_price_at_signal REAL,
            atr_at_signal REAL,
            setup_score REAL,
            setup_grade TEXT,
            total_score REAL,
            verdict TEXT,
            feature_json TEXT NOT NULL DEFAULT '{}',
            regime_version TEXT,
            market_regime TEXT,
            trend_regime TEXT,
            volatility_regime TEXT,
            regime_quality TEXT,
            funding_rate REAL,
            funding_rate_mean REAL,
            funding_interval_hours REAL,
            next_funding_time_ms INTEGER,
            mark_index_basis_pct REAL,
            funding_cost_pct REAL,
            funding_adjusted_rr1 REAL,
            best_bid_at_signal REAL,
            best_ask_at_signal REAL,
            spread_bps_at_signal REAL,
            order_book_observed_at_ms INTEGER,
            bid_depth_notional_at_signal REAL,
            ask_depth_notional_at_signal REAL,
            order_book_imbalance_at_signal REAL,
            liquidity_persistence_json TEXT NOT NULL DEFAULT '{}',
            exchange_rules_json TEXT NOT NULL DEFAULT '{}',
            economic_target_version TEXT,
            economic_model_run_id TEXT,
            economic_fill_probability REAL,
            economic_profit_probability REAL,
            economic_expected_net_r REAL,
            economic_prediction_mode TEXT,
            status TEXT NOT NULL DEFAULT 'WAIT_ENTRY',
            entry_touch_time_ms INTEGER,
            confirmation_time_ms INTEGER,
            fill_time_ms INTEGER,
            actual_entry_price REAL,
            partial_time_ms INTEGER,
            exit_time_ms INTEGER,
            exit_price REAL,
            wait_bars INTEGER,
            holding_bars INTEGER,
            mfe_pct REAL,
            mae_pct REAL,
            mfe_r REAL,
            mae_r REAL,
            gross_r REAL,
            cost_r REAL,
            net_r REAL,
            realized_funding_rate_sum_long REAL,
            last_mark_price REAL,
            live_mark_price REAL,
            live_mark_time_ms INTEGER,
            live_mark_source TEXT,
            max_leverage_at_signal REAL,
            active_stop REAL,
            break_even_armed INTEGER NOT NULL DEFAULT 0,
            data_gap_expected_ms INTEGER,
            data_gap_detected_at_ms INTEGER,
            data_gap_repair_attempts INTEGER NOT NULL DEFAULT 0,
            data_gap_recovered_at_ms INTEGER,
            fill_audit_status TEXT,
            fill_audit_observed_at_ms INTEGER,
            fill_audit_latency_ms INTEGER,
            fill_audit_best_bid REAL,
            fill_audit_best_ask REAL,
            fill_audit_spread_bps REAL,
            fill_audit_bid_depth_notional REAL,
            fill_audit_ask_depth_notional REAL,
            fill_audit_imbalance REAL,
            fill_audit_execution_json TEXT NOT NULL DEFAULT '{}',
            fill_audit_attempts INTEGER NOT NULL DEFAULT 0,
            fill_audit_last_attempt_ms INTEGER,
            strategy_type TEXT NOT NULL DEFAULT 'WAVE',
            dca_count INTEGER NOT NULL DEFAULT 0,
            dca_last_time_ms INTEGER,
            dca_last_price REAL,
            dca_avg_entry_price REAL,
            dca_total_risk_multiplier REAL NOT NULL DEFAULT 1.0,
            last_evaluated_ms INTEGER,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            UNIQUE(
                exchange, symbol, timeframe, signal_time_ms,
                strategy_version, policy_version, side
            )
        );

        CREATE TABLE IF NOT EXISTS paper_trade_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            paper_trade_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_time_ms INTEGER NOT NULL,
            price REAL,
            r_multiple REAL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at_ms INTEGER NOT NULL,
            UNIQUE(paper_trade_id, event_type, event_time_ms),
            FOREIGN KEY (paper_trade_id) REFERENCES paper_trades(paper_trade_id)
        );

        CREATE TABLE IF NOT EXISTS paper_intrabar_alerts (
            alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
            paper_trade_id TEXT NOT NULL,
            alert_type TEXT NOT NULL CHECK(
                alert_type IN ('TP1_TOUCH', 'STOP_TOUCH', 'BOTH_TOUCH')
            ),
            candle_open_ms INTEGER NOT NULL,
            observed_at_ms INTEGER NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            mark_price REAL,
            state TEXT NOT NULL DEFAULT 'PROVISIONAL' CHECK(
                state IN ('PROVISIONAL', 'CONFIRMED', 'INVALIDATED')
            ),
            resolved_at_ms INTEGER,
            resolution_event_type TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            UNIQUE(paper_trade_id, alert_type, candle_open_ms),
            FOREIGN KEY (paper_trade_id) REFERENCES paper_trades(paper_trade_id)
        );

        CREATE TABLE IF NOT EXISTS liquidity_snapshots (
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            observed_at_ms INTEGER NOT NULL,
            mid_price REAL NOT NULL,
            best_bid REAL NOT NULL,
            best_ask REAL NOT NULL,
            spread_bps REAL NOT NULL,
            bid_notional REAL NOT NULL,
            ask_notional REAL NOT NULL,
            imbalance REAL NOT NULL,
            bid_wall_price REAL,
            bid_wall_notional REAL,
            ask_wall_price REAL,
            ask_wall_notional REAL,
            ingested_at_ms INTEGER NOT NULL,
            PRIMARY KEY (exchange, symbol, observed_at_ms)
        );

        CREATE TABLE IF NOT EXISTS model_runs (
            run_id TEXT PRIMARY KEY,
            created_at_ms INTEGER NOT NULL,
            strategy_version TEXT NOT NULL,
            sample_count INTEGER NOT NULL,
            train_end_ms INTEGER,
            test_start_ms INTEGER,
            test_end_ms INTEGER,
            feature_json TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            model_path TEXT,
            promoted INTEGER NOT NULL DEFAULT 0,
            decision_reason TEXT
        );

        CREATE TABLE IF NOT EXISTS learning_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at_ms INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS training_jobs (
            job_id TEXT PRIMARY KEY,
            job_type TEXT NOT NULL,
            scheduled_for_ms INTEGER NOT NULL,
            trigger_source TEXT NOT NULL,
            status TEXT NOT NULL CHECK(
                status IN ('RUNNING', 'SUCCEEDED', 'SKIPPED', 'FAILED')
            ),
            attempt_count INTEGER NOT NULL DEFAULT 1,
            started_at_ms INTEGER NOT NULL,
            finished_at_ms INTEGER,
            result_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            UNIQUE(job_type, scheduled_for_ms)
        );

        CREATE TABLE IF NOT EXISTS outcome_factory_cursors (
            factory_version TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            exchange TEXT NOT NULL,
            symbol TEXT NOT NULL,
            label_timeframe TEXT NOT NULL,
            last_event_time_ms INTEGER,
            examined_events INTEGER NOT NULL DEFAULT 0,
            samples_upserted INTEGER NOT NULL DEFAULT 0,
            plans_created INTEGER NOT NULL DEFAULT 0,
            last_status TEXT NOT NULL DEFAULT 'NEW',
            updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(
                factory_version, strategy_version, exchange, symbol,
                label_timeframe
            )
        );

        CREATE INDEX IF NOT EXISTS idx_bars_lookup
            ON bars(symbol, timeframe, event_time_ms);
        CREATE INDEX IF NOT EXISTS idx_samples_pending
            ON signal_samples(label_status, event_time_ms);
        CREATE INDEX IF NOT EXISTS idx_samples_labeled
            ON signal_samples(label, event_time_ms);
        CREATE INDEX IF NOT EXISTS idx_funding_lookup
            ON funding_rates(exchange, symbol, funding_time_ms);
        CREATE INDEX IF NOT EXISTS idx_plan_evaluations_policy
            ON plan_evaluations(policy_version, plan_status);
        CREATE INDEX IF NOT EXISTS idx_paper_trades_active
            ON paper_trades(status, signal_time_ms);
        CREATE INDEX IF NOT EXISTS idx_paper_trades_symbol
            ON paper_trades(exchange, symbol, signal_time_ms);
        CREATE INDEX IF NOT EXISTS idx_paper_trade_events_trade
            ON paper_trade_events(paper_trade_id, event_time_ms);
        CREATE INDEX IF NOT EXISTS idx_paper_trade_events_recent
            ON paper_trade_events(event_time_ms DESC, event_id DESC);
        CREATE INDEX IF NOT EXISTS idx_paper_intrabar_alerts_recent
            ON paper_intrabar_alerts(observed_at_ms DESC, alert_id DESC);
        CREATE INDEX IF NOT EXISTS idx_paper_intrabar_alerts_trade
            ON paper_intrabar_alerts(paper_trade_id, candle_open_ms DESC);
        CREATE INDEX IF NOT EXISTS idx_liquidity_snapshots_recent
            ON liquidity_snapshots(exchange, symbol, observed_at_ms DESC);
        CREATE INDEX IF NOT EXISTS idx_training_jobs_recent
            ON training_jobs(scheduled_for_ms DESC);
        """
        with self._connect() as conn:
            conn.executescript(schema)
            # Migration idempotent cho DB được tạo bởi bản adaptive-learning
            # đầu tiên: outcome_time_ms giữ nghĩa label outcome; plan có cột
            # riêng để funding/holding time của hai bài toán không lẫn nhau.
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(signal_samples)")
            }
            if "plan_outcome_time_ms" not in columns:
                conn.execute(
                    "ALTER TABLE signal_samples ADD COLUMN plan_outcome_time_ms INTEGER"
                )
            migrations = {
                "sample_source": "TEXT NOT NULL DEFAULT 'live_scanner'",
                "research_only": "INTEGER NOT NULL DEFAULT 0",
                "plan_policy_version": "TEXT NOT NULL DEFAULT 'legacy-touch-v1'",
                "regime_version": "TEXT",
                "market_regime": "TEXT",
                "trend_regime": "TEXT",
                "volatility_regime": "TEXT",
                "regime_quality": "TEXT",
                "funding_rate": "REAL",
                "funding_rate_mean": "REAL",
                "funding_interval_hours": "REAL",
                "next_funding_time_ms": "INTEGER",
                "mark_index_basis_pct": "REAL",
                "funding_cost_pct": "REAL",
                "funding_adjusted_rr1": "REAL",
                "actual_entry_price": "REAL",
                "entry_touch_time_ms": "INTEGER",
                "confirmation_time_ms": "INTEGER",
                "partial_time_ms": "INTEGER",
                "wait_bars": "INTEGER",
                "holding_bars": "INTEGER",
                "mfe_r": "REAL",
                "mae_r": "REAL",
            }
            for name, column_type in migrations.items():
                if name not in columns:
                    conn.execute(
                        f"ALTER TABLE signal_samples ADD COLUMN {name} {column_type}"
                    )
            # Các sample do lệnh bootstrap cũ tạo ra không phải quan sát live.
            # Migration provenance giúp model/report không gọi nhầm chúng là
            # forward paper evidence sau khi nâng cấp alpha.9.
            conn.execute(
                """
                UPDATE signal_samples
                SET sample_source='historical_feature_bootstrap', research_only=1
                WHERE verdict='HISTORICAL_BOOTSTRAP'
                  AND sample_source='live_scanner'
                """
            )
            # Index này phải tạo SAU migration vì DB cũ chưa có sample_source
            # tại thời điểm executescript phía trên chạy.
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_samples_source_pending
                ON signal_samples(sample_source, label_status, event_time_ms)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_factory_cursors_updated
                ON outcome_factory_cursors(
                    factory_version, strategy_version, updated_at_ms
                )
                """
            )

            # v3.5: giá quan sát live được lưu riêng, tuyệt đối không ghi đè
            # last_mark_price từ nến đóng đang dùng để đánh giá causal TP/SL.
            paper_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(paper_trades)")
            }
            paper_migrations = {
                "live_mark_price": "REAL",
                "live_mark_time_ms": "INTEGER",
                "live_mark_source": "TEXT",
                "max_leverage_at_signal": "REAL",
                "data_gap_expected_ms": "INTEGER",
                "data_gap_detected_at_ms": "INTEGER",
                "data_gap_repair_attempts": "INTEGER NOT NULL DEFAULT 0",
                "data_gap_recovered_at_ms": "INTEGER",
                "best_bid_at_signal": "REAL",
                "best_ask_at_signal": "REAL",
                "spread_bps_at_signal": "REAL",
                "order_book_observed_at_ms": "INTEGER",
                "bid_depth_notional_at_signal": "REAL",
                "ask_depth_notional_at_signal": "REAL",
                "order_book_imbalance_at_signal": "REAL",
                "liquidity_persistence_json": "TEXT NOT NULL DEFAULT '{}'",
                "exchange_rules_json": "TEXT NOT NULL DEFAULT '{}'",
                "economic_target_version": "TEXT",
                "economic_model_run_id": "TEXT",
                "economic_fill_probability": "REAL",
                "economic_profit_probability": "REAL",
                "economic_expected_net_r": "REAL",
                "economic_prediction_mode": "TEXT",
                "regime_version": "TEXT",
                "market_regime": "TEXT",
                "trend_regime": "TEXT",
                "volatility_regime": "TEXT",
                "regime_quality": "TEXT",
                "fill_audit_status": "TEXT",
                "fill_audit_observed_at_ms": "INTEGER",
                "fill_audit_latency_ms": "INTEGER",
                "fill_audit_best_bid": "REAL",
                "fill_audit_best_ask": "REAL",
                "fill_audit_spread_bps": "REAL",
                "fill_audit_bid_depth_notional": "REAL",
                "fill_audit_ask_depth_notional": "REAL",
                "fill_audit_imbalance": "REAL",
                "fill_audit_execution_json": "TEXT NOT NULL DEFAULT '{}'",
                "fill_audit_attempts": "INTEGER NOT NULL DEFAULT 0",
                "fill_audit_last_attempt_ms": "INTEGER",
                "strategy_type": "TEXT NOT NULL DEFAULT 'WAVE'",
                "dca_count": "INTEGER NOT NULL DEFAULT 0",
                "dca_last_time_ms": "INTEGER",
                "dca_last_price": "REAL",
                "dca_avg_entry_price": "REAL",
                "dca_total_risk_multiplier": "REAL NOT NULL DEFAULT 1.0",
            }
            for name, column_type in paper_migrations.items():
                if name not in paper_columns:
                    conn.execute(
                        f"ALTER TABLE paper_trades ADD COLUMN {name} {column_type}"
                    )
            # Tạo sau migration để DB alpha.5 cũ không lỗi vì cột audit chưa có
            # tại thời điểm executescript chạy.
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_paper_fill_audit_pending
                ON paper_trades(fill_audit_status, fill_time_ms)
                """
            )
            # Alpha.10: backfill nhỏ, tăng dần; index tạo sau migration để
            # database từ các alpha cũ vẫn nâng cấp idempotent.
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_samples_regime_backfill
                ON signal_samples(regime_version, event_time_ms)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_paper_regime_backfill
                ON paper_trades(regime_version, signal_time_ms)
                """
            )
            # v4 alpha.5: DATA_GAP từng bị ghi như outcome terminal, khiến trade
            # biến mất khỏi tracker và không bao giờ được thử lại sau backfill.
            # Chuyển bản ghi cũ sang trạng thái repair có thể retry; exit giả do
            # lỗi dữ liệu được xóa nhưng event DATA_GAP cũ vẫn giữ làm audit.
            conn.execute(
                """
                UPDATE paper_trades
                SET data_gap_expected_ms=COALESCE(data_gap_expected_ms, exit_time_ms),
                    data_gap_detected_at_ms=COALESCE(data_gap_detected_at_ms, updated_at_ms),
                    data_gap_repair_attempts=MAX(COALESCE(data_gap_repair_attempts, 0), 1),
                    status='DATA_REPAIR_PENDING', exit_time_ms=NULL,
                    exit_price=NULL, updated_at_ms=?
                WHERE status='DATA_GAP'
                """,
                (_now_ms(),),
            )
            conn.execute("PRAGMA optimize")

    def append_bars(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        df: pd.DataFrame,
        *,
        tail: Optional[int] = None,
    ) -> int:
        if df is None or df.empty:
            return 0
        selected = df.tail(tail) if tail else df
        ingested_at = _now_ms()
        rows = [
            (
                exchange,
                symbol,
                timeframe,
                timestamp_to_milliseconds(index),
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.volume),
                ingested_at,
            )
            for index, row in selected.iterrows()
        ]
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO bars(
                    exchange, symbol, timeframe, event_time_ms,
                    open, high, low, close, volume, ingested_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return conn.total_changes - before

    def record_universe(self, exchange: str, universe: Dict[str, Any], tail: int = 3) -> int:
        inserted = 0
        for symbol, bundle in universe.items():
            for timeframe, frame in getattr(bundle, "ohlcv", {}).items():
                inserted += self.append_bars(exchange, symbol, timeframe, frame, tail=tail)
            self.append_funding_rates(
                exchange, symbol, getattr(bundle, "funding_history", None) or []
            )
        return inserted

    def append_funding_rates(
        self, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]]
    ) -> int:
        """Lưu settlement funding thật; INSERT OR IGNORE chống trùng."""
        ingested_at = _now_ms()
        values = []
        for row in rows:
            timestamp = row.get("funding_time_ms", row.get("timestamp"))
            rate = row.get("funding_rate", row.get("fundingRate"))
            timestamp_value = _finite(timestamp)
            rate_value = _finite(rate)
            if timestamp_value is None or rate_value is None:
                continue
            values.append(
                (
                    exchange,
                    _canonical_contract_symbol(symbol),
                    int(timestamp_value),
                    float(rate_value),
                    _finite(row.get("mark_price", row.get("markPrice"))),
                    ingested_at,
                )
            )
        if not values:
            return 0
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO funding_rates(
                    exchange, symbol, funding_time_ms, funding_rate,
                    mark_price, ingested_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            return conn.total_changes - before

    def record_liquidity_snapshot(
        self,
        exchange: str,
        liquidity: Any,
        *,
        min_observations: int = 3,
        tolerance_bps: float = 35.0,
        max_age_seconds: int = 600,
    ) -> Dict[str, Any]:
        """Lưu depth snapshot và xác nhận wall tồn tại qua nhiều lần quét.

        Một wall được coi là bền khi strongest wall cùng phía xuất hiện ít
        nhất ``min_observations`` snapshot trong cửa sổ thời gian và nằm trong
        ``tolerance_bps`` so với wall hiện tại. Không gọi đây là liquidation
        heatmap: đây vẫn chỉ là visible resting depth có thể bị hủy.
        """
        observed_ms = int(getattr(liquidity, "observed_at_ms"))
        symbol = str(getattr(liquidity, "symbol")).upper()
        bid_clusters = list(getattr(liquidity, "bid_clusters", []) or [])
        ask_clusters = list(getattr(liquidity, "ask_clusters", []) or [])
        bid_wall = max(bid_clusters, key=lambda item: item.notional) if bid_clusters else None
        ask_wall = max(ask_clusters, key=lambda item: item.notional) if ask_clusters else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO liquidity_snapshots(
                    exchange, symbol, observed_at_ms, mid_price, best_bid,
                    best_ask, spread_bps, bid_notional, ask_notional, imbalance,
                    bid_wall_price, bid_wall_notional,
                    ask_wall_price, ask_wall_notional, ingested_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(exchange), symbol, observed_ms,
                    float(liquidity.mid_price), float(liquidity.best_bid),
                    float(liquidity.best_ask), float(liquidity.spread_bps),
                    float(liquidity.bid_notional), float(liquidity.ask_notional),
                    float(liquidity.imbalance),
                    _finite(getattr(bid_wall, "price", None)),
                    _finite(getattr(bid_wall, "notional", None)),
                    _finite(getattr(ask_wall, "price", None)),
                    _finite(getattr(ask_wall, "notional", None)),
                    _now_ms(),
                ),
            )
            cutoff = observed_ms - max(1, int(max_age_seconds)) * 1000
            rows = conn.execute(
                """
                SELECT * FROM liquidity_snapshots
                WHERE exchange=? AND symbol=? AND observed_at_ms>=?
                  AND observed_at_ms<=?
                ORDER BY observed_at_ms DESC LIMIT ?
                """,
                (
                    str(exchange), symbol, cutoff, observed_ms,
                    max(int(min_observations) * 4, int(min_observations)),
                ),
            ).fetchall()

        def side_result(side: str, current_wall: Any) -> Dict[str, Any]:
            price_field = f"{side}_wall_price"
            current = _finite(getattr(current_wall, "price", None))
            matches = []
            if current is not None:
                for row in rows:
                    historical = _finite(row[price_field])
                    if historical is None:
                        continue
                    distance_bps = abs(historical / current - 1.0) * 10_000.0
                    if distance_bps <= float(tolerance_bps):
                        matches.append(
                            {
                                "observed_at_ms": int(row["observed_at_ms"]),
                                "price": historical,
                                "distance_bps": round(distance_bps, 4),
                            }
                        )
            return {
                "confirmed": len(matches) >= max(1, int(min_observations)),
                "matching_observations": len(matches),
                "required_observations": max(1, int(min_observations)),
                "current_wall_price": current,
                "matches": matches,
            }

        return {
            "source": "visible_depth_wall",
            "observed_at_ms": observed_ms,
            "window_snapshots": len(rows),
            "max_age_seconds": int(max_age_seconds),
            "tolerance_bps": float(tolerance_bps),
            "bid": side_result("bid", bid_wall),
            "ask": side_result("ask", ask_wall),
        }

    def list_funding_series(self, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
        where, params = ("WHERE exchange=?", [exchange]) if exchange else ("", [])
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT exchange, symbol, COUNT(*) AS funding_rows,
                           MIN(funding_time_ms) AS first_ms,
                           MAX(funding_time_ms) AS last_ms
                    FROM funding_rates {where}
                    GROUP BY exchange, symbol ORDER BY symbol""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def load_bars(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        *,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> pd.DataFrame:
        clauses = ["exchange=?", "symbol=?", "timeframe=?"]
        params: List[Any] = [exchange, symbol, timeframe]
        if start_ms is not None:
            clauses.append("event_time_ms>=?")
            params.append(int(start_ms))
        if end_ms is not None:
            clauses.append("event_time_ms<=?")
            params.append(int(end_ms))
        query = (
            "SELECT event_time_ms, open, high, low, close, volume FROM bars WHERE "
            + " AND ".join(clauses)
            + " ORDER BY event_time_ms"
        )
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        frame = pd.DataFrame.from_records([dict(row) for row in rows])
        frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
        return frame

    def load_bar_ranges(
        self,
        ranges: Dict[tuple, tuple],
    ) -> Dict[tuple, List[Dict[str, Any]]]:
        """Đọc nhiều series/range qua một SQLite connection.

        Entry Policy Lab có thể chứa hàng trăm symbol. Dùng một connection
        ngắn cho toàn batch tránh chi phí mở/đóng WAL connection theo từng
        coin, nhưng mỗi query vẫn bám primary-key index của bảng ``bars``.
        """
        output: Dict[tuple, List[Dict[str, Any]]] = {}
        if not ranges:
            return output
        with self._connect() as conn:
            for key, bounds in ranges.items():
                exchange, symbol, timeframe = key
                start_ms, end_ms = bounds
                rows = conn.execute(
                    """
                    SELECT event_time_ms, open, high, low, close, volume
                    FROM bars
                    WHERE exchange=? AND symbol=? AND timeframe=?
                      AND event_time_ms>=? AND event_time_ms<=?
                    ORDER BY event_time_ms
                    """,
                    (
                        str(exchange),
                        str(symbol),
                        str(timeframe),
                        int(start_ms),
                        int(end_ms),
                    ),
                ).fetchall()
                output[key] = [dict(row) for row in rows]
        return output

    def list_series(self, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
        where, params = ("WHERE exchange=?", [exchange]) if exchange else ("", [])
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT exchange, symbol, timeframe, COUNT(*) AS bars,
                           MIN(event_time_ms) AS first_ms, MAX(event_time_ms) AS last_ms
                    FROM bars {where}
                    GROUP BY exchange, symbol, timeframe
                    ORDER BY symbol, timeframe""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def load_outcome_factory_cursors(
        self,
        *,
        factory_version: str,
        strategy_version: str,
        exchange: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["factory_version=?", "strategy_version=?"]
        params: List[Any] = [str(factory_version), str(strategy_version)]
        if exchange:
            clauses.append("exchange=?")
            params.append(str(exchange))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM outcome_factory_cursors WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at_ms, symbol",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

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
        """Cập nhật cursor và cộng counter theo một write nhỏ, idempotent theo key."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO outcome_factory_cursors(
                    factory_version, strategy_version, exchange, symbol,
                    label_timeframe, last_event_time_ms, examined_events,
                    samples_upserted, plans_created, last_status, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(
                    factory_version, strategy_version, exchange, symbol,
                    label_timeframe
                ) DO UPDATE SET
                    last_event_time_ms=CASE
                        WHEN excluded.last_event_time_ms IS NULL
                        THEN outcome_factory_cursors.last_event_time_ms
                        ELSE MAX(
                            COALESCE(outcome_factory_cursors.last_event_time_ms, 0),
                            excluded.last_event_time_ms
                        ) END,
                    examined_events=outcome_factory_cursors.examined_events
                        + excluded.examined_events,
                    samples_upserted=outcome_factory_cursors.samples_upserted
                        + excluded.samples_upserted,
                    plans_created=outcome_factory_cursors.plans_created
                        + excluded.plans_created,
                    last_status=excluded.last_status,
                    updated_at_ms=excluded.updated_at_ms
                """,
                (
                    str(factory_version),
                    str(strategy_version),
                    str(exchange),
                    str(symbol),
                    str(label_timeframe),
                    int(last_event_time_ms) if last_event_time_ms is not None else None,
                    max(0, int(examined_events)),
                    max(0, int(samples_upserted)),
                    max(0, int(plans_created)),
                    str(last_status or "UNKNOWN")[:64],
                    _now_ms(),
                ),
            )

    def outcome_factory_counts(self, sample_source: str) -> Dict[str, Any]:
        """Snapshot nhỏ cho CLI/dashboard, không đọc payload feature lớn."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS samples,
                       SUM(CASE WHEN label_status='PENDING' THEN 1 ELSE 0 END) AS pending,
                       SUM(CASE WHEN label_status IN ('RESOLVED', 'AMBIGUOUS') THEN 1 ELSE 0 END) AS labeled,
                       SUM(CASE WHEN actionable=1 AND side IS NOT NULL THEN 1 ELSE 0 END) AS plans,
                       MIN(event_time_ms) AS first_ms,
                       MAX(event_time_ms) AS last_ms
                FROM signal_samples WHERE sample_source=?
                """,
                (str(sample_source),),
            ).fetchone()
            evaluations = conn.execute(
                """
                SELECT e.policy_version, COUNT(*) AS n
                FROM plan_evaluations e
                JOIN signal_samples s ON s.sample_id=e.sample_id
                WHERE s.sample_source=?
                GROUP BY e.policy_version ORDER BY e.policy_version
                """,
                (str(sample_source),),
            ).fetchall()
        return {
            "samples": int(row["samples"] or 0),
            "pending": int(row["pending"] or 0),
            "labeled": int(row["labeled"] or 0),
            "plans": int(row["plans"] or 0),
            "first_ms": row["first_ms"],
            "last_ms": row["last_ms"],
            "policy_evaluations": {
                str(item["policy_version"]): int(item["n"])
                for item in evaluations
            },
        }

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
        if current_price <= 0 or atr <= 0 or not features:
            return 0
        safe_features = {
            key: value for key, raw in features.items()
            if (value := _finite(raw)) is not None
        }
        if not safe_features:
            return 0

        plan = trade_plan
        funding = funding_context
        side = getattr(plan, "side", None) if plan else None
        plan_status = "WAIT_ENTRY" if plan else "NOT_APPLICABLE"
        regime = classify_regime(safe_features, side=side).storage_values()
        values = (
            exchange,
            symbol,
            timeframe,
            int(event_time_ms),
            strategy_version,
            str(sample_source or "live_scanner"),
            int(bool(research_only)),
            TRADE_LIFECYCLE.policy_version,
            json.dumps(safe_features, sort_keys=True, separators=(",", ":")),
            regime["regime_version"],
            regime["market_regime"],
            regime["trend_regime"],
            regime["volatility_regime"],
            regime["regime_quality"],
            _finite(total_score),
            verdict,
            float(current_price),
            float(atr),
            side,
            _finite(getattr(plan, "entry_low", None)),
            _finite(getattr(plan, "entry_high", None)),
            _finite(getattr(plan, "entry", None)),
            _finite(getattr(plan, "stop_loss", None)),
            _finite(getattr(plan, "take_profit_1", None)),
            _finite(setup_score, 0.0),
            int(bool(actionable)),
            _finite(getattr(funding, "funding_rate", None)),
            _finite(getattr(funding, "funding_rate_mean", None)),
            _finite(getattr(funding, "funding_interval_hours", None)),
            _finite(getattr(funding, "next_funding_time_ms", None)),
            _finite(getattr(funding, "mark_index_basis_pct", None)),
            _finite(getattr(plan, "funding_cost_pct", None)),
            _finite(getattr(plan, "funding_adjusted_rr1", None)),
            plan_status,
            _now_ms(),
        )
        with self._connect() as conn:
            before = conn.total_changes
            conn.execute(
                """
                INSERT INTO signal_samples(
                    exchange, symbol, timeframe, event_time_ms, strategy_version,
                    sample_source, research_only,
                    plan_policy_version, feature_json, regime_version,
                    market_regime, trend_regime, volatility_regime,
                    regime_quality, total_score, verdict, current_price, atr,
                    side, entry_low, entry_high, entry_price, stop_loss,
                    take_profit_1, setup_score, actionable, funding_rate,
                    funding_rate_mean, funding_interval_hours, next_funding_time_ms,
                    mark_index_basis_pct, funding_cost_pct, funding_adjusted_rr1,
                    plan_status, created_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exchange, symbol, timeframe, event_time_ms, strategy_version)
                DO UPDATE SET
                    sample_source=excluded.sample_source,
                    research_only=excluded.research_only,
                    feature_json=excluded.feature_json,
                    regime_version=excluded.regime_version,
                    market_regime=excluded.market_regime,
                    trend_regime=excluded.trend_regime,
                    volatility_regime=excluded.volatility_regime,
                    regime_quality=excluded.regime_quality,
                    total_score=excluded.total_score,
                    verdict=excluded.verdict,
                    plan_policy_version=CASE
                        WHEN excluded.side IS NOT NULL
                             AND signal_samples.plan_status IN ('NOT_APPLICABLE', 'WAIT_ENTRY')
                        THEN excluded.plan_policy_version
                        ELSE signal_samples.plan_policy_version END,
                    side=COALESCE(excluded.side, signal_samples.side),
                    entry_low=COALESCE(excluded.entry_low, signal_samples.entry_low),
                    entry_high=COALESCE(excluded.entry_high, signal_samples.entry_high),
                    entry_price=COALESCE(excluded.entry_price, signal_samples.entry_price),
                    stop_loss=COALESCE(excluded.stop_loss, signal_samples.stop_loss),
                    take_profit_1=COALESCE(excluded.take_profit_1, signal_samples.take_profit_1),
                    setup_score=MAX(excluded.setup_score, signal_samples.setup_score),
                    actionable=MAX(excluded.actionable, signal_samples.actionable),
                    funding_rate=COALESCE(excluded.funding_rate, signal_samples.funding_rate),
                    funding_rate_mean=COALESCE(excluded.funding_rate_mean, signal_samples.funding_rate_mean),
                    funding_interval_hours=COALESCE(excluded.funding_interval_hours, signal_samples.funding_interval_hours),
                    next_funding_time_ms=COALESCE(excluded.next_funding_time_ms, signal_samples.next_funding_time_ms),
                    mark_index_basis_pct=COALESCE(excluded.mark_index_basis_pct, signal_samples.mark_index_basis_pct),
                    funding_cost_pct=COALESCE(excluded.funding_cost_pct, signal_samples.funding_cost_pct),
                    funding_adjusted_rr1=COALESCE(excluded.funding_adjusted_rr1, signal_samples.funding_adjusted_rr1),
                    plan_status=CASE
                        WHEN excluded.side IS NOT NULL AND signal_samples.plan_status='NOT_APPLICABLE'
                        THEN 'WAIT_ENTRY' ELSE signal_samples.plan_status END
                WHERE signal_samples.sample_source!='live_scanner'
                   OR excluded.sample_source='live_scanner'
                """,
                values,
            )
            return conn.total_changes - before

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
        inserted = 0
        for symbol, score in scores.items():
            ta_result = ta_by_symbol.get(symbol)
            tf_signal = getattr(ta_result, "per_tf", {}).get(timeframe) if ta_result else None
            if tf_signal is None:
                continue
            event_time_ms = _finite(getattr(ta_result, "as_of_ms", None))
            if event_time_ms is None:
                continue
            interval_ms = timeframe_to_milliseconds(timeframe)
            if sample_stride_bars > 1 and (int(event_time_ms) // interval_ms) % sample_stride_bars != 0:
                continue
            was_notified = symbol in notified_symbols if notified_symbols is not None else bool(score.actionable)
            inserted += self.upsert_signal_sample(
                exchange=exchange,
                symbol=symbol,
                timeframe=timeframe,
                event_time_ms=int(event_time_ms),
                strategy_version=strategy_version,
                features=getattr(score, "ml_features", {}),
                total_score=score.total_score,
                verdict=score.verdict,
                current_price=ta_result.last_close,
                atr=ta_result.atr_primary,
                # Chỉ đánh giá plan thực sự đã vượt setup gate và được gửi
                # ở thông báo 3+, tránh tính cả shortlist nội bộ chưa công bố.
                trade_plan=score.trade_plan if was_notified else None,
                funding_context=score,
                setup_score=score.setup_score,
                actionable=was_notified,
            )
        return inserted

    def _future_bars(
        self,
        row: sqlite3.Row,
        horizon_bars: int,
        *,
        conn: Optional[sqlite3.Connection] = None,
    ) -> List[sqlite3.Row]:
        def load(active_conn: sqlite3.Connection) -> List[sqlite3.Row]:
            return active_conn.execute(
                """
                SELECT event_time_ms, open, high, low, close, volume
                FROM bars
                WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=?
                ORDER BY event_time_ms ASC LIMIT ?
                """,
                (
                    row["exchange"], row["symbol"], row["timeframe"],
                    row["event_time_ms"], horizon_bars,
                ),
            ).fetchall()
        if conn is not None:
            return load(conn)
        with self._connect() as active_conn:
            return load(active_conn)

    @staticmethod
    def _label_path(row: sqlite3.Row, future: Sequence[sqlite3.Row], barrier_atr: float) -> Dict[str, Any]:
        current = float(row["current_price"])
        atr = float(row["atr"])
        upper, lower = current + barrier_atr * atr, current - barrier_atr * atr
        # Chỉ đo excursion đến đúng thời điểm thoát label. Nếu tính cả các
        # nến sau khi barrier đã chạm, báo cáo MFE/MAE sẽ âm thầm nhìn tương lai.
        mfe = 0.0
        mae = 0.0

        for bar in future:
            mfe = max(mfe, (float(bar["high"]) / current - 1.0) * 100.0)
            mae = min(mae, (float(bar["low"]) / current - 1.0) * 100.0)
            hit_up = float(bar["high"]) >= upper
            hit_down = float(bar["low"]) <= lower
            if hit_up and hit_down:
                return {
                    "label": None,
                    "label_quality": "same_bar_ambiguous",
                    "label_status": "AMBIGUOUS",
                    "sample_weight": 0.0,
                    "future_return_pct": (float(bar["close"]) / current - 1.0) * 100.0,
                    "realized_return_pct": None,
                    "mfe_pct": mfe,
                    "mae_pct": mae,
                    "outcome_time_ms": int(bar["event_time_ms"]),
                }
            if hit_up or hit_down:
                signed = barrier_atr * atr / current * 100.0
                return {
                    "label": 1 if hit_up else 0,
                    "label_quality": "triple_barrier",
                    "label_status": "RESOLVED",
                    "sample_weight": 1.0,
                    "future_return_pct": (float(bar["close"]) / current - 1.0) * 100.0,
                    "realized_return_pct": signed if hit_up else -signed,
                    "mfe_pct": mfe,
                    "mae_pct": mae,
                    "outcome_time_ms": int(bar["event_time_ms"]),
                }

        final_return = (float(future[-1]["close"]) / current - 1.0) * 100.0
        return {
            "label": 1 if final_return > 0 else 0,
            "label_quality": "horizon_close",
            "label_status": "RESOLVED",
            "sample_weight": 0.5,
            "future_return_pct": final_return,
            "realized_return_pct": final_return,
            "mfe_pct": mfe,
            "mae_pct": mae,
            "outcome_time_ms": int(future[-1]["event_time_ms"]),
        }

    @staticmethod
    def _plan_path(row: sqlite3.Row, future: Sequence[sqlite3.Row]) -> Dict[str, Any]:
        policy = TRADE_LIFECYCLE
        # Các setup đã ghi bởi bản cũ phải tiếp tục được chấm theo semantics
        # cũ. Nếu ép confirmation/partial lên dữ liệu cũ, thống kê trước và
        # sau nâng cấp sẽ bị trộn thành một thí nghiệm không hợp lệ.
        if str(row["plan_policy_version"] or "legacy-touch-v1") != policy.policy_version:
            class LegacyTouchPolicy:
                require_retest_confirmation = False
                entry_expiry_bars = len(future)
                confirmation_max_bars = 1
                partial_tp_r = 0.0
                partial_tp_fraction = 0.0
                break_even_trigger_r = 0.0
                time_stop_bars = len(future) + 1
                time_stop_min_mfe_r = 0.0

            policy = LegacyTouchPolicy()
        return simulate_retest_plan(
            row,
            future,
            interval_ms=timeframe_to_milliseconds(str(row["timeframe"])),
            policy=policy,
        )

    @staticmethod
    def _write_plan_evaluation(
        conn: sqlite3.Connection,
        sample_id: int,
        policy_version: str,
        plan: Dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO plan_evaluations(
                sample_id, policy_version, plan_status, plan_r_multiple,
                fill_time_ms, actual_entry_price, entry_touch_time_ms,
                confirmation_time_ms, partial_time_ms, wait_bars, holding_bars,
                mfe_pct, mae_pct, mfe_r, mae_r, outcome_time_ms, evaluated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sample_id, policy_version) DO UPDATE SET
                plan_status=excluded.plan_status,
                plan_r_multiple=excluded.plan_r_multiple,
                fill_time_ms=excluded.fill_time_ms,
                actual_entry_price=excluded.actual_entry_price,
                entry_touch_time_ms=excluded.entry_touch_time_ms,
                confirmation_time_ms=excluded.confirmation_time_ms,
                partial_time_ms=excluded.partial_time_ms,
                wait_bars=excluded.wait_bars,
                holding_bars=excluded.holding_bars,
                mfe_pct=excluded.mfe_pct,
                mae_pct=excluded.mae_pct,
                mfe_r=excluded.mfe_r,
                mae_r=excluded.mae_r,
                outcome_time_ms=excluded.outcome_time_ms,
                evaluated_at_ms=excluded.evaluated_at_ms
            """,
            (
                int(sample_id),
                str(policy_version),
                str(plan.get("plan_status") or "INVALID_PLAN"),
                plan.get("plan_r_multiple"),
                plan.get("fill_time_ms"),
                plan.get("actual_entry_price"),
                plan.get("entry_touch_time_ms"),
                plan.get("confirmation_time_ms"),
                plan.get("partial_time_ms"),
                plan.get("wait_bars"),
                plan.get("holding_bars"),
                plan.get("mfe_pct"),
                plan.get("mae_pct"),
                plan.get("mfe_r"),
                plan.get("mae_r"),
                plan.get("outcome_time_ms"),
                _now_ms(),
            ),
        )

    def resolve_pending(
        self,
        horizon_bars: int,
        barrier_atr: float,
        *,
        sample_source: Optional[str] = None,
        max_samples: Optional[int] = None,
    ) -> Dict[str, int]:
        """Resolve nhãn theo một transaction/batch có thể giới hạn.

        Alpha.9 tách queue live và research bằng ``sample_source``. Trước đây
        mỗi sample mở tối thiểu hai SQLite connection riêng; với backlog lớn,
        việc đó gây churn WAL và làm scanner chậm. Giờ toàn batch dùng chung
        một connection và caller live có thể đặt LIMIT nhỏ.
        """
        clauses = ["label_status='PENDING'"]
        params: List[Any] = []
        if sample_source:
            clauses.append("sample_source=?")
            params.append(str(sample_source))
        limit_sql = ""
        if max_samples is not None:
            limit_sql = " LIMIT ?"
            params.append(max(1, int(max_samples)))

        resolved = ambiguous = invalid_gap = waiting = 0
        with self._connect() as conn:
            pending = conn.execute(
                "SELECT * FROM signal_samples WHERE "
                + " AND ".join(clauses)
                + " ORDER BY event_time_ms, sample_id"
                + limit_sql,
                params,
            ).fetchall()
            for index, row in enumerate(pending, 1):
                future = self._future_bars(row, horizon_bars, conn=conn)
                if len(future) < horizon_bars:
                    waiting += 1
                    continue
                interval_ms = timeframe_to_milliseconds(row["timeframe"])
                expected = [
                    int(row["event_time_ms"]) + i * interval_ms
                    for i in range(horizon_bars)
                ]
                actual = [int(bar["event_time_ms"]) for bar in future]
                if actual != expected:
                    # LIMIT có thể vẫn trả đủ H hàng sau một gap; horizon khi
                    # đó bị kéo dài. Loại sample thay vì huấn luyện sai path.
                    conn.execute(
                        """
                        UPDATE signal_samples SET
                            label=NULL, label_quality='non_contiguous_future_bars',
                            label_status='INVALID_DATA_GAP', label_resolved_at_ms=?,
                            sample_weight=0.0, plan_status='DATA_GAP'
                        WHERE sample_id=?
                        """,
                        (_now_ms(), row["sample_id"]),
                    )
                    invalid_gap += 1
                    continue
                label = self._label_path(row, future, barrier_atr)
                plan = self._plan_path(row, future)
                conn.execute(
                    """
                    UPDATE signal_samples SET
                        label=?, label_quality=?, label_status=?, label_resolved_at_ms=?,
                        sample_weight=?, future_return_pct=?, realized_return_pct=?,
                        mfe_pct=?, mae_pct=?, plan_status=?, plan_r_multiple=?,
                        fill_time_ms=?, actual_entry_price=?, entry_touch_time_ms=?,
                        confirmation_time_ms=?, partial_time_ms=?, wait_bars=?,
                        holding_bars=?, mfe_r=?, mae_r=?, outcome_time_ms=?,
                        plan_outcome_time_ms=?
                    WHERE sample_id=?
                    """,
                    (
                        label.get("label"), label["label_quality"], label["label_status"], _now_ms(),
                        label["sample_weight"], label["future_return_pct"], label["realized_return_pct"],
                        plan.get("mfe_pct", label["mfe_pct"]), plan.get("mae_pct", label["mae_pct"]),
                        plan["plan_status"], plan.get("plan_r_multiple"), plan.get("fill_time_ms"),
                        plan.get("actual_entry_price"), plan.get("entry_touch_time_ms"),
                        plan.get("confirmation_time_ms"), plan.get("partial_time_ms"),
                        plan.get("wait_bars"), plan.get("holding_bars"),
                        plan.get("mfe_r"), plan.get("mae_r"),
                        label["outcome_time_ms"], plan.get("outcome_time_ms"), row["sample_id"],
                    ),
                )
                self._write_plan_evaluation(
                    conn,
                    int(row["sample_id"]),
                    str(row["plan_policy_version"] or "legacy-touch-v1"),
                    plan,
                )
                if label["label_status"] == "AMBIGUOUS":
                    ambiguous += 1
                else:
                    resolved += 1
                if index % 250 == 0:
                    conn.commit()
        return {
            "selected": len(pending),
            "resolved": resolved,
            "ambiguous": ambiguous,
            "invalid_gap": invalid_gap,
            "waiting": waiting,
        }

    def replay_plan_policy(
        self,
        horizon_bars: int,
        *,
        policy: Any = TRADE_LIFECYCLE,
        sample_source: Optional[str] = None,
        max_compute: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Chấm lại plan lịch sử dưới policy mới mà không sửa outcome cũ.

        Chỉ dùng plan/feature đã snapshot tại event_time và các nến kế tiếp.
        PRIMARY KEY(sample_id, policy_version) làm thao tác idempotent.
        """
        policy_version = str(policy.policy_version)
        source_clause = " AND s.sample_source=?" if sample_source else ""
        source_params: List[Any] = [str(sample_source)] if sample_source else []
        with self._connect() as conn:
            eligible = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM signal_samples s "
                    "WHERE s.side IS NOT NULL AND s.actionable=1" + source_clause,
                    source_params,
                ).fetchone()["n"]
            )
            cached = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM signal_samples s
                    JOIN plan_evaluations e ON e.sample_id=s.sample_id
                    WHERE s.side IS NOT NULL AND s.actionable=1
                      AND e.policy_version=? AND e.plan_status!='DATA_GAP'
                    """ + source_clause,
                    [policy_version, *source_params],
                ).fetchone()["n"]
            )
            limit_sql = ""
            query_params: List[Any] = [policy_version, *source_params]
            if max_compute is not None:
                limit_sql = " LIMIT ?"
                query_params.append(max(1, int(max_compute)))
            # Chỉ đọc những row chưa được chấm (hoặc DATA_GAP cần thử lại),
            # thay vì materialize toàn bộ lịch sử cùng một set cached_ids.
            rows = conn.execute(
                """
                SELECT s.* FROM signal_samples s
                LEFT JOIN plan_evaluations e
                  ON e.sample_id=s.sample_id AND e.policy_version=?
                WHERE s.side IS NOT NULL AND s.actionable=1
                """ + source_clause + """
                  AND (e.sample_id IS NULL OR e.plan_status='DATA_GAP')
                ORDER BY s.event_time_ms, s.sample_id
                """ + limit_sql,
                query_params,
            ).fetchall()

            waiting = invalid_gap = computed = 0
            for row in rows:
                sample_id = int(row["sample_id"])
                future = self._future_bars(row, horizon_bars, conn=conn)
                if len(future) < horizon_bars:
                    waiting += 1
                    continue
                interval_ms = timeframe_to_milliseconds(str(row["timeframe"]))
                expected = [
                    int(row["event_time_ms"]) + i * interval_ms
                    for i in range(horizon_bars)
                ]
                actual = [int(bar["event_time_ms"]) for bar in future]
                if actual != expected:
                    plan = {"plan_status": "DATA_GAP"}
                    invalid_gap += 1
                else:
                    plan = simulate_retest_plan(
                        row,
                        future,
                        interval_ms=interval_ms,
                        policy=policy,
                    )
                self._write_plan_evaluation(
                    conn, sample_id, policy_version, plan
                )
                computed += 1
                if computed % 250 == 0:
                    conn.commit()
        return {
            "policy_version": policy_version,
            "eligible": eligible,
            "evaluated": min(eligible, cached + computed),
            "computed": computed,
            "cached": cached,
            "waiting": waiting,
            "invalid_gap": invalid_gap,
        }

    def load_training_frame(
        self,
        feature_order: Sequence[str],
        *,
        strategy_version: Optional[str] = None,
    ) -> pd.DataFrame:
        strategy_filter = " AND strategy_version=?" if strategy_version else ""
        params: Sequence[Any] = (strategy_version,) if strategy_version else ()
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT sample_id, exchange, symbol, timeframe, event_time_ms, outcome_time_ms,
                       feature_json, label, sample_weight, future_return_pct,
                       realized_return_pct, funding_rate, funding_rate_mean,
                       funding_interval_hours, next_funding_time_ms,
                       mark_index_basis_pct
                FROM signal_samples
                WHERE label_status='RESOLVED' AND label IS NOT NULL
                {strategy_filter}
                ORDER BY event_time_ms, symbol
                """,
                params,
            ).fetchall()
        records: List[Dict[str, Any]] = []
        for row in rows:
            features = json.loads(row["feature_json"])
            interval_ms = timeframe_to_milliseconds(row["timeframe"])
            outcome_time_ms = row["outcome_time_ms"]
            holding_ms = (
                int(outcome_time_ms) - int(row["event_time_ms"]) + interval_ms
                if outcome_time_ms is not None
                else interval_ms
            )
            record = {
                "sample_id": row["sample_id"],
                "exchange": row["exchange"],
                "symbol": row["symbol"],
                "event_time_ms": row["event_time_ms"],
                "outcome_time_ms": outcome_time_ms,
                "label": int(row["label"]),
                "sample_weight": float(row["sample_weight"]),
                "future_return_pct": float(row["future_return_pct"] or 0.0),
                "realized_return_pct": float(row["realized_return_pct"] or 0.0),
                "holding_hours": max(interval_ms, holding_ms) / 3_600_000,
                "funding_rate": _finite(row["funding_rate"]),
                "funding_rate_mean": _finite(row["funding_rate_mean"]),
                "funding_interval_hours": _finite(row["funding_interval_hours"]),
                "next_funding_time_ms": _finite(row["next_funding_time_ms"]),
                "mark_index_basis_pct": _finite(row["mark_index_basis_pct"]),
            }
            record.update({name: _finite(features.get(name), 0.0) for name in feature_order})
            records.append(record)
        self._attach_realized_funding(records, "event_time_ms", "outcome_time_ms")
        return pd.DataFrame.from_records(records)

    def _attach_realized_funding(
        self,
        records: List[Dict[str, Any]],
        start_field: str,
        end_field: str,
    ) -> None:
        """Gắn tổng funding LONG thực tế trong (entry, exit].

        Giá trị 0.0 có nghĩa DB có kỳ settlement kế tiếp nhưng nó nằm sau
        lúc thoát; None nghĩa chưa có coverage và backtest phải dùng fallback.
        """
        if not records:
            return
        keys = {
            (str(r.get("exchange")), _canonical_contract_symbol(str(r.get("symbol"))))
            for r in records
        }
        histories: Dict[tuple, List[tuple]] = {key: [] for key in keys}
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT exchange, symbol, funding_time_ms, funding_rate
                   FROM funding_rates ORDER BY exchange, symbol, funding_time_ms"""
            ).fetchall()
        for row in rows:
            key = (
                str(row["exchange"]),
                _canonical_contract_symbol(str(row["symbol"])),
            )
            if key in histories:
                histories[key].append(
                    (int(row["funding_time_ms"]), float(row["funding_rate"]))
                )
        indexed_histories: Dict[tuple, tuple] = {}
        for key, history in histories.items():
            timestamps = [item[0] for item in history]
            cumulative = [0.0]
            for _, rate in history:
                cumulative.append(cumulative[-1] + rate)
            indexed_histories[key] = (timestamps, cumulative)
        for record in records:
            record["realized_funding_rate_sum_long"] = None
            start, end = record.get(start_field), record.get(end_field)
            if start is None or end is None:
                continue
            indexed = indexed_histories.get(
                (
                    str(record.get("exchange")),
                    _canonical_contract_symbol(str(record.get("symbol"))),
                ),
                [],
            )
            if not indexed:
                continue
            timestamps, cumulative = indexed
            first_index = bisect_right(timestamps, int(start))
            if first_index >= len(timestamps):
                continue
            interval_hours = _finite(record.get("funding_interval_hours"), 8.0) or 8.0
            # Funding intervals can be adjusted down to one hour.  Treat a gap
            # larger than 1.5 intervals (with a two-hour floor) as missing
            # history instead of silently assuming a zero funding payment.
            max_coverage_gap_ms = max(2.0, interval_hours * 1.5) * 3_600_000
            if timestamps[first_index] - int(start) > max_coverage_gap_ms:
                # Có history ở một giai đoạn khác không đồng nghĩa đoạn trade
                # này đã được phủ; tránh biến dữ liệu thiếu thành funding=0.
                continue
            last_index = bisect_right(timestamps, int(end))
            record["realized_funding_rate_sum_long"] = (
                cumulative[last_index] - cumulative[first_index]
            )

    def load_plan_outcomes(
        self,
        *,
        plan_policy_version: Optional[str] = None,
        sample_source: Optional[str] = None,
        strategy_version: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        policy_version = plan_policy_version or TRADE_LIFECYCLE.policy_version
        clauses: List[str] = []
        params: List[Any] = [policy_version]
        if sample_source:
            clauses.append("s.sample_source=?")
            params.append(str(sample_source))
        if strategy_version:
            clauses.append("s.strategy_version=?")
            params.append(str(strategy_version))
        extra_where = "".join(f" AND {clause}" for clause in clauses)
        bounded_limit = max(1, int(limit)) if limit is not None else None
        order_direction = "DESC" if bounded_limit is not None else "ASC"
        limit_clause = " LIMIT ?" if bounded_limit is not None else ""
        if bounded_limit is not None:
            params.append(bounded_limit)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.exchange, s.symbol, s.timeframe, s.event_time_ms,
                       s.strategy_version, e.policy_version AS plan_policy_version,
                       s.sample_source, s.research_only,
                       s.feature_json, s.regime_version, s.market_regime,
                       s.trend_regime, s.volatility_regime, s.regime_quality,
                       s.total_score, s.verdict,
                       s.current_price, s.atr, s.side,
                       s.entry_low, s.entry_high, s.entry_price, s.stop_loss,
                       s.take_profit_1, s.setup_score, s.actionable,
                       e.plan_status, e.plan_r_multiple, e.fill_time_ms,
                       e.actual_entry_price, e.entry_touch_time_ms,
                       e.confirmation_time_ms, e.partial_time_ms, e.wait_bars,
                       e.holding_bars, e.mfe_r, e.mae_r, e.outcome_time_ms,
                       e.mfe_pct, e.mae_pct, s.funding_rate,
                       s.funding_rate_mean, s.funding_interval_hours,
                       s.next_funding_time_ms, s.funding_cost_pct,
                       s.funding_adjusted_rr1, s.mark_index_basis_pct
                FROM plan_evaluations e
                JOIN signal_samples s ON s.sample_id=e.sample_id
                WHERE s.side IS NOT NULL AND e.policy_version=?
                  AND e.plan_status NOT IN ('PENDING', 'WAIT_ENTRY')
                """ + extra_where + f"""
                ORDER BY s.event_time_ms {order_direction}, s.symbol
                {limit_clause}
                """,
                params,
            ).fetchall()
        records = [dict(row) for row in rows]
        if bounded_limit is not None:
            records.sort(
                key=lambda item: (
                    int(item.get("event_time_ms") or 0),
                    str(item.get("symbol") or ""),
                )
            )
        # OHLCV chỉ cho biết TP/SL xảy ra đâu đó bên trong nến outcome. Dùng
        # close-time của nến làm cutoff funding bảo thủ, thay vì âm thầm coi
        # vị thế đã đóng ngay tại open-time và bỏ sót một settlement trong nến.
        for record in records:
            outcome_ms = record.get("outcome_time_ms")
            try:
                interval_ms = timeframe_to_milliseconds(str(record.get("timeframe")))
            except (TypeError, ValueError):
                interval_ms = 0
            record["funding_exit_time_ms"] = (
                int(outcome_ms) + interval_ms if outcome_ms is not None else None
            )
        self._attach_realized_funding(
            records, "fill_time_ms", "funding_exit_time_ms"
        )
        return pd.DataFrame.from_records(records)

    def load_paper_trade_outcomes(
        self,
        *,
        strategy_version: Optional[str] = None,
        policy_version: Optional[str] = None,
        include_no_fill: bool = False,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """Nạp outcome forward theo schema chung.

        Mặc định giữ hành vi cũ (chỉ filled) cho meta-label. Economic learner
        truyền ``include_no_fill=True`` để học riêng xác suất entry được fill.
        """
        terminal_statuses = (
            "'TP1', 'SL', 'SL_CONSERVATIVE', 'SL_AFTER_PARTIAL', "
            "'BREAKEVEN', 'BREAKEVEN_AFTER_PARTIAL', 'TIME_STOP', "
            "'TIME_STOP_AFTER_PARTIAL', 'OPEN_EXPIRED', 'OPEN_EXPIRED_PARTIAL'"
        )
        if include_no_fill:
            terminal_statuses += ", 'NO_FILL_EXPIRED', 'NO_CONFIRMATION_EXPIRED'"
        clauses = [f"status IN ({terminal_statuses})"]
        if not include_no_fill:
            clauses.insert(0, "fill_time_ms IS NOT NULL")
        params: List[Any] = []
        if strategy_version:
            clauses.append("strategy_version=?")
            params.append(strategy_version)
        if policy_version:
            clauses.append("policy_version=?")
            params.append(policy_version)
        bounded_limit = max(1, int(limit)) if limit is not None else None
        order_direction = "DESC" if bounded_limit is not None else "ASC"
        limit_clause = "LIMIT ?" if bounded_limit is not None else ""
        if bounded_limit is not None:
            params.append(bounded_limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT exchange, symbol, timeframe,
                       signal_time_ms AS event_time_ms,
                       strategy_version, policy_version AS plan_policy_version,
                       feature_json, regime_version, market_regime,
                       trend_regime, volatility_regime, regime_quality,
                       total_score, verdict,
                       current_price_at_signal AS current_price,
                       atr_at_signal AS atr, side, entry_low, entry_high,
                       planned_entry AS entry_price, stop_loss, take_profit_1,
                       take_profit_2, setup_score, setup_grade, 1 AS actionable,
                       status AS plan_status, gross_r AS plan_r_multiple,
                       net_r AS observed_net_r,
                       fill_time_ms, actual_entry_price, entry_touch_time_ms,
                       confirmation_time_ms, partial_time_ms, wait_bars,
                       holding_bars, mfe_r, mae_r, exit_time_ms AS outcome_time_ms,
                       mfe_pct, mae_pct, funding_rate, funding_rate_mean,
                       funding_interval_hours, next_funding_time_ms,
                       funding_cost_pct, funding_adjusted_rr1,
                       mark_index_basis_pct, realized_funding_rate_sum_long,
                       best_bid_at_signal, best_ask_at_signal,
                       spread_bps_at_signal, order_book_observed_at_ms,
                       bid_depth_notional_at_signal,
                       ask_depth_notional_at_signal,
                       order_book_imbalance_at_signal,
                       liquidity_persistence_json,
                       economic_target_version, economic_model_run_id,
                       economic_fill_probability,
                       economic_profit_probability,
                       economic_expected_net_r, economic_prediction_mode,
                       'paper_tracker' AS outcome_source
                FROM paper_trades
                WHERE {' AND '.join(clauses)}
                ORDER BY signal_time_ms {order_direction}, symbol
                {limit_clause}
                """,
                params,
            ).fetchall()
        records = [dict(row) for row in rows]
        if bounded_limit is not None:
            records.sort(
                key=lambda item: (
                    int(item.get("event_time_ms") or 0),
                    str(item.get("symbol") or ""),
                )
            )
        for record in records:
            interval_ms = timeframe_to_milliseconds(str(record["timeframe"]))
            record["funding_exit_time_ms"] = (
                int(record["outcome_time_ms"]) + interval_ms
                if record.get("outcome_time_ms") is not None
                else None
            )
        return pd.DataFrame.from_records(records)

    def load_paper_trade_plans(
        self,
        *,
        strategy_version: Optional[str] = None,
        policy_version: Optional[str] = None,
        terminal_only: bool = True,
    ) -> pd.DataFrame:
        """Nạp snapshot plan paper để replay policy entry research-only.

        Khác ``load_paper_trade_outcomes``, hàm này giữ cả policy snapshot và
        outcome quan sát dưới prefix ``observed_``. Caller có thể replay cùng
        một plan bằng nến point-in-time mà không ghi đè sự thật paper đã lưu.
        """
        terminal_statuses = (
            "'TP1', 'SL', 'SL_CONSERVATIVE', 'SL_AFTER_PARTIAL', "
            "'BREAKEVEN', 'BREAKEVEN_AFTER_PARTIAL', 'TIME_STOP', "
            "'TIME_STOP_AFTER_PARTIAL', 'OPEN_EXPIRED', "
            "'OPEN_EXPIRED_PARTIAL', 'NO_FILL_EXPIRED', "
            "'NO_CONFIRMATION_EXPIRED'"
        )
        clauses: List[str] = []
        params: List[Any] = []
        if terminal_only:
            clauses.append(f"status IN ({terminal_statuses})")
        if strategy_version:
            clauses.append("strategy_version=?")
            params.append(strategy_version)
        if policy_version:
            clauses.append("policy_version=?")
            params.append(policy_version)
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT paper_trade_id, exchange, symbol, timeframe,
                       signal_time_ms AS event_time_ms, strategy_version,
                       policy_version AS source_policy_version,
                       tracking_horizon_bars, require_retest_confirmation,
                       entry_expiry_bars, confirmation_max_bars,
                       partial_tp_r, partial_tp_fraction,
                       break_even_trigger_r, time_stop_bars,
                       time_stop_min_mfe_r, side, entry_low, entry_high,
                       planned_entry AS entry_price, stop_loss, take_profit_1,
                       take_profit_2, current_price_at_signal AS current_price,
                       atr_at_signal AS atr, setup_score, setup_grade,
                       total_score, verdict, feature_json, regime_version,
                       market_regime, trend_regime, volatility_regime,
                       regime_quality, funding_rate,
                       funding_rate_mean, funding_interval_hours,
                       next_funding_time_ms, funding_cost_pct,
                       funding_adjusted_rr1, mark_index_basis_pct,
                       status AS observed_plan_status,
                       gross_r AS observed_plan_r_multiple,
                       fill_time_ms AS observed_fill_time_ms,
                       actual_entry_price AS observed_actual_entry_price,
                       entry_touch_time_ms AS observed_entry_touch_time_ms,
                       confirmation_time_ms AS observed_confirmation_time_ms,
                       partial_time_ms AS observed_partial_time_ms,
                       wait_bars AS observed_wait_bars,
                       holding_bars AS observed_holding_bars,
                       mfe_pct AS observed_mfe_pct,
                       mae_pct AS observed_mae_pct,
                       mfe_r AS observed_mfe_r, mae_r AS observed_mae_r,
                       exit_time_ms AS observed_outcome_time_ms,
                       realized_funding_rate_sum_long AS
                           observed_realized_funding_rate_sum_long
                FROM paper_trades
                {where}
                ORDER BY signal_time_ms, symbol, paper_trade_id
                """,
                params,
            ).fetchall()
        return pd.DataFrame.from_records([dict(row) for row in rows])

    def backfill_regime_tags(
        self,
        *,
        config: Any,
        strategy_version: Optional[str] = None,
        max_rows: int = 500,
    ) -> Dict[str, Any]:
        """Gắn tag regime tăng dần, có hard limit và không đọc future bars.

        Cả hai bảng được xếp chung theo signal-time để một hard limit áp lên
        toàn transaction. Đây chỉ là thao tác lưu tag; paper và historical
        vẫn được query thành hai dataset riêng khi đánh giá. Classifier chỉ
        đọc ``feature_json`` và ``side`` của chính snapshot đã lưu.
        """
        bounded = max(0, int(max_rows))
        version = effective_regime_version(config)
        if bounded == 0:
            return {
                "classifier_version": version,
                "max_rows": 0,
                "selected": 0,
                "updated": 0,
                "by_table": {"signal_samples": 0, "paper_trades": 0},
                "bounded": True,
            }

        sample_strategy = " AND strategy_version=?" if strategy_version else ""
        paper_strategy = " AND strategy_version=?" if strategy_version else ""
        params: List[Any] = [version]
        if strategy_version:
            params.append(str(strategy_version))
        params.append(version)
        if strategy_version:
            params.append(str(strategy_version))
        params.append(bounded)

        by_table = {"signal_samples": 0, "paper_trades": 0}
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT table_name, row_id, event_time_ms, feature_json, side
                FROM (
                    SELECT 'signal_samples' AS table_name,
                           CAST(sample_id AS TEXT) AS row_id,
                           event_time_ms, feature_json, side
                    FROM signal_samples
                    WHERE COALESCE(regime_version, '') != ?{sample_strategy}
                    UNION ALL
                    SELECT 'paper_trades' AS table_name,
                           paper_trade_id AS row_id,
                           signal_time_ms AS event_time_ms, feature_json, side
                    FROM paper_trades
                    WHERE COALESCE(regime_version, '') != ?{paper_strategy}
                )
                ORDER BY event_time_ms ASC, table_name ASC, row_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
            sample_updates = []
            paper_updates = []
            for row in rows:
                values = classify_regime(
                    row["feature_json"], side=row["side"], config=config
                ).storage_values()
                update = (
                    values["regime_version"],
                    values["market_regime"],
                    values["trend_regime"],
                    values["volatility_regime"],
                    values["regime_quality"],
                    row["row_id"],
                )
                if row["table_name"] == "signal_samples":
                    sample_updates.append(update)
                else:
                    paper_updates.append(update)
            if sample_updates:
                conn.executemany(
                    """
                    UPDATE signal_samples
                    SET regime_version=?, market_regime=?, trend_regime=?,
                        volatility_regime=?, regime_quality=?
                    WHERE sample_id=?
                    """,
                    sample_updates,
                )
            if paper_updates:
                conn.executemany(
                    """
                    UPDATE paper_trades
                    SET regime_version=?, market_regime=?, trend_regime=?,
                        volatility_regime=?, regime_quality=?
                    WHERE paper_trade_id=?
                    """,
                    paper_updates,
                )
            by_table["signal_samples"] = len(sample_updates)
            by_table["paper_trades"] = len(paper_updates)

        return {
            "classifier_version": version,
            "max_rows": bounded,
            "selected": int(len(rows)),
            "updated": int(sum(by_table.values())),
            "by_table": by_table,
            "bounded": True,
        }

    def label_stats(self, strategy_version: str) -> Dict[str, Optional[int]]:
        """Đếm riêng schema/strategy hiện tại để không train trộn phiên bản."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS labeled, MIN(event_time_ms) AS first_ms,
                       MAX(event_time_ms) AS last_ms
                FROM signal_samples
                WHERE label_status='RESOLVED' AND label IS NOT NULL
                  AND strategy_version=?
                """,
                (strategy_version,),
            ).fetchone()
        return {
            "labeled": int(row["labeled"]),
            "first_ms": row["first_ms"],
            "last_ms": row["last_ms"],
        }

    def plan_evaluation_stats(
        self, strategy_version: str, policy_version: str
    ) -> Dict[str, Optional[int]]:
        """Đếm outcome đã fill của đúng strategy + plan policy."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS filled, MIN(s.event_time_ms) AS first_ms,
                       MAX(s.event_time_ms) AS last_ms
                FROM plan_evaluations e
                JOIN signal_samples s ON s.sample_id=e.sample_id
                WHERE s.strategy_version=? AND e.policy_version=?
                  AND e.fill_time_ms IS NOT NULL
                  AND e.outcome_time_ms IS NOT NULL
                """,
                (strategy_version, policy_version),
            ).fetchone()
        return {
            "filled": int(row["filled"]),
            "first_ms": row["first_ms"],
            "last_ms": row["last_ms"],
        }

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
        run_id = run_id or uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO model_runs(
                    run_id, created_at_ms, strategy_version, sample_count,
                    train_end_ms, test_start_ms, test_end_ms, feature_json,
                    metrics_json, model_path, promoted, decision_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, _now_ms(), strategy_version, sample_count, train_end_ms,
                    test_start_ms, test_end_ms, json.dumps(list(feature_order)),
                    json.dumps(metrics, sort_keys=True), model_path, int(promoted), decision_reason,
                ),
            )
        return run_id

    def set_metadata(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at_ms=excluded.updated_at_ms
                """,
                (key, value, _now_ms()),
            )

    def get_metadata(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM learning_metadata WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    @staticmethod
    def _decode_training_job(row: Any) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        item = dict(row)
        try:
            item["result"] = json.loads(item.pop("result_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["result"] = {}
            item.pop("result_json", None)
        return item

    def get_training_job(
        self, job_type: str, scheduled_for_ms: int
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM training_jobs
                WHERE job_type=? AND scheduled_for_ms=?
                """,
                (str(job_type), int(scheduled_for_ms)),
            ).fetchone()
        return self._decode_training_job(row)

    def claim_training_job(
        self,
        *,
        job_type: str,
        scheduled_for_ms: int,
        trigger_source: str,
        now_ms: Optional[int] = None,
        stale_after_ms: int = 7_200_000,
    ) -> Dict[str, Any]:
        """Claim một slot training một cách atomic giữa nhiều process.

        Một scanner và một dashboard có thể cùng đọc DB, nhưng chỉ process
        thắng transaction ``BEGIN IMMEDIATE`` được phép chạy job. Job RUNNING
        bị bỏ dở chỉ được nhận lại sau timeout để tránh khóa vĩnh viễn.
        """
        started_ms = int(_now_ms() if now_ms is None else now_ms)
        safe_type = str(job_type).strip().upper()
        safe_trigger = str(trigger_source or "scanner").strip()[:64]
        if not safe_type:
            raise ValueError("job_type không được để trống")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """
                SELECT * FROM training_jobs
                WHERE job_type=? AND scheduled_for_ms=?
                """,
                (safe_type, int(scheduled_for_ms)),
            ).fetchone()
            if existing is not None:
                recoverable = (
                    str(existing["status"]) == "RUNNING"
                    and started_ms - int(existing["started_at_ms"])
                    >= max(60_000, int(stale_after_ms))
                )
                if not recoverable:
                    return {
                        "claimed": False,
                        "job": self._decode_training_job(existing),
                    }
                conn.execute(
                    """
                    UPDATE training_jobs
                    SET trigger_source=?, status='RUNNING',
                        attempt_count=attempt_count+1, started_at_ms=?,
                        finished_at_ms=NULL, result_json='{}',
                        error_message=NULL, updated_at_ms=?
                    WHERE job_id=?
                    """,
                    (safe_trigger, started_ms, started_ms, existing["job_id"]),
                )
                row = conn.execute(
                    "SELECT * FROM training_jobs WHERE job_id=?",
                    (existing["job_id"],),
                ).fetchone()
                return {"claimed": True, "recovered": True, "job": self._decode_training_job(row)}

            job_id = uuid.uuid4().hex
            conn.execute(
                """
                INSERT INTO training_jobs(
                    job_id, job_type, scheduled_for_ms, trigger_source,
                    status, attempt_count, started_at_ms, created_at_ms,
                    updated_at_ms
                ) VALUES (?, ?, ?, ?, 'RUNNING', 1, ?, ?, ?)
                """,
                (
                    job_id,
                    safe_type,
                    int(scheduled_for_ms),
                    safe_trigger,
                    started_ms,
                    started_ms,
                    started_ms,
                ),
            )
            row = conn.execute(
                "SELECT * FROM training_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        return {"claimed": True, "recovered": False, "job": self._decode_training_job(row)}

    def finish_training_job(
        self,
        job_id: str,
        *,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        final_status = str(status).strip().upper()
        if final_status not in {"SUCCEEDED", "SKIPPED", "FAILED"}:
            raise ValueError("Trạng thái kết thúc training job không hợp lệ")
        finished_ms = int(_now_ms() if now_ms is None else now_ms)
        payload = json.dumps(
            result or {}, ensure_ascii=False, sort_keys=True, allow_nan=False
        )
        safe_error = str(error_message)[:1000] if error_message else None
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE training_jobs
                SET status=?, finished_at_ms=?, result_json=?,
                    error_message=?, updated_at_ms=?
                WHERE job_id=? AND status='RUNNING'
                """,
                (
                    final_status,
                    finished_ms,
                    payload,
                    safe_error,
                    finished_ms,
                    str(job_id),
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("Training job không tồn tại hoặc đã kết thúc")
            row = conn.execute(
                "SELECT * FROM training_jobs WHERE job_id=?", (str(job_id),)
            ).fetchone()
        decoded = self._decode_training_job(row)
        if decoded is None:  # pragma: no cover - guarded by the update above
            raise RuntimeError("Không đọc lại được training job")
        return decoded

    def list_training_jobs(self, limit: int = 20) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM training_jobs
                ORDER BY scheduled_for_ms DESC, created_at_ms DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [self._decode_training_job(row) or {} for row in rows]

    def status(self) -> Dict[str, Any]:
        with self._connect() as conn:
            bars = conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"]
            funding_rows = conn.execute(
                "SELECT COUNT(*) AS n FROM funding_rates"
            ).fetchone()["n"]
            samples = conn.execute("SELECT COUNT(*) AS n FROM signal_samples").fetchone()["n"]
            samples_with_funding = conn.execute(
                "SELECT COUNT(*) AS n FROM signal_samples WHERE funding_rate IS NOT NULL"
            ).fetchone()["n"]
            labeled = conn.execute(
                "SELECT COUNT(*) AS n FROM signal_samples WHERE label_status='RESOLVED'"
            ).fetchone()["n"]
            label_range = conn.execute(
                """SELECT MIN(event_time_ms) AS first_ms, MAX(event_time_ms) AS last_ms
                   FROM signal_samples WHERE label_status='RESOLVED'"""
            ).fetchone()
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM signal_samples WHERE label_status='PENDING'"
            ).fetchone()["n"]
            label_statuses = conn.execute(
                "SELECT label_status, COUNT(*) AS n FROM signal_samples GROUP BY label_status"
            ).fetchall()
            plans = conn.execute(
                """SELECT plan_status, COUNT(*) AS n FROM signal_samples
                   WHERE plan_status!='NOT_APPLICABLE' GROUP BY plan_status"""
            ).fetchall()
            plan_evaluations = conn.execute(
                """SELECT policy_version, plan_status, COUNT(*) AS n
                   FROM plan_evaluations
                   GROUP BY policy_version, plan_status
                   ORDER BY policy_version, plan_status"""
            ).fetchall()
            sample_sources = conn.execute(
                """
                SELECT sample_source, research_only, COUNT(*) AS n,
                       SUM(CASE WHEN label_status='PENDING' THEN 1 ELSE 0 END) AS pending,
                       SUM(CASE WHEN actionable=1 THEN 1 ELSE 0 END) AS actionable
                FROM signal_samples
                GROUP BY sample_source, research_only
                ORDER BY sample_source
                """
            ).fetchall()
            last_run = conn.execute(
                """
                SELECT * FROM model_runs
                WHERE strategy_version NOT LIKE 'meta:%'
                  AND strategy_version NOT LIKE 'economic:%'
                ORDER BY created_at_ms DESC LIMIT 1
                """
            ).fetchone()
        last_model = dict(last_run) if last_run else None
        if last_model:
            for key in ("feature_json", "metrics_json"):
                try:
                    last_model[key] = json.loads(last_model[key])
                except (TypeError, json.JSONDecodeError):
                    pass
        return {
            "database_path": os.path.abspath(self.database_path),
            "bars": int(bars),
            "funding_rows": int(funding_rows),
            "samples": int(samples),
            "samples_with_funding_snapshot": int(samples_with_funding),
            "labeled": int(labeled),
            "labeled_first_ms": label_range["first_ms"],
            "labeled_last_ms": label_range["last_ms"],
            "pending": int(pending),
            "label_status": {row["label_status"]: int(row["n"]) for row in label_statuses},
            "plan_status": {row["plan_status"]: int(row["n"]) for row in plans},
            "plan_evaluations": {
                str(policy): {
                    row["plan_status"]: int(row["n"])
                    for row in plan_evaluations
                    if row["policy_version"] == policy
                }
                for policy in sorted({row["policy_version"] for row in plan_evaluations})
            },
            "sample_sources": {
                str(row["sample_source"]): {
                    "samples": int(row["n"]),
                    "pending": int(row["pending"] or 0),
                    "actionable": int(row["actionable"] or 0),
                    "research_only": bool(row["research_only"]),
                }
                for row in sample_sources
            },
            "last_model_run": last_model,
        }
