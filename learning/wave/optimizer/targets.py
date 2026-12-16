"""One preselected plan, one possible fill, no fallback into a different zone."""

from dataclasses import dataclass

from learning.tracking.candle_evaluation import cost_r
from learning.tracking.helpers import RESOLVED_EXIT_STATUSES, _policy_for_trade
from learning.wave.optimizer.entry import (
    anchors,
    find_trigger,
    price_boundary,
    tick_price,
    zones,
)
from learning.wave.optimizer.stops import (
    STOP_RULES,
    StructureExit,
    after_exit,
    instrument_tick,
    stop_level,
)
from learning.tracking.trade_lifecycle import simulate_position
from learning.wave.entry import Limits, assessment, number

TARGETS = ("near", "fixed", "structure", "runner")
BARRIERS = (0.8, 1.0, 1.5, 2.0, 3.0)


@dataclass(frozen=True)
class Plan:
    zone: int
    stop: str
    target: str

    def __post_init__(self):
        if self.stop not in STOP_RULES or self.target not in TARGETS or self.zone not in range(3):
            raise ValueError("Invalid entry, stop or target")

    @property
    def key(self):
        return f"{self.zone}.{self.stop}.{self.target}"


def barriers(case, index, entry, stop):
    """Counterfactual first passage through the full horizon, with fixed original SL."""
    d = 1 if case.row["side"] == "LONG" else -1
    risk = abs(entry - stop)
    result = {}
    for bar in case.bars[index:]:
        adverse, best = (bar["low"], bar["high"]) if d == 1 else (bar["high"], bar["low"])
        opening = d * (bar["open"] - entry) / risk
        for r in BARRIERS:
            if str(r) in result:
                continue
            if opening >= r - 1e-10:
                result[str(r)] = "tp"
            elif d * (adverse - stop) <= 0:
                result[str(r)] = "sl"
            elif d * (best - entry) / risk >= r - 1e-10:
                result[str(r)] = "tp"
        if len(result) == len(BARRIERS):
            break
    return {str(r): result.get(str(r), "censored") for r in BARRIERS}


def target_level(row, zone, stop, rule):
    _, meta = anchors(row)
    tick = instrument_tick(row)
    d = 1 if row["side"] == "LONG" else -1
    if rule == "near":
        levels = [number(v) for v in meta.get("hvn", [])]
        opposing = [v for v in levels if v and v > 0 and d * (v - zone.center) > 0]
        if not opposing:
            return None
        value = min(opposing, key=lambda v: abs(v - zone.center)) - d * tick
    elif rule == "fixed":
        value = zone.center + 2 * (zone.center - stop)
    else:
        value = number(row.get("take_profit_2" if rule == "runner" else "take_profit_1"))
        if not value:
            return None
        value -= number(meta.get("funding_shift")) or 0.0
    return tick_price(value, tick, d < 0)


def abstain(case, reason, unknown=False):
    row = case.row
    return {
        "paper_trade_id": case.key,
        "decision_ms": row["signal_decided_at_ms"],
        "signal_ms": row["signal_time_ms"],
        "side": row["side"],
        "grade": row.get("setup_grade"),
        "volatility": row.get("volatility_regime"),
        "stop": row["stop_loss"],
        "fill_time_ms": None,
        "gross_r": 0.0,
        "cost_r": 0.0,
        "net_r": 0.0,
        "plan_status": "UNKNOWN" if unknown else "SKIP",
        "reason": reason,
    }


