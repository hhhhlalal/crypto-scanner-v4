"""SQLite schema definitions, migrations, and index initialization for LearningStore."""

from __future__ import annotations

import json
from typing import Any
from learning.storage.helpers import _now_ms

# Bảng audit của EventBus. LearningStore và core.event_bus dùng chung định nghĩa
# này. Bản cũ của EventBus tạo thêm idx_events_type_ts trùng cột với index chính,
# nên mỗi lần ghi phải cập nhật hai index; xóa index thừa không làm mất dữ liệu.
SYSTEM_EVENTS_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS system_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        source TEXT NOT NULL,
        correlation_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        timestamp_ms INTEGER NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_system_events_type_ts
    ON system_events(event_type, timestamp_ms)
    """,
    "DROP INDEX IF EXISTS idx_events_type_ts",
)


def ensure_system_events(conn: Any) -> None:
    for statement in SYSTEM_EVENTS_SCHEMA:
        conn.execute(statement)


def initialize_schema(store: Any) -> None:
    schema = """
    CREATE TABLE IF NOT EXISTS paper_rr_opportunities (
        intent_id TEXT PRIMARY KEY,
        signal_time_ms INTEGER NOT NULL,
        signal_decided_at_ms INTEGER NOT NULL,
        exchange TEXT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        strategy_type TEXT NOT NULL,
        strategy_version TEXT NOT NULL,
        policy_version TEXT NOT NULL,
        outcome TEXT NOT NULL,
        reason TEXT,
        snapshot_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rr_time ON paper_rr_opportunities(signal_time_ms, intent_id);

    CREATE TABLE IF NOT EXISTS wave_scan_intervals (
        exchange TEXT NOT NULL,
        strategy TEXT NOT NULL,
        policy TEXT NOT NULL,
        bucket_ms INTEGER NOT NULL,
        PRIMARY KEY(exchange, strategy, policy, bucket_ms)
    );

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

    -- Public 5-minute futures metrics (data.binance.vision): open interest and
    -- long/short ratios. event_time_ms is the end of the 5-minute window.
    CREATE TABLE IF NOT EXISTS derivatives_metrics (
        exchange TEXT NOT NULL,
        symbol TEXT NOT NULL,
        event_time_ms INTEGER NOT NULL,
        open_interest REAL,
        open_interest_value REAL,
        top_trader_account_ratio REAL,
        top_trader_position_ratio REAL,
        global_account_ratio REAL,
        taker_buy_sell_ratio REAL,
        ingested_at_ms INTEGER NOT NULL,
        PRIMARY KEY (exchange, symbol, event_time_ms)
    );

    -- Nến giá mark (không có volume) chỉ dùng để kiểm tra thanh lý khi replay;
    -- thanh lý trên Binance USD-M theo giá mark, không theo giá khớp cuối.
    CREATE TABLE IF NOT EXISTS mark_price_bars (
        exchange TEXT NOT NULL,
        symbol TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        event_time_ms INTEGER NOT NULL,
        open REAL NOT NULL,
        high REAL NOT NULL,
        low REAL NOT NULL,
        close REAL NOT NULL,
        ingested_at_ms INTEGER NOT NULL,
        PRIMARY KEY (exchange, symbol, timeframe, event_time_ms)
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
        order_book_imbalance_common_at_signal REAL,
        depth_ladder_json TEXT NOT NULL DEFAULT '{}',
        entry_fill_model TEXT,
        entry_fill_json TEXT NOT NULL DEFAULT '{}',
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
    with store._connect() as conn:
        conn.executescript(schema)
        ensure_system_events(conn)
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
            "feature_schema_version": "TEXT",
            "feature_missing_json": "TEXT",
            "sample_source": "TEXT NOT NULL DEFAULT 'live_scanner'",
            "research_only": "INTEGER NOT NULL DEFAULT 0",
            "plan_policy_version": "TEXT NOT NULL DEFAULT 'legacy-touch-v1'",
            "plan_policy_json": "TEXT",
            "plan_decided_at_ms": "INTEGER",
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
            "order_book_imbalance_common_at_signal": "REAL",
            "depth_ladder_json": "TEXT NOT NULL DEFAULT '{}'",
            "entry_fill_model": "TEXT",
            "entry_fill_json": "TEXT NOT NULL DEFAULT '{}'",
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
            "live_execution_time_ms": "INTEGER",
            "live_execution_sequence": "INTEGER NOT NULL DEFAULT 0",
            "execution_model": "TEXT",
            "partial_exit_price": "REAL",
            "partial_realized_r": "REAL",
            "exit_policy_version": "TEXT",
            "partial_fraction_applied": "REAL",
            "entry_quantity": "REAL",
            "partial_exit_quantity": "REAL",
            "remaining_quantity": "REAL",
            "partial_rounding_reason": "TEXT",
            "exit_target_level": "INTEGER",
            "funding_cost_pct": "REAL",
            # Never backfill these from mutable execution/settlement columns.
            "decision_funding_cost_pct": "REAL",
            "decision_snapshot_version": "INTEGER",
            "decision_spread_bps": "REAL",
            "decision_bid_depth": "REAL",
            "decision_ask_depth": "REAL",
            "terminal_at_ms": "INTEGER",
            "terminal_known_at_ms": "INTEGER",
            "feature_available_at_ms": "INTEGER",
            "signal_decided_at_ms": "INTEGER",
            "fill_eligible_at_ms": "INTEGER",
            "wave_context_json": "TEXT",
            "signal_clock_status": "TEXT",
            "signal_age_ms": "INTEGER",
            "fine_1m_close_ms": "INTEGER",
            "fine_5m_close_ms": "INTEGER",
            "fine_age_ms": "INTEGER",
            "fine_clock_status": "TEXT",
            "fine_data_cutoff_ms": "INTEGER",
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
        from learning.tracking import signal_clock
        signal_clock.ensure_schema(conn)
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

def vacuum_old_data(store: Any, days_retention: int = 30, *, archive_root=None) -> dict[str, int]:
    """Prune raw market history only; preserve ledger, snapshots and active dependencies.

    Does not compact SQLite or claim to aggregate discarded records. Open/repair
    contracts and unresolved labels pin their complete raw history conservatively.
    """
    if isinstance(days_retention, bool) or not isinstance(days_retention, int) or days_retention < 1:
        raise ValueError("days_retention must be a positive integer")
    cutoff_ms = _now_ms() - days_retention * 86400000
    from learning.tracking.helpers import RESOLVED_EXIT_STATUSES, NO_FILL_STATUSES
    terminal = sorted(RESOLVED_EXIT_STATUSES | NO_FILL_STATUSES | {"INVALID_PLAN", "CLOSED"})
    canonical = lambda value: str(value).upper().split(":", 1)[0]
    venue = lambda value: "binance" if value == "binanceusdm" else value
    deleted = {"paper_trades": 0, "signal_samples": 0}
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        marks = ','.join('?' for _ in terminal)
        protected = list(conn.execute(f"SELECT exchange,symbol FROM paper_trades WHERE status NOT IN ({marks})", terminal))
        protected += list(conn.execute("""SELECT exchange,symbol FROM signal_samples
            WHERE label_status='PENDING' OR plan_status IN ('PENDING','WAIT_ENTRY','WAIT_CONFIRMATION','OPEN','PARTIAL_OPEN','DATA_REPAIR_PENDING')"""))
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_portfolio_positions'").fetchone():
            # Include even a terminal tracker row if its account position is still open.
            protected += list(conn.execute("""SELECT t.exchange,t.symbol FROM paper_trades t
                JOIN paper_portfolio_positions p ON p.paper_trade_id=t.paper_trade_id WHERE p.allocation_status='OPEN'"""))
            orphan = conn.execute("""SELECT 1 FROM paper_portfolio_positions p LEFT JOIN paper_trades t
                ON p.paper_trade_id=t.paper_trade_id WHERE p.allocation_status='OPEN' AND t.paper_trade_id IS NULL LIMIT 1""").fetchone()
            if orphan:
                return {**deleted, "bars": 0, "funding_rates": 0, "liquidity_snapshots": 0}
        # Reserve the writer before the separate read-only backup, so no new
        # records can arrive between a verified snapshot and deletion.
        from pathlib import Path
        from learning.sources.archive import create_archive
        archive = create_archive(store.database_path,
            archive_root or Path(store.database_path).parent / 'archives', purpose='before_retention')
        conn.execute("INSERT OR REPLACE INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)",
                     ('last_retention_archive', json.dumps(archive), _now_ms()))
        conn.execute("CREATE TEMP TABLE retained_contracts(exchange TEXT,symbol TEXT, PRIMARY KEY(exchange,symbol))")
        conn.executemany("INSERT OR IGNORE INTO retained_contracts VALUES (?,?)",
                         [(venue(row['exchange']), canonical(row['symbol'])) for row in protected])
        for table, timestamp in (("bars", "event_time_ms"), ("funding_rates", "funding_time_ms"),
                                 ("liquidity_snapshots", "observed_at_ms")):
            cursor = conn.execute(f"""DELETE FROM {table} WHERE {timestamp} < ? AND NOT EXISTS (
                SELECT 1 FROM retained_contracts p
                WHERE p.exchange=CASE WHEN {table}.exchange='binanceusdm' THEN 'binance' ELSE {table}.exchange END
                  AND p.symbol=UPPER(CASE WHEN INSTR({table}.symbol,':')>0
                    THEN SUBSTR({table}.symbol,1,INSTR({table}.symbol,':')-1) ELSE {table}.symbol END))""", (cutoff_ms,))
            deleted[table] = cursor.rowcount
        conn.execute("DROP TABLE retained_contracts")
    return deleted
