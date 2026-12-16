"""Trade sizing, leverage resolution, order execution simulation, and settlement lifecycle."""

from __future__ import annotations

from learning.portfolio import margin_release, account_ledger, fill_fees, funding_settlement
from learning.portfolio import stress_loss
from learning.portfolio.capital_eligibility import RESEARCH_ONLY_STATUS, capital_eligibility

import json
from typing import Any, Dict, Optional

from learning.portfolio.helpers import (
    _now_ms,
    _number,
    _round,
    TRUSTED_EXIT_STATUSES,
)
from learning.portfolio.schema import get_account
from learning.portfolio.equity import (
    get_position,
    get_reserved_margin,
    equity_state,
    observe_equity,
)
from learning.portfolio.risk_gates import (
    circuit_breaker_gate,
    correlation_gate,
    portfolio_risk_gate,
)
from learning.portfolio.sizing import calculate_sizing
from learning.portfolio.sizing import resolve_max_leverage as sizing_leverage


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


def _strategy(trade: Any) -> Optional[str]:
    return str(trade["strategy_type"]) if "strategy_type" in trade.keys() else None


def resolve_max_leverage(portfolio: Any, trade: Any) -> tuple[float, str]:
    return sizing_leverage(portfolio.config, dict(trade))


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
    inserted = conn.execute(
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
        "BLOCKED_STRESS_LOSS": "POSITION_BLOCKED_STRESS_LOSS",
        RESEARCH_ONLY_STATUS: "POSITION_RESEARCH_ONLY",
    }.get(reason)
    if inserted.rowcount:
        account_ledger.record(
            conn, account_id=portfolio.account_id, kind="REJECT",
            paper_trade_id=trade_id, occurred_at_ms=int(event_time_ms or now_ms),
            known_at_ms=now_ms, source="portfolio_gate", side=str(trade["side"]),
            strategy=_strategy(trade), metadata={"reason": reason})
    if event_type:
        metadata = (
            execution
            if reason in ("REJECTED_EXCHANGE_RULES", RESEARCH_ONLY_STATUS)
            else circuit_breaker
            if reason == "BLOCKED_CIRCUIT_BREAKER"
            else portfolio_gate
            if reason in ("BLOCKED_PORTFOLIO_RISK", "BLOCKED_STRESS_LOSS")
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

    eq_state = observe_equity(portfolio, conn, int(event_time_ms), prefer_live=prefer_live)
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

    eligibility = capital_eligibility(portfolio.config, trade)
    if not eligibility["eligible"]:
        mark_ignored(portfolio, conn, trade, RESEARCH_ONLY_STATUS,
                     execution=eligibility, event_time_ms=event_time_ms)
        return {"status": "research_only", "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]), "side": str(trade["side"]),
                "eligibility": eligibility}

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
    # P1.3a stress-loss-gate-v1: close-now daily loss and all-stops-gapped
    # drawdown, from the same equity snapshot. Only new entries pass here.
    stress_gate = stress_loss.stress_loss_gate(
        portfolio, conn, trade, int(event_time_ms), eq_state, cb_gate,
        max(0.0, balance * min(0.01, max(0.0, risk_fraction))
            * float(cb_gate.get("budget_multiplier", 1.0))))
    if not stress_gate["allowed"]:
        mark_ignored(portfolio, conn, trade, stress_loss.STATUS, gate=corr_gate,
                     portfolio_gate=stress_gate, circuit_breaker=cb_gate,
                     event_time_ms=event_time_ms)
        return {"status": "blocked_stress_loss", "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]), "side": str(trade["side"]),
                "stress_loss_gate": stress_gate}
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
    from config import LEARNING
    costs = getattr(portfolio, "learning_config", LEARNING)
    account_snapshot = {**eq_state,
        "reserved_margin_usdt": get_reserved_margin(portfolio, conn, int(event_time_ms)),
        "free_margin_usdt": max(0.0, balance - get_reserved_margin(
            portfolio, conn, int(event_time_ms))),
        "remaining_total_open_risk_usdt": risk_budget,
        "remaining_same_side_open_risk_usdt": risk_budget,
        "circuit_breaker": cb_gate}
    sizing, leverage_source = calculate_sizing(portfolio.config, costs, trade, account_snapshot)
    execution = {**sizing.execution, "sizing_version": sizing.sizing_version,
                 "risk_calculation": sizing.to_dict()}
    if sizing.status != "APPROVED":
        reason = ("REJECTED_NO_FREE_MARGIN" if sizing.status == "REJECTED_NO_FREE_MARGIN"
                  else "REJECTED_INVALID_GEOMETRY" if sizing.status == "REJECTED_INVALID_GEOMETRY"
                  else "REJECTED_EXCHANGE_RULES")
        mark_ignored(portfolio, conn, trade, reason, gate=corr_gate,
                     portfolio_gate=port_gate, execution=execution, circuit_breaker=cb_gate,
                     event_time_ms=event_time_ms)
        return {"status": "rejected_exchange_rules", "paper_trade_id": trade_id,
                "symbol": str(trade["symbol"]), "side": str(trade["side"]), "execution": execution}
    risk_budget = sizing.risk_budget_usdt
    requested_notional = sizing.execution["requested_notional_usdt"]
    requested_quantity = sizing.execution["requested_quantity"]
    filled_contracts = sizing.execution["filled_quantity"]
    notional = sizing.notional_usdt
    margin = sizing.margin_required_usdt
    quantity = sizing.quantity
    actual_risk = sizing.stop_risk_usdt
    estimated_costs = sizing.estimated_costs_usdt
    max_leverage = sizing.max_leverage_allowed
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
            requested_quantity,
            filled_contracts,
            sizing.execution_status,
            sizing.execution_reason,
            sizing.execution["fill_fraction"],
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
    account_ledger.record(
        conn, account_id=portfolio.account_id, kind="RESERVE", paper_trade_id=trade_id,
        occurred_at_ms=int(event_time_ms), known_at_ms=int(event_time_ms), source="portfolio_allocation",
        side=str(trade["side"]), strategy=_strategy(trade),
        metadata={"margin_usdt": margin, "risk_usdt": actual_risk})
    account_ledger.record(
        conn, account_id=portfolio.account_id, kind="FILL", paper_trade_id=trade_id,
        occurred_at_ms=int(event_time_ms), known_at_ms=int(event_time_ms), source="paper_fill",
        side=str(trade["side"]), quantity=_number(filled_contracts), price=entry,
        strategy=_strategy(trade),
        metadata={"notional_usdt": notional, "fill_model": trade["execution_model"]
                  if "execution_model" in trade.keys() else None})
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


def _prepaid_partial_fee(portfolio: Any, conn: Any, trade_id: str) -> Optional[float]:
    """Fee of the partial already booked at its own time (R2b), as a negative amount."""
    # A restart can change both fee flags. Only the immutable row proves payment.
    row = conn.execute(
        "SELECT SUM(amount_usdt) FROM paper_account_ledger "
        "WHERE account_id=? AND paper_trade_id=? AND kind='FEE' AND leg=?",
        (portfolio.account_id, trade_id, fill_fees.PARTIAL_LEG)).fetchone()
    return None if row[0] is None else float(row[0])


def settle(
    portfolio: Any, conn: Any, trade: Any, event_time_ms: int, *, known_at_ms: Optional[int] = None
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
    # R2b: a fee booked at the partial already moved the stored balance.
    paid = _prepaid_partial_fee(portfolio, conn, trade_id) if trusted else None
    prepaid = paid or 0.0
    balance_after = max(0.0, balance_before + net_pnl - prepaid)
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
    occurred = int(event_time_ms)
    common = dict(account_id=portfolio.account_id, paper_trade_id=trade_id,
                  occurred_at_ms=occurred, known_at_ms=known_at_ms if known_at_ms is not None else now_ms,
                  side=str(trade["side"]),
                  strategy=_strategy(trade))
    if trusted:
        account_ledger.record(conn, kind="PRICE_PNL", amount_usdt=gross_pnl,
                              source="tracker_exit", price=_number(trade["exit_price"]),
                              metadata={"gross_r": gross_r}, **common)
        funding_estimate = (funding_settlement.estimate_usdt(position, trade)
                            if funding_settlement.enabled(portfolio.config) else None)
        fees: list = []
        if fill_fees.enabled(portfolio.config):
            from config import LEARNING

            # fill-fees-v1: the exchange fee of each fill gets its own FEE row;
            # COSTS keeps the rest of the estimate, so the total is unchanged.
            fee_bps = float(getattr(getattr(portfolio, "learning_config", LEARNING), "fee_bps_per_side", 0.0))
            fees = fill_fees.fee_rows(position, trade, fee_bps, occurred)
        if paid is not None:
            fees = [row for row in fees if row["leg"] != fill_fees.PARTIAL_LEG]
        # Exclude the prepaid amount from residual COSTS even after fee-per-fill rollback.
        fee_total = prepaid + sum(row["amount_usdt"] for row in fees)
        at_partial = fill_fees.partial_fee_enabled(portfolio.config)
        for row in fees:
            when = occurred
            if at_partial and row["leg"] == fill_fees.PARTIAL_LEG:
                # R2b: the partial's fee belongs to its own time; booked there by
                # sync, or now if this close came in the same step.
                when = int(row["metadata"]["fill_time_ms"])
            account_ledger.record(conn, kind="FEE", leg=row["leg"], amount_usdt=row["amount_usdt"],
                                  source="fee_schedule_config", metadata=row["metadata"],
                                  **{**common, "occurred_at_ms": when,
                                     "price": row["price"], "quantity": row["quantity"]})
        cost_metadata: Dict[str, Any] = {"cost_r": cost_r}
        if fees or paid is not None:
            cost_metadata.update({"excludes_fees": True, "fees_usdt": fee_total})
        if funding_estimate is None:
            account_ledger.record(conn, kind="COSTS", amount_usdt=-cost_usdt - fee_total,
                                  source="tracker_cost_model_estimate",
                                  metadata=cost_metadata, **common)
        else:
            # funding-settlements-v1: the funding part of the estimate gets its
            # own row, so exchange settlements can replace exactly that part.
            account_ledger.record(conn, kind="COSTS", amount_usdt=-cost_usdt - funding_estimate - fee_total,
                                  source="tracker_cost_model_estimate",
                                  metadata={**cost_metadata, "excludes_funding": True}, **common)
            account_ledger.record(conn, kind="FUNDING", leg=funding_settlement.ESTIMATE_LEG,
                                  amount_usdt=funding_estimate,
                                  source="tracker_funding_estimate",
                                  metadata={"funding_cost_pct": _number(trade["funding_cost_pct"])},
                                  **common)
        clamp = balance_after - (balance_before + net_pnl - prepaid)
        if abs(clamp) > account_ledger.TOLERANCE_USDT:
            account_ledger.record(conn, kind="ADJUSTMENT", leg="balance_floor",
                                  amount_usdt=clamp, source="balance_floor_at_zero", **common)
    released_margin = _number(position["margin_usdt"])
    if released_margin is not None and margin_release.enabled(portfolio.config):
        # margin-release-v1: a partial already freed its share.
        released_margin *= 1.0 - margin_release.released_fraction(trade)
    account_ledger.record(conn, kind="RELEASE", source="portfolio_settle",
                          metadata={"margin_usdt": _number(position["margin_usdt"]),
                                    "released_margin_usdt": released_margin}, **common)
    account_ledger.record(conn, kind="SETTLE" if trusted else "VOID", source="portfolio_settle",
                          metadata={"tracker_exit_status": tracker_status,
                                    "net_pnl_usdt": net_pnl}, **common)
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
