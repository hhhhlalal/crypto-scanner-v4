"""Read-only SCALP admission checks. Only the allocator can commit PAPER capital."""

import json

from learning.execution.simulator import simulate_order_size
from learning.portfolio.capital_eligibility import capital_eligibility
from learning.portfolio.equity import equity_state
from learning.portfolio.sizing import calculate_sizing


def preview(tracker, conn, trade):
    """Rule out impossible orders without treating changing depth as a fixed constraint."""
    portfolio = tracker.portfolio
    check = capital_eligibility(portfolio.config, trade)
    # A missing book may be supplied by the executable quote. Unknown rules
    # and stale signals remain observable in the research population.
    issues = [r for r in check["reasons"] if r != "missing_fill_side_depth"]
    if issues:
        return {"status": "unverified", "reason": ",".join(issues)}
    low, high = trade["entry_low"], trade["entry_high"]
    account = equity_state(portfolio, conn, trade["signal_decided_at_ms"])
    # The near-stop edge maximizes the risk-limited notional on either side.
    # Ignore transient liquidity. The matcher tests the actual executable depth.
    candidate = dict(trade, planned_entry=low if trade["side"] == "LONG" else high,
                     ask_depth_notional_at_signal=None, bid_depth_notional_at_signal=None)
    size, _ = calculate_sizing(portfolio.config, tracker.learning_config, candidate, account, is_preview=True)
    cap = size.execution.get("requested_notional_usdt")
    if not cap:
        return {"status": "unverified", "reason": size.status}
    rules = size.execution["rules"]
    # Max contracts at the lowest price, then value them at the highest price.
    # This is an upper bound even when a step changes inside the entry zone.
    bound = simulate_order_size(requested_notional_usdt=cap, reference_price=low,
                                rules={**rules, "min_notional": None})
    reason = None
    if bound.status == "REJECTED":
        reason = bound.reason
    elif min(cap, rules["max_notional"] or cap, bound.base_quantity * high) + 1e-12 < rules["min_notional"]:
        reason = "below_min_notional"
    return {"status": "rejected" if reason else "pending_quote", "reason": reason,
            "notional_cap_usdt": cap, "min_notional": rules["min_notional"]}


def thin_quote(trade, price, depth, participation):
    """Can even the entire participation allowance reach the exchange minimum?"""
    if depth is None or depth <= 0:
        return "no_fill_side_depth"
    if participation <= 0:
        return None
    cap = depth * min(100., participation) / 100.
    decision = simulate_order_size(requested_notional_usdt=cap, reference_price=price,
                                   rules=json.loads(trade["exchange_rules_json"]))
    return decision.reason if decision.status == "REJECTED" else None
