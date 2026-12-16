"""SQLite schema definitions, migrations, and account initialization for PaperPortfolio."""

from __future__ import annotations

from learning.portfolio import account_ledger

import math
from typing import Any, Optional

from learning.portfolio.helpers import _now_ms


def initialize_schema(portfolio: Any) -> None:
    """Tạo schema/account một lần; không reset balance đã tích lũy."""
    schema = """
    CREATE TABLE IF NOT EXISTS paper_accounts (
        account_id TEXT PRIMARY KEY,
        currency TEXT NOT NULL DEFAULT 'USDT',
        initial_balance_usdt REAL NOT NULL,
        realized_balance_usdt REAL NOT NULL,
        started_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS paper_equity_peaks (
        account_id TEXT NOT NULL,
        observed_at_ms INTEGER NOT NULL,
        equity_usdt REAL NOT NULL,
        PRIMARY KEY (account_id, observed_at_ms)
    );

    -- R4c: a peak whose write failed, kept in the step's own transaction until folded.
    CREATE TABLE IF NOT EXISTS paper_equity_peak_evidence (
        account_id TEXT NOT NULL,
        observed_at_ms INTEGER NOT NULL,
        equity_usdt REAL NOT NULL,
        reason TEXT,
        created_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, observed_at_ms)
    );

    -- R4d: a candle step that started writing and whose sync has not observed equity yet.
    CREATE TABLE IF NOT EXISTS paper_equity_step_marks (
        account_id TEXT NOT NULL,
        observe_at_ms INTEGER NOT NULL,
        created_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, observe_at_ms)
    );

    CREATE TABLE IF NOT EXISTS paper_portfolio_positions (
        account_id TEXT NOT NULL,
        paper_trade_id TEXT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        allocation_status TEXT NOT NULL,
        opened_at_ms INTEGER,
        equity_at_open_usdt REAL,
        risk_fraction REAL,
        margin_fraction REAL,
        risk_budget_usdt REAL,
        actual_risk_usdt REAL,
        max_leverage REAL,
        leverage_source TEXT,
        margin_usdt REAL,
        notional_usdt REAL,
        quantity REAL,
        requested_notional_usdt REAL,
        requested_quantity REAL,
        filled_contracts REAL,
        execution_status TEXT,
        execution_reason TEXT,
        execution_fill_fraction REAL,
        execution_json TEXT NOT NULL DEFAULT '{}',
        circuit_breaker_status TEXT,
        circuit_breaker_json TEXT NOT NULL DEFAULT '{}',
        entry_price REAL,
        stop_loss REAL,
        tracker_exit_status TEXT,
        closed_at_ms INTEGER,
        exit_price REAL,
        gross_r REAL,
        cost_r REAL,
        net_r REAL,
        gross_pnl_usdt REAL,
        cost_usdt REAL,
        net_pnl_usdt REAL,
        balance_after_usdt REAL,
        risk_gate_status TEXT,
        correlation_cluster_size INTEGER,
        correlation_cluster_json TEXT NOT NULL DEFAULT '{}',
        portfolio_risk_status TEXT,
        portfolio_risk_json TEXT NOT NULL DEFAULT '{}',
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, paper_trade_id),
        FOREIGN KEY (account_id) REFERENCES paper_accounts(account_id),
        FOREIGN KEY (paper_trade_id) REFERENCES paper_trades(paper_trade_id)
    );

    CREATE TABLE IF NOT EXISTS paper_portfolio_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL,
        paper_trade_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        event_time_ms INTEGER NOT NULL,
        amount_usdt REAL,
        balance_after_usdt REAL,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at_ms INTEGER NOT NULL,
        UNIQUE(account_id, paper_trade_id, event_type),
        FOREIGN KEY (account_id) REFERENCES paper_accounts(account_id),
        FOREIGN KEY (paper_trade_id) REFERENCES paper_trades(paper_trade_id)
    );

    CREATE INDEX IF NOT EXISTS idx_paper_portfolio_positions_status
        ON paper_portfolio_positions(account_id, allocation_status, opened_at_ms);
    CREATE INDEX IF NOT EXISTS idx_paper_portfolio_history
        ON paper_portfolio_positions(
            account_id, allocation_status, closed_at_ms DESC
        );
    CREATE INDEX IF NOT EXISTS idx_paper_portfolio_events_time
        ON paper_portfolio_events(account_id, event_time_ms);

    CREATE TABLE IF NOT EXISTS paper_circuit_breaker_audit (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL,
        event_time_ms INTEGER NOT NULL,
        old_state TEXT NOT NULL,
        new_state TEXT NOT NULL,
        reasons_json TEXT NOT NULL DEFAULT '[]',
        equity_usdt REAL,
        drawdown_pct REAL,
        consecutive_losses INTEGER,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at_ms INTEGER NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_circuit_breaker_audit_time
        ON paper_circuit_breaker_audit(account_id, event_time_ms);
    """
    now_ms = _now_ms()
    initial = float(getattr(portfolio.config, "initial_balance_usdt", 100.0))
    with portfolio.store._connect() as conn:
        conn.executescript(schema)
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(paper_portfolio_positions)")
        }
        migrations = {
            "risk_gate_status": "TEXT",
            "correlation_cluster_size": "INTEGER",
            "correlation_cluster_json": "TEXT NOT NULL DEFAULT '{}'",
            "portfolio_risk_status": "TEXT",
            "portfolio_risk_json": "TEXT NOT NULL DEFAULT '{}'",
            "requested_notional_usdt": "REAL",
            "requested_quantity": "REAL",
            "filled_contracts": "REAL",
            "execution_status": "TEXT",
            "execution_reason": "TEXT",
            "execution_fill_fraction": "REAL",
            "execution_json": "TEXT NOT NULL DEFAULT '{}'",
            "circuit_breaker_status": "TEXT",
            "circuit_breaker_json": "TEXT NOT NULL DEFAULT '{}'",
            "estimated_costs_usdt": "REAL",
            "total_risk_at_stop_usdt": "REAL",
            "net_breakeven_price": "REAL",
            "effective_leverage": "REAL",
        }
        for name, column_type in migrations.items():
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE paper_portfolio_positions ADD COLUMN {name} {column_type}"
                )
        account_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(paper_accounts)")
        }
        if "equity_high_water_mark_usdt" not in account_cols:
            conn.execute(
                "ALTER TABLE paper_accounts ADD COLUMN equity_high_water_mark_usdt REAL"
            )
            conn.execute(
                "UPDATE paper_accounts SET equity_high_water_mark_usdt=realized_balance_usdt WHERE equity_high_water_mark_usdt IS NULL"
            )
        if "circuit_breaker_state" not in account_cols:
            conn.execute(
                "ALTER TABLE paper_accounts ADD COLUMN circuit_breaker_state TEXT DEFAULT 'ACTIVE'"
            )
        if "circuit_breaker_updated_at_ms" not in account_cols:
            conn.execute(
                "ALTER TABLE paper_accounts ADD COLUMN circuit_breaker_updated_at_ms INTEGER"
            )
        # Khôi phục allocation từng bị void nhầm bởi lỗi DATA_GAP terminal.
        # Lần void cũ không đổi balance (PnL=0), nên mở lại là idempotent.
        conn.execute(
            """
            UPDATE paper_portfolio_positions
            SET allocation_status='OPEN', tracker_exit_status=NULL,
                closed_at_ms=NULL, exit_price=NULL, gross_r=NULL,
                cost_r=NULL, net_r=NULL, gross_pnl_usdt=NULL,
                cost_usdt=NULL, net_pnl_usdt=NULL,
                balance_after_usdt=NULL, updated_at_ms=?
            WHERE allocation_status='VOID_UNTRUSTED_OUTCOME'
              AND tracker_exit_status='DATA_GAP'
              AND paper_trade_id IN (
                  SELECT paper_trade_id FROM paper_trades
                  WHERE status='DATA_REPAIR_PENDING'
              )
            """,
            (now_ms,),
        )
        if portfolio.enabled:
            conn.execute(
                """
                INSERT OR IGNORE INTO paper_accounts(
                    account_id, currency, initial_balance_usdt,
                    realized_balance_usdt, started_at_ms, updated_at_ms,
                    equity_high_water_mark_usdt, circuit_breaker_state
                ) VALUES (?, 'USDT', ?, ?, ?, ?, ?, 'ACTIVE')
                """,
                (portfolio.account_id, initial, initial, now_ms, now_ms, initial),
            )
        account_ledger.ensure_schema(conn)
        if portfolio.enabled:
            account_ledger.open_existing_account(conn, portfolio.account_id, now_ms)
        # Legacy scalar peaks have no history: do not backdate them into replay.
        conn.execute("""INSERT OR IGNORE INTO paper_equity_peaks(account_id, observed_at_ms, equity_usdt)
            SELECT account_id, updated_at_ms, equity_high_water_mark_usdt FROM paper_accounts a
            WHERE equity_high_water_mark_usdt > initial_balance_usdt
              AND NOT EXISTS (SELECT 1 FROM paper_equity_peaks p WHERE p.account_id=a.account_id)""")
        conn.execute("PRAGMA optimize")


