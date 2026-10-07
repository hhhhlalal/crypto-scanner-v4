"""Trade sizing, leverage resolution, order execution simulation, and settlement lifecycle."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from learning._portfolio_helpers import (
    _now_ms,
    _number,
    _round,
    TRUSTED_EXIT_STATUSES,
)
from learning._portfolio_schema import get_account
from learning._portfolio_equity import (
    get_position,
    get_reserved_margin,
    equity_state,
)
from learning._portfolio_risk_gates import (
    circuit_breaker_gate,
    correlation_gate,
    portfolio_risk_gate,
)
from learning.execution_simulator import simulate_order_size


def insert_event(
    portfolio: Any,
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
            portfolio.account_id,
            trade_id,
            event_type,
            int(event_time_ms),
            _number(amount_usdt),
            _number(balance_after_usdt),
            json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
            _now_ms(),
        ),
    )


def resolve_max_leverage(portfolio: Any, trade: Any) -> tuple[float, str]:
    resolver = getattr(portfolio.config, "max_leverage_for", None)
    snapshot = trade["max_leverage_at_signal"]
    if callable(resolver):
        return resolver(str(trade["symbol"]), snapshot)
    try:
        raw = float(snapshot)
        source = "exchange_metadata"
    except (TypeError, ValueError):
        raw = float(getattr(portfolio.config, "fallback_max_leverage", 20.0))
        source = "safe_fallback"
    hard_cap = float(getattr(portfolio.config, "hard_max_leverage", 125.0))
    return max(1.0, min(raw, hard_cap)), source


def mark_ignored(
    portfolio: Any,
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
            portfolio.account_id,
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
        insert_event(
            portfolio,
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


def allocate(
    portfolio: Any, conn: Any, trade: Any, event_time_ms: int, *, prefer_live: bool = False
) -> Dict[str, Any]:
    trade_id = str(trade["paper_trade_id"])
    existing = get_position(portfolio, conn, trade_id)
    if existing is not None:
        return {"status": "exists", "paper_trade_id": trade_id}

    eq_state = equity_state(portfolio, conn, int(event_time_ms), prefer_live=prefer_live)
    if eq_state["missing_marks"]:
        mark_ignored(portfolio, conn, trade, "BLOCKED_MISSING_MARKS", event_time_ms=event_time_ms,
                     portfolio_gate={"status": "BLOCKED_MISSING_MARKS", "missing_marks": eq_state["missing_marks"]})
        return {"status": "blocked_missing_marks", "paper_trade_id": trade_id}
    balance = float(eq_state["risk_equity_usdt"])
    realized_balance = float(eq_state["realized_balance_usdt"])
    entry = _number(trade["actual_entry_price"])
    stop = _number(trade["stop_loss"])
    if entry is None or stop is None or entry <= 0 or abs(entry - stop) <= 0:
        mark_ignored(portfolio, conn, trade, "REJECTED_INVALID_GEOMETRY")
        return {"status": "rejected_invalid_geometry", "paper_trade_id": trade_id}

    cb_gate = circuit_breaker_gate(
        portfolio, conn, int(event_time_ms), eq_state
    )
    if not cb_gate["allowed"]:
        mark_ignored(
            portfolio,
            conn,
            trade,
            "BLOCKED_CIRCUIT_BREAKER",
            circuit_breaker=cb_gate,
            event_time_ms=event_time_ms,
        )
        return {
            "status": "blocked_circuit_breaker",
            "paper_trade_id": trade_id,
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "circuit_breaker": cb_gate,
        }

    corr_gate = correlation_gate(portfolio, conn, trade, event_time_ms)
    if not corr_gate["allowed"]:
        mark_ignored(
            portfolio,
            conn,
            trade,
            "BLOCKED_CORRELATION",
            gate=corr_gate,
            circuit_breaker=cb_gate,
            event_time_ms=event_time_ms,
        )
        return {
            "status": "blocked_correlation",
            "paper_trade_id": trade_id,
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "risk_gate": corr_gate,
        }

    risk_fraction = float(getattr(portfolio.config, "risk_per_trade_pct", 1.0)) / 100.0
    margin_fraction = (
        float(getattr(portfolio.config, "max_margin_per_trade_pct", 1.0)) / 100.0
    )
    max_leverage, leverage_source = resolve_max_leverage(portfolio, trade)
    risk_fraction = min(0.01, max(0.0, risk_fraction))
    requested_risk_budget = max(0.0, balance * risk_fraction * float(cb_gate.get("budget_multiplier", 1.0)))
    port_gate = portfolio_risk_gate(
        portfolio,
        conn,
        side=str(trade["side"]),
        balance=balance,
        requested_risk_usdt=requested_risk_budget,
    )
    if not port_gate["allowed"]:
        mark_ignored(
            portfolio,
            conn,
            trade,
            "BLOCKED_PORTFOLIO_RISK",
            gate=corr_gate,
            portfolio_gate=port_gate,
            circuit_breaker=cb_gate,
            event_time_ms=event_time_ms,
        )
        return {
            "status": "blocked_portfolio_risk",
            "paper_trade_id": trade_id,
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "risk_gate": corr_gate,
            "portfolio_risk_gate": port_gate,
        }
    risk_budget = float(port_gate["approved_risk_usdt"])
    free_margin = max(0.0, balance - get_reserved_margin(portfolio, conn))
    margin_budget = min(max(0.0, balance * margin_fraction), free_margin)
    stop_fraction = abs(entry - stop) / entry
    from config import LEARNING
    from learning.data_quality import timeframe_to_milliseconds
    costs = getattr(portfolio, "learning_config", LEARNING)
    horizon_hours = int(trade["tracking_horizon_bars"]) * timeframe_to_milliseconds(trade["timeframe"]) / 3600000
    cost_fraction = ((1 + stop / entry) * (float(costs.fee_bps_per_side) + float(costs.slippage_bps_per_side))
                     + max(0, float(costs.funding_bps_per_8h)) * horizon_hours / 8) / 10000
    if trade["execution_model"] != "bid-ask-single-entry-v1":
        cost_fraction += max(0.0, float(trade["spread_bps_at_signal"] or 0)) / 10000
    notional_by_risk = risk_budget / (stop_fraction + cost_fraction)
    notional_by_margin = margin_budget * max_leverage
    requested_notional = min(notional_by_risk, notional_by_margin)

    if requested_notional <= 0 or margin_budget <= 0:
        mark_ignored(portfolio, conn, trade, "REJECTED_NO_FREE_MARGIN")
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
            getattr(portfolio.config, "max_depth_participation_pct", 1.0)
        ),
    )
    execution = decision.to_dict()
    if decision.status == "REJECTED":
        mark_ignored(
            portfolio,
            conn,
            trade,
            "REJECTED_EXCHANGE_RULES",
            gate=corr_gate,
            portfolio_gate=port_gate,
            execution=execution,
            circuit_breaker=cb_gate,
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
    estimated_costs = notional * cost_fraction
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
            entry_price, stop_loss, created_at_ms, updated_at_ms,
            risk_gate_status, correlation_cluster_size,
            correlation_cluster_json, portfolio_risk_status,
            portfolio_risk_json
        ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            portfolio.account_id,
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
            cb_gate["status"],
            json.dumps(cb_gate, sort_keys=True, separators=(",", ":")),
            entry,
            stop,
            now_ms,
            now_ms,
            corr_gate["risk_gate_status"],
            corr_gate["cluster_size"],
            json.dumps(corr_gate, sort_keys=True, separators=(",", ":")),
            port_gate["status"],
            json.dumps(
                port_gate, sort_keys=True, separators=(",", ":")
            ),
        ),
    )
    conn.execute(
        "UPDATE paper_portfolio_positions SET estimated_costs_usdt=?, total_risk_at_stop_usdt=? WHERE account_id=? AND paper_trade_id=?",
        (estimated_costs, actual_risk + estimated_costs, portfolio.account_id, trade_id),
    )
    insert_event(
        portfolio,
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
            "risk_gate": corr_gate,
            "portfolio_risk_gate": port_gate,
            "execution": execution,
            "risk_equity_usdt": balance,
            "realized_balance_usdt": realized_balance,
            "circuit_breaker": cb_gate,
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
        "circuit_breaker": cb_gate,
        "max_leverage": _round(max_leverage, 2),
        "leverage_source": leverage_source,
        "risk_gate": corr_gate,
        "portfolio_risk_gate": port_gate,
    }


def settle(
    portfolio: Any, conn: Any, trade: Any, event_time_ms: int
) -> Dict[str, Any]:
    trade_id = str(trade["paper_trade_id"])
    position = get_position(portfolio, conn, trade_id)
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

    account = get_account(portfolio, conn)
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
            portfolio.account_id,
            trade_id,
        ),
    )
    conn.execute(
        """
        UPDATE paper_accounts SET realized_balance_usdt=?, updated_at_ms=?
        WHERE account_id=?
        """,
        (balance_after, now_ms, portfolio.account_id),
    )
    insert_event(
        portfolio,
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
