"""One WAVE population for offline books, execution ML and data-quality counts."""

from collections import Counter

from learning.wave.snapshot import DecisionWindow, verified


def select_wave(store, strategy, policy, start, end, exchange):
    """Window is half-open for decisions. Evidence must be available by end."""
    if not exchange or not 0 <= start < end:
        raise ValueError("Invalid WAVE observation window")
    window = DecisionWindow(exchange, start)
    cases, source = verified(store, strategy, policy, end, window=window)
    excluded = Counter(source["excluded"])
    eligible = source["scoped"] - excluded["immature"]
    scope = {
        "exchange": exchange,
        "timeframe": window.timeframe,
        "start_ms": start,
        "end_ms": end,
        "in_scope_total": source["scoped"],
        "immature": excluded["immature"],
        "eligible": eligible,
        "verified": len(cases),
        "unverified": eligible - len(cases),
        "mature_missing_label": excluded["not_terminal"] + excluded["late_label"],
        "late_bars": excluded["late_bars"],
        "excluded": dict(excluded),
    }
    return cases, scope, source
