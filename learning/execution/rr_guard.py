"""rr-guard-v1: net reward:risk at the worst fill a plan can receive.

The paper account sizes a position so that a full stop costs the risk budget:
the stop distance plus round-trip costs. A target exit pays the target distance
minus the same costs. The ratio the account realizes between a target exit and
a full stop is therefore

    net reward:risk = (reward - cost) / (risk + cost)

with reward, risk and cost in price units at the fill. Costs are both trading
legs (fee plus slippage, at least half the observed spread per side, as in
``effective_slippage_bps``) and funding the side is expected to pay. A funding
credit never helps a plan pass, as in the WAVE entry gate.

A limit order inside a zone can fill anywhere in it, and the candle engine
fills a confirmed retest at the confirmation close, which can sit at the
unfavourable edge. The gate therefore uses the worst edge of the zone, and
``clip_zone`` narrows the zone to prices that clear the minimum instead of
dropping a plan whose better half still qualifies.

Pure functions, no database or exchange access.
"""

from __future__ import annotations

import math
from typing import Any, Optional, Tuple

from learning.execution.simulator import effective_slippage_bps

RR_GUARD_VERSION = "rr-guard-v1"


def _sign(side: Any) -> int:
    side = str(side or "").upper()
    if side == "LONG":
        return 1
    if side == "SHORT":
        return -1
    raise ValueError("side must be LONG or SHORT")


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def cost_fraction(
    *,
    fee_bps_per_side: float,
    slippage_bps_per_side: float,
    spread_bps: Any = None,
    adverse_funding_pct: Any = 0.0,
) -> float:
    """Round-trip trading cost plus funding owed, as a fraction of the entry price."""
    fee = max(0.0, float(fee_bps_per_side))
    slippage = effective_slippage_bps(slippage_bps_per_side, spread_bps)
    funding = max(0.0, _finite(adverse_funding_pct) or 0.0)
    return 2.0 * (fee + slippage) / 10_000.0 + funding / 100.0


def net_rr(side: Any, entry: float, stop: float, target: float, cost: float, *,
           partial_r: float = 0.0, partial_fraction: float = 0.0) -> Optional[float]:
    """Net target payout at the proposed fill under the configured exit schedule."""
    sign = _sign(side)
    entry, stop, target = float(entry), float(stop), float(target)
    risk, reward = sign * (entry - stop), sign * (target - entry)
    if (entry <= 0 or risk <= 0 or reward <= 0
            or not all(math.isfinite(v) for v in (entry, risk, reward, cost, partial_r, partial_fraction))
            or partial_r < 0 or not 0 <= partial_fraction <= 1):
        return None
    paid = max(0.0, float(cost)) * entry
    if partial_r > 0 and partial_fraction > 0:
        return policy_net_rr(reward / risk, paid / risk, partial_r=partial_r,
                             partial_fraction=partial_fraction)
    return (reward - paid) / (risk + paid)


def cost_r(side: Any, entry: float, stop: float, cost: float) -> Optional[float]:
    """Costs in units of the stop distance at ``entry``."""
    risk = _sign(side) * (float(entry) - float(stop))
    if risk <= 0:
        return None
    return max(0.0, float(cost)) * float(entry) / risk


def worst_fill(side: Any, entry_low: float, entry_high: float) -> float:
    """The zone edge with the least reward and the most risk."""
    return float(entry_high) if _sign(side) == 1 else float(entry_low)


def entry_limit(side: Any, stop: float, target: float, cost: float, min_rr: float) -> Optional[float]:
    """Highest LONG entry (lowest SHORT entry) whose net reward:risk is ``min_rr``.

    LONG:  (target - e - k e) / (e - stop + k e) >= m  <=>  e <= (target + m stop) / ((1 + m)(1 + k))
    SHORT: (e - target - k e) / (stop - e + k e) >= m  <=>  e >= (target + m stop) / ((1 + m)(1 - k))
    """
    m, k = float(min_rr), max(0.0, float(cost))
    if m < 0:
        raise ValueError("min_rr must not be negative")
    numerator = float(target) + m * float(stop)
    if _sign(side) == 1:
        return numerator / ((1.0 + m) * (1.0 + k))
    if k >= 1.0:
        return None
    return numerator / ((1.0 + m) * (1.0 - k))


