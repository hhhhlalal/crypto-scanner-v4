"""Deterministic execution scenarios over recorded paper plans; no exchange I/O.

Signal-time depth is a capacity proxy, never a reconstructed fill-time book.
Post-confirmation audits and observed outcomes are deliberately not inputs.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from config.base import ADAPTIVE_EXIT_POLICIES
from learning.backtest import CostModel
from learning.execution.book_fill import FULL, walk_book
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.simulator import normalize_execution_rules, simulate_order_size
from learning.evaluation.outcome_analyzer import FILLED_STATUSES, NO_FILL_STATUSES
from learning.portfolio.perpetual_risk import (
    isolated_liquidation_price, mark_liquidation_check, stop_before_liquidation,
)
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.execution.partial_exit import (
    CANDLE_ROUNDING_POLICY,
    PARTIAL,
    REMAINDER_COST_VERSION,
    plan_partial,
    remainder_costs_enabled,
    split_funding_pct,
)

ENGINE_VERSION = "execution-replay-v2"
FLAT_FILL_MODEL = "flat"
BOOK_WALK_FILL_MODEL = "book_walk"
FILL_MODELS = frozenset({FLAT_FILL_MODEL, BOOK_WALK_FILL_MODEL})
FILLED = frozenset(FILLED_STATUSES | {"SL_GAP", "SL_GAP_AFTER_PARTIAL", "LIQUIDATED_MARK"})
NO_FILL = frozenset(NO_FILL_STATUSES | {"NO_EXECUTION_EXPIRED", "EXECUTION_REJECTED"})
TERMINAL = FILLED | NO_FILL
POLICY_DEFAULTS = {
    "require_retest_confirmation": True,
    "entry_confirmation_mode": "directional_midpoint",
    "entry_expiry_bars": 8, "confirmation_max_bars": 2,
    "partial_tp_r": 0.8, "partial_tp_fraction": 0.5,
    "break_even_trigger_r": 1.0, "time_stop_bars": 12,
    "time_stop_min_mfe_r": 0.3, "take_profit_r_cap": 0.0,
}


def finite(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                    separators=(",", ":")).encode()).hexdigest()[:20]


def policy_snapshot(source: Any) -> Dict[str, Any]:
    data = source if isinstance(source, dict) else vars(source)
    policy = {key: data.get(key, value) for key, value in POLICY_DEFAULTS.items()}
    if policy["require_retest_confirmation"] not in (True, 1):
        raise ValueError("Execution research requires confirmed entry")
    policy["require_retest_confirmation"] = True
    if policy["entry_confirmation_mode"] not in {"directional_midpoint", "directional_zone"}:
        raise ValueError("Unsupported entry confirmation mode")
    for key in ("entry_expiry_bars", "confirmation_max_bars", "time_stop_bars"):
        value = finite(policy[key])
        if value is None or not 1 <= value <= 512 or int(value) != value:
            raise ValueError(f"Invalid {key}")
        policy[key] = int(value)
    for key in ("partial_tp_r", "partial_tp_fraction", "break_even_trigger_r",
                "time_stop_min_mfe_r", "take_profit_r_cap"):
        value = finite(policy[key])
        if value is None or not 0 <= value <= 100:
            raise ValueError(f"Invalid {key}")
        policy[key] = value
    if policy["partial_tp_fraction"] > 1:
        raise ValueError("partial_tp_fraction must be <= 1")
    # Old snapshots do not supply these fields. Keep replay of historical
    # artifacts possible, and retain the actual gate when the source provides it.
    for key, upper in (("min_net_risk_reward", 10), ("wave_min_zone_atr", 1)):
        if data.get(key) is not None:
            value = finite(data[key])
            if value is None or not 0 <= value <= upper:
                raise ValueError(f"Invalid {key}")
            policy[key] = value
    if data.get("policy_version"):
        policy["policy_version"] = str(data["policy_version"])
    if "partial_remainder_costs" in data:
        if data["partial_remainder_costs"] not in (True, False):
            raise ValueError("Invalid partial_remainder_costs")
        policy["partial_remainder_costs"] = bool(data["partial_remainder_costs"])
    if not (policy["partial_tp_r"] > 0 and 0 < policy["partial_tp_fraction"] < 1):
        mode = "full"
    elif policy.get("policy_version") in ADAPTIVE_EXIT_POLICIES:
        mode = "adaptive"
    else:
        mode = "fixed"
    policy["partial_mode"] = mode
    return policy


@dataclass(frozen=True)
class ExecutionScenario:
    name: str = "conservative"
    latency_bars: int = 0
    spread_multiplier: float = 1.0
    depth_haircut: float = 1.0
    participation_pct: float = 1.0
    slippage_bps: float = 2.0
    impact_bps_at_cap: float = 2.0
    fee_bps_per_side: float = 4.0
    funding_bps_per_8h: float = 1.0
    notional_usdt: float = 100.0
    max_snapshot_age_ms: int = 300_000

    def __post_init__(self) -> None:
        for key, value in asdict(self).items():
            if key == "name":
                continue
            if finite(value) is None or value < 0:
                raise ValueError(f"Invalid scenario {key}")
        if (int(self.latency_bars) != self.latency_bars or self.latency_bars > 8
                or not 0 < self.depth_haircut <= 1
                or not 0 < self.participation_pct <= 100
                or not 0 < self.notional_usdt <= 1_000_000
                or not 0 < self.max_snapshot_age_ms <= 3_600_000
                or max(self.slippage_bps, self.impact_bps_at_cap, self.fee_bps_per_side) > 1000
                or not 1 <= self.spread_multiplier <= 10):
            raise ValueError("Invalid execution scenario bounds")

    @property
    def version(self) -> str:
        return f"{ENGINE_VERSION}:{fingerprint(asdict(self))}"


def load_plan_batch(store: Any, strategy: str, policy: str, limit: int) -> List[Dict[str, Any]]:
    with store._connect() as conn:
        rows = conn.execute(
            """SELECT * FROM paper_trades WHERE strategy_version=? AND policy_version=?
               ORDER BY signal_time_ms DESC, paper_trade_id DESC LIMIT ?""",
            (strategy, policy, min(2000, max(1, int(limit)))),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def load_paths(store: Any, plans: List[Dict[str, Any]], now_ms: int) -> Dict[str, list]:
    """Bound every indexed query to at most 512 bars, with one short connection.

    An old missing bar stops the usable prefix; open candles never enter replay.
    """
    paths = {}
    with store._connect() as conn:
        for plan in plans:
            interval = timeframe_to_milliseconds(plan["timeframe"])
            start = int(plan["signal_time_ms"])
            horizon = int(plan["tracking_horizon_bars"])
            if not 1 <= horizon <= 512:
                paths[plan["paper_trade_id"]] = []
                continue
            end = min(start + (horizon - 1) * interval, now_ms - interval)
            rows = conn.execute(
                """SELECT event_time_ms, open, high, low, close, volume FROM bars
                   WHERE exchange=? AND symbol=? AND timeframe=?
                     AND event_time_ms>=? AND event_time_ms<=?
                   ORDER BY event_time_ms LIMIT 512""",
                (plan["exchange"], plan["symbol"], plan["timeframe"], start, end),
            ).fetchall()
            paths[plan["paper_trade_id"]] = [dict(row) for row in rows]
    return paths


def load_mark_paths(store: Any, plans: List[Dict[str, Any]], now_ms: int) -> Dict[str, list]:
    """Nến giá mark cùng cửa sổ với ``load_paths``; rỗng nếu chưa backfill."""
    paths = {}
    for plan in plans:
        interval = timeframe_to_milliseconds(plan["timeframe"])
        start = int(plan["signal_time_ms"])
        horizon = int(plan["tracking_horizon_bars"])
        if not 1 <= horizon <= 512:
            paths[plan["paper_trade_id"]] = []
            continue
        end = min(start + (horizon - 1) * interval, now_ms - interval)
        paths[plan["paper_trade_id"]] = store.load_mark_price_bars(
            plan["exchange"], plan["symbol"], plan["timeframe"], start, end)
    return paths


def apply_mark_liquidation(plan: Dict[str, Any], outcome: Dict[str, Any],
                           liquidation: Dict[str, Any], scenario: "ExecutionScenario") -> Dict[str, Any]:
    """Thay kết quả bằng mất trọn ký quỹ nếu giá mark chạm thanh lý trước khi thoát.

    Cùng một nến chạm cả thanh lý (mark) và stop (giá cuối) thì chọn thanh lý,
    vì không biết thứ tự trong nến; đây là giả định thận trọng.
    """
    leverage = finite(liquidation.get("leverage"))
    rate = finite(liquidation.get("maintenance_rate"))
    if leverage is None or leverage <= 0 or rate is None or not 0 <= rate < 1:
        raise ValueError("liquidation cần leverage > 0 và maintenance_rate trong [0, 1)")
    entry = float(outcome["actual_entry_price"])
    quantity = float(outcome["execution"]["base_quantity"])
    margin = entry * quantity / leverage
    liquidation_price = isolated_liquidation_price(plan["side"], entry, quantity, margin, rate)
    check = mark_liquidation_check(
        plan["side"], liquidation_price, liquidation.get("mark_bars") or [],
        start_ms=int(outcome["fill_time_ms"]), end_ms=int(outcome["outcome_time_ms"]),
        interval_ms=timeframe_to_milliseconds(plan["timeframe"]))
    check.update(leverage=leverage, maintenance_rate=rate, margin_usdt=margin,
                 guard_would_block=not stop_before_liquidation(
                     plan["side"], float(plan["stop_loss"]), liquidation_price))
    result = {**outcome, "mark_liquidation": check}
    if check["status"] != "LIQUIDATED":
        return result
    planned = float(plan["planned_entry"])
    intended_risk = scenario.notional_usdt * abs(planned - float(plan["stop_loss"])) / planned
    pnl = -(margin + entry * quantity * scenario.fee_bps_per_side / 10_000.0)
    return {**result, "plan_status": "LIQUIDATED_MARK", "net_pnl_usdt": pnl,
            "utility_r": pnl / intended_risk,
            "net_r_after_fill": pnl / (quantity * abs(entry - float(plan["stop_loss"])))}


def closed_bar_prefix(bars, start, interval, horizon, now_ms):
    """Return the contiguous valid closed-bar prefix and expected length."""
    expected_count = min(horizon, max(0, (now_ms - start) // interval))
    by_time = {int(bar["event_time_ms"]): bar for bar in bars}
    future = []
    for index in range(expected_count):
        bar = by_time.get(start + index * interval)
        if bar is None:
            break
        values = [finite(bar.get(key)) for key in ("open", "high", "low", "close")]
        if (any(v is None or v <= 0 for v in values)
                or not values[2] <= min(values[0], values[3]) <= max(values[0], values[3]) <= values[1]):
            break
        future.append(bar)
    return future, expected_count


def book_walk_slippage(plan: Dict[str, Any], scenario: "ExecutionScenario") -> Dict[str, Any]:
    """Trượt giá vào/ra (bps so với mid) khi đi qua sổ lệnh lúc tín hiệu.

    Dùng ``depth_ladder_json`` (top level mỗi phía), khối lượng mỗi mức nhân
    ``depth_haircut``. Không đủ độ sâu cho toàn bộ notional thì trả lý do.
    """
    try:
        ladder = json.loads(plan.get("depth_ladder_json") or "{}")
    except (TypeError, ValueError):
        ladder = {}
    if not isinstance(ladder, dict) or not ladder:
        return {"quality": "missing_depth_ladder"}
    best_bid, best_ask = finite(ladder.get("best_bid")), finite(ladder.get("best_ask"))
    if best_bid is None or best_ask is None or not 0 < best_bid < best_ask:
        return {"quality": "invalid_depth_ladder"}
    mid = (best_bid + best_ask) / 2.0

    def _levels(key: str) -> list:
        out = []
        for level in ladder.get(key) or []:
            if isinstance(level, (list, tuple)) and len(level) >= 2:
                price, quantity = finite(level[0]), finite(level[1])
                if price is not None and quantity is not None:
                    out.append((price, quantity * scenario.depth_haircut))
        return out

    side = str(plan["side"]).upper()
    opposite = "SHORT" if side == "LONG" else "LONG"
    entry_levels, exit_levels = (
        (_levels("ask_levels"), _levels("bid_levels")) if side == "LONG"
        else (_levels("bid_levels"), _levels("ask_levels"))
    )
    entry = walk_book(entry_levels, side, notional=scenario.notional_usdt, mid_price=mid)
    exit_ = walk_book(exit_levels, opposite, notional=scenario.notional_usdt, mid_price=mid)
    if entry.status != FULL or exit_.status != FULL:
        return {"quality": "insufficient_depth_ladder",
                "entry_fill_ratio": entry.fill_ratio, "exit_fill_ratio": exit_.fill_ratio}
    return {"quality": "signal_depth_ladder",
            "entry_bps": max(0.0, entry.slippage_bps_vs_mid or 0.0) * scenario.spread_multiplier,
            "exit_bps": max(0.0, exit_.slippage_bps_vs_mid or 0.0) * scenario.spread_multiplier,
            "entry_levels_used": entry.levels_used, "exit_levels_used": exit_.levels_used}


def funding_lookup_for(store: Any) -> Callable[[Dict[str, Any], int, int], Optional[float]]:
    """Tra funding settlement thật trong đúng cửa sổ giữ lệnh mô phỏng (có cache)."""
    from learning.storage.datasets import realized_funding_between

    cache: Dict[tuple, Optional[float]] = {}

    def lookup(plan: Dict[str, Any], start_ms: int, end_ms: int) -> Optional[float]:
        key = (plan["exchange"], plan["symbol"], int(start_ms), int(end_ms),
               plan.get("funding_interval_hours"))
        if key not in cache:
            cache[key] = realized_funding_between(store, plan["exchange"], plan["symbol"],
                int(start_ms), int(end_ms), plan.get("funding_interval_hours"))
        return cache[key]

    return lookup


def replay_execution(plan: Dict[str, Any], bars: list, policy: Dict[str, Any],
                     scenario: ExecutionScenario, *, now_ms: int,
                     fill_model: str = FLAT_FILL_MODEL,
                     funding_lookup: Optional[Callable[[Dict[str, Any], int, int], Optional[float]]] = None,
                     liquidation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Independent simulated outcome in fixed planned-risk units.

    Funding uses the real settlements inside the simulated holding window when
    ``funding_lookup`` finds full coverage; otherwise a signed signal-snapshot
    estimate, or the flat fallback when the plan has no funding rate. Funding
    from the paper trade's own (different) holding window is never reused.

    ``fill_model="flat"`` (mặc định) giữ nguyên mô hình trượt giá cũ.
    ``"book_walk"`` lấy trượt giá vào/ra từ việc đi qua sổ lệnh lúc tín hiệu.
    ``liquidation`` (leverage, maintenance_rate, mark_bars) bật kiểm tra thanh
    lý theo giá mark cho lệnh đã khớp; mặc định tắt.
    """
    if fill_model not in FILL_MODELS:
        raise ValueError(f"Unsupported fill model {fill_model!r}")
    interval = timeframe_to_milliseconds(plan["timeframe"])
    start = int(plan["signal_time_ms"])
    horizon = int(plan["tracking_horizon_bars"])
    result: Dict[str, Any] = {
        "paper_trade_id": plan["paper_trade_id"],
        "scenario_version": (scenario.version if fill_model == FLAT_FILL_MODEL
                             else f"{scenario.version}:book-walk-v1"),
        "source": "paper_forward_execution_proxy", "terminal": False,
        "filled": False, "utility_r": None, "fill_fraction": None,
        "plan_status": "PENDING", "book_quality": "not_required",
    }
    if not 1 <= horizon <= 512:
        return {**result, "plan_status": "INVALID_HORIZON"}
    future, expected_count = closed_bar_prefix(bars, start, interval, horizon, now_ms)
    complete = len(future) == horizon
    clean_policy = policy_snapshot(policy)
    row = {key: plan.get(key) for key in ("side", "entry_low", "entry_high", "stop_loss", "take_profit_1")}
    row["entry_price"] = plan["planned_entry"]
    if any(finite(row[key]) is None or float(row[key]) <= 0 for key in row if key != "side"):
        return {**result, "plan_status": "INVALID_PLAN"}
    if plan.get("strategy_type") == "WAVE":
        row.update(strategy_type="WAVE", fill_eligible_at_ms=plan.get("fill_eligible_at_ms") or 0)
    if clean_policy["partial_mode"] == "adaptive":
        # Registration freezes the effective threshold after the RR gate.
        # A missing threshold is unknown, never a zero-utility refusal.
        effective = finite(plan.get("partial_tp_r"))
        if effective is None or effective < clean_policy["partial_tp_r"]:
            return {**result, "plan_status": "MISSING_ADAPTIVE_THRESHOLD"}
        clean_policy["partial_tp_r"] = effective
    preliminary = simulate_retest_plan(row, future, interval_ms=interval,
        policy=SimpleNamespace(**clean_policy), observation_complete=complete)
    status = preliminary["plan_status"]
    if status in NO_FILL_STATUSES:
        return {**result, **preliminary, "terminal": True, "utility_r": 0.0, "fill_fraction": 0.0}
    if preliminary.get("fill_time_ms") is None:
        return {**result, "plan_status": "DATA_GAP" if len(future) < expected_count else status}

    observed = finite(plan.get("order_book_observed_at_ms"))
    decision = finite(plan.get("created_at_ms"))
    spread = finite(plan.get("spread_bps_at_signal"))
    depth = finite(plan.get("ask_depth_notional_at_signal" if plan["side"] == "LONG" else "bid_depth_notional_at_signal"))
    try:
        raw_rules = json.loads(plan.get("exchange_rules_json") or "{}")
    except (ValueError, TypeError):
        raw_rules = {}
    rules = normalize_execution_rules(raw_rules)
    quality = "signal_snapshot_proxy"
    if observed is None or decision is None:
        quality = "missing_timestamp"
    elif observed > decision:
        quality = "future_snapshot"
    elif decision - observed > scenario.max_snapshot_age_ms:
        quality = "stale_snapshot"
    elif spread is None or not 0 <= spread <= 2000 or depth is None or depth <= 0:
        quality = "missing_or_invalid_book"
    elif rules["quantity_step"] is None or rules["price_tick"] is None:
        quality = "missing_exchange_rules"
    if quality != "signal_snapshot_proxy":
        return {**result, "plan_status": "MISSING_EXECUTION_DATA", "book_quality": quality}

    if fill_model == BOOK_WALK_FILL_MODEL:
        walked = book_walk_slippage(plan, scenario)
        if walked["quality"] != "signal_depth_ladder":
            return {**result, "plan_status": "MISSING_EXECUTION_DATA", "book_quality": walked["quality"]}
        slip = max(scenario.slippage_bps, walked["entry_bps"])
        exit_slip = max(scenario.slippage_bps, walked["exit_bps"])
        result.update(book_walk=walked)
    else:
        capacity = depth * scenario.depth_haircut * scenario.participation_pct / 100.0
        impact = scenario.impact_bps_at_cap * min(1.0, scenario.notional_usdt / capacity)
        slip = max(scenario.slippage_bps, spread * scenario.spread_multiplier / 2.0) + impact
        exit_slip = slip
    result.update(fill_model=fill_model)
    simulated = simulate_retest_plan(row, future, interval_ms=interval,
        policy=SimpleNamespace(**clean_policy), observation_complete=complete,
        execution={"latency_bars": scenario.latency_bars, "entry_slippage_bps": slip,
                   "price_tick": rules["price_tick"]})
    status = simulated["plan_status"]
    result.update(simulated)
    result.update(book_quality=quality, entry_slippage_bps=slip,
                  snapshot_age_at_decision_ms=int(decision - observed))
    if status in NO_FILL:
        return {**result, "terminal": True, "utility_r": 0.0, "fill_fraction": 0.0}
    entry = finite(simulated.get("actual_entry_price"))
    if entry is None:
        return {**result, "plan_status": "DATA_GAP" if len(future) < expected_count else status}
    size = simulate_order_size(requested_notional_usdt=scenario.notional_usdt,
        reference_price=entry, rules=raw_rules,
        visible_depth_notional_usdt=depth * scenario.depth_haircut,
        max_depth_participation_pct=scenario.participation_pct)
    result.update(execution=size.to_dict(), fill_fraction=size.fill_fraction)
    if size.status == "REJECTED":
        return {**result, "plan_status": "EXECUTION_REJECTED", "terminal": True,
                "fill_time_ms": None, "utility_r": 0.0}
    if status not in FILLED:
        return {**result, "plan_status": "DATA_GAP" if len(future) < expected_count else status}
    remainder = (clean_policy["partial_remainder_costs"] if "partial_remainder_costs" in clean_policy
                 else remainder_costs_enabled())
    fraction = float(clean_policy["partial_tp_fraction"])
    if remainder:
        # partial-remainder-v1: size the partial in contracts of the simulated
        # fill; a partial that cannot be rounded is skipped, as in the candle engine.
        result["partial_remainder_version"] = REMAINDER_COST_VERSION
        if 0 < fraction < 1:
            sized = plan_partial(fraction, size.filled_quantity, size.rules)
            applied = sized["applied_fraction"] if sized["mode"] == PARTIAL else 0.0
            reason = (sized["reason"] if sized["mode"] == PARTIAL
                      else str(sized["reason"]).replace("_full_exit", "_no_partial"))
            result.update(partial_sizing={
                "configured_fraction": fraction, "applied_fraction": applied,
                "entry_quantity": sized["entry_quantity"],
                "exit_quantity": sized["exit_quantity"] if applied else 0.0,
                "remaining_quantity": sized["remaining_quantity"] if applied else sized["entry_quantity"],
                "reason": reason, "rounding_policy": CANDLE_ROUNDING_POLICY})
            if abs(applied - fraction) > 1e-12:
                fraction = applied
                simulated = simulate_retest_plan(row, future, interval_ms=interval,
                    policy=SimpleNamespace(**{**clean_policy, "partial_tp_fraction": applied}),
                    observation_complete=complete,
                    execution={"latency_bars": scenario.latency_bars, "entry_slippage_bps": slip,
                               "price_tick": rules["price_tick"]})
                status = simulated["plan_status"]
                result.update(simulated)
                if status not in FILLED:
                    return {**result, "plan_status": "DATA_GAP" if len(future) < expected_count else status}
    risk = abs(entry - float(plan["stop_loss"]))
    planned = float(plan["planned_entry"])
    intended_risk = scenario.notional_usdt * abs(planned - float(plan["stop_loss"])) / planned
    if intended_risk <= 0:
        return {**result, "plan_status": "INVALID_PLAN"}
    exit_ms = int(simulated["outcome_time_ms"]) + interval
    hours = max(0.0, (exit_ms - simulated["fill_time_ms"]) / 3_600_000.0)
    realized_funding = (funding_lookup(plan, int(simulated["fill_time_ms"]), exit_ms)
                        if funding_lookup is not None else None)
    funding_source = ("realized_settlements" if realized_funding is not None
                      else "signal_snapshot_estimate" if finite(plan.get("funding_rate")) is not None
                      else "flat_fallback")
    fill_ms = int(simulated["fill_time_ms"])
    partial_ms = simulated.get("partial_time_ms")
    split = remainder and partial_ms is not None and 0 < fraction < 1
    before_realized = None
    if split and realized_funding is not None:
        before_realized = funding_lookup(plan, fill_ms, min(exit_ms, int(partial_ms) + interval))
        if before_realized is None:
            # Both spans must come from the same source.
            realized_funding = None
            funding_source = ("signal_snapshot_estimate" if finite(plan.get("funding_rate")) is not None
                              else "flat_fallback")

    def funding_pct(start_ms: int, end_ms: int) -> float:
        realized = realized_funding
        if realized is not None and end_ms < exit_ms:
            realized = before_realized
        return CostModel(funding_bps_per_8h=scenario.funding_bps_per_8h).funding_cost_pct(
            max(0.0, (end_ms - start_ms) / 3_600_000.0), side=plan["side"],
            funding_rate=plan.get("funding_rate"),
            funding_rate_mean=plan.get("funding_rate_mean"),
            funding_interval_hours=plan.get("funding_interval_hours"),
            next_funding_time_ms=plan.get("next_funding_time_ms"),
            entry_time_ms=start_ms, exit_time_ms=end_ms,
            realized_funding_rate_sum_long=realized)

    if split:
        # Settlements after the partial bar closes are paid on the remainder only.
        funding = split_funding_pct(funding_pct, fraction, fill_ms, int(partial_ms) + interval, exit_ms)
    else:
        funding = funding_pct(fill_ms, exit_ms)
    # Entry slippage is already in the fill price. Exit slip is charged once;
    # fee uses aggregate exit proceeds, including partial exits.
    direction = 1.0 if plan["side"] == "LONG" else -1.0
    gross_per_base = simulated["plan_r_multiple"] * risk
    exit_equivalent = entry + direction * gross_per_base
    cost_per_base = ((entry + exit_equivalent) * scenario.fee_bps_per_side / 10_000.0
                     + exit_equivalent * exit_slip / 10_000.0 + entry * funding / 100.0)
    pnl = size.base_quantity * (gross_per_base - cost_per_base)
    outcome = {**result, "terminal": True, "filled": True,
            "net_pnl_usdt": pnl, "utility_r": pnl / intended_risk,
            "net_r_after_fill": (gross_per_base - cost_per_base) / risk,
            "funding_cost_pct": funding, "funding_source": funding_source,
            "book_age_at_simulated_fill_ms": simulated["fill_time_ms"] - int(observed)}
    if liquidation is not None:
        outcome = apply_mark_liquidation(plan, outcome, liquidation, scenario)
    return outcome


