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
from typing import Any, Dict, List, Optional

from learning.portfolio.perpetual_risk import (
    isolated_liquidation_price,
    min_margin_fraction_for_stop,
    stop_before_liquidation,
)
from learning.execution.simulator import (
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
    execution: Dict[str, Any] = field(default_factory=dict)
    sizing_version: str = "single-entry-risk-v2"
    # Giá thanh lý isolated ước tính và tỉ lệ maintenance đã dùng (None nếu tắt).
    liquidation_price: Optional[float] = None
    maintenance_margin_rate: Optional[float] = None
    limitations: str = (
        "Stop loss budget is an estimate based on continuous market assumptions. "
        "It does not guarantee protection against overnight gaps, exchange downtime, "
        "or extreme liquidity slippage."
    )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        return data


def _finite(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a financial number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Financial numbers must be finite")
    return number


class RiskEngine:
    """Pure sizing shared by agent preview and transactional paper allocation."""

    @staticmethod
    def calculate_trade_risk(
        *, symbol, side, entry_price, stop_loss, account_snapshot,
        risk_per_trade_pct=1.0, max_margin_per_trade_pct=1.0,
        max_leverage_allowed=20.0, fee_bps_per_side=4.0,
        slippage_bps_per_side=2.0, funding_rate_estimate_pct=0.0,
        funding_bps_per_8h=0.0, holding_hours=0.0,
        spread_bps_at_signal=0.0, execution_model="bid-ask-single-entry-v1",
        budget_multiplier=1.0, exchange_rules=None, visible_depth_notional=None,
        max_depth_participation_pct=1.0, is_preview=False,
        maintenance_margin_rate_pct=None, liquidation_buffer_bps=0.0,
    ) -> RiskCalculationResult:
        """Reserve exit fees at stop, horizon funding and legacy spread.

        Bid/ask fills already include spread. Funding reserve never increases
        quantity through an assumed credit. Results retain unrounded economic
        values; rounding belongs to presentation, not the ledger.
        """
        side, symbol = str(side or "").upper(), str(symbol or "").upper()
        reject = lambda status, reason, decision=None: RiskEngine._rejected(
            status, symbol, side, entry_price, stop_loss, account_snapshot,
            reason, is_preview=is_preview, execution_decision=decision)
        try:
            entry, stop = _finite(entry_price), _finite(stop_loss)
            if (side not in {"LONG", "SHORT"} or entry <= 0 or stop <= 0
                    or (side == "LONG" and stop >= entry)
                    or (side == "SHORT" and stop <= entry)):
                raise ValueError("Stop must be on the loss side of entry")
        except (TypeError, ValueError, OverflowError):
            return reject("REJECTED_INVALID_GEOMETRY", "Invalid side, entry or stop")
        try:
            realized = _finite(account_snapshot.get("realized_balance_usdt", 0))
            equity = _finite(account_snapshot.get("equity_usdt", realized))
            risk_equity = _finite(account_snapshot.get("risk_equity_usdt", realized))
            reserved = _finite(account_snapshot.get("reserved_margin_usdt", 0))
            free = _finite(account_snapshot.get("free_margin_usdt",
                account_snapshot.get("free_balance_usdt", max(0, risk_equity-reserved))))
            risk_pct, margin_pct, leverage = map(_finite, (risk_per_trade_pct,
                max_margin_per_trade_pct, max_leverage_allowed))
            multiplier = _finite(budget_multiplier)
            fee, slip, funding, hours, spread, rate = map(_finite, (fee_bps_per_side,
                slippage_bps_per_side, funding_bps_per_8h, holding_hours,
                spread_bps_at_signal, funding_rate_estimate_pct))
            participation = _finite(max_depth_participation_pct)
            if (reserved < 0 or free < 0 or not 0 <= risk_pct <= 100
                    or not 0 <= margin_pct <= 100 or leverage < 1
                    or not 0 <= multiplier <= 1 or min(fee, slip, funding, hours, spread) < 0
                    or not 0 < participation <= 100):
                raise ValueError("Invalid risk, cost, margin or leverage input")
            if visible_depth_notional is not None and _finite(visible_depth_notional) <= 0:
                raise ValueError("Visible depth must be positive when supplied")
            base_budget = max(0, risk_equity) * min(1.0, risk_pct)/100 * multiplier
            total = _finite(account_snapshot.get("remaining_total_open_risk_usdt", base_budget))
            same_side = _finite(account_snapshot.get("remaining_same_side_risk_usdt",
                account_snapshot.get("remaining_same_side_open_risk_usdt", base_budget)))
            if min(total, same_side) < 0:
                raise ValueError("Invalid remaining risk")
        except (AttributeError, TypeError, ValueError, OverflowError):
            return reject("REJECTED_INVALID_INPUT", "Invalid account, cost or sizing inputs")
        if risk_equity <= 0 or account_snapshot.get("missing_marks", 0):
            return reject("REJECTED_NO_RISK_EQUITY", "Missing marks or no usable risk equity")
        budget = min(base_budget, total, same_side)
        if budget <= 0:
            return reject("BLOCKED_PORTFOLIO_RISK", "No remaining risk budget")
        free = min(free, max(0, risk_equity-reserved))
        margin_budget = min(free, risk_equity * margin_pct/100)
        if margin_budget <= 0:
            return reject("REJECTED_NO_FREE_MARGIN", "No free margin budget")

        per_side = (fee + slip)/10000
        funding_fraction = funding/10000 * hours/8
        funding_fraction += max(0, rate if side == "LONG" else -rate)/100
        extra = funding_fraction + (spread/10000 if execution_model != "bid-ask-single-entry-v1" else 0)
        # Same per-unit reserve used for quantity, risk caps and the ledger.
        unit_cost = (entry + stop)*per_side + entry*extra
        unit_stop = abs(entry-stop)
        desired = budget/(unit_stop+unit_cost)*entry
        requested = min(desired, margin_budget*leverage)
        # Isolated margin phải đủ để giá thanh lý nằm sau stop; nếu không, vị
        # thế bị thanh lý trước khi SL được tính tới.
        liq_rate = None
        min_margin_fraction = 0.0
        if maintenance_margin_rate_pct is not None:
            try:
                liq_rate = _finite(maintenance_margin_rate_pct)/100
                buffer = _finite(liquidation_buffer_bps)/10000
                if not 0 <= liq_rate < 1 or buffer < 0:
                    raise ValueError
                min_margin_fraction = min_margin_fraction_for_stop(unit_stop/entry, liq_rate, buffer)
            except (TypeError, ValueError, OverflowError):
                return reject("REJECTED_INVALID_INPUT", "Invalid maintenance margin input")
            if min_margin_fraction > 0:
                requested = min(requested, margin_budget/min_margin_fraction)
        if not all(math.isfinite(v) for v in (unit_cost, desired, requested)) or per_side >= 1:
            return reject("REJECTED_INVALID_INPUT", "Unsupported cost magnitude")
        rules = normalize_execution_rules(exchange_rules)
        contract_price = entry * rules["contract_size"]
        if not math.isfinite(contract_price) or contract_price <= 0:
            return reject("REJECTED_INVALID_INPUT", "Unsupported contract price magnitude")
        decision = simulate_order_size(requested_notional_usdt=requested,
            reference_price=entry, rules=rules,
            visible_depth_notional_usdt=visible_depth_notional,
            max_depth_participation_pct=participation)
        if decision.status == "REJECTED":
            return reject("REJECTED_" + decision.reason.upper(), decision.reason, decision)
        quantity, notional = decision.base_quantity, decision.approved_notional_usdt
        stop_risk, costs = quantity*unit_stop, quantity*unit_cost
        if (not all(math.isfinite(v) for v in (quantity, notional, stop_risk, costs))
                or stop_risk+costs > budget+1e-9 or notional > margin_budget*leverage+1e-9):
            return reject("REJECTED_RISK_OVERFLOW", "Rounded size exceeds a financial cap", decision)
        effective = max(1.0, notional/margin_budget)
        if min_margin_fraction > 0:
            effective = max(1.0, min(effective, 1.0/min_margin_fraction))
        margin = notional/effective
        liquidation_price = (isolated_liquidation_price(side, entry, quantity, margin, liq_rate)
                             if liq_rate is not None and quantity > 0 else None)
        if liq_rate is not None and not stop_before_liquidation(side, stop, liquidation_price):
            return reject("REJECTED_LIQUIDATION_BEFORE_STOP",
                          "Isolated margin would liquidate before the stop", decision)
        net_be = (entry*(1+per_side+extra)/(1-per_side) if side == "LONG"
                  else entry*(1-per_side-extra)/(1+per_side))
        if not math.isfinite(net_be) or net_be <= 0:
            return reject("REJECTED_INVALID_INPUT", "No positive net break-even price", decision)
        reasons = []
        if budget < base_budget: reasons.append("Portfolio risk budget reduced")
        if requested < desired: reasons.append("Sizing constrained by margin/leverage cap")
        if min_margin_fraction > 0 and margin_budget/min_margin_fraction < desired:
            reasons.append("Sizing constrained so liquidation stays beyond the stop")
        return RiskCalculationResult(status="APPROVED", symbol=symbol, side=side,
            entry_price=entry, stop_loss=stop, realized_balance_usdt=realized,
            equity_usdt=equity, risk_equity_usdt=risk_equity,
            reserved_margin_usdt=reserved, free_margin_usdt=free,
            risk_budget_usdt=budget, stop_loss_per_unit=unit_stop,
            estimated_adverse_cost_per_unit=unit_cost,
            total_unit_risk_at_stop=unit_stop+unit_cost, quantity=quantity,
            notional_usdt=notional, margin_required_usdt=margin,
            effective_leverage=effective, max_leverage_allowed=leverage,
            stop_risk_usdt=stop_risk, estimated_costs_usdt=costs,
            total_risk_at_stop_usdt=stop_risk+costs,
            risk_pct_of_equity=(stop_risk+costs)/risk_equity*100,
            gross_breakeven_price=entry, net_breakeven_price=net_be,
            execution_status=decision.status, execution_reason=decision.reason,
            is_preview=is_preview, reasons=reasons, execution=decision.to_dict(),
            liquidation_price=liquidation_price,
            maintenance_margin_rate=liq_rate)

    @staticmethod
    def _rejected(status, symbol, side, entry, stop, account_snapshot, reason_msg,
                  *, is_preview=False, execution_decision=None):
        def safe(value):
            try: return _finite(value)
            except (TypeError, ValueError, OverflowError): return 0.0
        account = account_snapshot if isinstance(account_snapshot, dict) else {}
        entry, stop = safe(entry), safe(stop)
        realized = safe(account.get("realized_balance_usdt", 0))
        equity = safe(account.get("equity_usdt", realized))
        risk_equity = safe(account.get("risk_equity_usdt", realized))
        reserved = safe(account.get("reserved_margin_usdt", 0))
        free = safe(account.get("free_margin_usdt", account.get("free_balance_usdt", 0)))
        return RiskCalculationResult(status=status, symbol=symbol, side=side,
            entry_price=entry, stop_loss=stop, realized_balance_usdt=realized,
            equity_usdt=equity, risk_equity_usdt=risk_equity,
            reserved_margin_usdt=reserved, free_margin_usdt=free,
            risk_budget_usdt=0, stop_loss_per_unit=abs(entry-stop),
            estimated_adverse_cost_per_unit=0, total_unit_risk_at_stop=0,
            quantity=0, notional_usdt=0, margin_required_usdt=0,
            effective_leverage=1, max_leverage_allowed=1, stop_risk_usdt=0,
            estimated_costs_usdt=0, total_risk_at_stop_usdt=0, risk_pct_of_equity=0,
            gross_breakeven_price=entry, net_breakeven_price=entry,
            execution_status=execution_decision.status if execution_decision else "REJECTED",
            execution_reason=execution_decision.reason if execution_decision else reason_msg,
            is_preview=is_preview, reasons=[reason_msg],
            execution=execution_decision.to_dict() if execution_decision else {})