def clip_zone(
    side: Any,
    entry_low: float,
    entry_high: float,
    stop: float,
    target: float,
    cost: float,
    min_rr: float,
    *,
    partial_r: float = 0.0,
    partial_fraction: float = 0.0,
) -> Optional[Tuple[float, float]]:
    """Intersect the full-target and partial-target payout constraints.

    A partial never pays more than the target. Its payout is the minimum of
    the full reward and the weighted reward, including when TP precedes it.
    Each net-ratio constraint is linear after multiplying by the positive
    stop-plus-cost denominator. A high partial fraction can also cut the
    near-stop edge, so do not assume only the adverse edge needs clipping.
    """
    low, high = sorted((float(entry_low), float(entry_high)))
    if (not all(math.isfinite(v) for v in (low, high, stop, target, cost, min_rr, partial_r, partial_fraction))
            or partial_r < 0 or not 0 <= partial_fraction <= 1):
        return None
    limit = entry_limit(side, stop, target, cost, min_rr)
    if limit is None:
        return None
    if _sign(side) == 1:
        high = min(high, limit)
        valid = float(stop) < low < high < float(target)
    else:
        low = max(low, limit)
        valid = float(target) < low < high < float(stop)
    if not valid or low <= 0:
        return None
    if partial_r > 0 and partial_fraction > 0:
        sign = _sign(side)

        def slack(entry: float) -> float:
            risk = sign * (entry - stop)
            reward = sign * (target - entry)
            return ((1 - partial_fraction) * reward + (partial_fraction * partial_r - min_rr) * risk
                    - (1 + min_rr) * max(0.0, cost) * entry)

        left, right = slack(low), slack(high)
        if max(left, right) < 0:
            return None
        if min(left, right) < 0:
            boundary = low + (high - low) * left / (left - right)
            if left < 0:
                low = boundary
            else:
                high = boundary
    return (low, high) if low < high else None


def wave_width_rejection(low, high, atr, minimum):
    """Applied only after the net gate. Do not widen a zone to satisfy the floor."""
    if minimum <= 0:
        return ""
    if atr is None or not math.isfinite(atr) or atr <= 0:
        return "invalid_zone_atr"
    width = high - low
    # Tolerate cancellation at the exact boundary, including sub-cent quotes.
    if width <= 0 or width + 4 * max(math.ulp(low), math.ulp(high)) < minimum * atr:
        return "zone_too_narrow"
    return ""


def policy_net_rr(
    target_r: float, cost_r_value: float, *, partial_r: float = 0.0, partial_fraction: float = 0.0
) -> float:
    """Net ratio of the profit exit a policy books, as in the WAVE entry gate.

    A partial below the target books ``partial_fraction`` at ``partial_r`` and
    the rest at the target, so the profit exit averages below the target.
    """
    target_r, cost = float(target_r), max(0.0, float(cost_r_value))
    fraction = float(partial_fraction) if 0.0 < float(partial_r) < target_r else 0.0
    weighted = fraction * float(partial_r) + (1.0 - fraction) * target_r
    return (weighted - cost) / (1.0 + cost)


def partial_threshold(side, low, high, stop, target, cost, minimum, *, partial_r, partial_fraction):
    """Earliest partial compatible with the entire full-target zone.

    f * partial_r + (1-f) * target_r >= m + (1+m) * cost_r.
    The right-hand bound on partial_r is linear-fractional in the fill
    with a positive denominator, so its maximum is at an endpoint.
    The candle engine skips the partial when TP1 is reached first.
    """
    if not (minimum > 0 and partial_r > 0 and 0 < partial_fraction < 1):
        return partial_r
    zone = clip_zone(side, low, high, stop, target, cost, minimum)
    if zone is None:
        return partial_r
    sign = _sign(side)
    earliest = partial_r
    for entry in zone:
        risk = sign * (entry - stop)
        reward = sign * (target - entry)
        required = minimum * risk + (1 + minimum) * cost * entry
        threshold = (required - (1 - partial_fraction) * reward) / (partial_fraction * risk)
        earliest = max(earliest, threshold)
    # Round only upward and leave a tiny numerical margin for the second clip.
    return math.ceil(earliest * 1000) / 1000 if earliest > partial_r else partial_r


def exit_zones(side, low, high, stop, target, cost, minimum, start, fraction):
    """Compare exit schedules on the same structural levels, before observing future bars."""
    adaptive = partial_threshold(side, low, high, stop, target, cost, minimum,
                                 partial_r=start, partial_fraction=fraction)
    return {
        name: (clip_zone(side, low, high, stop, target, cost, minimum,
                         partial_r=r, partial_fraction=f), r, f)
        for name, r, f in (("fixed", start, fraction), ("adaptive", adaptive, fraction), ("full", 0., 1.))
    }