def summarize(rows: list) -> Dict[str, Any]:
    terminal = [row for row in rows if row.get("terminal")]
    filled = [row for row in terminal if row.get("filled")]
    values = [row["utility_r"] for row in terminal]
    return {"plans": len(rows), "terminal": len(terminal), "filled": len(filled),
            "coverage": len(terminal) / len(rows) if rows else 0.0,
            "average_utility_r_per_setup": sum(values) / len(values) if values else None,
            "partial_fills": sum(0 < row["fill_fraction"] < 0.999999 for row in filled),
            "rejections": sum(row["plan_status"] == "EXECUTION_REJECTED" for row in rows),
            "missing_execution_data": sum(row["plan_status"] == "MISSING_EXECUTION_DATA" for row in rows),
            "data_gaps": sum(row["plan_status"] == "DATA_GAP" for row in rows),
            "mark_liquidations": sum(row.get("plan_status") == "LIQUIDATED_MARK" for row in rows),
            "mark_data_incomplete": sum((row.get("mark_liquidation") or {}).get("status")
                                        == "INCOMPLETE_MARK_DATA" for row in rows),
            "funding_sources": {source: sum(row.get("funding_source") == source for row in filled)
                                for source in ("realized_settlements", "signal_snapshot_estimate",
                                               "flat_fallback")}}
