"""Replay a single verified WAVE path. Only a private policy copy is modified."""

from dataclasses import dataclass

from learning.tracking.candle_evaluation import cost_r
from learning.tracking.helpers import (
    BREAKEVEN_STATUSES,
    RESOLVED_EXIT_STATUSES,
    SL_STATUSES,
    _json_dict,
    _policy_for_trade,
)
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.wave.entry import Limits, assessment, gates, number

DEFAULT_LIMITS = Limits()
FILTERS = ("rr", "policy_rr", "cost", "atr", "quality", "extension", "market",
           "skip_b", "skip_b_transition", "skip_high_vol")
BOOKS = ("rolling", "cooldown")
VARIANTS = (
    "E0",
    "E1",
    "E1_struct",
    "E2",
    "E3",
    "E4",
    "expiry4",
    "expiry8",
    "invalidate",
    "wide_vol",
    "next_open",
    "health",
    *FILTERS,
    *BOOKS,
)


@dataclass(frozen=True)
class Case:
    row: dict
    bars: list
    interval: int

    @property
    def key(self):
        return self.row["paper_trade_id"]


def replay(tracker, case, variant, limits=DEFAULT_LIMITS, *, fraction_override=None):
    if variant not in VARIANTS and variant != "K3":
        raise ValueError("Unknown WAVE experiment")
    row, bars, iv = case.row.copy(), case.bars, case.interval
    policy = _policy_for_trade(row)
    ctx = _json_dict(row.get("wave_context_json"))
    if ctx.get("cutoff") != row["signal_time_ms"] or ctx.get("timeframe") != row["timeframe"]:
        ctx = {}
    sign = 1 if row["side"] == "LONG" else -1
    atr = number(ctx.get("atr"))
    planned = row["planned_entry"]
    decided = row["signal_decided_at_ms"]
    row["fill_eligible_at_ms"] = max(decided, row["fill_eligible_at_ms"])
    info = {
        "paper_trade_id": case.key,
        "decision_ms": decided,
        "signal_ms": row["signal_time_ms"],
        "side": row["side"],
        "grade": row.get("setup_grade"),
        "volatility": row.get("volatility_regime"),
        "stop": row["stop_loss"],
        "fill_time_ms": None,
        "gross_r": 0.0,
        "cost_r": 0.0,
        "net_r": 0.0,
    }

    def skip(reason, unknown=False):
        return dict(info, plan_status="UNKNOWN" if unknown else "SKIP", reason=reason)

    if variant == "health":
        if not isinstance(ctx.get("shadow_blocks"), list):
            return skip("missing_health", True)
        if ctx["shadow_blocks"]:
            return skip("health_" + ctx["shadow_blocks"][0])
    if variant == "wide_vol":
        if row.get("volatility_regime") in (None, "", "UNKNOWN"):
            return skip("missing_volatility", True)
        if row["volatility_regime"] == "HIGH_VOL":
            if not atr or atr <= 0:
                return skip("missing_entry_atr", True)
            row["stop_loss"] -= sign * 0.5 * atr
            if row["stop_loss"] <= 0:
                return skip("invalid_widened_stop", True)
            info["stop"] = row["stop_loss"]
    if variant in ("E1", "E1_struct"):
        policy.partial_tp_fraction = 0.0
    if variant == "E1_struct":
        policy.break_even_trigger_r = 1.5
    if variant == "E2":
        if not atr or atr <= 0:
            return skip("missing_entry_atr", True)
        target = number(row.get("take_profit_2"))
        if not target or target <= 0 or sign * (target - row["take_profit_1"]) <= 0:
            return skip("missing_tp2", True)
        row["take_profit_1"] = target
        policy.partial_tp_fraction, policy.partial_tp_r = 0.25, 1.0
        policy.trail_distance = limits.trailing_atr * atr
        policy.break_even_trigger_r = 0.0
    if variant == "E3":
        policy.time_stop_bars, policy.time_stop_min_mfe_r = 4, 0.2
    if variant in ("expiry4", "expiry8"):
        policy.entry_expiry_bars = int(variant[-1])
    if variant == "invalidate":
        policy.cancel_on_break = True
    if fraction_override is not None:
        policy.partial_tp_fraction = fraction_override

    def check(price, at, stage):
        metrics = assessment(row, price, at, tracker.cost_model, policy, ctx, limits)
        info[stage] = metrics
        if variant in FILTERS:
            allowed = gates(metrics, row, ctx, limits)[variant]
            if allowed is None:
                return skip("missing_" + variant, True)
            if not allowed:
                return skip(stage + "_" + variant)
        return None

    rejected = check(planned, decided, "plan")
    if rejected:
        return rejected
    execution = {"latency_bars": 0, "entry_slippage_bps": 0} if variant == "next_open" else None

    def run():
        policy.research_stop_trace = {}
        return simulate_retest_plan(row, bars, interval_ms=iv, policy=policy, execution=execution)

    path = run()
    if path["plan_status"] == "INVALIDATED":
        return skip("structure_broken")
    if path["plan_status"] == "EXECUTION_REJECTED":
        return skip("next_open_geometry")
    if path["plan_status"] == "INVALID_PLAN":
        return skip("invalid_fill", True)
    at = path["fill_time_ms"]
    if at is None:
        return dict(info, **path)
    price = path["actual_entry_price"]
    if variant == "E1_struct":
        levels = [number(row.get(name)) for name in ("take_profit_1", "take_profit_2")]
        valid = [
            p for p in levels if p and p > 0 and sign * (p - price) >= 1.5 * abs(price - row["stop_loss"])
        ]
        if not valid:
            return skip("no_structural_target")
        row["take_profit_1"] = min(valid, key=lambda p: abs(p - price))
    rejected = check(price, at, "fill")
    if rejected:
        return rejected
    if variant == "K3" and 0 < policy.partial_tp_fraction < 1 and 0 < policy.partial_tp_r < info["fill"]["target_r"]:
        # Zero after lot rounding uses the unmodified A trigger. A gap remains a gap.
        policy.be_after_partial = True
        policy.break_even_trigger_r = max(1.0, policy.partial_tp_r)
        path = run()
    if variant in ("E1_struct", "E4"):
        # At the BE trigger lock at least the forecast cost, taking into
        # account cash already realized on any *earlier* partial.
        f = policy.partial_tp_fraction if 0 < policy.partial_tp_r <= policy.break_even_trigger_r else 0.0
        f = f if f < 1 else 0.0
        policy.be_offset_r = max(0.0, (info["fill"]["cost_r"] - f * policy.partial_tp_r) / (1 - f))
        path = run()
    # Explicit gap statuses belong to the next-open experiment only. Use
    # the normal settlement status and record the gap on a separate axis.
    status = path["plan_status"]
    if variant == "next_open" and status in ("SL_GAP", "SL_GAP_AFTER_PARTIAL"):
        path["execution_status"] = status
        status = path["plan_status"] = "SL" if status == "SL_GAP" else "SL_AFTER_PARTIAL"
    if status not in RESOLVED_EXIT_STATUSES:
        return skip("unresolved_path", True)
    armed = policy.research_stop_trace.get("be_bar_ms")
    path["be_effective_ms"] = None if armed is None else armed + iv
    adverse = sign * (path["active_stop"] - path["exit_price"]) if status in SL_STATUSES | BREAKEVEN_STATUSES else 0.0
    path["gap_exit"] = adverse > 0
    remaining = 1 - policy.partial_tp_fraction if path["partial_time_ms"] is not None else 1.0
    # Attribution only. The actual fill is already used in gross_r.
    path["gap_loss_r"] = max(0.0, adverse) * remaining / abs(price - row["stop_loss"])
    path["partial_fraction_used"] = policy.partial_tp_fraction
    path["partial_tp_r"] = policy.partial_tp_r
    path.update(cost_r(tracker, row, path, bars, iv))
    path["known_at_ms"] = path["outcome_time_ms"] + iv
    return {**info, **path}
