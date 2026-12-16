"""Portfolio sync reconciliation, live mark metrics, snapshots, and board/event enrichers."""

from __future__ import annotations

from config import LEARNING
from learning import account_ledger, fill_fees, funding_settlement, margin_release
from learning.partial_exit import applied_fraction
import json
from typing import Any, Dict, Iterable, List, Optional

from learning._portfolio_helpers import (
    realized_partial_r,
    _now_ms,
    _number,
    _round,
    TRACKER_OPEN_STATUSES,
    TRACKER_REPAIR_STATUS,
)
from learning._portfolio_schema import get_account
from learning._portfolio_equity import (
    get_position,
    equity_state,
    observe_step_equity,
)
from learning._portfolio_risk_gates import circuit_breaker_gate
from learning._portfolio_execution import (
    allocate,
    settle,
    mark_ignored,
)


def sync(portfolio: Any, observe_at_ms: Optional[int] = None, *, closes_step: bool = False) -> Dict[str, Any]:
    """Đồng bộ fill/close theo event time, gọi lặp không nhân đôi PnL.

    R4c: với ``observe_at_ms``, đỉnh vốn cuối bước được ghi trong chính giao dịch này
    (``equity_peak`` trong kết quả), nên không có khoảng hở giữa bước và lần ghi đỉnh.
    """
    if not portfolio.enabled:
        return {"enabled": False, "opened": 0, "closed": 0, "voided": 0}

    clock_ms = int(observe_at_ms) if observe_at_ms is not None else _now_ms()
    allocations: List[Dict[str, Any]] = []
    settlements: List[Dict[str, Any]] = []
    ignored = 0
    released = 0
    with portfolio.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = get_account(portfolio, conn)
        if account is None:
            return {"enabled": False, "error": "paper_account_missing"}
        if closes_step and observe_at_ms is not None:
            # R4d: this step's own mark is closed inside the transaction that finishes the
            # step (its entries, exits and peak). Closed first so the entry gate below never
            # counts the running step as one that stopped; a failed transaction keeps it.
            from learning._portfolio_equity import close_step_marks
            close_step_marks(portfolio, conn, int(observe_at_ms))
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
            (portfolio.account_id,),
        ).fetchall()

        event_queue: List[tuple[int, int, float, str, Any]] = []
        include_history = bool(
            getattr(portfolio.config, "include_existing_closed_trades", False)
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
                    mark_ignored(portfolio, conn, trade, "IGNORED_PRE_ACCOUNT")
                    ignored += 1
                    continue
                opened_at = max(account_started, int(trade["fill_time_ms"]))
                quality_order = -float(_number(trade["setup_score"], 0.0) or 0.0)
                event_queue.append(
                    (opened_at, 1, quality_order, "OPEN", trade)
                )

            if (portfolio_status == "OPEN" or portfolio_status is None) \
                    and trade["partial_time_ms"] is not None \
                    and (margin_release.enabled(portfolio.config)
                         or fill_fees.partial_fee_enabled(portfolio.config)):
                event_queue.append(
                    (max(account_started, int(trade["partial_time_ms"])), 0, 0.0, "PARTIAL", trade)
                )

            if not tracker_open:
                closed_at = int(
                    trade["exit_time_ms"] or trade["last_evaluated_ms"] or clock_ms
                )
                event_queue.append(
                    (max(account_started, closed_at), 2, 0.0, "CLOSE", trade)
                )

        event_queue.sort(
            key=lambda item: (item[0], item[1], item[2], item[4]["paper_trade_id"])
        )
        for event_time_ms, _priority, _quality, kind, trade in event_queue:
            if kind == "PARTIAL":
                position = get_position(portfolio, conn, str(trade["paper_trade_id"]))
                if position is not None and position["allocation_status"] == "OPEN":
                    strategy = trade["strategy_type"] if "strategy_type" in trade.keys() else None
                    released += margin_release.book_partial_release(
                        portfolio, conn, position, trade, event_time_ms, strategy=strategy)
                    # R2b: the partial pays its exchange fee now, not at the close.
                    observed = int(observe_at_ms) if observe_at_ms is not None else _now_ms()
                    fill_fees.book_partial_fee(portfolio, conn, position, trade, observed,
                                               strategy=strategy)
                continue
            if kind == "OPEN":
                result = allocate(portfolio, conn, trade, event_time_ms)
                if result["status"] in {
                    "opened",
                    "blocked_correlation",
                    "blocked_portfolio_risk",
                    "blocked_circuit_breaker",
                    "blocked_missing_marks",
                    "rejected_exchange_rules",
                    "research_only",
                }:
                    allocations.append(result)
            else:
                if get_position(portfolio, conn, str(trade["paper_trade_id"])) is None:
                    opened = allocate(portfolio, conn, trade, event_time_ms)
                    if opened["status"] in {
                        "opened",
                        "blocked_correlation",
                        "blocked_portfolio_risk",
                        "blocked_circuit_breaker",
                        "blocked_missing_marks",
                        "rejected_exchange_rules",
                        "research_only",
                    }:
                        allocations.append(opened)
                # Without an explicit step, sync replays the ordered paper events.
                # External funding evidence has its own observation clock below.
                observed = clock_ms if observe_at_ms is not None else event_time_ms
                result = settle(portfolio, conn, trade, event_time_ms, known_at_ms=observed)
                if result["status"] in {"closed", "voided"}:
                    settlements.append(result)

        funding = (funding_settlement.reconcile_closed(portfolio, conn, clock_ms, replay=observe_at_ms is not None)
                   if funding_settlement.enabled(portfolio.config) else None)
        equity_peak = (observe_step_equity(portfolio, conn, int(observe_at_ms))
                       if observe_at_ms is not None else None)
    with portfolio.store._connect() as conn:
        ledger = account_ledger.reconcile(conn, portfolio.account_id)
    return {
        "enabled": True,
        "ledger": ledger,
        "funding_settlements": funding,
        "partial_margin_releases": int(released),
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
        "blocked_missing_marks": sum(item["status"] == "blocked_missing_marks" for item in allocations),
        "closed": sum(item["status"] == "closed" for item in settlements),
        "voided": sum(item["status"] == "voided" for item in settlements),
        "ignored_pre_account": ignored,
        "allocations": allocations,
        "settlements": settlements,
        **({"equity_peak": equity_peak} if equity_peak is not None else {}),
    }


def live_metrics(row: Any, valuation=None, config: Any = None) -> Dict[str, Any]:
    entry = float(row["entry_price"])
    stop = float(row["stop_loss"])
    direction = 1.0 if row["side"] == "LONG" else -1.0
    mark = _number(row["tracker_live_mark_price"])
    mark_source = row["tracker_live_mark_source"]
    if mark is None:
        mark = _number(row["tracker_last_mark_price"], entry)
        mark_source = "last_closed_candle"
    if valuation is not None:
        mark, mark_source = valuation["mark_price"], valuation["mark_source"]
    unit_risk = abs(entry - stop)
    current_r = direction * (float(mark) - entry) / unit_risk if unit_risk else 0.0
    if row["tracker_status"] == "PARTIAL_OPEN":
        fraction = applied_fraction(row)
        gross_r = realized_partial_r(row) * fraction + current_r * (1.0 - fraction)
    else:
        gross_r = current_r
    risk_usdt = float(row["actual_risk_usdt"] or 0.0)
    cost_r = _number(row["tracker_cost_r"])
    if cost_r is None:
        # The entry cost is incurred at the fill; show it at once (P0.6).
        incurred = account_ledger.incurred_entry_cost_usdt(row, config or LEARNING)
        cost_r = incurred / risk_usdt if risk_usdt else 0.0
    net_r = gross_r - cost_r
    return {
        "mark_price": float(mark),
        "mark_source": str(mark_source or "unknown"),
        "gross_r_live": gross_r,
        "net_r_live": net_r,
        "unrealized_pnl_usdt": risk_usdt * net_r,
    }


def snapshot(portfolio: Any, display_quotes=None, *, now_ms=None) -> Dict[str, Any]:
    """Balance đã chốt + equity mark-to-market của các vị thế mở."""
    if not portfolio.enabled:
        return {"enabled": False}
    with portfolio.store._connect() as conn:
        account = get_account(portfolio, conn)
        if account is None:
            return {"enabled": False, "error": "paper_account_missing"}
        open_rows = conn.execute(
            """
            SELECT p.*,
                   t.exchange AS tracker_exchange, t.symbol AS tracker_symbol,
                   t.live_mark_time_ms AS tracker_live_mark_time_ms,
                   t.status AS tracker_status,
                   t.partial_tp_r, t.entry_fill_model, t.partial_tp_fraction, t.partial_fraction_applied, t.partial_realized_r, t.partial_exit_price,
                   t.partial_time_ms,
                   t.live_mark_price AS tracker_live_mark_price,
                   t.live_mark_source AS tracker_live_mark_source,
                   t.last_mark_price AS tracker_last_mark_price,
                   t.cost_r AS tracker_cost_r
            FROM paper_portfolio_positions AS p
            JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
            WHERE p.account_id=? AND p.allocation_status='OPEN'
            ORDER BY COALESCE(p.opened_at_ms, p.created_at_ms), p.paper_trade_id
            """,
            (portfolio.account_id,),
        ).fetchall()
        position_stats = conn.execute(
            """
            SELECT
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
                SUM(CASE WHEN allocation_status='RESEARCH_ONLY_MISSING_INPUTS'
                    THEN 1 ELSE 0 END) AS research_only_positions,
                SUM(CASE WHEN allocation_status='OPEN'
                              AND portfolio_risk_status='SCALED_PORTFOLIO_RISK'
                    THEN 1 ELSE 0 END) AS portfolio_risk_scaled_positions
            FROM paper_portfolio_positions
            WHERE account_id=?
            """,
            (portfolio.account_id,),
        ).fetchone()
        outcomes = account_ledger.closed_results(portfolio, conn, now_ms)
        ledger_peak = conn.execute(
            """
            SELECT MAX(balance_after_usdt) AS peak_balance
            FROM paper_portfolio_events
            WHERE account_id=? AND balance_after_usdt IS NOT NULL
            """,
            (portfolio.account_id,),
        ).fetchone()["peak_balance"]
        snapshot_ms = int(now_ms) if now_ms is not None else _now_ms()
        eq_state = equity_state(
            portfolio, conn, snapshot_ms, prefer_live=True
        )
        circuit_breaker = circuit_breaker_gate(
            portfolio, conn, snapshot_ms, eq_state, record=False
        )
        ledger_balance = None
        if eq_state.get("balance_source") == "ledger":
            # Không truyền now_ms nghĩa là ảnh chụp hiện tại: lấy mọi bút toán
            # đã ghi, như cột số dư cũ. Có now_ms thì đọc đúng tại thời điểm đó.
            ledger_as_of = None if now_ms is None else snapshot_ms
            ledger_balance = account_ledger.balance(
                conn, portfolio.account_id, float(account["initial_balance_usdt"]),
                as_of_ms=ledger_as_of, known_by_ms=ledger_as_of)
            ledger_peak = account_ledger.peak_balance(
                conn, portfolio.account_id, float(account["initial_balance_usdt"]),
                snapshot_ms if ledger_as_of is not None else 2**62, known_by_ms=ledger_as_of)
        ledger_check = account_ledger.reconcile(conn, portfolio.account_id)
        funding_block = funding_settlement.summary(conn, portfolio.account_id, known_by_ms=now_ms)

    open_positions: List[Dict[str, Any]] = []
    valuations = {item["paper_trade_id"]: item for item in eq_state["marks"]}
    for row in open_rows:
        valuation = valuations.get(str(row["paper_trade_id"]), {"mark_price": float(row["entry_price"]),
            "mark_source": "entry_fallback_missing_mark", "mark_unavailable": True})
        if display_quotes:
            from market.live_prices import contract_id
            from config import LIVE_PRICES
            quote = display_quotes.get(
                (row['tracker_exchange'], contract_id(row['tracker_exchange'], row['tracker_symbol']))
            )
            if quote and (
                quote['event_ms'] >= int(row['tracker_live_mark_time_ms'] or 0)
                and 0 <= snapshot_ms - quote['event_ms'] <= LIVE_PRICES.stale_seconds * 1000
                and (_number(quote.get('price'), 0) or 0) > 0
            ):
                row = dict(row)
                row['tracker_live_mark_price'] = quote['price']
                row['tracker_live_mark_source'] = quote['source']
                valuation = {"mark_price": quote['price'], "mark_source": quote['source'], "mark_unavailable": False}
        metrics = live_metrics(row, valuation, getattr(portfolio, "learning_config", LEARNING))
        metrics["mark_unavailable"] = valuation.get("mark_unavailable", False)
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
                "held_margin_usdt": margin_release.held_margin(row, portfolio.config),
                "notional_usdt": float(row["notional_usdt"]),
                "risk_budget_usdt": float(row["risk_budget_usdt"]),
                "actual_risk_usdt": float(row["actual_risk_usdt"]),
                "total_risk_at_stop_usdt": float(row["total_risk_at_stop_usdt"] or row["actual_risk_usdt"]),
                "estimated_costs_usdt": float(row["estimated_costs_usdt"] or 0),
                "portfolio_risk_status": str(
                    row["portfolio_risk_status"] or "UNKNOWN"
                ),
                **{
                    key: _round(value) if isinstance(value, float) else value
                    for key, value in metrics.items()
                },
            }
        )

    missing_marks = sum(item["mark_unavailable"] for item in open_positions) + eq_state.get("orphan_positions", 0)
    initial = float(account["initial_balance_usdt"])
    balance = float(account["realized_balance_usdt"])
    if ledger_balance is not None:
        balance = float(ledger_balance)
    unrealized = sum(float(item["unrealized_pnl_usdt"]) for item in open_positions)
    equity = balance + unrealized
    risk_equity = 0.0 if missing_marks else max(0.0, min(balance, equity))
    realized_pnl = balance - initial
    total_pnl = equity - initial
    reserved_margin = sum(float(item["held_margin_usdt"]) for item in open_positions)
    open_risk = sum(float(item["total_risk_at_stop_usdt"]) for item in open_positions)
    long_open_risk = sum(
        float(item["total_risk_at_stop_usdt"])
        for item in open_positions
        if item["side"] == "LONG"
    )
    short_open_risk = sum(
        float(item["total_risk_at_stop_usdt"])
        for item in open_positions
        if item["side"] == "SHORT"
    )
    max_total_open_risk_pct = float(
        getattr(portfolio.config, "max_total_open_risk_pct", 4.0)
    )
    max_same_side_open_risk_pct = float(
        getattr(portfolio.config, "max_same_side_open_risk_pct", 3.0)
    )
    max_total_open_risk = risk_equity * max_total_open_risk_pct / 100.0
    max_same_side_open_risk = risk_equity * max_same_side_open_risk_pct / 100.0
    peak_balance = max(
        initial,
        balance,
        float(ledger_peak) if ledger_peak is not None else initial,
        float(eq_state["equity_high_water_mark_usdt"]),
    )
    drawdown_pct = (equity / peak_balance - 1.0) * 100.0 if peak_balance > 0 else 0.0
    positions_by_trade_id = {
        item["paper_trade_id"]: item for item in open_positions
    }
    return {
        "enabled": True,
        "account_id": portfolio.account_id,
        "currency": str(account["currency"]),
        "started_at_ms": int(account["started_at_ms"]),
        "initial_balance_usdt": _round(initial),
        "balance_source": eq_state.get("balance_source", "positions"),
        "ledger_reads_version": account_ledger.LEDGER_READS_VERSION,
        "ledger_reconciled": bool(ledger_check.get("ok")),
        "funding": {key: (_round(value) if isinstance(value, float) else value)
                    for key, value in funding_block.items() if key != "settled_trade_ids"},
        "realized_balance_usdt": _round(balance),
        "unrealized_pnl_usdt": _round(unrealized),
        "realized_pnl_usdt": _round(realized_pnl),
        "equity_usdt": _round(equity),
        "risk_equity_usdt": _round(risk_equity),
        "missing_marks": missing_marks,
        "equity_data_quality": "degraded" if missing_marks else "available",
        "sizing_equity_policy": "min(realized_balance, live_equity)",
        "total_pnl_usdt": _round(total_pnl),
        "total_return_pct": _round(total_pnl / initial * 100.0 if initial else 0.0, 4),
        "peak_balance_usdt": _round(peak_balance),
        "current_drawdown_pct": _round(drawdown_pct, 4),
        "reserved_margin_usdt": _round(reserved_margin),
        "free_balance_usdt": _round(max(0.0, risk_equity - reserved_margin)),
        # capital-efficiency-v1: phí thoát dự phòng của các vị thế mở (không ghi sổ).
        "open_exit_cost_reserve_usdt": _round(eq_state.get("open_exit_cost_reserve_usdt", 0.0)),
        "total_exposure_pct": _round(sum(float(item["notional_usdt"]) for item in open_positions) / equity * 100.0 if equity > 0 else 0.0),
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
        "closed_positions": len(outcomes),
        "winning_positions": sum(r["net_usdt"] > 0 for r in outcomes),
        "losing_positions": sum(r["net_usdt"] < 0 for r in outcomes),
        "breakeven_positions": sum(r["net_usdt"] == 0 for r in outcomes),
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
        # Tín hiệu thiếu rule/độ sâu: tracker vẫn theo dõi, tài khoản không cấp vốn.
        "research_only_positions": int(
            position_stats["research_only_positions"] or 0
        ),
        "portfolio_risk_scaled_positions": int(
            position_stats["portfolio_risk_scaled_positions"] or 0
        ),
        "risk_per_trade_pct": float(getattr(portfolio.config, "risk_per_trade_pct", 1.0)),
        "max_margin_per_trade_pct": float(
            getattr(portfolio.config, "max_margin_per_trade_pct", 1.0)
        ),
        "correlation_limit_enabled": bool(
            getattr(portfolio.config, "correlation_limit_enabled", True)
        ),
        "max_correlated_positions": int(
            getattr(portfolio.config, "max_correlated_positions", 3)
        ),
        "correlation_threshold": float(
            getattr(portfolio.config, "correlation_threshold", 0.75)
        ),
        "correlation_timeframe": str(
            getattr(portfolio.config, "correlation_timeframe", "1h")
        ),
        "correlation_fail_closed": bool(
            getattr(portfolio.config, "correlation_fail_closed", True)
        ),
        "circuit_breaker": circuit_breaker,
        "positions": open_positions,
        "positions_by_trade_id": positions_by_trade_id,
    }


# Re-export enrichment functions
from learning._portfolio_enrichment import enrich_board, enrich_events


def history(portfolio: Any, limit: int = 50) -> List[Dict[str, Any]]:
    with portfolio.store._connect() as conn:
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
            (portfolio.account_id, max(1, min(500, int(limit)))),
        ).fetchall()
    return [dict(row) for row in rows]
