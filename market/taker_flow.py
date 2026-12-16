"""Validate closed Binance aggregate intervals before using volume as a feature."""
import math
from data_collector.models import TakerVolumeFlow

_PERIODS = {"5m": 300000, "15m": 900000, "30m": 1800000,
            "1h": 3600000, "2h": 7200000, "4h": 14400000,
            "6h": 21600000, "12h": 43200000, "1d": 86400000}


def normalize_taker_flow(symbol, payload, period, limit, as_of_ms):
    step = _PERIODS.get(period)
    if step is None or not 1 <= limit <= 499 or not isinstance(payload, list):
        return None
    buckets = {}
    try:
        for row in payload:
            raw_stamp = float(row["timestamp"])
            stamp = int(raw_stamp)
            buy, sell = float(row["buyVol"]), float(row["sellVol"])
            if (raw_stamp != stamp or stamp <= 0 or stamp > as_of_ms or
                    not all(math.isfinite(v) and v >= 0 for v in (buy, sell))):
                return None
            # Binance timestamp is period START; an unfinished bucket is not causal.
            if stamp + step > as_of_ms:
                continue
            if stamp in buckets and buckets[stamp] != (buy, sell):
                return None
            buckets[stamp] = (buy, sell)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    stamps = sorted(buckets)[-limit:]
    if (len(stamps) != limit or any(b-a != step for a, b in zip(stamps, stamps[1:]))
            or as_of_ms - (stamps[-1] + step) > step + 60000):
        return None
    buy = sum(buckets[t][0] for t in stamps)
    sell = sum(buckets[t][1] for t in stamps)
    total = buy + sell
    if not math.isfinite(total) or total <= 0:
        return None
    window = step * limit
    return TakerVolumeFlow(
        symbol=symbol, buy_volume=buy, sell_volume=sell,
        buy_sell_ratio=buy/sell if sell else None,
        buy_pressure_pct=100*buy/total, taker_imbalance_ratio=(buy-sell)/total,
        cumulative_volume_delta_1h=buy-sell if window == 3600000 else None,
        window_start_ms=stamps[0], window_end_ms=stamps[-1]+step,
        window_ms=window, quality="complete_closed_intervals")
