"""Closed-bar evidence for a pullback. Scores are directional, not probabilities."""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd


def _window(frame, minutes, size, cutoff=None):
    """Reject stale sequences, bad prints and gaps. The collector supplies closed bars only."""
    if frame is None or len(frame) < size or not isinstance(frame.index, pd.DatetimeIndex):
        return None
    recent = frame.iloc[-size:]
    period = minutes * 60_000
    opened = int(recent.index[-1].timestamp() * 1000) if not pd.isna(recent.index[-1]) else -1
    if opened % period or (cutoff is not None and not 0 <= cutoff - opened - period < period):
        return None
    if not (recent.index[1:] - recent.index[:-1] == pd.Timedelta(minutes=minutes)).all():
        return None
    try:
        o, h, low, c, v = recent[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float).T
    except (KeyError, ValueError, TypeError):
        return None
    if not (np.isfinite([o, h, low, c, v]).all() and (low > 0).all() and (v >= 0).all()
            and (low <= np.minimum(o, c)).all() and (np.maximum(o, c) <= h).all()):
        return None
    return o, h, low, c, v


def impulse(frame, side):
    """Signed close pressure and a one-bar reversal through the previous range midpoint."""
    window = _window(frame, 1, 6)
    if window is None:
        return 0., False
    o, h, low, c, v = window
    sign = 1 if side == "LONG" else -1
    span = h - low
    if span[-1] <= 0 or v[-1] <= 0:
        return 0., False
    clv = np.divide((c-low) - (h-c), span, out=np.zeros_like(c), where=span > 0)
    # A high close on a green candle accompanied by volume favours LONG, and vice versa.
    pressure = float(np.average(clv[-3:], weights=v[-3:]))
    efficiency = (c[-1]-c[-2]) / max(np.abs(np.diff(c)).sum(), span[-1])
    strength = float(sign * (clv[-1] + pressure + efficiency) / 3)
    reversal = (sign * (c[-1]-o[-1]) > 0 and sign * (c[-1]-c[-2]) > 0
                and sign * (c[-1]-(h[-2]+low[-2])/2) > 0 and sign * clv[-1] >= 0.5
                and v[-1] >= np.median(v[:-1]) and strength > 0)
    return strength, bool(reversal)


def target_room(frame, side: str, entry: float, atr: float, cutoff=None) -> Optional[float]:
    """Distance to the nearest opposing pivot, confirmed by two *closed* bars to its right."""
    window = _window(frame, 5, 24, cutoff)
    if window is None or not math.isfinite(atr) or atr <= 0:
        return None
    _, high, low, _, _ = window
    sign = 1 if side == "LONG" else -1
    prices = high if sign == 1 else -low
    levels = [p for i, p in enumerate(prices) if 2 <= i < len(prices)-2
              and p > max(prices[i-2:i]) and p > max(prices[i+1:i+3]) and p > sign * entry]
    if not levels:
        return None
    return max(0., float(min(levels) - sign * entry - 0.1 * atr))


def defended_pullback(frame, side, cutoff):
    """Only reprice a rejected signal after a high-volume rejection of the previous range."""
    window = _window(frame, 5, 7, cutoff) if cutoff is not None else None
    if window is None:
        return False
    _, high, low, close, volume = window
    sign = 1 if side == "LONG" else -1
    extreme = low if sign > 0 else -high
    level = min(extreme[:-1])
    return bool(extreme[-1] <= level < sign * close[-1]
                and sign * (close[-1] - (high[-1] + low[-1]) / 2) > 0
                and volume[-1] > 0 and volume[-1] >= np.median(volume[:-1]))