def evaluate(tracker, case, plan, *, limits=Limits(), mode="retest", noise_atr=0.0, early=False):
    """Fit nothing here. Filters see the snapshot, closed trigger, then the next open only."""
    row = case.row.copy()
    ctx, meta = anchors(row)
    side = row["side"]
    d = 1 if side == "LONG" else -1
    info = abstain(case, "unavailable", True)
    info["candidate"] = plan.key

    def skip(reason, unknown=False):
        return dict(info, plan_status="UNKNOWN" if unknown else "SKIP", reason=reason)

    atr = number(ctx.get("atr"))
    tick = instrument_tick(row)
    if not meta or meta.get("unavailable") or not tick or not atr or atr <= 0:
        return skip("missing_snapshot_or_tick", True)
    available = zones(row)
    if plan.zone >= len(available):
        return skip("zone_unavailable")
    zone = available[plan.zone]
    policy = _policy_for_trade(row)
    policy.partial_tp_fraction = policy.break_even_trigger_r = 0.0
    if plan.target == "runner":
        policy.trail_distance = limits.trailing_atr * atr
    try:
        trigger = find_trigger(case, zone, mode, require_sweep=plan.stop == "sweep")
    except ValueError as exc:
        if str(exc) != "missing_swing":
            raise
        return skip("missing_swing", True)
    if plan.stop == "sweep" and trigger is None:
        return skip("no_sweep")
    stop = stop_level(row, zone, plan.stop, trigger, noise_atr)
    if stop is None:
        return skip("no_valid_stop")
    target = target_level(row, zone, stop, plan.target)
    if not target or target <= 0 or d * (target - zone.center) <= 0:
        return skip("no_valid_target")
    row.update(stop_loss=stop, take_profit_1=target, spread_bps_at_signal=row["decision_spread_bps"])
    info.update(stop=stop, target=target, zone_basis=zone.basis)
    at = trigger.confirmed_ms if plan.stop == "sweep" else row["signal_decided_at_ms"]
    check = assessment(row, zone.center, at, tracker.cost_model, policy, ctx, limits)
    info["plan"] = check
    if check["net_policy_rr"] < limits.net_rr or check["cost_r"] > limits.max_cost_r:
        return skip("plan_rr_or_cost")
    if check["stop_atr"] < limits.min_stop_atr:
        return skip("plan_stop_too_tight")
    if trigger is None:
        return skip("no_confirmation")
    earlier = case.bars[: trigger.index]
    if any(
        b["event_time_ms"] >= row["fill_eligible_at_ms"] and d * (b["close"] - stop) <= 0 for b in earlier
    ):
        return skip("broken_before_fill")
    price = tick_price(case.bars[trigger.index]["open"], tick, d > 0)
    if not zone.low <= price <= zone.high or d * (price - stop) <= 0 or d * (target - price) <= 0:
        return skip("outside_entry")
    fill = assessment(row, price, trigger.confirmed_ms, tracker.cost_model, policy, ctx, limits)
    distance = fill["cost_r"] * abs(price - stop)
    boundary = price_boundary(side, stop, target, limits.net_rr, distance / price)
    info.update(fill=fill, price_limit=tick_price(boundary, tick, d < 0))
    if (
        d * (price - info["price_limit"]) > 0
        or fill["net_policy_rr"] < limits.net_rr
        or fill["cost_r"] > limits.max_cost_r
    ):
        return skip("fill_rr_or_cost")
    if fill["stop_atr"] < limits.min_stop_atr:
        return skip("fill_stop_too_tight")
    control = StructureExit(
        zone.low if d > 0 else zone.high,
        tick,
        early=early,
        protect=plan.target == "structure",
        fee_distance=distance,
    )
    path = simulate_position(
        case.bars,
        side=side,
        stop=stop,
        target=target,
        actual_entry=price,
        fill_index=trigger.index,
        fill_time_ms=trigger.confirmed_ms,
        first_touch_time_ms=trigger.touch_ms,
        confirmation_time_ms=trigger.confirmed_ms,
        policy=policy,
        open_fill=True,
        management=control,
    )
    if path["plan_status"] not in RESOLVED_EXIT_STATUSES:
        return skip("unresolved", True)
    path.update(partial_fraction_used=0.0, partial_tp_r=policy.partial_tp_r)
    exit_ms = path["outcome_time_ms"]
    exit_bar = case.bars[(exit_ms - row["signal_time_ms"]) // case.interval]
    opened_beyond = (
        path["plan_status"].startswith(("SL", "BREAKEVEN"))
        and d * (exit_bar["open"] - path["active_stop"]) <= 0
    ) or (path["plan_status"] == "TP1" and d * (exit_bar["open"] - target) >= 0)
    at_open = opened_beyond or path.get("exit_reason") in ("structure_failed", "gap_through_stop")
    path["known_at_ms"] = exit_ms if at_open else exit_ms + case.interval
    path.update(cost_r(tracker, row, path, case.bars, case.interval))
    result = {**info, **path}
    result.pop("reason", None)
    result["barriers"] = barriers(case, trigger.index, price, stop)
    result["post_exit"] = after_exit(case, result, target)
    return result
