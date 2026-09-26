"""Sổ tài sản USDT giả định cho các lệnh của :mod:`paper_trade_tracker`.

Module này không đặt lệnh và không đọc nến để tự kết luận TP/SL. Nó chỉ:

* cấp position size khi PaperTradeTracker xác nhận ``fill_time_ms``;
* giới hạn cả risk-at-stop và margin theo phần trăm balance;
* giới hạn risk-at-stop cộng dồn toàn danh mục và theo riêng LONG/SHORT;
* dùng max leverage snapshot của coin nhưng vẫn áp hard cap cấu hình;
* quy đổi net-R đã gồm fee/slippage/funding thành PnL USDT;
* cập nhật balance/equity idempotent qua SQLite.

Leverage đã nằm trong ``notional = margin * leverage``. PnL tuyệt đối được
tính từ quantity/notional (tương đương ``actual_risk * net_r``), tuyệt đối
không nhân leverage thêm lần nữa.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

from config import PAPER_PORTFOLIO
from learning.data_quality import timeframe_to_milliseconds
from learning.execution_simulator import simulate_order_size
from learning.risk_engine import RiskEngine
from learning.store import LearningStore
from market_correlation import compute_correlation, exposure_correlation


TRACKER_OPEN_STATUSES = frozenset({"OPEN", "PARTIAL_OPEN"})
TRACKER_REPAIR_STATUS = "DATA_REPAIR_PENDING"
TRUSTED_EXIT_STATUSES = frozenset(
    {
        "TP1",
        "SL",
        "SL_CONSERVATIVE",
        "SL_AFTER_PARTIAL",
        "BREAKEVEN",
        "BREAKEVEN_AFTER_PARTIAL",
        "TIME_STOP",
        "TIME_STOP_AFTER_PARTIAL",
        "OPEN_EXPIRED",
        "OPEN_EXPIRED_PARTIAL",
    }
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _round(value: Optional[float], digits: int = 6) -> Optional[float]:
    return round(float(value), digits) if value is not None else None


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
        schema = """
        CREATE TABLE IF NOT EXISTS paper_accounts (
            account_id TEXT PRIMARY KEY,
            currency TEXT NOT NULL DEFAULT 'USDT',
            initial_balance_usdt REAL NOT NULL,
            realized_balance_usdt REAL NOT NULL,
            started_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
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
        initial = float(getattr(self.config, "initial_balance_usdt", 100.0))
        with self.store._connect() as conn:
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
            if self.enabled:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO paper_accounts(
                        account_id, currency, initial_balance_usdt,
                        realized_balance_usdt, started_at_ms, updated_at_ms,
                        equity_high_water_mark_usdt, circuit_breaker_state
                    ) VALUES (?, 'USDT', ?, ?, ?, ?, ?, 'ACTIVE')
                    """,
                    (self.account_id, initial, initial, now_ms, now_ms, initial),
                )
            conn.execute("PRAGMA optimize")

    def _account(self, conn: Any) -> Optional[Any]:
        return conn.execute(
            "SELECT * FROM paper_accounts WHERE account_id=?", (self.account_id,)
        ).fetchone()

    def configure_initial_capital(self, capital: float) -> float:
        """Change only a pristine account; a restart must never erase its ledger."""
        if isinstance(capital, bool):
            raise ValueError("Capital must be a finite positive number")
        capital = float(capital)
        if not math.isfinite(capital) or capital <= 0:
            raise ValueError("Capital must be a finite positive number")
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            account = self._account(conn)
            if account is None:
                raise ValueError("Paper account is disabled or missing")
            if capital == float(account["initial_balance_usdt"]):
                return capital
            has_history = conn.execute("SELECT 1 FROM paper_trades LIMIT 1").fetchone()
            for table in ("paper_portfolio_positions", "paper_portfolio_events"):
                has_history = has_history or conn.execute(
                    f"SELECT 1 FROM {table} WHERE account_id=? LIMIT 1", (self.account_id,)
                ).fetchone()
            if has_history or account["realized_balance_usdt"] != account["initial_balance_usdt"]:
                raise ValueError("Account has trading history; use a separate database for a new experiment")
            conn.execute(
                "UPDATE paper_accounts SET initial_balance_usdt=?, realized_balance_usdt=?, updated_at_ms=? WHERE account_id=?",
                (capital, capital, _now_ms(), self.account_id),
            )
        return capital

    def _position(self, conn: Any, trade_id: str) -> Optional[Any]:
        return conn.execute(
            """
            SELECT * FROM paper_portfolio_positions
            WHERE account_id=? AND paper_trade_id=?
            """,
            (self.account_id, trade_id),
        ).fetchone()

    def _reserved_margin(self, conn: Any) -> float:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(margin_usdt), 0.0) AS total
            FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='OPEN'
            """,
            (self.account_id,),
        ).fetchone()
        return float(row["total"] or 0.0)

    def _open_risk(self, conn: Any, side: Optional[str] = None) -> float:
        """Tổng loss-at-stop đã cấp cho các vị thế đang mở."""
        side_clause = " AND side=?" if side else ""
        params = (self.account_id, str(side).upper()) if side else (self.account_id,)
        row = conn.execute(
            f"""
            SELECT COALESCE(SUM(actual_risk_usdt), 0.0) AS total
            FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='OPEN'{side_clause}
            """,
            params,
        ).fetchone()
        return float(row["total"] or 0.0)

    def _position_mark_at(
        self, conn: Any, row: Any, as_of_ms: int, *, prefer_live: bool
    ) -> tuple[float, str, bool]:
        """Giá mark causal tại thời điểm cấp vốn; live chỉ dùng cho snapshot hiện tại."""
        entry = float(row["entry_price"])
        if prefer_live:
            live = _number(row["tracker_live_mark_price"])
            live_ms = _number(row["tracker_live_mark_time_ms"])
            if live is not None and (live_ms is None or live_ms <= as_of_ms):
                return float(live), str(row["tracker_live_mark_source"] or "live"), False

        timeframe = str(row["timeframe"])
        cutoff_ms = int(as_of_ms) - timeframe_to_milliseconds(timeframe)
        canonical = self._canonical_symbol(row["symbol"])
        candidates = list(
            dict.fromkeys(
                (
                    str(row["symbol"]).strip().upper(),
                    canonical,
                    f"{canonical}:USDT",
                )
            )
        )
        for symbol in candidates:
            mark = conn.execute(
                """
                SELECT close FROM bars
                WHERE exchange=? AND symbol=? AND timeframe=?
                  AND event_time_ms<=?
                ORDER BY event_time_ms DESC LIMIT 1
                """,
                (row["exchange"], symbol, timeframe, cutoff_ms),
            ).fetchone()
            if mark is not None:
                return float(mark["close"]), "closed_candle_asof", False

        last_closed = _number(row["tracker_last_mark_price"])
        last_evaluated = _number(row["tracker_last_evaluated_ms"])
        if (
            last_closed is not None
            and last_evaluated is not None
            and last_evaluated <= as_of_ms
        ):
            return float(last_closed), "tracker_closed_mark", False
        return entry, "entry_fallback_missing_mark", True

    def _equity_state(
        self, conn: Any, as_of_ms: int, *, prefer_live: bool = False
    ) -> Dict[str, Any]:
        """Tái dựng balance/equity point-in-time cho sizing không nhìn tương lai."""
        account = self._account(conn)
        initial = float(account["initial_balance_usdt"])
        realized_row = conn.execute(
            """
            SELECT COALESCE(SUM(net_pnl_usdt), 0.0) AS pnl
            FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='CLOSED'
              AND closed_at_ms IS NOT NULL AND closed_at_ms<=?
            """,
            (self.account_id, int(as_of_ms)),
        ).fetchone()
        realized_balance = initial + float(realized_row["pnl"] or 0.0)
        rows = conn.execute(
            """
            SELECT p.*, t.exchange, t.timeframe,
                   t.status AS tracker_status, t.partial_time_ms,
                   t.partial_tp_r, t.partial_tp_fraction,
                   t.live_mark_price AS tracker_live_mark_price,
                   t.live_mark_time_ms AS tracker_live_mark_time_ms,
                   t.live_mark_source AS tracker_live_mark_source,
                   t.last_mark_price AS tracker_last_mark_price,
                   t.last_evaluated_ms AS tracker_last_evaluated_ms,
                   t.cost_r AS tracker_cost_r
            FROM paper_portfolio_positions AS p
            JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
            WHERE p.account_id=? AND p.opened_at_ms IS NOT NULL
              AND p.opened_at_ms<=?
              AND (p.closed_at_ms IS NULL OR p.closed_at_ms>?)
              AND p.allocation_status IN ('OPEN', 'CLOSED')
            ORDER BY p.opened_at_ms, p.paper_trade_id
            """,
            (self.account_id, int(as_of_ms), int(as_of_ms)),
        ).fetchall()
        unrealized = 0.0
        missing_marks = 0
        marks: List[Dict[str, Any]] = []
        for row in rows:
            mark, source, missing = self._position_mark_at(
                conn, row, int(as_of_ms), prefer_live=prefer_live
            )
            missing_marks += int(missing)
            entry = float(row["entry_price"])
            stop = float(row["stop_loss"])
            unit_risk = abs(entry - stop)
            direction = 1.0 if str(row["side"]).upper() == "LONG" else -1.0
            current_r = direction * (mark - entry) / unit_risk if unit_risk else 0.0
            partial_before_asof = (
                row["partial_time_ms"] is not None
                and int(row["partial_time_ms"]) <= int(as_of_ms)
            )
            if partial_before_asof:
                fraction = max(0.0, min(1.0, float(row["partial_tp_fraction"] or 0.0)))
                gross_r = float(row["partial_tp_r"] or 0.0) * fraction + current_r * (1.0 - fraction)
            else:
                gross_r = current_r
            cost_r = 0.0
            evaluated_ms = _number(row["tracker_last_evaluated_ms"])
            if prefer_live or (evaluated_ms is not None and evaluated_ms <= as_of_ms):
                cost_r = _number(row["tracker_cost_r"], 0.0) or 0.0
            pnl = float(row["actual_risk_usdt"] or 0.0) * (gross_r - cost_r)
            unrealized += pnl
            marks.append(
                {
                    "paper_trade_id": str(row["paper_trade_id"]),
                    "mark_price": mark,
                    "mark_source": source,
                    "unrealized_pnl_usdt": pnl,
                }
            )
        equity = realized_balance + unrealized
        risk_equity = max(0.0, min(realized_balance, equity))
        account = self._account(conn)
        prev_hwm = (
            float(account["equity_high_water_mark_usdt"])
            if account and "equity_high_water_mark_usdt" in account.keys() and account["equity_high_water_mark_usdt"] is not None
            else float(account["initial_balance_usdt"] if account else realized_balance)
        )
        current_hwm = max(prev_hwm, equity)
        if account and current_hwm > prev_hwm:
            conn.execute(
                "UPDATE paper_accounts SET equity_high_water_mark_usdt=?, updated_at_ms=? WHERE account_id=?",
                (current_hwm, int(as_of_ms), self.account_id),
            )
        return {
            "as_of_ms": int(as_of_ms),
            "realized_balance_usdt": realized_balance,
            "unrealized_pnl_usdt": unrealized,
            "equity_usdt": equity,
            "risk_equity_usdt": risk_equity,
            "equity_high_water_mark_usdt": current_hwm,
            "reserved_margin_usdt": sum(float(row["margin_usdt"] or 0.0) for row in rows),
            "open_risk_usdt": sum(float(row["actual_risk_usdt"] or 0.0) for row in rows),
            "missing_marks": missing_marks,
            "marks": marks,
        }

    def _circuit_breaker_gate(
        self, conn: Any, event_time_ms: int, equity_state: Dict[str, Any]
    ) -> Dict[str, Any]:
        enabled = bool(getattr(self.config, "circuit_breakers_enabled", True))
        daily_limit = float(getattr(self.config, "max_daily_realized_loss_pct", 3.0))
        drawdown_limit = float(getattr(self.config, "max_equity_drawdown_pct", 10.0))
        streak_limit = max(1, int(getattr(self.config, "max_consecutive_losses", 4)))
        cooldown_hours = float(getattr(self.config, "circuit_breaker_cooldown_hours", 4.0))
        cooldown_ms = int(cooldown_hours * 3600_000)
        base = {
            "enabled": enabled,
            "as_of_ms": int(event_time_ms),
            "max_daily_realized_loss_pct": daily_limit,
            "max_equity_drawdown_pct": drawdown_limit,
            "max_consecutive_losses": streak_limit,
            "cooldown_hours": cooldown_hours,
        }
        if not enabled:
            return {
                **base,
                "allowed": True,
                "status": "DISABLED",
                "state": "DISABLED",
                "reasons": [],
                "budget_multiplier": 1.0,
            }

        # Daily loss calculation: UTC 00:00:00 midnight start
        day_start_ms = int(event_time_ms) // 86_400_000 * 86_400_000
        daily = conn.execute(
            """
            SELECT COALESCE(SUM(net_pnl_usdt), 0.0) AS pnl
            FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='CLOSED'
              AND closed_at_ms>=? AND closed_at_ms<=?
            """,
            (self.account_id, day_start_ms, int(event_time_ms)),
        ).fetchone()
        daily_pnl = float(daily["pnl"] or 0.0)
        realized = float(equity_state["realized_balance_usdt"])
        day_start_balance = max(1e-12, realized - daily_pnl)
        daily_loss_pct = max(0.0, -daily_pnl / day_start_balance * 100.0)

        # Drawdown calculation against BOTH balance peak and historical equity HWM
        account = self._account(conn)
        peak_row = conn.execute(
            """
            SELECT MAX(balance_after_usdt) AS peak
            FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='CLOSED'
              AND closed_at_ms IS NOT NULL AND closed_at_ms<=?
            """,
            (self.account_id, int(event_time_ms)),
        ).fetchone()
        
        hwm = float(equity_state.get("equity_high_water_mark_usdt") or (account["initial_balance_usdt"] if account else 100.0))
        peak = max(
            float(account["initial_balance_usdt"] if account else 100.0),
            float(peak_row["peak"] or (account["initial_balance_usdt"] if account else 100.0)),
            hwm,
        )
        equity = float(equity_state["equity_usdt"])
        drawdown_pct = max(0.0, (peak - equity) / peak * 100.0) if peak > 0 else 100.0

        # Consecutive loss calculation
        losses = conn.execute(
            """
            SELECT net_pnl_usdt, closed_at_ms FROM paper_portfolio_positions
            WHERE account_id=? AND allocation_status='CLOSED'
              AND closed_at_ms IS NOT NULL AND closed_at_ms<=?
            ORDER BY closed_at_ms DESC, paper_trade_id DESC
            """,
            (self.account_id, int(event_time_ms)),
        ).fetchall()
        consecutive_losses = 0
        last_loss_time_ms = 0
        for row in losses:
            if float(row["net_pnl_usdt"] or 0.0) < 0:
                consecutive_losses += 1
                if not last_loss_time_ms and row["closed_at_ms"]:
                    last_loss_time_ms = int(row["closed_at_ms"])
            else:
                break

        # Check hard violations
        hard_reasons = []
        if daily_loss_pct >= daily_limit:
            hard_reasons.append("DAILY_LOSS_LIMIT")
        if drawdown_pct >= drawdown_limit:
            hard_reasons.append("DRAWDOWN_LIMIT")
        if float(equity_state["risk_equity_usdt"]) <= 0:
            hard_reasons.append("NO_RISK_EQUITY")

        current_db_state = (
            str(account["circuit_breaker_state"])
            if account and "circuit_breaker_state" in account.keys() and account["circuit_breaker_state"] is not None
            else "ACTIVE"
        )
        new_state = "ACTIVE"
        reasons = list(hard_reasons)
        budget_multiplier = 1.0

        if hard_reasons:
            new_state = "BLOCKED"
            allowed = False
            budget_multiplier = 0.0
        elif consecutive_losses >= streak_limit:
            # Check cooldown
            elapsed = int(event_time_ms) - last_loss_time_ms if last_loss_time_ms else 0
            if elapsed >= cooldown_ms:
                # Cooldown passed and no hard blockers -> LIMITED_RETRY state
                new_state = "LIMITED_RETRY"
                allowed = True
                budget_multiplier = 0.5  # Probe with half risk budget
            else:
                new_state = "COOLDOWN" if elapsed > 0 else "BLOCKED"
                allowed = False
                budget_multiplier = 0.0
                reasons.append("CONSECUTIVE_LOSS_LIMIT")
        else:
            new_state = "ACTIVE"
            allowed = True
            budget_multiplier = 1.0

        # Record audit trail if state transitioned
        if account and new_state != current_db_state:
            conn.execute(
                """
                INSERT INTO paper_circuit_breaker_audit (
                    account_id, event_time_ms, old_state, new_state, reasons_json,
                    equity_usdt, drawdown_pct, consecutive_losses, details_json, created_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.account_id,
                    int(event_time_ms),
                    current_db_state,
                    new_state,
                    json.dumps(reasons),
                    equity,
                    drawdown_pct,
                    consecutive_losses,
                    json.dumps({"daily_loss_pct": daily_loss_pct, "peak": peak}),
                    _now_ms(),
                ),
            )
            conn.execute(
                "UPDATE paper_accounts SET circuit_breaker_state=?, circuit_breaker_updated_at_ms=? WHERE account_id=?",
                (new_state, int(event_time_ms), self.account_id),
            )

        status = "PASSED" if allowed and not reasons else ("LIMITED_RETRY" if new_state == "LIMITED_RETRY" else "BLOCKED_" + "+".join(reasons))
        return {
            **base,
            "allowed": allowed,
            "status": status,
            "state": new_state,
            "reasons": reasons,
            "budget_multiplier": budget_multiplier,
            "daily_realized_pnl_usdt": _round(daily_pnl),
            "daily_realized_loss_pct": _round(daily_loss_pct, 4),
            "peak_balance_usdt": _round(peak),
            "equity_high_water_mark_usdt": _round(hwm),
            "equity_usdt": _round(equity),
            "drawdown_pct": _round(drawdown_pct, 4),
            "consecutive_losses": consecutive_losses,
            "risk_equity_usdt": _round(equity_state["risk_equity_usdt"]),
            "missing_marks": int(equity_state["missing_marks"]),
        }

    def _portfolio_risk_gate(
        self,
        conn: Any,
        *,
        side: str,
        balance: float,
        requested_risk_usdt: float,
    ) -> Dict[str, Any]:
        """Cấp ngân sách còn lại theo trần tổng và trần cùng hướng."""
        max_total_pct = float(
            getattr(self.config, "max_total_open_risk_pct", 4.0)
        )
        max_side_pct = float(
            getattr(self.config, "max_same_side_open_risk_pct", 3.0)
        )
        total_open = self._open_risk(conn)
        side_open = self._open_risk(conn, side)
        total_limit = max(0.0, balance * max_total_pct / 100.0)
        side_limit = max(0.0, balance * max_side_pct / 100.0)
        remaining_total = max(0.0, total_limit - total_open)
        remaining_side = max(0.0, side_limit - side_open)
        approved = min(
            max(0.0, requested_risk_usdt), remaining_total, remaining_side
        )
        epsilon = max(1e-9, balance * 1e-9)
        if approved <= epsilon:
            status = "BLOCKED_PORTFOLIO_RISK"
            allowed = False
            approved = 0.0
        elif approved + epsilon < requested_risk_usdt:
            status = "SCALED_PORTFOLIO_RISK"
            allowed = True
        else:
            status = "PASSED_PORTFOLIO_RISK"
            allowed = True
        return {
            "allowed": allowed,
            "status": status,
            "side": str(side).upper(),
            "balance_usdt": _round(balance),
            "requested_risk_usdt": _round(requested_risk_usdt),
            "approved_risk_usdt": _round(approved),
            "open_total_risk_usdt": _round(total_open),
            "open_same_side_risk_usdt": _round(side_open),
            "max_total_open_risk_pct": max_total_pct,
            "max_same_side_open_risk_pct": max_side_pct,
            "total_limit_usdt": _round(total_limit),
            "same_side_limit_usdt": _round(side_limit),
            "remaining_total_usdt": _round(remaining_total),
            "remaining_same_side_usdt": _round(remaining_side),
        }

    @staticmethod
    def _canonical_symbol(symbol: Any) -> str:
        return str(symbol or "").strip().upper().split(":", 1)[0]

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
        canonical = self._canonical_symbol(symbol)
        # ``bars.event_time_ms`` là thời điểm MỞ nến. Correlation chỉ được nhìn
        # thấy một hàng nếu cây đó đã đóng tại thời điểm cấp vốn. Nếu chỉ lọc
        # ``event_time_ms <= as_of_ms`` thì cây 1h vừa mở đúng lúc fill vẫn lọt
        # vào gate, tạo look-ahead âm thầm.
        closed_open_cutoff_ms = int(as_of_ms) - timeframe_to_milliseconds(timeframe)
        candidates = list(
            dict.fromkeys(
                (
                    str(symbol).strip().upper(),
                    canonical,
                    f"{canonical}:USDT",
                )
            )
        )
        best: Dict[int, float] = {}
        for candidate in candidates:
            rows = conn.execute(
                """
                SELECT event_time_ms, close
                FROM bars
                WHERE exchange=? AND symbol=? AND timeframe=?
                  AND event_time_ms<=?
                ORDER BY event_time_ms DESC LIMIT ?
                """,
                (
                    str(exchange),
                    candidate,
                    str(timeframe),
                    closed_open_cutoff_ms,
                    max(2, int(lookback)) + 1,
                ),
            ).fetchall()
            if len(rows) > len(best):
                best = {int(row["event_time_ms"]): float(row["close"]) for row in rows}
        if not best:
            return pd.Series(dtype=float)
        return pd.Series(best, dtype=float).sort_index()

    def _correlation_gate(
        self, conn: Any, trade: Any, event_time_ms: int
    ) -> Dict[str, Any]:
        """Giới hạn cụm exposure tương quan tại đúng thời điểm fill.

        Cụm được xây như graph: mỗi cạnh nối hai vị thế có correlation PnL
        vượt ngưỡng. Vì có điều chỉnh theo LONG/SHORT, một SHORT tương quan
        dương với một LONG được xem là hedge thay vì cộng dồn rủi ro.
        """
        enabled = bool(getattr(self.config, "correlation_limit_enabled", True))
        limit = max(1, int(getattr(self.config, "max_correlated_positions", 3)))
        threshold = float(getattr(self.config, "correlation_threshold", 0.75))
        timeframe = str(getattr(self.config, "correlation_timeframe", "1h"))
        lookback = max(10, int(getattr(self.config, "correlation_lookback_bars", 72)))
        min_observations = max(
            5, int(getattr(self.config, "correlation_min_observations", 24))
        )
        fail_closed = bool(
            getattr(self.config, "correlation_fail_closed", True)
        )
        base = {
            "enabled": enabled,
            "max_positions": limit,
            "threshold": threshold,
            "timeframe": timeframe,
            "lookback_bars": lookback,
            "min_observations": min_observations,
            "fail_closed": fail_closed,
            "as_of_ms": int(event_time_ms),
        }
        if not enabled:
            return {
                **base,
                "allowed": True,
                "risk_gate_status": "DISABLED",
                "cluster_size": 1,
                "cluster_members": [str(trade["symbol"])],
                "pairwise": [],
                "insufficient_symbols": [],
            }

        open_rows = conn.execute(
            """
            SELECT p.paper_trade_id, p.symbol, p.side, t.exchange
            FROM paper_portfolio_positions AS p
            JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
            WHERE p.account_id=? AND p.allocation_status='OPEN'
            ORDER BY p.opened_at_ms, p.paper_trade_id
            """,
            (self.account_id,),
        ).fetchall()
        candidate_id = str(trade["paper_trade_id"])
        nodes = [
            {
                "id": candidate_id,
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "exchange": str(trade["exchange"]),
            },
            *[
                {
                    "id": str(row["paper_trade_id"]),
                    "symbol": str(row["symbol"]),
                    "side": str(row["side"]),
                    "exchange": str(row["exchange"]),
                }
                for row in open_rows
            ],
        ]
        if len(nodes) == 1:
            return {
                **base,
                "allowed": True,
                "risk_gate_status": "PASSED_EMPTY",
                "cluster_size": 1,
                "cluster_members": [str(trade["symbol"])],
                "pairwise": [],
                "insufficient_symbols": [],
            }

        series = {
            node["id"]: self._close_series(
                conn,
                exchange=node["exchange"],
                symbol=node["symbol"],
                timeframe=timeframe,
                as_of_ms=int(event_time_ms),
                lookback=lookback,
            )
            for node in nodes
        }
        adjacency = {node["id"]: set() for node in nodes}
        pairwise: List[Dict[str, Any]] = []
        insufficient = set()
        for left_index, left in enumerate(nodes):
            for right in nodes[left_index + 1 :]:
                corr = compute_correlation(
                    series[left["id"]],
                    series[right["id"]],
                    lookback,
                    min_observations=min_observations,
                )
                if not math.isfinite(corr):
                    insufficient.update((left["symbol"], right["symbol"]))
                    # Không có đủ return thì không được âm thầm mở vô hạn.
                    # Fallback bảo thủ gom các vị thế cùng hướng vào một cụm;
                    # opposite-side vẫn được coi là hedge cho tới khi có data.
                    if fail_closed and left["side"] == right["side"]:
                        adjacency[left["id"]].add(right["id"])
                        adjacency[right["id"]].add(left["id"])
                    continue
                effective = exposure_correlation(corr, left["side"], right["side"])
                if left["id"] == candidate_id or right["id"] == candidate_id:
                    peer = right if left["id"] == candidate_id else left
                    pairwise.append(
                        {
                            "symbol": peer["symbol"],
                            "side": peer["side"],
                            "price_correlation": round(corr, 6),
                            "exposure_correlation": round(effective, 6),
                        }
                    )
                if effective >= threshold:
                    adjacency[left["id"]].add(right["id"])
                    adjacency[right["id"]].add(left["id"])

        component = set()
        pending = [candidate_id]
        while pending:
            node_id = pending.pop()
            if node_id in component:
                continue
            component.add(node_id)
            pending.extend(adjacency[node_id] - component)
        by_id = {node["id"]: node for node in nodes}
        members = [
            f"{by_id[node_id]['symbol']} {by_id[node_id]['side']}"
            for node_id in component
        ]
        allowed = len(component) <= limit
        if not allowed:
            status = "BLOCKED_CORRELATION"
        elif insufficient and fail_closed:
            status = "FALLBACK_SAME_SIDE"
        elif insufficient:
            status = "INSUFFICIENT_DATA_ALLOWED"
        else:
            status = "PASSED_CORRELATION"
        return {
            **base,
            "allowed": allowed,
            "risk_gate_status": status,
            "cluster_size": len(component),
            "cluster_members": sorted(members),
            "pairwise": sorted(
                pairwise,
                key=lambda item: item["exposure_correlation"],
                reverse=True,
            ),
            "insufficient_symbols": sorted(insufficient),
        }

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
        conn.execute(
            """
            INSERT OR IGNORE INTO paper_portfolio_events(
                account_id, paper_trade_id, event_type, event_time_ms,
                amount_usdt, balance_after_usdt, metadata_json, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.account_id,
                trade_id,
                event_type,
                int(event_time_ms),
                _number(amount_usdt),
                _number(balance_after_usdt),
                json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
                _now_ms(),
            ),
        )

    def _resolve_max_leverage(self, trade: Any) -> tuple[float, str]:
        resolver = getattr(self.config, "max_leverage_for", None)
        snapshot = trade["max_leverage_at_signal"]
        if callable(resolver):
            return resolver(str(trade["symbol"]), snapshot)
        try:
            raw = float(snapshot)
            source = "exchange_metadata"
        except (TypeError, ValueError):
            raw = float(getattr(self.config, "fallback_max_leverage", 20.0))
            source = "safe_fallback"
        hard_cap = float(getattr(self.config, "hard_max_leverage", 125.0))
        return max(1.0, min(raw, hard_cap)), source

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
        now_ms = _now_ms()
        trade_id = str(trade["paper_trade_id"])
        gate = dict(gate or {})
        portfolio_gate = dict(portfolio_gate or {})
        execution = dict(execution or {})
        circuit_breaker = dict(circuit_breaker or {})
        conn.execute(
            """
            INSERT OR IGNORE INTO paper_portfolio_positions(
                account_id, paper_trade_id, symbol, side, allocation_status,
                tracker_exit_status, risk_gate_status,
                correlation_cluster_size, correlation_cluster_json,
                portfolio_risk_status, portfolio_risk_json,
                requested_notional_usdt, requested_quantity, filled_contracts,
                execution_status, execution_reason, execution_fill_fraction,
                execution_json, circuit_breaker_status, circuit_breaker_json,
                created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.account_id,
                trade_id,
                trade["symbol"],
                trade["side"],
                reason,
                trade["status"],
                gate.get("risk_gate_status"),
                gate.get("cluster_size"),
                json.dumps(gate, sort_keys=True, separators=(",", ":")),
                portfolio_gate.get("status"),
                json.dumps(
                    portfolio_gate, sort_keys=True, separators=(",", ":")
                ),
                _number(execution.get("requested_notional_usdt")),
                _number(execution.get("requested_quantity")),
                _number(execution.get("filled_quantity")),
                execution.get("status"),
                execution.get("reason"),
                _number(execution.get("fill_fraction")),
                json.dumps(execution, sort_keys=True, separators=(",", ":")),
                circuit_breaker.get("status"),
                json.dumps(circuit_breaker, sort_keys=True, separators=(",", ":")),
                now_ms,
                now_ms,
            ),
        )
        event_type = {
            "BLOCKED_CORRELATION": "POSITION_BLOCKED_CORRELATION",
            "BLOCKED_PORTFOLIO_RISK": "POSITION_BLOCKED_PORTFOLIO_RISK",
            "REJECTED_EXCHANGE_RULES": "POSITION_REJECTED_EXCHANGE_RULES",
            "BLOCKED_CIRCUIT_BREAKER": "POSITION_BLOCKED_CIRCUIT_BREAKER",
        }.get(reason)
        if event_type:
            metadata = (
                execution
                if reason == "REJECTED_EXCHANGE_RULES"
                else circuit_breaker
                if reason == "BLOCKED_CIRCUIT_BREAKER"
                else portfolio_gate
                if reason == "BLOCKED_PORTFOLIO_RISK"
                else gate
            )
            self._insert_event(
                conn,
                trade_id,
                event_type,
                int(event_time_ms or now_ms),
                metadata=metadata,
            )
            conn.execute(
                f"""
                INSERT OR IGNORE INTO paper_trade_events(
                    paper_trade_id, event_type, event_time_ms, price,
                    r_multiple, metadata_json, created_at_ms
                ) VALUES (?, '{event_type}', ?, ?, NULL, ?, ?)
                """,
                (
                    trade_id,
                    int(event_time_ms or now_ms),
                    _number(trade["actual_entry_price"]),
                    json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                    now_ms,
                ),
            )

    def _allocate(self, conn: Any, trade: Any, event_time_ms: int) -> Dict[str, Any]:
        trade_id = str(trade["paper_trade_id"])
        existing = self._position(conn, trade_id)
        if existing is not None:
            return {"status": "exists", "paper_trade_id": trade_id}

        equity_state = self._equity_state(conn, int(event_time_ms))
        balance = float(equity_state["risk_equity_usdt"])
        realized_balance = float(equity_state["realized_balance_usdt"])
        entry = _number(trade["actual_entry_price"])
        stop = _number(trade["stop_loss"])
        if entry is None or stop is None or entry <= 0 or abs(entry - stop) <= 0:
            self._mark_ignored(conn, trade, "REJECTED_INVALID_GEOMETRY")
            return {"status": "rejected_invalid_geometry", "paper_trade_id": trade_id}

        circuit_breaker = self._circuit_breaker_gate(
            conn, int(event_time_ms), equity_state
        )
        if not circuit_breaker["allowed"]:
            self._mark_ignored(
                conn,
                trade,
                "BLOCKED_CIRCUIT_BREAKER",
                circuit_breaker=circuit_breaker,
                event_time_ms=event_time_ms,
            )
            return {
                "status": "blocked_circuit_breaker",
                "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "circuit_breaker": circuit_breaker,
            }

        gate = self._correlation_gate(conn, trade, event_time_ms)
        if not gate["allowed"]:
            self._mark_ignored(
                conn,
                trade,
                "BLOCKED_CORRELATION",
                gate=gate,
                circuit_breaker=circuit_breaker,
                event_time_ms=event_time_ms,
            )
            return {
                "status": "blocked_correlation",
                "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "risk_gate": gate,
            }

        risk_fraction = float(getattr(self.config, "risk_per_trade_pct", 1.0)) / 100.0
        margin_fraction = (
            float(getattr(self.config, "max_margin_per_trade_pct", 1.0)) / 100.0
        )
        max_leverage, leverage_source = self._resolve_max_leverage(trade)
        requested_risk_budget = max(0.0, balance * risk_fraction)
        portfolio_gate = self._portfolio_risk_gate(
            conn,
            side=str(trade["side"]),
            balance=balance,
            requested_risk_usdt=requested_risk_budget,
        )
        if not portfolio_gate["allowed"]:
            self._mark_ignored(
                conn,
                trade,
                "BLOCKED_PORTFOLIO_RISK",
                gate=gate,
                portfolio_gate=portfolio_gate,
                circuit_breaker=circuit_breaker,
                event_time_ms=event_time_ms,
            )
            return {
                "status": "blocked_portfolio_risk",
                "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "risk_gate": gate,
                "portfolio_risk_gate": portfolio_gate,
            }
        risk_budget = float(portfolio_gate["approved_risk_usdt"])
        free_margin = max(0.0, balance - self._reserved_margin(conn))
        margin_budget = min(max(0.0, balance * margin_fraction), free_margin)
        stop_fraction = abs(entry - stop) / entry
        notional_by_risk = risk_budget / stop_fraction
        notional_by_margin = margin_budget * max_leverage
        requested_notional = min(notional_by_risk, notional_by_margin)

        if requested_notional <= 0 or margin_budget <= 0:
            self._mark_ignored(conn, trade, "REJECTED_NO_FREE_MARGIN")
            return {"status": "rejected_no_free_margin", "paper_trade_id": trade_id}

        try:
            exchange_rules = json.loads(trade["exchange_rules_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            exchange_rules = {}
        visible_depth = (
            trade["ask_depth_notional_at_signal"]
            if str(trade["side"]).upper() == "LONG"
            else trade["bid_depth_notional_at_signal"]
        )
        decision = simulate_order_size(
            requested_notional_usdt=requested_notional,
            reference_price=entry,
            rules=exchange_rules,
            visible_depth_notional_usdt=visible_depth,
            max_depth_participation_pct=float(
                getattr(self.config, "max_depth_participation_pct", 1.0)
            ),
        )
        execution = decision.to_dict()
        if decision.status == "REJECTED":
            self._mark_ignored(
                conn,
                trade,
                "REJECTED_EXCHANGE_RULES",
                gate=gate,
                portfolio_gate=portfolio_gate,
                execution=execution,
                circuit_breaker=circuit_breaker,
                event_time_ms=event_time_ms,
            )
            return {
                "status": "rejected_exchange_rules",
                "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "execution": execution,
            }

        notional = float(decision.approved_notional_usdt)
        margin = notional / max_leverage
        quantity = float(decision.base_quantity)
        actual_risk = quantity * abs(entry - stop)
        now_ms = _now_ms()
        conn.execute(
            """
            INSERT INTO paper_portfolio_positions(
                account_id, paper_trade_id, symbol, side, allocation_status,
                opened_at_ms, equity_at_open_usdt, risk_fraction,
                margin_fraction, risk_budget_usdt, actual_risk_usdt,
                max_leverage, leverage_source, margin_usdt, notional_usdt,
                quantity, requested_notional_usdt, requested_quantity,
                filled_contracts, execution_status, execution_reason,
                execution_fill_fraction, execution_json,
                circuit_breaker_status, circuit_breaker_json,
                entry_price, stop_loss, created_at_ms, updated_at_ms
                , risk_gate_status, correlation_cluster_size,
                correlation_cluster_json, portfolio_risk_status,
                portfolio_risk_json
            ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.account_id,
                trade_id,
                trade["symbol"],
                trade["side"],
                int(event_time_ms),
                balance,
                risk_fraction,
                margin_fraction,
                risk_budget,
                actual_risk,
                max_leverage,
                leverage_source,
                margin,
                notional,
                quantity,
                requested_notional,
                decision.requested_quantity,
                decision.filled_quantity,
                decision.status,
                decision.reason,
                decision.fill_fraction,
                json.dumps(execution, sort_keys=True, separators=(",", ":")),
                circuit_breaker["status"],
                json.dumps(circuit_breaker, sort_keys=True, separators=(",", ":")),
                entry,
                stop,
                now_ms,
                now_ms,
                gate["risk_gate_status"],
                gate["cluster_size"],
                json.dumps(gate, sort_keys=True, separators=(",", ":")),
                portfolio_gate["status"],
                json.dumps(
                    portfolio_gate, sort_keys=True, separators=(",", ":")
                ),
            ),
        )
        self._insert_event(
            conn,
            trade_id,
            "POSITION_OPENED",
            int(event_time_ms),
            balance_after_usdt=realized_balance,
            metadata={
                "risk_budget_usdt": risk_budget,
                "requested_risk_budget_usdt": requested_risk_budget,
                "actual_risk_usdt": actual_risk,
                "margin_usdt": margin,
                "notional_usdt": notional,
                "max_leverage": max_leverage,
                "leverage_source": leverage_source,
                "risk_gate": gate,
                "portfolio_risk_gate": portfolio_gate,
                "execution": execution,
                "risk_equity_usdt": balance,
                "realized_balance_usdt": realized_balance,
                "circuit_breaker": circuit_breaker,
            },
        )
        return {
            "status": "opened",
            "paper_trade_id": trade_id,
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "risk_budget_usdt": _round(risk_budget),
            "requested_risk_budget_usdt": _round(requested_risk_budget),
            "actual_risk_usdt": _round(actual_risk),
            "margin_usdt": _round(margin),
            "notional_usdt": _round(notional),
            "quantity": _round(quantity, 10),
            "execution": execution,
            "risk_equity_usdt": _round(balance),
            "circuit_breaker": circuit_breaker,
            "max_leverage": _round(max_leverage, 2),
            "leverage_source": leverage_source,
            "risk_gate": gate,
            "portfolio_risk_gate": portfolio_gate,
        }

    def _settle(self, conn: Any, trade: Any, event_time_ms: int) -> Dict[str, Any]:
        trade_id = str(trade["paper_trade_id"])
        position = self._position(conn, trade_id)
        if position is None or position["allocation_status"] != "OPEN":
            return {"status": "not_open", "paper_trade_id": trade_id}

        tracker_status = str(trade["status"])
        trusted = tracker_status in TRUSTED_EXIT_STATUSES
        gross_r = _number(trade["gross_r"], 0.0) if trusted else 0.0
        cost_r = _number(trade["cost_r"], 0.0) if trusted else 0.0
        net_r = _number(trade["net_r"], 0.0) if trusted else 0.0
        actual_risk = float(position["actual_risk_usdt"] or 0.0)
        gross_pnl = actual_risk * float(gross_r or 0.0)
        cost_usdt = actual_risk * float(cost_r or 0.0)
        net_pnl = actual_risk * float(net_r or 0.0)

        account = self._account(conn)
        balance_before = float(account["realized_balance_usdt"])
        balance_after = max(0.0, balance_before + net_pnl)
        now_ms = _now_ms()
        allocation_status = "CLOSED" if trusted else "VOID_UNTRUSTED_OUTCOME"
        conn.execute(
            """
            UPDATE paper_portfolio_positions SET
                allocation_status=?, tracker_exit_status=?, closed_at_ms=?,
                exit_price=?, gross_r=?, cost_r=?, net_r=?, gross_pnl_usdt=?,
                cost_usdt=?, net_pnl_usdt=?, balance_after_usdt=?, updated_at_ms=?
            WHERE account_id=? AND paper_trade_id=?
            """,
            (
                allocation_status,
                tracker_status,
                int(event_time_ms),
                _number(trade["exit_price"]),
                gross_r,
                cost_r,
                net_r,
                gross_pnl,
                cost_usdt,
                net_pnl,
                balance_after,
                now_ms,
                self.account_id,
                trade_id,
            ),
        )
        conn.execute(
            """
            UPDATE paper_accounts SET realized_balance_usdt=?, updated_at_ms=?
            WHERE account_id=?
            """,
            (balance_after, now_ms, self.account_id),
        )
        self._insert_event(
            conn,
            trade_id,
            "POSITION_SETTLED" if trusted else "POSITION_VOIDED",
            int(event_time_ms),
            amount_usdt=net_pnl,
            balance_after_usdt=balance_after,
            metadata={
                "tracker_exit_status": tracker_status,
                "gross_r": gross_r,
                "cost_r": cost_r,
                "net_r": net_r,
            },
        )
        return {
            "status": "closed" if trusted else "voided",
            "paper_trade_id": trade_id,
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "tracker_exit_status": tracker_status,
            "net_r": _round(net_r),
            "net_pnl_usdt": _round(net_pnl),
            "balance_after_usdt": _round(balance_after),
        }

    def sync(self) -> Dict[str, Any]:
        """Đồng bộ fill/close theo event time, gọi lặp không nhân đôi PnL."""
        if not self.enabled:
            return {"enabled": False, "opened": 0, "closed": 0, "voided": 0}

        allocations: List[Dict[str, Any]] = []
        settlements: List[Dict[str, Any]] = []
        ignored = 0
        with self.store._connect() as conn:
            account = self._account(conn)
            if account is None:
                return {"enabled": False, "error": "paper_account_missing"}
            rows = conn.execute(
                """
                SELECT t.*, p.allocation_status AS portfolio_status
                FROM paper_trades AS t
                LEFT JOIN paper_portfolio_positions AS p
                  ON p.account_id=? AND p.paper_trade_id=t.paper_trade_id
                WHERE t.fill_time_ms IS NOT NULL
                  AND (p.paper_trade_id IS NULL OR p.allocation_status='OPEN')
                ORDER BY t.fill_time_ms, t.paper_trade_id
                """,
                (self.account_id,),
            ).fetchall()

            event_queue: List[tuple[int, int, float, str, Any]] = []
            include_history = bool(
                getattr(self.config, "include_existing_closed_trades", False)
            )
            account_started = int(account["started_at_ms"])
            for trade in rows:
                trade_id = str(trade["paper_trade_id"])
                portfolio_status = trade["portfolio_status"]
                tracker_open = (
                    str(trade["status"]) in TRACKER_OPEN_STATUSES
                    or str(trade["status"]) == TRACKER_REPAIR_STATUS
                )
                created_before_account = int(trade["created_at_ms"]) < account_started

                if portfolio_status is None:
                    if created_before_account and not tracker_open and not include_history:
                        self._mark_ignored(conn, trade, "IGNORED_PRE_ACCOUNT")
                        ignored += 1
                        continue
                    opened_at = max(account_started, int(trade["fill_time_ms"]))
                    # Nếu nhiều fill cùng timestamp tranh phần risk còn lại,
                    # ưu tiên setup_score đã biết tại signal-time; trade id
                    # chỉ là tie-breaker ổn định.
                    quality_order = -float(_number(trade["setup_score"], 0.0) or 0.0)
                    event_queue.append(
                        (opened_at, 1, quality_order, "OPEN", trade)
                    )

                if not tracker_open:
                    closed_at = int(
                        trade["exit_time_ms"] or trade["last_evaluated_ms"] or _now_ms()
                    )
                    event_queue.append(
                        (max(account_started, closed_at), 2, 0.0, "CLOSE", trade)
                    )

            event_queue.sort(
                key=lambda item: (item[0], item[1], item[2], item[4]["paper_trade_id"])
            )
            for event_time_ms, _priority, _quality, kind, trade in event_queue:
                if kind == "OPEN":
                    result = self._allocate(conn, trade, event_time_ms)
                    if result["status"] in {
                        "opened",
                        "blocked_correlation",
                        "blocked_portfolio_risk",
                        "blocked_circuit_breaker",
                        "rejected_exchange_rules",
                    }:
                        allocations.append(result)
                else:
                    if self._position(conn, str(trade["paper_trade_id"])) is None:
                        opened = self._allocate(conn, trade, event_time_ms)
                        if opened["status"] in {
                            "opened",
                            "blocked_correlation",
                            "blocked_portfolio_risk",
                            "blocked_circuit_breaker",
                            "rejected_exchange_rules",
                        }:
                            allocations.append(opened)
                    result = self._settle(conn, trade, event_time_ms)
                    if result["status"] in {"closed", "voided"}:
                        settlements.append(result)

        return {
            "enabled": True,
            "opened": sum(item["status"] == "opened" for item in allocations),
            "blocked_correlation": sum(
                item["status"] == "blocked_correlation" for item in allocations
            ),
            "blocked_portfolio_risk": sum(
                item["status"] == "blocked_portfolio_risk" for item in allocations
            ),
            "blocked_circuit_breaker": sum(
                item["status"] == "blocked_circuit_breaker" for item in allocations
            ),
            "rejected_exchange_rules": sum(
                item["status"] == "rejected_exchange_rules" for item in allocations
            ),
            "closed": sum(item["status"] == "closed" for item in settlements),
            "voided": sum(item["status"] == "voided" for item in settlements),
            "ignored_pre_account": ignored,
            "allocations": allocations,
            "settlements": settlements,
        }

    @staticmethod
    def _live_metrics(row: Any) -> Dict[str, Any]:
        entry = float(row["entry_price"])
        stop = float(row["stop_loss"])
        direction = 1.0 if row["side"] == "LONG" else -1.0
        mark = _number(row["tracker_live_mark_price"])
        mark_source = row["tracker_live_mark_source"]
        if mark is None:
            mark = _number(row["tracker_last_mark_price"], entry)
            mark_source = "last_closed_candle"
        unit_risk = abs(entry - stop)
        current_r = direction * (float(mark) - entry) / unit_risk if unit_risk else 0.0
        if row["tracker_status"] == "PARTIAL_OPEN":
            fraction = max(0.0, min(1.0, float(row["partial_tp_fraction"] or 0.0)))
            gross_r = float(row["partial_tp_r"] or 0.0) * fraction + current_r * (1.0 - fraction)
        else:
            gross_r = current_r
        cost_r = _number(row["tracker_cost_r"], 0.0) or 0.0
        net_r = gross_r - cost_r
        risk_usdt = float(row["actual_risk_usdt"] or 0.0)
        return {
            "mark_price": float(mark),
            "mark_source": str(mark_source or "unknown"),
            "gross_r_live": gross_r,
            "net_r_live": net_r,
            "unrealized_pnl_usdt": risk_usdt * net_r,
        }

    def snapshot(self, display_quotes=None) -> Dict[str, Any]:
        """Balance đã chốt + equity mark-to-market của các vị thế mở."""
        if not self.enabled:
            return {"enabled": False}
        with self.store._connect() as conn:
            account = self._account(conn)
            if account is None:
                return {"enabled": False, "error": "paper_account_missing"}
            open_rows = conn.execute(
                """
                SELECT p.*,
                       t.exchange AS tracker_exchange, t.symbol AS tracker_symbol,
                       t.live_mark_time_ms AS tracker_live_mark_time_ms,
                       t.status AS tracker_status,
                       t.partial_tp_r, t.partial_tp_fraction,
                       t.live_mark_price AS tracker_live_mark_price,
                       t.live_mark_source AS tracker_live_mark_source,
                       t.last_mark_price AS tracker_last_mark_price,
                       t.cost_r AS tracker_cost_r
                FROM paper_portfolio_positions AS p
                JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
                WHERE p.account_id=? AND p.allocation_status='OPEN'
                ORDER BY COALESCE(p.opened_at_ms, p.created_at_ms), p.paper_trade_id
                """,
                (self.account_id,),
            ).fetchall()
            position_stats = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN allocation_status='CLOSED' THEN 1 ELSE 0 END)
                        AS closed_positions,
                    SUM(CASE WHEN allocation_status='CLOSED' AND net_pnl_usdt>0
                        THEN 1 ELSE 0 END) AS winning_positions,
                    SUM(CASE WHEN allocation_status='CLOSED' AND net_pnl_usdt<0
                        THEN 1 ELSE 0 END) AS losing_positions,
                    SUM(CASE WHEN allocation_status='CLOSED'
                                  AND COALESCE(net_pnl_usdt, 0)=0
                        THEN 1 ELSE 0 END) AS breakeven_positions,
                    SUM(CASE WHEN allocation_status NOT IN ('OPEN', 'CLOSED')
                        THEN 1 ELSE 0 END) AS ignored_positions,
                    SUM(CASE WHEN allocation_status='BLOCKED_CORRELATION'
                        THEN 1 ELSE 0 END) AS correlation_blocked_positions,
                    SUM(CASE WHEN allocation_status='BLOCKED_PORTFOLIO_RISK'
                        THEN 1 ELSE 0 END) AS portfolio_risk_blocked_positions,
                    SUM(CASE WHEN allocation_status='BLOCKED_CIRCUIT_BREAKER'
                        THEN 1 ELSE 0 END) AS circuit_breaker_blocked_positions,
                    SUM(CASE WHEN allocation_status='REJECTED_EXCHANGE_RULES'
                        THEN 1 ELSE 0 END) AS exchange_rule_rejected_positions,
                    SUM(CASE WHEN allocation_status='OPEN'
                                  AND portfolio_risk_status='SCALED_PORTFOLIO_RISK'
                        THEN 1 ELSE 0 END) AS portfolio_risk_scaled_positions
                FROM paper_portfolio_positions
                WHERE account_id=?
                """,
                (self.account_id,),
            ).fetchone()
            ledger_peak = conn.execute(
                """
                SELECT MAX(balance_after_usdt) AS peak_balance
                FROM paper_portfolio_events
                WHERE account_id=? AND balance_after_usdt IS NOT NULL
                """,
                (self.account_id,),
            ).fetchone()["peak_balance"]
            snapshot_ms = _now_ms()
            equity_state = self._equity_state(
                conn, snapshot_ms, prefer_live=True
            )
            circuit_breaker = self._circuit_breaker_gate(
                conn, snapshot_ms, equity_state
            )

        open_positions: List[Dict[str, Any]] = []
        for row in open_rows:
            if display_quotes:
                from live_prices import contract_id
                from config import LIVE_PRICES
                quote = display_quotes.get((row['tracker_exchange'], contract_id(row['tracker_exchange'], row['tracker_symbol'])))
                if quote and (quote['event_ms'] >= int(row['tracker_live_mark_time_ms'] or 0)
                              or snapshot_ms-quote['event_ms'] <= LIVE_PRICES.stale_seconds*1000):
                    row = dict(row)
                    row['tracker_live_mark_price'] = quote['price']
                    row['tracker_live_mark_source'] = quote['source']
            metrics = self._live_metrics(row)
            open_positions.append(
                {
                    "paper_trade_id": str(row["paper_trade_id"]),
                    "symbol": str(row["symbol"]),
                    "side": str(row["side"]),
                    "entry_price": float(row["entry_price"]),
                    "stop_loss": float(row["stop_loss"]),
                    "quantity": float(row["quantity"]),
                    "requested_notional_usdt": _round(
                        _number(row["requested_notional_usdt"])
                    ),
                    "requested_quantity": _round(
                        _number(row["requested_quantity"]), 10
                    ),
                    "filled_contracts": _round(
                        _number(row["filled_contracts"]), 10
                    ),
                    "execution_status": str(row["execution_status"] or "LEGACY"),
                    "execution_reason": str(row["execution_reason"] or "legacy"),
                    "execution_fill_fraction": _round(
                        _number(row["execution_fill_fraction"])
                    ),
                    "max_leverage": float(row["max_leverage"]),
                    "leverage_source": str(row["leverage_source"]),
                    "margin_usdt": float(row["margin_usdt"]),
                    "notional_usdt": float(row["notional_usdt"]),
                    "risk_budget_usdt": float(row["risk_budget_usdt"]),
                    "actual_risk_usdt": float(row["actual_risk_usdt"]),
                    "portfolio_risk_status": str(
                        row["portfolio_risk_status"] or "UNKNOWN"
                    ),
                    **{
                        key: _round(value) if isinstance(value, float) else value
                        for key, value in metrics.items()
                    },
                }
            )

        initial = float(account["initial_balance_usdt"])
        balance = float(account["realized_balance_usdt"])
        unrealized = sum(float(item["unrealized_pnl_usdt"]) for item in open_positions)
        equity = balance + unrealized
        risk_equity = max(0.0, min(balance, equity))
        realized_pnl = balance - initial
        total_pnl = equity - initial
        reserved_margin = sum(float(item["margin_usdt"]) for item in open_positions)
        open_risk = sum(float(item["actual_risk_usdt"]) for item in open_positions)
        long_open_risk = sum(
            float(item["actual_risk_usdt"])
            for item in open_positions
            if item["side"] == "LONG"
        )
        short_open_risk = sum(
            float(item["actual_risk_usdt"])
            for item in open_positions
            if item["side"] == "SHORT"
        )
        max_total_open_risk_pct = float(
            getattr(self.config, "max_total_open_risk_pct", 4.0)
        )
        max_same_side_open_risk_pct = float(
            getattr(self.config, "max_same_side_open_risk_pct", 3.0)
        )
        max_total_open_risk = risk_equity * max_total_open_risk_pct / 100.0
        max_same_side_open_risk = risk_equity * max_same_side_open_risk_pct / 100.0
        peak_balance = max(
            initial,
            balance,
            float(ledger_peak) if ledger_peak is not None else initial,
        )
        drawdown_pct = (equity / peak_balance - 1.0) * 100.0 if peak_balance > 0 else 0.0
        positions_by_trade_id = {
            item["paper_trade_id"]: item for item in open_positions
        }
        return {
            "enabled": True,
            "account_id": self.account_id,
            "currency": str(account["currency"]),
            "started_at_ms": int(account["started_at_ms"]),
            "initial_balance_usdt": _round(initial),
            "realized_balance_usdt": _round(balance),
            "unrealized_pnl_usdt": _round(unrealized),
            "realized_pnl_usdt": _round(realized_pnl),
            "equity_usdt": _round(equity),
            "risk_equity_usdt": _round(risk_equity),
            "sizing_equity_policy": "min(realized_balance, live_equity)",
            "total_pnl_usdt": _round(total_pnl),
            "total_return_pct": _round(total_pnl / initial * 100.0 if initial else 0.0, 4),
            "peak_balance_usdt": _round(peak_balance),
            "current_drawdown_pct": _round(drawdown_pct, 4),
            "reserved_margin_usdt": _round(reserved_margin),
            "free_balance_usdt": _round(max(0.0, risk_equity - reserved_margin)),
            "open_risk_usdt": _round(open_risk),
            "open_risk_pct": _round(
                open_risk / risk_equity * 100.0 if risk_equity > 0 else 0.0, 4
            ),
            "long_open_risk_usdt": _round(long_open_risk),
            "short_open_risk_usdt": _round(short_open_risk),
            "max_total_open_risk_pct": max_total_open_risk_pct,
            "max_total_open_risk_usdt": _round(max_total_open_risk),
            "remaining_total_open_risk_usdt": _round(
                max(0.0, max_total_open_risk - open_risk)
            ),
            "max_same_side_open_risk_pct": max_same_side_open_risk_pct,
            "max_same_side_open_risk_usdt": _round(max_same_side_open_risk),
            "open_positions": len(open_positions),
            "closed_positions": int(position_stats["closed_positions"] or 0),
            "winning_positions": int(position_stats["winning_positions"] or 0),
            "losing_positions": int(position_stats["losing_positions"] or 0),
            "breakeven_positions": int(position_stats["breakeven_positions"] or 0),
            "ignored_positions": int(position_stats["ignored_positions"] or 0),
            "correlation_blocked_positions": int(
                position_stats["correlation_blocked_positions"] or 0
            ),
            "portfolio_risk_blocked_positions": int(
                position_stats["portfolio_risk_blocked_positions"] or 0
            ),
            "circuit_breaker_blocked_positions": int(
                position_stats["circuit_breaker_blocked_positions"] or 0
            ),
            "exchange_rule_rejected_positions": int(
                position_stats["exchange_rule_rejected_positions"] or 0
            ),
            "portfolio_risk_scaled_positions": int(
                position_stats["portfolio_risk_scaled_positions"] or 0
            ),
            "risk_per_trade_pct": float(getattr(self.config, "risk_per_trade_pct", 1.0)),
            "max_margin_per_trade_pct": float(
                getattr(self.config, "max_margin_per_trade_pct", 1.0)
            ),
            "correlation_limit_enabled": bool(
                getattr(self.config, "correlation_limit_enabled", True)
            ),
            "max_correlated_positions": int(
                getattr(self.config, "max_correlated_positions", 3)
            ),
            "correlation_threshold": float(
                getattr(self.config, "correlation_threshold", 0.75)
            ),
            "correlation_timeframe": str(
                getattr(self.config, "correlation_timeframe", "1h")
            ),
            "correlation_fail_closed": bool(
                getattr(self.config, "correlation_fail_closed", True)
            ),
            "circuit_breaker": circuit_breaker,
            "positions": open_positions,
            "positions_by_trade_id": positions_by_trade_id,
        }

    def enrich_board(self, board: Dict[str, Any], display_quotes=None) -> Dict[str, Any]:
        """Gắn PnL USDT/position size vào board mà không đổi lifecycle."""
        output = dict(board or {})
        snapshot = self.snapshot(display_quotes=display_quotes)
        lookup = dict(snapshot.pop("positions_by_trade_id", {}) or {})
        snapshot.pop("positions", None)
        output["portfolio"] = snapshot
        output["recent_events"] = self.enrich_events(
            list(output.get("recent_events") or [])
        )
        trade_ids = [
            str(item.get("paper_trade_id") or "")
            for section in ("long_positions", "short_positions")
            for item in list(output.get(section) or [])
        ]
        trade_ids = [trade_id for trade_id in trade_ids if trade_id]
        allocation_rows: Dict[str, Any] = {}
        if trade_ids:
            placeholders = ",".join("?" for _ in trade_ids)
            with self.store._connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT paper_trade_id, allocation_status, risk_gate_status,
                           correlation_cluster_size, correlation_cluster_json,
                           portfolio_risk_status, portfolio_risk_json,
                           execution_status, execution_reason,
                           execution_fill_fraction, execution_json,
                           circuit_breaker_status, circuit_breaker_json
                    FROM paper_portfolio_positions
                    WHERE account_id=? AND paper_trade_id IN ({placeholders})
                    """,
                    (self.account_id, *trade_ids),
                ).fetchall()
            allocation_rows = {str(row["paper_trade_id"]): row for row in rows}

        for section in ("long_positions", "short_positions"):
            enriched = []
            for raw in list(output.get(section) or []):
                item = dict(raw)
                trade_id = str(item.get("paper_trade_id") or "")
                allocation = lookup.get(trade_id)
                allocation_row = allocation_rows.get(trade_id)
                raw_status = (
                    str(allocation_row["allocation_status"])
                    if allocation_row is not None
                    else "NOT_SYNCED"
                )
                item.update(
                    {
                        "entry_fill_confirmed": True,
                        "position_state_label": "PAPER ĐÃ KHỚP · ĐANG CHẠY",
                        "account_allocation_status": raw_status,
                        "account_funded": raw_status == "OPEN",
                        "account_allocation_label": {
                            "OPEN": "ĐÃ CẤP VỐN",
                            "BLOCKED_CORRELATION": "CHỈ THEO DÕI · CHẶN TƯƠNG QUAN",
                            "BLOCKED_PORTFOLIO_RISK": "CHỈ THEO DÕI · HẾT NGÂN SÁCH RỦI RO",
                            "BLOCKED_CIRCUIT_BREAKER": "CHỈ THEO DÕI · CIRCUIT BREAKER",
                            "REJECTED_EXCHANGE_RULES": "CHỈ THEO DÕI · KHÔNG ĐẠT RULE SÀN",
                            "REJECTED_NO_FREE_MARGIN": "CHỈ THEO DÕI · HẾT MARGIN",
                            "REJECTED_INVALID_GEOMETRY": "CHỈ THEO DÕI · PLAN KHÔNG HỢP LỆ",
                            "NOT_SYNCED": "ĐANG ĐỒNG BỘ",
                        }.get(raw_status, f"CHỈ THEO DÕI · {raw_status}"),
                    }
                )
                if allocation_row is not None:
                    item["account_risk_gate_status"] = allocation_row[
                        "risk_gate_status"
                    ]
                    item["account_correlation_cluster_size"] = allocation_row[
                        "correlation_cluster_size"
                    ]
                    item["account_portfolio_risk_status"] = allocation_row[
                        "portfolio_risk_status"
                    ]
                    item["account_execution_status"] = allocation_row[
                        "execution_status"
                    ]
                    item["account_execution_reason"] = allocation_row[
                        "execution_reason"
                    ]
                    item["account_execution_fill_fraction"] = allocation_row[
                        "execution_fill_fraction"
                    ]
                    item["account_circuit_breaker_status"] = allocation_row[
                        "circuit_breaker_status"
                    ]
                    try:
                        item["account_correlation_gate"] = json.loads(
                            allocation_row["correlation_cluster_json"] or "{}"
                        )
                    except (TypeError, json.JSONDecodeError):
                        item["account_correlation_gate"] = {}
                    try:
                        item["account_portfolio_risk_gate"] = json.loads(
                            allocation_row["portfolio_risk_json"] or "{}"
                        )
                    except (TypeError, json.JSONDecodeError):
                        item["account_portfolio_risk_gate"] = {}
                    try:
                        item["account_execution"] = json.loads(
                            allocation_row["execution_json"] or "{}"
                        )
                    except (TypeError, json.JSONDecodeError):
                        item["account_execution"] = {}
                    try:
                        item["account_circuit_breaker"] = json.loads(
                            allocation_row["circuit_breaker_json"] or "{}"
                        )
                    except (TypeError, json.JSONDecodeError):
                        item["account_circuit_breaker"] = {}
                if allocation:
                    item.update(
                        {
                            "account_margin_usdt": allocation["margin_usdt"],
                            "account_notional_usdt": allocation["notional_usdt"],
                            "account_quantity": allocation["quantity"],
                            "account_max_leverage": allocation["max_leverage"],
                            "account_leverage_source": allocation["leverage_source"],
                            "account_risk_usdt": allocation["actual_risk_usdt"],
                            "account_unrealized_pnl_usdt": allocation[
                                "unrealized_pnl_usdt"
                            ],
                            "account_net_r_live": allocation["net_r_live"],
                        }
                    )
                enriched.append(item)
            output[section] = enriched
        output["positions"] = sorted(
            [
                *list(output.get("long_positions") or []),
                *list(output.get("short_positions") or []),
            ],
            key=lambda item: (
                float(item.get("distance_to_stop_pct") or 0.0),
                float(item.get("pnl_pct") or 0.0),
            ),
        )
        output["portfolio_allocated_open"] = sum(
            bool(item.get("account_funded")) for item in output["positions"]
        )
        output["portfolio_observation_only_open"] = sum(
            not bool(item.get("account_funded")) for item in output["positions"]
        )
        return output

    def enrich_events(self, events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Thêm sizing/PnL tài khoản vào transition gửi terminal/ntfy."""
        records = [dict(event) for event in events]
        ids = [str(event.get("paper_trade_id") or "") for event in records]
        ids = [trade_id for trade_id in ids if trade_id]
        if not ids:
            return records
        placeholders = ",".join("?" for _ in ids)
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM paper_portfolio_positions
                WHERE account_id=? AND paper_trade_id IN ({placeholders})
                """,
                (self.account_id, *ids),
            ).fetchall()
        by_id = {str(row["paper_trade_id"]): row for row in rows}
        for event in records:
            row = by_id.get(str(event.get("paper_trade_id") or ""))
            if row is None:
                continue
            event.update(
                {
                    "account_allocation_status": str(row["allocation_status"]),
                    "account_risk_gate_status": row["risk_gate_status"],
                    "account_portfolio_risk_status": row[
                        "portfolio_risk_status"
                    ],
                    "account_correlation_cluster_size": row[
                        "correlation_cluster_size"
                    ],
                    "account_margin_usdt": _round(_number(row["margin_usdt"])),
                    "account_notional_usdt": _round(_number(row["notional_usdt"])),
                    "account_max_leverage": _round(_number(row["max_leverage"]), 2),
                    "account_risk_usdt": _round(_number(row["actual_risk_usdt"])),
                    "account_net_pnl_usdt": _round(_number(row["net_pnl_usdt"])),
                    "account_balance_after_usdt": _round(
                        _number(row["balance_after_usdt"])
                    ),
                }
            )
            try:
                event["account_correlation_gate"] = json.loads(
                    row["correlation_cluster_json"] or "{}"
                )
            except (TypeError, json.JSONDecodeError):
                event["account_correlation_gate"] = {}
            try:
                event["account_portfolio_risk_gate"] = json.loads(
                    row["portfolio_risk_json"] or "{}"
                )
            except (TypeError, json.JSONDecodeError):
                event["account_portfolio_risk_gate"] = {}
        return records

    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.store._connect() as conn:
            rows = conn.execute(
                """
                SELECT paper_trade_id, symbol, side, tracker_exit_status,
                       opened_at_ms, closed_at_ms, entry_price, exit_price,
                       max_leverage, margin_usdt, notional_usdt,
                       actual_risk_usdt, net_r, net_pnl_usdt,
                       balance_after_usdt
                FROM paper_portfolio_positions
                WHERE account_id=? AND allocation_status='CLOSED'
                ORDER BY closed_at_ms DESC LIMIT ?
                """,
                (self.account_id, max(1, min(500, int(limit)))),
            ).fetchall()
        return [dict(row) for row in rows]
