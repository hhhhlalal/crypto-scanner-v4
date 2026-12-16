"""P1.3c · capital-levels-v1: the same paper book at different starting capital.

Two read-only checks, neither of which changes leverage:

* ``basket_leg_check`` splits ``capital × gross`` equally across a basket and
  rounds each leg down to the contract's quantity step, using the rules the
  caller supplies for that moment. A leg is tradeable only when the rounded
  quantity meets ``min_quantity`` and ``min_notional``. A symbol with no rules
  is reported as ``missing_rules``, never assumed tradeable. It also gives the
  smallest capital at which every leg clears the contract minimums at the
  same gross exposure.
* R9: every rule is checked with ``replay_inputs.rule_at`` at the decision
  time. A rule missing any contract field, its source, event, receipt or
  effective time, one received or effective after the decision, an expired or
  conflicting one, or a decision with no time, blocks its leg and the basket's
  minimum capital. Absent fields are never read as "no minimum".
  ``basket_leg_check_at`` resolves the rules from raw observations.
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

from learning.capture.replay_inputs import NUMERIC_RULES, rule_at
from learning.capture import replay_inputs as _inputs
from learning.sources.contract_identity import contract_identity, identity_mismatch, same_contract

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
    """Smallest notional a single leg can hold under these contract rules.

    R9: every contract field must be present and positive; a missing minimum is
    unknown, not zero, so the answer is then None.
    """
    step = _positive(rules.get("quantity_step"))
    contract = _positive(rules.get("contract_size"))
    min_qty = _positive(rules.get("min_quantity"))
    min_notional = _positive(rules.get("min_notional"))
    if None in (step, contract, min_qty, min_notional) or _positive(price) is None:
        return None
    unit = float(price) * contract
    quantity = _round_up(max(min_qty, min_notional / unit), step)
    return quantity * unit


IDENTITY_REASONS = ("missing_identity", "unidentified_contract", "wrong_exchange",
                    "wrong_symbol", "wrong_contract_type")
_BLOCKED = ("missing_rules", "missing_price", "invalid_rule", "no_visible_rule",
            "conflicting_rules", "expired_rule", "missing_decision_time", *IDENTITY_REASONS)


def check_contract_rule(symbol: str, rules: Mapping[str, Any], as_of_ms: Optional[int], *,
                        exchange: Optional[str] = None):
    """R9: re-check a supplied rule with ``rule_at`` at the decision time.

    Returns ``(rule, reason, fields)``; ``rule`` is None when capital must not be
    confirmed. A rule resolved earlier carries its own ``as_of_ms``. When the
    rule also carries ``observations`` (the raw captures it came from),
    ``rule_at`` must resolve them at the same time to the same contract fields,
    otherwise the reason is ``conflicting_rules``. Shared by the basket check and
    the paper capital gate (``capital_eligibility``).

    contract-identity-v1: with ``exchange`` (the trade's own venue) the rule must
    name its exchange and symbol, and they must be the trade's contract:
    ``wrong_exchange``, ``wrong_symbol``, ``wrong_contract_type``,
    ``missing_identity`` or ``unidentified_contract`` otherwise. The rule's own
    names are never used to confirm themselves. Without ``exchange`` (a basket
    sized on one venue's rules) only the symbol is compared, as before.
    """
    if not rules:
        return None, "missing_rules", []
    # A known identity conflict outranks absent sizing data or a missing clock.
    # A partial identity may disprove a match, but never confirms it.
    expected = contract_identity(exchange, symbol) if exchange is not None else None
    if expected is not None:
        probe_venue = rules.get("exchange") or exchange
        probe_name = rules.get("symbol") or symbol
        found = contract_identity(probe_venue, probe_name, rules)
        if found is None:
            return None, "unidentified_contract", ["exchange", "symbol", "market_type", "settle"]
        problem = identity_mismatch(expected, found)
        if problem:
            return None, problem, {"wrong_exchange": ["exchange"], "wrong_symbol": ["symbol"]}.get(
                problem, ["market_type", "settle"])
    decision = as_of_ms if as_of_ms is not None else rules.get("as_of_ms")
    if isinstance(decision, bool) or not isinstance(decision, int) or decision < 0:
        return None, "missing_decision_time", ["as_of_ms"]
    if not _inputs._text(symbol):
        return None, "missing_identity", ["trade.symbol"]
    # List every absent field at once, so the report names all that is missing.
    absent = {key for key in NUMERIC_RULES if not _inputs._positive(rules.get(key))}
    absent.update(key for key in ("event_ms", "received_ms", "effective_at_ms")
                  if not _inputs._stamp(rules.get(key)))
    if not _inputs._text(rules.get("source")):
        absent.add("source")
    if exchange is not None:
        # The rule must name its own contract; the trade's name is never lent to it.
        absent.update(key for key in ("exchange", "symbol") if not _inputs._text(rules.get(key)))
        if absent:
            return None, ("missing_identity" if absent <= {"exchange", "symbol"} else "invalid_rule"), sorted(absent)
        if not _inputs._text(exchange):
            return None, "missing_identity", ["trade.exchange"]
        if expected is None:
            return None, "unidentified_contract", ["trade.exchange", "trade.symbol"]
        venue, name = rules["exchange"], rules["symbol"]
    else:
        venue = rules.get("exchange") or "unspecified"
        name = rules.get("symbol", symbol)
        if not _inputs._text(name) or not same_contract(venue, symbol, venue, name, rules):
            return None, "invalid_rule", ["symbol"]
        if absent:
            return None, "invalid_rule", sorted(absent)
    top = {key: value for key, value in rules.items() if key != "observations"}
    row = dict(top, kind="rule", exchange=venue, symbol=name)
    found = rule_at([row], exchange=venue, symbol=name, as_of_ms=decision)
    if found["rule"] is None or "observations" not in rules:
        return found["rule"], found["reason"], list(found["fields"])
    observations = rules.get("observations")
    if not isinstance(observations, list) or not all(isinstance(o, Mapping) for o in observations):
        return None, "invalid_rule", ["observations"]
    if exchange is not None:
        # Each raw capture names its own contract; one without a name does not count.
        rows = [dict(o, kind="rule") for o in observations]
    else:
        rows = [dict(o, kind="rule", exchange=o.get("exchange") or venue,
                     symbol=o.get("symbol", name)) for o in observations]
    seen = rule_at(rows, exchange=venue, symbol=name, as_of_ms=decision)
    if seen["rule"] is None:
        return None, seen["reason"], list(seen["fields"])
    differ = [key for key in NUMERIC_RULES if seen["rule"][key] != found["rule"][key]]
    if differ:
        return None, "conflicting_rules", differ
    return found["rule"], None, []


_checked_rule = check_contract_rule


def basket_leg_check_at(capital_usdt: float, prices: Mapping[str, float],
                        observations: Iterable[Mapping[str, Any]], *, exchange: str,
                        as_of_ms: int, gross: float = 1.0) -> Dict[str, Any]:
    """R9: resolve each symbol's rule with ``rule_at`` from raw observations, then check.

    Every symbol stays in the report; one without a usable rule keeps the
    ``rule_at`` reason and blocks the minimum capital for the whole basket.
    """
    rows = list(observations)
    resolved: Dict[str, Dict[str, Any]] = {}
    refused: Dict[str, Dict[str, Any]] = {}
    for symbol in prices:
        found = rule_at(rows, exchange=exchange, symbol=symbol, as_of_ms=as_of_ms)
        if found["rule"]:
            resolved[symbol] = found["rule"]
        else:
            refused[symbol] = found
    report = basket_leg_check(capital_usdt, prices, resolved, gross=gross, as_of_ms=as_of_ms,
                              exchange=exchange)
    for leg in report["legs"]:
        found = refused.get(leg["symbol"])
        if found:
            leg.update(reason=found["reason"], rule_fields=found["fields"],
                       rule_sources=found["sources"])
            report["untradeable"][leg["symbol"]] = found["reason"]
    return report


def basket_leg_check(capital_usdt: float, prices: Mapping[str, float],
                     rules_by_symbol: Mapping[str, Mapping[str, Any]], *,
                     gross: float = 1.0, as_of_ms: Optional[int] = None,
                     exchange: Optional[str] = None) -> Dict[str, Any]:
    """Size every leg on its own contract rule.

    ``exchange`` is the venue the basket trades on. With it each rule must name
    that venue and the leg's contract (contract-identity-v1); without it only
    the symbol is compared and the report says ``venue_checked: False``.
    """
    symbols = sorted(prices)
    if not symbols or capital_usdt <= 0 or gross <= 0:
        raise ValueError("basket_leg_check needs symbols, positive capital and positive gross")
    target = float(capital_usdt) * float(gross) / len(symbols)
    legs: List[Dict[str, Any]] = []
    needed: List[float] = []
    for symbol in symbols:
        price = _positive(prices[symbol])
        supplied = rules_by_symbol.get(symbol) or {}
        rules, problem, fields = _checked_rule(symbol, supplied, as_of_ms, exchange=exchange)
        leg: Dict[str, Any] = {"symbol": symbol, "price": price, "target_notional_usdt": target,
                               "rules_source": (rules or {}).get("source"),
                               "rules_received_ms": (rules or {}).get("received_ms"),
                               "rules_effective_at_ms": (rules or {}).get("effective_at_ms"),
                               "rules_as_of_ms": (rules or {}).get("as_of_ms")}
        if rules is None or price is None:
            leg.update(tradeable=False, reason=problem or "missing_price", rule_fields=fields,
                       quantity=None, notional_usdt=0.0)
            legs.append(leg)
            continue
        step = float(rules["quantity_step"])
        # R9: rule_at guarantees every field is positive, so no default stands in.
        contract = float(rules["contract_size"])
        quantity = _round_down(target / (price * contract), step)
        notional = quantity * price * contract
        min_qty = float(rules["min_quantity"])
        min_notional = float(rules["min_notional"])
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
    missing = [leg["symbol"] for leg in legs if leg["reason"] in _BLOCKED]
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
        # Chỉ tính được khi mọi mã có rule đủ trường, đã biết và đang hiệu lực; thiếu thì không đoán.
        "minimum_capital_for_all_legs_usdt": max(needed) if needed and not missing else None,
        "leverage_changed": False,
        "venue_checked": exchange is not None,
    }


def compare_capital_levels(events: Iterable[Mapping[str, Any]], contract: Mapping[str, Any],
                           levels: Iterable[float], *, output_directory: Any) -> Dict[str, Any]:
    """Run the funded replay once per capital level; only the starting balance changes."""
    from learning.research.economic_portfolio import replay_portfolios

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
