"""Tracker subpackage - Paper trade tracking, khớp lệnh live & vòng đời lệnh."""

import importlib

__all__ = [
    "PaperTradeTracker",
    "simulate_retest_plan",
    "OutcomeAnalyzer",
    "MarketRouter",
]

_EXPORTS = {
    "PaperTradeTracker": (".paper_trade_tracker", "PaperTradeTracker"),
    "simulate_retest_plan": (".trade_lifecycle", "simulate_retest_plan"),
    "OutcomeAnalyzer": (".outcome_analyzer", "OutcomeAnalyzer"),
    "MarketRouter": (".market_router", "MarketRouter"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        mod_path, attr = _EXPORTS[name]
        mod = importlib.import_module(mod_path, package=__name__)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
