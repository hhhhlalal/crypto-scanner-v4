"""
Legacy predictor_model.py facade.
This module has been refactored and split into the `scoring/` package.
This file is kept for backward compatibility with existing imports.
"""

from scoring import (
    DerivativesSignal,
    TradePlan,
    ScoreResult,
    score_derivatives,
    build_trade_plan,
    build_smart_trade_plan,
    enrich_trade_plan_with_liquidity,
    apply_funding_to_trade_plan,
    finalize_setup_score,
    MLTrendPredictor,
    build_ml_features,
    MultiFactorScorer,
)

__all__ = [
    "DerivativesSignal",
    "TradePlan",
    "ScoreResult",
    "score_derivatives",
    "build_trade_plan",
    "build_smart_trade_plan",
    "enrich_trade_plan_with_liquidity",
    "apply_funding_to_trade_plan",
    "finalize_setup_score",
    "MLTrendPredictor",
    "build_ml_features",
    "MultiFactorScorer",
]
