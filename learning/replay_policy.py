"""Opt-in paper experiments. Never change the scanner's risk or cost configuration."""
from __future__ import annotations

from learning.partial_exit import exit_mode, FULL_AT_TP1, FULL_AT_TP2

POLICIES = {"cost_filter": ("target", "partial_then_entry")}


def validate(policy):
    for key, choices in POLICIES.items():
        if key in policy and policy[key] not in choices:
            raise ValueError("Invalid replay policy: " + key)


def exit_scenarios(trade, entry, stamp, costs):
    """Net R using executable prices, planned fractions and one hour of funding.

    This is a decision-time diagnostic. The matcher still sizes and rounds the
    actual partial, walks the book and charges funding over its observed lifetime.
    """
    side = trade["side"]
    sign = 1 if side == "LONG" else -1
    stop, first = float(trade["stop_loss"]), float(trade["take_profit_1"])
    risk = sign * (entry - stop)
    second = float(trade["take_profit_2"] or first)
    fraction = float(trade["partial_tp_fraction"])
    mode = exit_mode(fraction, trade["take_profit_2"] is not None, trade["exit_policy_version"])
    if mode == FULL_AT_TP1:
        fraction = 1.
    elif mode == FULL_AT_TP2:
        fraction = 0.
    if risk <= 0 or sign * (first-entry) <= 0 or sign * (second-first) < 0:
        return None
    funding = costs.funding_cost_pct(1., side=side,
        funding_rate=trade["funding_rate"], funding_rate_mean=trade["funding_rate_mean"],
        funding_interval_hours=trade["funding_interval_hours"],
        next_funding_time_ms=trade["next_funding_time_ms"],
        entry_time_ms=stamp, exit_time_ms=stamp + 3_600_000)
    per_side = (costs.fee_bps_per_side + costs.slippage_bps_per_side) / 10_000

    def net(exit_price):
        fees = (entry + exit_price) * per_side
        return (sign * (exit_price-entry) - fees - entry * funding / 100) / risk

    return {"stop": net(stop), "target": net(fraction*first + (1-fraction)*second),
            "partial_then_entry": net(fraction*first + (1-fraction)*entry)}
