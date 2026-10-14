"""Labs subpackage - Môi trường thực nghiệm, backtest, regime và scalp research."""

import importlib

__all__ = [
    "CostModel",
    "AdaptiveCycle",
    "CrowdSentimentAnalyzer",
    "classify_regime",
    "effective_regime_version",
    "RegimeEvaluation",
    "ScalpResearch",
    "ResearchConfig",
    "SessionBreakoutLab",
]

_EXPORTS = {
    "CostModel": (".backtest", "CostModel"),
    "AdaptiveCycle": (".adaptive_cycle", "AdaptiveCycle"),
    "CrowdSentimentAnalyzer": (".crowd_sentiment", "CrowdSentimentAnalyzer"),
    "classify_regime": (".regime", "classify_regime"),
    "effective_regime_version": (".regime", "effective_regime_version"),
    "RegimeEvaluation": (".regime_evaluation", "RegimeEvaluation"),
    "ScalpResearch": (".scalp_research", "ScalpResearch"),
    "ResearchConfig": (".scalp_research", "ResearchConfig"),
    "SessionBreakoutLab": (".session_breakout_lab", "SessionBreakoutLab"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        mod_path, attr = _EXPORTS[name]
        mod = importlib.import_module(mod_path, package=__name__)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
