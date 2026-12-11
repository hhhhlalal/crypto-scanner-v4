"""Circuit breaker rules, portfolio risk budget limits, and pairwise correlation gates."""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List

import pandas as pd

from learning._portfolio_helpers import _now_ms, _round, _canonical_symbol
from learning._portfolio_schema import get_account
from learning._portfolio_equity import get_open_risk
from learning.data_quality import timeframe_to_milliseconds
from market_correlation import compute_correlation, exposure_correlation


def circuit_breaker_gate(
    portfolio: Any, conn: Any, event_time_ms: int, equity_state: Dict[str, Any]
) -> Dict[str, Any]:
    enabled = bool(getattr(portfolio.config, "circuit_breakers_enabled", True))
    daily_limit = float(getattr(portfolio.config, "max_daily_realized_loss_pct", 3.0))
    drawdown_limit = float(getattr(portfolio.config, "max_equity_drawdown_pct", 10.0))
    streak_limit = max(1, int(getattr(portfolio.config, "max_consecutive_losses", 4)))
    cooldown_hours = float(getattr(portfolio.config, "circuit_breaker_cooldown_hours", 4.0))
    cooldown_ms = int(cooldown_hours * 3600_000)
    base = {
        "enabled": enabled,
        "as_of_ms": int(event_time_ms),
        "max_daily_realized_loss_pct": daily_limit,
        "max_equity_drawdown_pct": drawdown_limit,
        "max_consecutive_losses": streak_limit,
        "cooldown_hours": cooldown_hours,
    }
    if int(equity_state.get("missing_marks", 0)):
        return {**base, "allowed": False, "status": "BLOCKED_MISSING_MARKS", "state": "DATA_UNAVAILABLE",
                "reasons": ["MISSING_MARKS"], "budget_multiplier": 0.0,
                "missing_marks": int(equity_state["missing_marks"])}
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
        (portfolio.account_id, day_start_ms, int(event_time_ms)),
    ).fetchone()
    daily_pnl = float(daily["pnl"] or 0.0)
    realized = float(equity_state["realized_balance_usdt"])
    day_start_balance = max(1e-12, realized - daily_pnl)
    daily_loss_pct = max(0.0, -daily_pnl / day_start_balance * 100.0)

    # Drawdown calculation against BOTH balance peak and historical equity HWM
    account = get_account(portfolio, conn)
    peak_row = conn.execute(
        """
        SELECT MAX(balance_after_usdt) AS peak
        FROM paper_portfolio_positions
        WHERE account_id=? AND allocation_status='CLOSED'
          AND closed_at_ms IS NOT NULL AND closed_at_ms<=?
        """,
        (portfolio.account_id, int(event_time_ms)),
    ).fetchone()

    hwm = float(
        equity_state.get("equity_high_water_mark_usdt")
        or (account["initial_balance_usdt"] if account else 100.0)
    )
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
        (portfolio.account_id, int(event_time_ms)),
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
        if account
        and "circuit_breaker_state" in account.keys()
        and account["circuit_breaker_state"] is not None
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
    if (account and new_state != current_db_state
            and int(event_time_ms) >= int(account["circuit_breaker_updated_at_ms"] or 0)):
        conn.execute(
            """
            INSERT INTO paper_circuit_breaker_audit (
                account_id, event_time_ms, old_state, new_state, reasons_json,
                equity_usdt, drawdown_pct, consecutive_losses, details_json, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                portfolio.account_id,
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
            (new_state, int(event_time_ms), portfolio.account_id),
        )

    status = "LIMITED_RETRY" if new_state == "LIMITED_RETRY" else ("PASSED" if allowed else "BLOCKED_" + "+".join(reasons))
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


# Trạng thái tracker coi là dừng lỗ trọn vẹn (không tính SL sau khi đã chốt TP1).
STOP_EXIT_STATUSES = ("SL", "SL_CONSERVATIVE")


def symbol_stop_cooldown_gate(
    portfolio: Any, conn: Any, symbol: str, event_time_ms: int
) -> Dict[str, Any]:
    """Không cấp vốn lại cho một coin trong một khoảng sau khi nó vừa dính stop.

    Chỉ xét các vị thế đã đóng trước thời điểm sự kiện, nên replay không nhìn
    trước tương lai. Tracker vẫn ghi outcome để dataset không bị lệch.
    """
    hours = max(0.0, float(getattr(portfolio.config, "symbol_stop_cooldown_hours", 0.0)))
    canonical = _canonical_symbol(symbol)
    base = {"cooldown_hours": hours, "symbol": canonical, "as_of_ms": int(event_time_ms)}
    if hours <= 0:
        return {**base, "allowed": True, "status": "DISABLED"}
    window_start = int(event_time_ms) - int(hours * 3600_000)
    marks = ",".join("?" for _ in STOP_EXIT_STATUSES)
    rows = conn.execute(
        f"""
        SELECT paper_trade_id, symbol, closed_at_ms, tracker_exit_status
        FROM paper_portfolio_positions
        WHERE account_id=? AND allocation_status='CLOSED'
          AND tracker_exit_status IN ({marks})
          AND closed_at_ms IS NOT NULL AND closed_at_ms>=? AND closed_at_ms<=?
        ORDER BY closed_at_ms DESC
        """,
        (portfolio.account_id, *STOP_EXIT_STATUSES, window_start, int(event_time_ms)),
    ).fetchall()
    for row in rows:
        if _canonical_symbol(row["symbol"]) != canonical:
            continue
        stopped_at = int(row["closed_at_ms"])
        return {
            **base,
            "allowed": False,
            "status": "BLOCKED_SYMBOL_COOLDOWN",
            "last_stop_trade_id": str(row["paper_trade_id"]),
            "last_stop_at_ms": stopped_at,
            "cooldown_until_ms": stopped_at + int(hours * 3600_000),
        }
    return {**base, "allowed": True, "status": "PASSED"}


def portfolio_risk_gate(
    portfolio: Any,
    conn: Any,
    *,
    side: str,
    balance: float,
    requested_risk_usdt: float,
) -> Dict[str, Any]:
    """Cấp ngân sách còn lại theo trần tổng và trần cùng hướng."""
    max_total_pct = float(
        getattr(portfolio.config, "max_total_open_risk_pct", 4.0)
    )
    max_side_pct = float(
        getattr(portfolio.config, "max_same_side_open_risk_pct", 3.0)
    )
    total_open = get_open_risk(portfolio, conn)
    side_open = get_open_risk(portfolio, conn, side)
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


def close_series(
    portfolio: Any,
    conn: Any,
    *,
    exchange: str,
    symbol: str,
    timeframe: str,
    as_of_ms: int,
    lookback: int,
) -> pd.Series:
    """Đọc close point-in-time; không dùng bất kỳ nến sau thời điểm fill."""
    canonical = _canonical_symbol(symbol)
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


def correlation_gate(
    portfolio: Any, conn: Any, trade: Any, event_time_ms: int
) -> Dict[str, Any]:
    """Giới hạn cụm exposure tương quan tại đúng thời điểm fill.

    Cụm được xây như graph: mỗi cạnh nối hai vị thế có correlation PnL
    vượt ngưỡng. Vì có điều chỉnh theo LONG/SHORT, một SHORT tương quan
    dương với một LONG được xem là hedge thay vì cộng dồn rủi ro.
    """
    enabled = bool(getattr(portfolio.config, "correlation_limit_enabled", True))
    limit = max(1, int(getattr(portfolio.config, "max_correlated_positions", 3)))
    threshold = float(getattr(portfolio.config, "correlation_threshold", 0.75))
    timeframe = str(getattr(portfolio.config, "correlation_timeframe", "1h"))
    lookback = max(10, int(getattr(portfolio.config, "correlation_lookback_bars", 72)))
    min_observations = max(
        5, int(getattr(portfolio.config, "correlation_min_observations", 24))
    )
    fail_closed = bool(
        getattr(portfolio.config, "correlation_fail_closed", True)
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
        (portfolio.account_id,),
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
        node["id"]: close_series(
            portfolio,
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
