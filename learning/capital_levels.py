"""P1.3c · capital-levels-v1: the same paper book at different starting capital.

Two read-only checks, neither of which changes leverage:

* ``basket_leg_check`` splits ``capital × gross`` equally across a basket and
  rounds each leg down to the contract's quantity step, using the rules the
  caller supplies for that moment. A leg is tradeable only when the rounded
  quantity meets ``min_quantity`` and ``min_notional``. A symbol with no rules
  is reported as ``missing_rules``, never assumed tradeable. It also gives the
  smallest capital at which every leg clears the contract minimums at the
  same gross exposure.
* ``compare_capital_levels`` runs the funded paper replay once per capital
  level on the same events, costs and limits, changing only
  ``initial_balance_usdt``, and lists money, drawdown and how many
  opportunities each level could not fund.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

VERSION = "capital-levels-v1"
DEFAULT_CAPITAL_USDT = 100.0
_EPS = 1e-12


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _round_down(quantity: float, step: float) -> float:
    return math.floor(quantity / step + 1e-9) * step


def _round_up(quantity: float, step: float) -> float:
    return math.ceil(quantity / step - 1e-9) * step


def leg_minimum_notional(price: float, rules: Mapping[str, Any]) -> Optional[float]:
    """Smallest notional a single leg can hold under these contract rules."""
    step = _positive(rules.get("quantity_step"))
    if step is None or _positive(price) is None:
        return None
    contract = _positive(rules.get("contract_size")) or 1.0
    unit = float(price) * contract
    min_qty = _positive(rules.get("min_quantity")) or step
    min_notional = _positive(rules.get("min_notional")) or 0.0
    quantity = _round_up(max(min_qty, min_notional / unit), step)
    return quantity * unit


def basket_leg_check(capital_usdt: float, prices: Mapping[str, float],
                     rules_by_symbol: Mapping[str, Mapping[str, Any]], *,
                     gross: float = 1.0, as_of_ms: Optional[int] = None) -> Dict[str, Any]:
    symbols = sorted(prices)
    if not symbols or capital_usdt <= 0 or gross <= 0:
        raise ValueError("basket_leg_check needs symbols, positive capital and positive gross")
    target = float(capital_usdt) * float(gross) / len(symbols)
    legs: List[Dict[str, Any]] = []
    needed: List[float] = []
    for symbol in symbols:
        price = _positive(prices[symbol])
        rules = rules_by_symbol.get(symbol) or {}
        step = _positive(rules.get("quantity_step"))
        leg: Dict[str, Any] = {"symbol": symbol, "price": price, "target_notional_usdt": target,
                               "rules_source": rules.get("source"),
                               "rules_as_of_ms": rules.get("as_of_ms")}
        if price is None or step is None:
            leg.update(tradeable=False, reason="missing_rules" if step is None else "missing_price",
                       quantity=None, notional_usdt=0.0)
            legs.append(leg)
            continue
        contract = _positive(rules.get("contract_size")) or 1.0
        quantity = _round_down(target / (price * contract), step)
        notional = quantity * price * contract
        min_qty = _positive(rules.get("min_quantity")) or step
        min_notional = _positive(rules.get("min_notional")) or 0.0
        reason = None
        if quantity + _EPS < min_qty:
            reason = "below_min_quantity"
        elif notional + _EPS < min_notional:
            reason = "below_min_notional"
        minimum = leg_minimum_notional(price, rules)
        needed.append(minimum * len(symbols) / float(gross))
        leg.update(tradeable=reason is None, reason=reason, quantity=quantity,
                   notional_usdt=notional if reason is None else 0.0,
                   rounding_drift_pct=(notional - target) / target * 100.0,
                   leg_minimum_notional_usdt=minimum)
        legs.append(leg)
    tradeable = [leg for leg in legs if leg["tradeable"]]
    missing = [leg["symbol"] for leg in legs if leg["reason"] in ("missing_rules", "missing_price")]
    held = sum(leg["notional_usdt"] for leg in tradeable)
    return {
        "version": VERSION, "as_of_ms": as_of_ms, "capital_usdt": float(capital_usdt),
        "gross": float(gross), "legs": legs, "symbols": len(symbols),
        "target_leg_notional_usdt": target,
        "tradeable_legs": len(tradeable),
        "untradeable": {leg["symbol"]: leg["reason"] for leg in legs if not leg["tradeable"]},
        "missing_rules_or_price": missing,
        "held_gross": held / float(capital_usdt),
        "target_gross": float(gross),
        # Chỉ tính được khi mọi mã có rule; thiếu rule thì không đoán.
        "minimum_capital_for_all_legs_usdt": max(needed) if needed and not missing else None,
        "leverage_changed": False,
    }


def compare_capital_levels(events: Iterable[Mapping[str, Any]], contract: Mapping[str, Any],
                           levels: Iterable[float], *, output_directory: Any) -> Dict[str, Any]:
    """Run the funded replay once per capital level; only the starting balance changes."""
    from learning.economic_portfolio import replay_portfolios

    events = list(events)
    locked = copy.deepcopy(dict(contract))
    configs = locked.setdefault("configs", {})
    portfolio = configs.setdefault("portfolio", {})
    default = float(portfolio.get("initial_balance_usdt", DEFAULT_CAPITAL_USDT))
    chosen = sorted({default, *(float(level) for level in levels)})
    if any(level <= 0 for level in chosen):
        raise ValueError("capital levels must be positive")
    rows = []
    for level in chosen:
        variant = copy.deepcopy(locked)
        variant["configs"]["portfolio"]["initial_balance_usdt"] = level
        report = replay_portfolios(events, output_directory=Path(output_directory) / f"capital_{level:g}",
                                   baseline={}, candidate={}, contract=variant)
        branch = report["branches"]["baseline"]
        metrics = branch["metrics"]
        counts = branch.get("opportunity_accounting", {}).get("counts", {})
        refusals: Dict[str, int] = {}
        for row in branch["ledger"]:
            status = row.get("allocation_status")
            if status not in ("OPEN", "CLOSED"):
                refusals[status] = refusals.get(status, 0) + 1
        rows.append({
            "capital_usdt": level, "is_default": level == default,
            "net_pnl_usdt": metrics["net_pnl_usdt"], "return_pct": metrics["return_pct"],
            "max_drawdown_pct": metrics["max_drawdown_pct"],
            "funded_fills": metrics["funded_fills"], "virtual_fills": metrics["virtual_fills"],
            "allocation_rate": metrics["allocation_rate"], "net_cost_usdt": metrics["net_cost_usdt"],
            "refusals": dict(sorted(refusals.items())), "opportunity_states": counts,
            "money_reconciled": branch.get("money_reconciliation", {}).get("ok"),
        })
    return {"version": VERSION, "default_capital_usdt": default, "levels": rows,
            "only_changed": "portfolio.initial_balance_usdt", "leverage_changed": False}