def get_account(portfolio: Any, conn: Any) -> Optional[Any]:
    return conn.execute(
        "SELECT * FROM paper_accounts WHERE account_id=?", (portfolio.account_id,)
    ).fetchone()


def configure_initial_capital(portfolio: Any, capital: float) -> float:
    """Change only a pristine account; a restart must never erase its ledger."""
    if isinstance(capital, bool):
        raise ValueError("Capital must be a finite positive number")
    capital = float(capital)
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError("Capital must be a finite positive number")
    with portfolio.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = get_account(portfolio, conn)
        if account is None:
            raise ValueError("Paper account is disabled or missing")
        if capital == float(account["initial_balance_usdt"]):
            return capital
        has_history = conn.execute("SELECT 1 FROM paper_trades LIMIT 1").fetchone()
        for table in ("paper_portfolio_positions", "paper_portfolio_events"):
            has_history = has_history or conn.execute(
                f"SELECT 1 FROM {table} WHERE account_id=? LIMIT 1", (portfolio.account_id,)
            ).fetchone()
        if has_history or account["realized_balance_usdt"] != account["initial_balance_usdt"]:
            raise ValueError("Account has trading history; use a separate database for a new experiment")
        conn.execute("DELETE FROM paper_equity_peaks WHERE account_id=?", (portfolio.account_id,))
        conn.execute("DELETE FROM paper_equity_peak_evidence WHERE account_id=?", (portfolio.account_id,))
        conn.execute("DELETE FROM paper_equity_step_marks WHERE account_id=?", (portfolio.account_id,))
        conn.execute(
            "UPDATE paper_accounts SET initial_balance_usdt=?, realized_balance_usdt=?, equity_high_water_mark_usdt=?, circuit_breaker_state='ACTIVE', circuit_breaker_updated_at_ms=NULL, updated_at_ms=? WHERE account_id=?",
            (capital, capital, capital, _now_ms(), portfolio.account_id),
        )
    return capital
