"""Opt-in paper experiments. Never change the scanner's risk or cost configuration."""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from learning.execution.partial_exit import exit_mode, FULL_AT_TP1, FULL_AT_TP2

POLICIES = {"cost_filter": ("target", "partial_then_entry"),
            "entry_filter": ("cancel_on_stop", "next_1m_break"),
            "stop_rule": ("structure",),
            "exit_rule": ("full_tp1", "stall_5m", "trail_after_tp1"),
            "regime_filter": ("method_alignment",)}


def regime_block(event):
    """Use the original two axes. Never infer direction from the trade result."""
    from learning.regime import alignment_for_side, effective_regime_version
    state = event.get("regime_snapshot") or {}
    if (not isinstance(state, dict) or state.get("regime_version") != effective_regime_version()
            or state.get("volatility_regime") not in ("LOW_VOL", "NORMAL_VOL", "HIGH_VOL")):
        return "missing_regime_snapshot"
    if state["volatility_regime"] == "HIGH_VOL":
        return "high_volatility"
    trend = state.get("trend_regime")
    if event.get("method") == "sweep_reclaim":
        return None if trend == "RANGE" else "outside_range"
    if event.get("method") not in ("breakout_retest", "order_flow", "scalp_rsi"):
        return "unsupported_regime_method"
    side = (event.get("plan") or {}).get("side")
    return None if alignment_for_side(trend, side) == "WITH_TREND" else "not_with_trend"


def validate(policy):
    if policy.get("stop_rule") and policy.get("geometry_key"):
        raise ValueError("Select only one source of stop geometry")
    if policy.get("entry_filter") == "next_1m_break" and policy.get("batch_window_ms"):
        raise ValueError("Test ranking and next-candle confirmation separately")
    for key, choices in POLICIES.items():
        if key in policy and policy[key] not in choices:
            raise ValueError("Invalid replay policy: " + key)


def structure_plan(event):
    """Keep the original targets and let the common allocator re-size the risk."""
    from learning.features.candle_context import closed_context
    context = closed_context(event.get("history"), event.get("event_ms"))
    meta = event.get("metadata", {})
    tick = (meta.get("execution_rules") or {}).get("price_tick")
    spread = meta.get("spread_bps")
    if not context or not all(type(x) in (int, float) and math.isfinite(x) for x in (tick, spread)):
        return None
    if tick <= 0 or spread < 0:
        return None
    plan = event["plan"]
    entry, first = float(plan["entry"]), float(plan["take_profit"])
    sign = 1 if plan["side"] == "LONG" else -1
    extreme = context["low" if sign == 1 else "high"]
    buffer = max(tick, .1 * context["atr"], entry * spread / 10_000)
    step = Decimal(str(tick))
    raw = (Decimal(str(extreme)) - sign * Decimal(str(buffer))) / step
    stop = float(raw.to_integral_value(rounding=ROUND_FLOOR if sign == 1 else ROUND_CEILING) * step)
    if not 0 < stop or sign * (entry - stop) <= 0 or sign * (first - entry) <= 0:
        return None
    return dict(plan, stop_loss=stop, risk_reward=(first-entry)/(entry-stop), basis="structure")


def minute_key(event):
    from learning.tracking.helpers import _canonical_symbol
    venue = event.get("exchange", "binance")
    return ("binance" if venue == "binanceusdm" else venue, _canonical_symbol(event["symbol"]))


def confirms(trigger, bar, side):
    """The next close must cross the trigger extreme, not merely wick through."""
    if bar["event_ms"] != trigger["event_ms"] + 60_000:
        return False
    if side == "LONG":
        return float(bar["close"]) > float(trigger["high"])
    return side == "SHORT" and float(bar["close"]) < float(trigger["low"])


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
