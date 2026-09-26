"""Unified Risk Engine for Portfolio Position Sizing, Margin & Risk Management.

This module provides a unified risk calculator used by both Preview (Agent Wave
Tracker, Web Lab, CLI) and Paper Execution (PaperPortfolio._allocate).

Key principles:
1. Strict risk budgeting based on decision-time risk equity, not just initial capital.
2. Sizing formula incorporates adverse execution costs (round-trip fee + slippage):
       quantity = risk_budget / (stop_loss_per_unit + estimated_adverse_cost_per_unit)
3. Full separation of:
       - Realized balance
       - Equity (with unrealized PnL)
       - Risk equity (conservative base for sizing)
       - Reserved margin vs Free margin
       - Stop loss risk vs Adverse costs vs Total risk at stop
       - Maximum allowed leverage vs Effective leverage actually required
4. Exchange constraints (step size, min qty, min notional) never round quantity UP
   to exceed the risk budget.
5. Gross vs Net break-even price distinction.
6. Transparent risk warnings: stop orders cannot prevent gap/liquidity blackouts.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Dict, List, Optional, Tuple

from learning.execution_simulator import (
    ExecutionDecision,
    normalize_execution_rules,
    simulate_order_size,
)


@dataclass(frozen=True)
class RiskCalculationResult:
    """Detailed immutable breakdown of position sizing and portfolio risk."""

    status: str  # "APPROVED", "REJECTED_INVALID_GEOMETRY", "REJECTED_PORTFOLIO_RISK_LIMIT", etc.
    symbol: str
    side: str
    entry_price: float
    stop_loss: float
    
    # Capital and Equity state
    realized_balance_usdt: float
    equity_usdt: float
    risk_equity_usdt: float
    reserved_margin_usdt: float
    free_margin_usdt: float
    
    # Risk budget and per-unit metrics
    risk_budget_usdt: float
    stop_loss_per_unit: float
    estimated_adverse_cost_per_unit: float
    total_unit_risk_at_stop: float
    
    # Final approved position sizing
    quantity: float
    notional_usdt: float
    margin_required_usdt: float
    effective_leverage: float
    max_leverage_allowed: float
    
    # Risk breakdown in USDT
    stop_risk_usdt: float
    estimated_costs_usdt: float
    total_risk_at_stop_usdt: float
    risk_pct_of_equity: float
    
    # Exit benchmarks
    gross_breakeven_price: float
    net_breakeven_price: float
    
    # Execution audit and limitations
    execution_status: str
    execution_reason: str
    is_preview: bool
    reasons: List[str] = field(default_factory=list)
    limitations: str = (
        "Stop loss budget is an estimate based on continuous market assumptions. "
        "It does not guarantee protection against overnight gaps, exchange downtime, "
        "or extreme liquidity slippage."
    )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        return data


class RiskEngine:
    """Core mathematical engine for risk-managed position sizing."""

    @staticmethod
    def calculate_trade_risk(
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        account_snapshot: Dict[str, Any],
        risk_per_trade_pct: float = 1.0,
        max_margin_per_trade_pct: float = 1.0,
        max_leverage_allowed: float = 20.0,
        fee_bps_per_side: float = 4.0,
        slippage_bps_per_side: float = 2.0,
        funding_rate_estimate_pct: float = 0.0,
        exchange_rules: Optional[Dict[str, Any]] = None,
        visible_depth_notional: Optional[float] = None,
        max_depth_participation_pct: float = 1.0,
        is_preview: bool = False,
    ) -> RiskCalculationResult:
        """Calculates strict risk-budgeted position size and leverage.

        Args:
            symbol: Trading pair (e.g. 'BTC/USDT').
            side: 'LONG' or 'SHORT'.
            entry_price: Planned entry price.
            stop_loss: Hard stop-loss price.
            account_snapshot: Current state from PaperPortfolio.snapshot().
            risk_per_trade_pct: Max risk % of risk_equity per trade (e.g. 1.0).
            max_margin_per_trade_pct: Max margin % of risk_equity per trade (e.g. 1.0).
            max_leverage_allowed: Upper cap on leverage.
            fee_bps_per_side: Estimated taker/maker fee in bps (e.g. 4.0 bps = 0.04%).
            slippage_bps_per_side: Estimated slippage in bps.
            funding_rate_estimate_pct: Expected funding rate (conservative: never used to increase size).
            exchange_rules: Market filters (minQty, stepSize, minNotional, etc.).
            visible_depth_notional: Visible book depth on opposite side.
            max_depth_participation_pct: Ceiling on book depth consumption.
            is_preview: True if called for preview, False for execution.
        """
        side = str(side or "").upper()
        sym = str(symbol or "").upper()
        reasons: List[str] = []

        # 1. Geometry and numeric sanity validation
        try:
            entry = float(entry_price)
            stop = float(stop_loss)
        except (TypeError, ValueError):
            return RiskEngine._rejected(
                "REJECTED_INVALID_GEOMETRY",
                sym, side, 0.0, 0.0, account_snapshot,
                "Entry or stop loss is not a valid number",
                is_preview=is_preview,
            )

        if not math.isfinite(entry) or not math.isfinite(stop) or entry <= 0 or stop <= 0:
            return RiskEngine._rejected(
                "REJECTED_INVALID_GEOMETRY",
                sym, side, entry, stop, account_snapshot,
                "Prices must be finite and positive",
                is_preview=is_preview,
            )

        if side == "LONG" and stop >= entry:
            return RiskEngine._rejected(
                "REJECTED_INVALID_GEOMETRY",
                sym, side, entry, stop, account_snapshot,
                "LONG stop loss must be strictly below entry price",
                is_preview=is_preview,
            )
        elif side == "SHORT" and stop <= entry:
            return RiskEngine._rejected(
                "REJECTED_INVALID_GEOMETRY",
                sym, side, entry, stop, account_snapshot,
                "SHORT stop loss must be strictly above entry price",
                is_preview=is_preview,
            )

        stop_loss_per_unit = abs(entry - stop)
        if stop_loss_per_unit <= 1e-12:
            return RiskEngine._rejected(
                "REJECTED_INVALID_GEOMETRY",
                sym, side, entry, stop, account_snapshot,
                "Stop distance is virtually zero",
                is_preview=is_preview,
            )

        # 2. Extract account state
        realized_bal = float(account_snapshot.get("realized_balance_usdt", 0.0))
        equity = float(account_snapshot.get("equity_usdt", realized_bal))
        risk_equity = float(account_snapshot.get("risk_equity_usdt", realized_bal))
        reserved_margin = float(account_snapshot.get("reserved_margin_usdt", 0.0))
        free_margin = float(
            account_snapshot.get("free_margin_usdt", max(0.0, risk_equity - reserved_margin))
        )

        if risk_equity <= 0:
            return RiskEngine._rejected(
                "REJECTED_NO_RISK_EQUITY",
                sym, side, entry, stop, account_snapshot,
                "Risk equity is zero or negative",
                is_preview=is_preview,
            )

        # 3. Budget computation
        risk_pct = max(0.0, float(risk_per_trade_pct)) / 100.0
        base_budget = risk_equity * risk_pct

        # Portfolio aggregate and direction limits
        rem_total = float(
            account_snapshot.get("remaining_total_open_risk_usdt", base_budget)
        )
        rem_side = float(
            account_snapshot.get(
                "remaining_same_side_risk_usdt"
                if "remaining_same_side_risk_usdt" in account_snapshot
                else "remaining_same_side_open_risk_usdt",
                base_budget,
            )
        )

        risk_budget = min(base_budget, max(0.0, rem_total), max(0.0, rem_side))
        if risk_budget <= 1e-9:
            return RiskEngine._rejected(
                "BLOCKED_PORTFOLIO_RISK",
                sym, side, entry, stop, account_snapshot,
                "Open portfolio risk limit reached",
                is_preview=is_preview,
            )

        if risk_budget < base_budget - 1e-9:
            reasons.append(f"Risk scaled from {base_budget:.4f} to {risk_budget:.4f} by portfolio limits")

        # 4. Adverse Cost Modeling (round-trip fee + slippage)
        # Note: funding_rate_estimate_pct is only added if adverse (e.g. paying funding).
        # We NEVER use receiving funding to artificially increase position size!
        cost_bps = 2.0 * (float(fee_bps_per_side) + float(slippage_bps_per_side))
        if side == "LONG" and funding_rate_estimate_pct > 0:
            cost_bps += funding_rate_estimate_pct * 100.0
        elif side == "SHORT" and funding_rate_estimate_pct < 0:
            cost_bps += abs(funding_rate_estimate_pct) * 100.0

        estimated_adverse_cost_per_unit = entry * (cost_bps / 10000.0)
        total_unit_risk_at_stop = stop_loss_per_unit + estimated_adverse_cost_per_unit

        # Sizing formula: quantity = risk_budget / (stop_loss_per_unit + estimated_adverse_cost_per_unit)
        desired_quantity = risk_budget / total_unit_risk_at_stop
        desired_notional = desired_quantity * entry

        # 5. Margin and Leverage Caps
        margin_pct = max(0.0, float(max_margin_per_trade_pct)) / 100.0
        max_margin_budget = min(free_margin, risk_equity * margin_pct)
        if max_margin_budget <= 1e-9:
            return RiskEngine._rejected(
                "REJECTED_NO_FREE_MARGIN",
                sym, side, entry, stop, account_snapshot,
                "Insufficient free margin to collateralize trade",
                is_preview=is_preview,
            )

        hard_leverage_cap = max(1.0, float(max_leverage_allowed))
        max_notional_by_margin = max_margin_budget * hard_leverage_cap

        requested_notional = min(desired_notional, max_notional_by_margin)
        if requested_notional < desired_notional - 1e-9:
            reasons.append("Sizing constrained by margin/leverage cap")

        # 6. Exchange Rules & Liquidity Execution Simulation
        rules = normalize_execution_rules(exchange_rules)
        decision = simulate_order_size(
            requested_notional_usdt=requested_notional,
            reference_price=entry,
            rules=rules,
            visible_depth_notional_usdt=visible_depth_notional,
            max_depth_participation_pct=max_depth_participation_pct,
        )

        if decision.status == "REJECTED":
            return RiskEngine._rejected(
                f"REJECTED_{decision.reason.upper()}",
                sym, side, entry, stop, account_snapshot,
                f"Exchange rule rejection: {decision.reason}",
                is_preview=is_preview,
                execution_decision=decision,
            )

        approved_quantity = float(decision.base_quantity)
        approved_notional = float(decision.approved_notional_usdt)

        if approved_quantity <= 0 or approved_notional <= 0:
            return RiskEngine._rejected(
                "REJECTED_ZERO_QUANTITY",
                sym, side, entry, stop, account_snapshot,
                "Quantity rounded down to zero by step size",
                is_preview=is_preview,
                execution_decision=decision,
            )

        # 7. Recalculate true risk at stop after rounding
        stop_risk = approved_quantity * stop_loss_per_unit
        costs_risk = approved_quantity * estimated_adverse_cost_per_unit
        total_risk_at_stop = stop_risk + costs_risk

        # Double check: Never exceed risk budget (allow epsilon for float precision)
        if total_risk_at_stop > risk_budget + 1e-8:
            # Scale down one step if rounding error caused exceedance
            step = rules.get("quantity_step")
            if step and approved_quantity > step:
                approved_quantity -= step
                approved_notional = approved_quantity * entry
                stop_risk = approved_quantity * stop_loss_per_unit
                costs_risk = approved_quantity * estimated_adverse_cost_per_unit
                total_risk_at_stop = stop_risk + costs_risk

        # 8. Effective leverage & margin required (Do NOT default to max leverage!)
        # We allocate only the required leverage to fit within margin budget.
        # If notional <= max_margin_budget, we can safely run at 1.0x (unleveraged).
        if approved_notional <= max_margin_budget:
            effective_leverage = 1.0
            margin_required = approved_notional
        else:
            # We need leverage = notional / margin_budget, capped at hard_leverage_cap
            effective_leverage = min(hard_leverage_cap, approved_notional / max_margin_budget)
            # Round leverage to 2 decimals for clean reporting
            effective_leverage = max(1.0, math.ceil(effective_leverage * 100.0) / 100.0)
            margin_required = approved_notional / effective_leverage

        # 9. Breakeven calculations
        # Net breakeven covers entry and exit costs:
        cost_frac = cost_bps / 10000.0
        if side == "LONG":
            gross_be = entry
            # Net price required to cover round-trip fee: P_exit * (1 - fee) = P_entry * (1 + fee)
            net_be = entry * (1.0 + cost_frac)
        else:
            gross_be = entry
            net_be = entry * (1.0 - cost_frac)

        risk_pct_actual = (total_risk_at_stop / risk_equity * 100.0) if risk_equity > 0 else 0.0

        return RiskCalculationResult(
            status="APPROVED",
            symbol=sym,
            side=side,
            entry_price=entry,
            stop_loss=stop,
            realized_balance_usdt=realized_bal,
            equity_usdt=equity,
            risk_equity_usdt=risk_equity,
            reserved_margin_usdt=reserved_margin,
            free_margin_usdt=free_margin,
            risk_budget_usdt=round(risk_budget, 6),
            stop_loss_per_unit=round(stop_loss_per_unit, 8),
            estimated_adverse_cost_per_unit=round(estimated_adverse_cost_per_unit, 8),
            total_unit_risk_at_stop=round(total_unit_risk_at_stop, 8),
            quantity=round(approved_quantity, 8),
            notional_usdt=round(approved_notional, 6),
            margin_required_usdt=round(margin_required, 6),
            effective_leverage=round(effective_leverage, 2),
            max_leverage_allowed=hard_leverage_cap,
            stop_risk_usdt=round(stop_risk, 6),
            estimated_costs_usdt=round(costs_risk, 6),
            total_risk_at_stop_usdt=round(total_risk_at_stop, 6),
            risk_pct_of_equity=round(risk_pct_actual, 4),
            gross_breakeven_price=round(gross_be, 8),
            net_breakeven_price=round(net_be, 8),
            execution_status=decision.status,
            execution_reason=decision.reason,
            is_preview=is_preview,
            reasons=reasons,
        )

    @staticmethod
    def _rejected(
        status: str,
        symbol: str,
        side: str,
        entry: float,
        stop: float,
        account_snapshot: Dict[str, Any],
        reason_msg: str,
        *,
        is_preview: bool = False,
        execution_decision: Optional[ExecutionDecision] = None,
    ) -> RiskCalculationResult:
        realized_bal = float(account_snapshot.get("realized_balance_usdt", 0.0))
        equity = float(account_snapshot.get("equity_usdt", realized_bal))
        risk_equity = float(account_snapshot.get("risk_equity_usdt", realized_bal))
        reserved_margin = float(account_snapshot.get("reserved_margin_usdt", 0.0))
        free_margin = float(account_snapshot.get("free_margin_usdt", max(0.0, risk_equity - reserved_margin)))
        
        exec_status = execution_decision.status if execution_decision else "REJECTED"
        exec_reason = execution_decision.reason if execution_decision else reason_msg

        return RiskCalculationResult(
            status=status,
            symbol=symbol,
            side=side,
            entry_price=entry,
            stop_loss=stop,
            realized_balance_usdt=realized_bal,
            equity_usdt=equity,
            risk_equity_usdt=risk_equity,
            reserved_margin_usdt=reserved_margin,
            free_margin_usdt=free_margin,
            risk_budget_usdt=0.0,
            stop_loss_per_unit=abs(entry - stop) if entry and stop else 0.0,
            estimated_adverse_cost_per_unit=0.0,
            total_unit_risk_at_stop=0.0,
            quantity=0.0,
            notional_usdt=0.0,
            margin_required_usdt=0.0,
            effective_leverage=1.0,
            max_leverage_allowed=1.0,
            stop_risk_usdt=0.0,
            estimated_costs_usdt=0.0,
            total_risk_at_stop_usdt=0.0,
            risk_pct_of_equity=0.0,
            gross_breakeven_price=entry,
            net_breakeven_price=entry,
            execution_status=exec_status,
            execution_reason=exec_reason,
            is_preview=is_preview,
            reasons=[reason_msg],
        )
