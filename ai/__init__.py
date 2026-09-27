"""
AI Brain Layer Package.
LLM-powered reasoning with rule-based guardrails, memory, and EventBus integration.
"""

from ai.brain import AIBrain
from ai.context_builder import ContextBuilder
from ai.decision_engine import AIDecisionEngine
from ai.memory.trade_memory import TradeMemory
from ai.models import (
    DCAStrategy,
    PastTrade,
    SafetyCheckResult,
    TradeAction,
    TradeContext,
    TradeDecision,
    TradeDecisionSchema,
)
from ai.safety_validator import (
    MaxCorrelatedExposureRule,
    MaxDCAStepsRule,
    MaxDrawdownHaltRule,
    MaxOpenPositionsRule,
    MaxRiskPerTradeRule,
    MinConfidenceRule,
    SafetyRule,
    SafetyValidator,
    StopLossSanityRule,
)

__all__ = [
    "AIBrain",
    "ContextBuilder",
    "AIDecisionEngine",
    "SafetyValidator",
    "TradeMemory",
    "TradeAction",
    "DCAStrategy",
    "TradeContext",
    "TradeDecision",
    "TradeDecisionSchema",
    "PastTrade",
    "SafetyCheckResult",
    "SafetyRule",
    "MaxRiskPerTradeRule",
    "MinConfidenceRule",
    "MaxDrawdownHaltRule",
    "MaxOpenPositionsRule",
    "MaxCorrelatedExposureRule",
    "StopLossSanityRule",
    "MaxDCAStepsRule",
]
