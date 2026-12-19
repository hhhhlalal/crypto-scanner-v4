"""Price and cost constraints shared by the SCALP shortlist and paper registration."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math

from learning.backtest import CostModel
from learning.execution import rr_guard


def tick_price(price, tick, *, up):
    if not tick:
        return price
    grid = Decimal(str(tick))
    units = (Decimal(str(price)) / grid).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return float(units * grid)


def grid_zone(low, high, tick):
    """Round both limits inward, including after intersection with a preview."""
    if not (math.isfinite(low) and math.isfinite(high) and 0 < low <= high):
        return None
    if tick:
        if not math.isfinite(tick) or tick < 0:
            return None
        low, high = tick_price(low, tick, up=True), tick_price(high, tick, up=False)
    return (low, high) if low <= high else None


def zone_centre(side, zone, tick):
    low, high = zone
    midpoint = low + (high - low) / 2
    return max(low, min(high, tick_price(midpoint, tick, up=side == "SHORT")))


def funding_budget(costs, side, metadata, now_ms):
    """Reserve adverse funding over the 48 x 5m tracking window, never spend projected credits."""
    model = CostModel(funding_bps_per_8h=float(costs.funding_bps_per_8h))
    horizon_ms = 4 * 3_600_000
    next_time = model._number(metadata.get("next_funding_time_ms"))
    if not next_time or not now_ms or next_time < now_ms:
        next_time = None
    return max(0., model.funding_cost_pct(
        4., side=side, funding_rate=metadata.get("funding_rate"),
        funding_rate_mean=metadata.get("funding_rate_mean"),
        funding_interval_hours=metadata.get("funding_interval_hours"),
        next_funding_time_ms=next_time, entry_time_ms=now_ms,
        exit_time_ms=now_ms + horizon_ms if now_ms else None))


def cost_bound(low, stop, target, costs, spread, funding_pct):
    """Conservative bound for both exit notionals across the entire entry range."""
    trading = rr_guard.cost_fraction(fee_bps_per_side=costs.fee_bps_per_side,
                                     slippage_bps_per_side=costs.slippage_bps_per_side,
                                     spread_bps=spread)
    cost = trading + funding_pct / 100
    if low > 0:
        cost += trading / 2 * max(0., max(target, stop) / low - 1.)
    return cost


def zone(side, low, high, stop, target, minimum, costs, spread, funding_pct, tick):
    """Only prices on the exchange grid can fill."""
    cost = cost_bound(low, stop, target, costs, spread, funding_pct)
    allowed = ((low, high) if low == high else
               rr_guard.clip_zone(side, low, high, stop, target, cost, minimum))
    legal = grid_zone(*allowed, tick) if allowed else None
    if legal is None:
        return None, cost
    lo, hi = legal
    worst = rr_guard.worst_fill(side, lo, hi)
    net = rr_guard.net_rr(side, worst, stop, target, cost)
    if net is None or net < minimum - 1e-9:
        return None, cost
    return (lo, hi), cost


def bounded_target(side, entry, stop, first, second, room, minimum, cost, tick):
    """Pay the estimated costs only if there is room before both a confirmed level and TP2."""
    if not room or not second or not (minimum > 0 and entry > 0):
        return first
    sign = 1 if side == "LONG" else -1
    # (reward - cost) / (risk + cost) >= minimum at the original anchor.
    distance = minimum * abs(entry - stop) + (1 + minimum) * cost * entry
    # Preserve a gap to the runner. Do not move a stop or invent more range.
    cap = min(room, sign * (second - entry) - max(tick or 0., abs(entry-stop)*0.1))
    proposal = entry + sign * min(cap, distance)
    proposal = tick_price(proposal, tick, up=sign < 0)
    if proposal > 0 and sign * (proposal - first) > 0 and sign * (second - proposal) > 0:
        return proposal
    return first


def fill_edge(side, low, high, stop, target, minimum, costs, spread, reserve):
    """Intersect the frozen zone with the limit implied by the executable spread."""
    if minimum is None or not math.isfinite(minimum) or minimum <= 0:
        return None
    cost = cost_bound(low, stop, target, costs, spread, reserve)
    limit = rr_guard.entry_limit(side, stop, target, cost, minimum)
    if limit is None:
        return None
    return min(high, limit) if side == "LONG" else max(low, limit)
