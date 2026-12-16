"""Causal, unitless 5m features for the replay experiments."""
from __future__ import annotations

from learning.capture.market_observatory import valid_candle

INTERVAL = 300_000
CANDLE_FEATURES = ("body", "upper_wick", "lower_wick", "close_location", "range_atr",
                   "high_distance_atr", "low_distance_atr")


def closed_context(history, cutoff):
    """Require an intact ordered window. The last candle is outside its reference."""
    if type(cutoff) is not int or not history or len(history) < 21:
        return None
    rows = history[-21:]
    if any(not isinstance(r, dict) or not valid_candle(r) or type(r["event_time_ms"]) is not int
           for r in rows):
        return None
    if any(b["event_time_ms"] - a["event_time_ms"] != INTERVAL for a, b in zip(rows, rows[1:])):
        return None
    close_ms = rows[-1]["event_time_ms"] + INTERVAL
    if not 0 <= cutoff - close_ms < INTERVAL:
        return None
    prices = [tuple(float(r[k]) for k in ("open", "high", "low", "close", "volume")) for r in rows]
    o, h, low, c, volume = prices[-1]
    atr = sum(max(b[1], a[3])-min(b[2], a[3]) for a, b in zip(prices[-15:-1], prices[-14:])) / 14
    width = h-low
    typical = sum(r[4] for r in prices[:-1]) / 20
    if width <= 0 or atr <= 0 or typical <= 0:
        return None
    high20 = max(r[1] for r in prices[:-1])
    low20 = min(r[2] for r in prices[:-1])
    return dict(close_ms=close_ms, low=low, high=h, atr=atr, range_atr=width/atr,
                body=(c-o)/width, upper_wick=(h-max(o, c))/width, lower_wick=(min(o, c)-low)/width,
                close_location=(c-low)/width, relative_volume=volume/typical,
                high_distance_atr=(high20-c)/atr, low_distance_atr=(c-low20)/atr)
