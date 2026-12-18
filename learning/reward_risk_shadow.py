"""Read-only PAPER reward/risk. Never changes entry, sizing, stop, target or settlement.

Net target reward divided by net loss at the original stop is a conditional
scenario, not a forecast of realized average win / average loss. Outcomes are
read only in report(), after the two entry scenarios have been evaluated.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict

from learning._book_walk_entry import BOOK_WALK_MODEL
from learning.data_quality import timeframe_to_milliseconds
from learning.execution_simulator import effective_slippage_bps
from learning.partial_exit import (
    FULL_AT_TP1,
    PARTIAL,
    PARTIAL_EXIT_POLICY_VERSION,
    exit_mode,
    plan_partial,
    remainder_costs_enabled,
)

FLOOR = 1.20
_QUOTE = "bid-ask-single-entry-v1"


def assumptions(config):
    return dict(
        fee_bps=config.fee_bps_per_side,
        slip_bps=config.slippage_bps_per_side,
        funding_bps_8h=config.funding_bps_per_8h,
        round_wave=remainder_costs_enabled(),
    )


def _num(value):
    if isinstance(value, bool):
        raise ValueError
    x = float(value)
    if not math.isfinite(x):
        raise ValueError
    return x


def _meets(ratio):
    return ratio >= FLOOR or math.isclose(ratio, FLOOR, rel_tol=0, abs_tol=1e-12)


def _funding(row, costs):
    # The settlement column funding_cost_pct is overwritten on exit.
    # Never use a prospective credit to qualify an entry.
    pct = row.get("decision_funding_cost_pct")
    if pct is not None and (row.get("funding_rate") is not None or _num(pct) != 0):
        return max(0.0, _num(pct)) / 100.0, "decision"
    hours = _num(row["tracking_horizon_bars"]) * timeframe_to_milliseconds(row["timeframe"]) / 3_600_000
    if hours <= 0:
        raise ValueError
    return hours / 8 * _num(costs["funding_bps_8h"]) / 10_000, "fallback"


def _fraction(row, position, quoted, round_wave):
    value = _num(row["partial_tp_fraction"])
    if not 0 <= value <= 1:
        raise ValueError
    version = row.get("exit_policy_version")
    if quoted:
        mode = exit_mode(value, row.get("take_profit_2") is not None, version)
        if mode != PARTIAL:
            return (1.0 if mode == FULL_AT_TP1 else 0.0), mode
    elif not round_wave or version != PARTIAL_EXIT_POLICY_VERSION:
        return value, "configured"
    # Only the quantity and rules frozen on allocation can inform a fill.
    # A partial recorded at TP is future evidence, including for closed trades.
    if not position or position.get("filled_contracts") is None or not 0 < value < 1:
        return value, "configured"
    rules = json.loads(position.get("execution_json") or "{}")
    rules = rules.get("rules") if isinstance(rules, dict) else None
    if not isinstance(rules, dict):
        return value, "configured_no_rules"
    size = plan_partial(value, position["filled_contracts"], rules)
    # Candle engine skips an unsplittable partial. Book matcher exits at TP1.
    if not quoted and size["mode"] == FULL_AT_TP1:
        return 0.0, "no_partial_below_minimum"
    return size["applied_fraction"], size["reason"]


def evaluate(row, costs, *, at_fill=False, position=None):
    """Use only the plan or information available when filled, with explicit cost assumptions."""

    def unknown(reason):
        return dict(verdict="unknown", reason=reason, net_rr=None)

    try:
        side = {"LONG": 1.0, "SHORT": -1.0}[row["side"]]
        quoted = row.get("execution_model") == _QUOTE
        if (row.get("strategy_type"), quoted) not in {("WAVE", False), ("SCALP", True)}:
            return unknown("unsupported_engine")
        entry = _num(row["actual_entry_price" if at_fill else "planned_entry"])
        stop, first = _num(row["stop_loss"]), _num(row["take_profit_1"])
        risk = side * (entry - stop)
        if min(entry, stop, first, risk, side * (first - entry)) <= 0:
            return unknown("invalid_geometry")
        fraction, basis = _fraction(row, position if at_fill else None, quoted, costs["round_wave"])
        fee, slip = _num(costs["fee_bps"]), _num(costs["slip_bps"])
        if min(fee, slip, _num(costs["funding_bps_8h"])) < 0:
            return unknown("invalid_costs")
        funding, funding_basis = _funding(row, costs)
        if quoted:
            last = first if fraction == 1 else _num(row["take_profit_2"])
            if last <= 0 or (fraction < 1 and side * (last - first) <= 0):
                return unknown("invalid_tp2")
            objective = first * fraction + last * (1 - fraction)
            # A walked entry already contains entry slippage. Only the matcher
            # consumes bid/ask quotes, so no extra spread term is charged here.
            walked = at_fill and row.get("entry_fill_model") == BOOK_WALK_MODEL
            entry_cost = entry * (fee + (0 if walked else slip)) / 10_000

            def cost_r(price):
                return (entry_cost + price * (fee + slip) / 10_000 + entry * funding) / risk

            target_r = side * (last - entry) / risk
            gross = side * (objective - entry) / risk
            win_cost, loss_cost = cost_r(objective), cost_r(stop)
            minimum_target = None
        else:
            spread = row.get("decision_spread_bps")
            if spread is None or _num(spread) < 0:
                return unknown("missing_decision_spread")
            # WAVE ends at take_profit_1. The earlier R-based partial is not TP1.
            target_r = side * (first - entry) / risk
            trigger = _num(row["partial_tp_r"]) if fraction else 0.0
            if trigger < 0:
                return unknown("invalid_partial")
            if trigger == 0:
                fraction = 0.0
            gross = target_r - fraction * max(0.0, target_r - trigger)
            slip = effective_slippage_bps(slip, spread)
            win_cost = loss_cost = entry * (2 * (fee + slip) / 10_000 + funding) / risk
            required = FLOOR * (1 + loss_cost) + win_cost
            minimum_target = required
            if 0 < trigger < required and fraction:
                minimum_target = (
                    (required - fraction * trigger) / (1 - fraction) if fraction < 1 else None
                )
            if target_r <= trigger:
                fraction = 0.0
        reward, loss = gross - win_cost, 1 + loss_cost
        ratio = reward / loss
        if not all(math.isfinite(x) for x in (ratio, reward, loss, target_r, gross)) or (
            minimum_target is not None and not math.isfinite(minimum_target)
        ):
            return unknown("non_finite")
        if _meets(ratio):
            reason = "meets_floor"
        elif not _meets(target_r):
            reason = "target"
        elif not _meets(gross):
            reason = "partial"
        else:
            reason = "costs"
        return dict(
            entry=entry,
            target_r=target_r,
            gross_reward_r=gross,
            fraction=fraction,
            fraction_basis=basis,
            funding_basis=funding_basis,
            reward_net_r=reward,
            stop_loss_net_r=loss,
            net_rr=ratio,
            minimum_target_r=minimum_target,
            verdict="meets_floor" if _meets(ratio) else "below_floor",
            reason=reason,
        )
    except (TypeError, KeyError, ValueError, ArithmeticError):
        return unknown("missing_or_invalid_inputs")


def board_view(trade, position, costs):
    plan = evaluate(trade, costs)
    filled = trade.get("fill_time_ms") is not None
    current = evaluate(trade, costs, at_fill=True, position=position) if filled else plan
    return dict(
        minimum_net_rr=FLOOR,
        stage="fill" if filled else "plan",
        planned_net_rr=plan["net_rr"],
        net_rr=current["net_rr"],
        verdict=current["verdict"],
        reason=current["reason"],
        funding_basis=current.get("funding_basis"),
    )


def payoff(values):
    """Sign-based observations. Flats count for expectancy, never as wins or losses."""
    wins, losses, flat, missing = [], [], 0, 0
    for value in values:
        try:
            x = _num(value)
        except (TypeError, ValueError, OverflowError):
            missing += 1
            continue
        if x > 0:
            wins.append(x)
        elif x < 0:
            losses.append(-x)
        else:
            flat += 1
    n = len(wins) + len(losses) + flat
    profit, loss = math.fsum(wins), math.fsum(losses)
    win, lose = profit / len(wins) if wins else None, loss / len(losses) if losses else None
    ratio = win / lose if wins and losses else None
    return dict(
        observations=n,
        missing=missing,
        wins=len(wins),
        losses=len(losses),
        flat=flat,
        avg_win=win,
        avg_loss_abs=lose,
        payoff_ratio=ratio,
        meets_floor=_meets(ratio) if ratio is not None else None,
        win_rate=len(wins) / n if n else None,
        profit_factor=profit / loss if loss else None,
        mean_net=(profit - loss) / n if n else None,
        total_net=profit - loss if n else None,
    )


def report(trades, positions, costs):
    planned, filled, reasons = Counter(), Counter(), Counter()
    tracker, funded, orders = [], [], []
    cohorts = defaultdict(list)
    for row in trades:
        tid = row["paper_trade_id"]
        pos = positions.get(tid, {})
        plan = evaluate(row, costs)
        planned[plan["verdict"]] += 1
        if row.get("fill_time_ms") is None and row.get("status") not in (
            "WAIT_ENTRY",
            "WAIT_CONFIRMATION",
            "DATA_REPAIR_PENDING",
        ):
            continue
        fill = None
        lost = None
        if row.get("fill_time_ms") is not None:
            fill = evaluate(row, costs, at_fill=True, position=pos)
            filled[fill["verdict"]] += 1
            reasons[fill["reason"]] += 1
            # Isolate the price change from quantity rounding and entry book walk.
            repriced = evaluate(dict(row, planned_entry=row.get("actual_entry_price")), costs)
            if "unknown" not in (plan["verdict"], repriced["verdict"]):
                lost = plan["verdict"] == "meets_floor" and repriced["verdict"] == "below_floor"
            if row.get("exit_time_ms") is not None:
                tracker.append(row.get("net_r"))
                cohorts[fill["verdict"]].append(row.get("net_r"))
            if pos.get("allocation_status") == "CLOSED":
                funded.append(pos.get("net_pnl_usdt"))
        orders.append(
            dict(
                paper_trade_id=tid,
                symbol=row["symbol"],
                strategy=row["strategy_type"],
                side=row["side"],
                grade=row.get("setup_grade"),
                status=row["status"],
                allocation=pos.get("allocation_status"),
                plan=plan,
                at_fill=fill,
                lost_on_price=lost,
                realized_net_r=row.get("net_r") if row.get("exit_time_ms") is not None else None,
                realized_net_usdt=pos.get("net_pnl_usdt")
                if pos.get("allocation_status") == "CLOSED"
                else None,
            )
        )
    return dict(
        shadow_only=True,
        minimum_net_rr=FLOOR,
        assumptions=costs,
        tracker_net_r=payoff(tracker),
        funded_net_usdt=payoff(funded),
        plan_counts=dict(planned),
        at_fill_counts=dict(filled),
        at_fill_reasons=dict(reasons),
        lost_on_price=sum(order["lost_on_price"] is True for order in orders),
        closed_by_fill_verdict={k: payoff(v) for k, v in cohorts.items()},
        orders=orders,
    )
