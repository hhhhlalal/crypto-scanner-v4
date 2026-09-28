"""Validate executable quotes without renewing exchange timestamps."""
import math
from config.execution import EXECUTION


def executable_quote(quote, now_ms, config=EXECUTION):
    try:
        bid, ask = float(quote["bid"]), float(quote["ask"])
        stamp = int(quote["event_ms"])
        sequence = int(quote.get("update_id") or 0)
        if not all(math.isfinite(x) and x > 0 for x in (bid, ask)) or ask < bid:
            return None
        if stamp <= 0 or not -config.quote_future_tolerance_ms <= now_ms - stamp <= config.quote_max_age_ms:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return {**quote, "bid": bid, "ask": ask, "event_ms": stamp,
            "update_id": sequence, "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10000}
