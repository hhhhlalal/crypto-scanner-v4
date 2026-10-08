"""Validate executable quotes without renewing exchange timestamps."""
import math
from config.execution import EXECUTION


def executable_quote(quote, now_ms, config=EXECUTION, *, for_exit=False):
    try:
        if isinstance(quote["bid"], bool) or isinstance(quote["ask"], bool):
            return None
        bid, ask = float(quote["bid"]), float(quote["ask"])
        raw_stamp, raw_sequence = quote["event_ms"], quote.get("update_id", 0)
        if isinstance(raw_stamp, bool) or isinstance(raw_sequence, bool):
            return None
        stamp, sequence = int(raw_stamp), int(raw_sequence)
        if float(raw_stamp) != stamp or float(raw_sequence) != sequence or sequence < 0:
            return None
        max_age = config.exit_quote_max_age_ms if for_exit else config.quote_max_age_ms
        if not all(math.isfinite(x) and x > 0 for x in (bid, ask)) or ask < bid:
            return None
        if stamp <= 0 or not -config.quote_future_tolerance_ms <= now_ms - stamp <= max_age:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return {**quote, "bid": bid, "ask": ask, "event_ms": stamp,
            "update_id": sequence, "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10000}
