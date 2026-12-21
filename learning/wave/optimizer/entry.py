"""Causal WAVE candidates. Registration takes a small snapshot, research runs offline."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from learning.tracking.helpers import _json_dict
from learning.storage.data_quality import timestamp_to_milliseconds
from learning.wave.entry import _fresh, number
from learning.wave.replay import Case
from learning.wave.snapshot import _valid

MINUTE = 60_000
BAR = 15 * MINUTE
MODES = ("retest", "sweep", "mtf", "mtf-sweep")


@dataclass(frozen=True)
class Zone:
    center: float
    low: float
    high: float
    basis: str


@dataclass(frozen=True)
class Trigger:
    index: int
    touch_ms: int
    confirmed_ms: int
    extreme: float
    swept: bool


def tick_price(value, tick, up):
    unit = Decimal(str(tick))
    if unit <= 0 or not isfinite(value):
        raise ValueError("Invalid price or tick")
    units = (Decimal(str(value)) / unit).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return float(units * unit)


def _pivots(frame, cutoff, decided_at_ms=None):
    if frame is None or len(frame) < 5:
        return {}
    # Event time and arrival time are different. An appended future must
    # never displace a closed candle from the 36-bar lookback.
    decision = cutoff if decided_at_ms is None else decided_at_ms
    recent = []
    for b in frame.iloc[::-1].itertuples():
        close = timestamp_to_milliseconds(b.Index) + BAR
        if close > cutoff:
            continue
        received = getattr(b, "received_ms", getattr(b, "ingested_at_ms", frame.attrs.get("paper_received_ms", close)))
        if received is None or not close <= received <= decision:
            continue
        recent.append(b)
        if len(recent) == 36:
            break
    recent.reverse()
    if len(recent) < 5 or any(
        timestamp_to_milliseconds(b.Index) != cutoff - (len(recent) - i) * BAR for i, b in enumerate(recent)
    ):
        return {}
    result = {}
    for key, sign in (("low", 1), ("high", -1)):
        prices = [number(getattr(b, key)) for b in recent]
        if not all(v and v > 0 for v in prices):
            continue
        # Two bars on the right must have closed at the decision.
        for i in range(len(prices) - 3, 1, -1):
            if all(sign * (prices[j] - prices[i]) > 0 for j in (i - 2, i - 1, i + 1, i + 2)):
                result[key] = prices[i]
                break
    return result


def freeze_levels(ta, bundle, plan, cutoff, tf, *, decided_at_ms=None):
    """Keep up to two nonoverlapping alternatives to the registered zone, without new I/O."""
    if tf != "15m":
        return {}
    from scoring.trade_planner import ranked_retests

    try:
        offset = number(getattr(plan, "funding_entry_adjustment", None)) or 0.0
        result = {
            "version": 1,
            "funding_shift": offset,
            "zones": [],
            "pivots": _pivots((getattr(bundle, "ohlcv", None) or {}).get(tf), cutoff, decided_at_ms),
        }
        signals = {}
        for k, interval in (("1h", 4 * BAR), ("4h", 16 * BAR)):
            signal = _fresh(ta, k, cutoff)
            if signal is None:
                continue
            frame = (getattr(bundle, "ohlcv", None) or {}).get(k)
            seen = getattr(frame, "attrs", {}).get("paper_received_ms")
            if seen is not None and not signal.event_time_ms + interval <= seen <= (
                cutoff if decided_at_ms is None else decided_at_ms
            ):
                continue
            signals[k] = signal
        if "4h" in signals:
            result["trend_4h"] = number(getattr(signals["4h"], "trend_sub_score", None))
        if "1h" not in signals:
            return result
        result["breakout_1h"] = number(getattr(signals["1h"], "donchian_breakout", None))
        levels = set()
        for sig in signals.values():
            profile = getattr(sig, "volume_profile", None)
            for raw in getattr(profile, "hvn_levels", []) or []:
                level = number(raw)
                if level and level > 0:
                    levels.add(level)
        result["hvn"] = sorted(levels)
        price, atr = number(getattr(plan, "current_price", None)), number(getattr(plan, "atr", None))
        if not price or not atr or atr <= 0:
            return result
        half_width = (plan.entry_high - plan.entry_low) / 2
        if half_width <= 0:
            return result
        taken = [(plan.entry_low, plan.entry_high)]
        ranked = ranked_retests(plan.side, price, atr, signals)
        for _, center, bases, _ in sorted(ranked, key=lambda r: -r[0]):
            low, high = center - half_width, center + half_width
            if low <= 0 or any(low <= b and high >= a for a, b in taken):
                continue
            if plan.side == "LONG" and center > price or plan.side == "SHORT" and center < price:
                continue
            result["zones"].append([center, low, high, " + ".join(bases[:4])])
            taken.append((low, high))
            if len(taken) == 3:
                break
        return result
    except (TypeError, ValueError, AttributeError, IndexError, OverflowError):
        # Incomplete historical TA must not prevent registration of the original plan.
        return {"version": 1, "unavailable": True}


def anchors(row):
    ctx = _json_dict(row.get("wave_context_json"))
    if ctx.get("cutoff") != row["signal_time_ms"] or ctx.get("timeframe") != "15m":
        return {}, {}
    meta = _json_dict(ctx.get("optimizer"))
    if (
        meta.get("version") != 1
        or not isinstance(meta.get("pivots", {}), dict)
        or not isinstance(meta.get("hvn", []), list)
        or not isinstance(meta.get("zones", []), list)
        or number(meta.get("funding_shift", 0)) is None
    ):
        return ctx, {}
    return ctx, meta


def zones(row):
    _, meta = anchors(row)
    result = [Zone(row["planned_entry"], row["entry_low"], row["entry_high"], "registered")]
    for item in (meta.get("zones") or [])[:2]:
        if not isinstance(item, list) or len(item) != 4:
            continue
        center, low, high = (number(x) for x in item[:3])
        if (
            all((center, low, high))
            and 0 < low <= center <= high
            and not any(low <= z.high and high >= z.low for z in result)
        ):
            result.append(Zone(center, low, high, str(item[-1])))
    return result


def price_boundary(side, stop, target, ratio, cost_fraction, partial=0.0, partial_r=0.0):
    """Worst acceptable price, fees as a nonnegative round-trip fraction of entry."""
    if (
        side not in ("LONG", "SHORT")
        or not all(isfinite(x) for x in (stop, target, ratio, cost_fraction, partial, partial_r))
        or not (
            ratio > 0
            and 0 <= partial < 1
            and cost_fraction >= 0
            and min(stop, target) > 0
            and 0 <= partial_r
            and ratio > partial * partial_r
        )
    ):
        raise ValueError("Invalid reward, partial or cost")
    d = 1 if side == "LONG" else -1
    denom = (1 - partial) + (ratio - partial * partial_r) + d * (1 + ratio) * cost_fraction
    if denom <= 0 or d * (target - stop) <= 0:
        raise ValueError("Infeasible geometry")
    return ((1 - partial) * target + (ratio - partial * partial_r) * stop) / denom


def fine_case(conn, case):
    """Require a continuous one-minute tape. Never invent highs/lows from coarser bars."""
    row = case.row
    stamp = row["signal_time_ms"]
    if case.interval != BAR or stamp % BAR:
        return None
    n = len(case.bars) * 15
    bars = conn.execute(
        """SELECT event_time_ms,open,high,low,close,volume FROM bars
        WHERE exchange=? AND symbol=? AND timeframe='1m' AND event_time_ms>=? AND event_time_ms<?
        ORDER BY event_time_ms""",
        (row["exchange"], row["symbol"], stamp, stamp + n * MINUTE),
    ).fetchall()
    if len(bars) != n or any(
        b["event_time_ms"] != stamp + i * MINUTE or not _valid(b) for i, b in enumerate(bars)
    ):
        return None
    # Preserve durations, never extend expiry because a sweep took longer.
    changed = dict(row, timeframe="1m", tracking_horizon_bars=n)
    for key in ("entry_expiry_bars", "confirmation_max_bars", "time_stop_bars"):
        changed[key] = int(row[key]) * 15
    return Case(changed, bars, MINUTE)


def find_trigger(case, zone, mode, *, require_sweep=False):
    """Only inspect completed bars before the fill. None means valid expiry, not missing data."""
    if mode not in MODES or (mode.startswith("mtf")) != (case.interval == MINUTE):
        raise ValueError("Resolution and entry mode disagree")
    row, bars = case.row, case.bars
    side = row["side"]
    d = 1 if side == "LONG" else -1
    _, meta = anchors(row)
    pivot = number((meta.get("pivots") or {}).get("low" if d == 1 else "high"))
    sweep = require_sweep or mode.endswith("sweep")
    if sweep and not pivot:
        raise ValueError("missing_swing")
    floor = max(row["fill_eligible_at_ms"], row["signal_decided_at_ms"])
    expiry = min(len(bars), int(row["entry_expiry_bars"]))
    step = 5 if case.interval == MINUTE else 1
    for i in range(0, expiry - step + 1, step):
        block = bars[i : i + step]
        if block[0]["event_time_ms"] < floor:
            continue
        lo, hi = min(x["low"] for x in block), max(x["high"] for x in block)
        close = block[-1]["close"]
        extreme = lo if d == 1 else hi
        if lo > zone.high or hi < zone.low:
            continue
        swept = bool(pivot and d * (extreme - pivot) < 0 < d * (close - pivot))
        if sweep and not swept:
            continue
        if (
            d * (close - block[0]["open"]) <= 0
            or d * (close - zone.center) < 0
            or not zone.low <= close <= zone.high
        ):
            continue
        j = i + step
        if step == 5:
            # A fresh 1m candle must break the completed 5m confirmation.
            if j >= expiry or d * (bars[j]["close"] - (hi if d == 1 else lo)) <= 0:
                continue
            extreme = min(lo, bars[j]["low"]) if d == 1 else max(hi, bars[j]["high"])
            j += 1
        if j < len(bars):
            return Trigger(
                j, block[0]["event_time_ms"], bars[j - 1]["event_time_ms"] + case.interval, extreme, swept
            )
    return None
