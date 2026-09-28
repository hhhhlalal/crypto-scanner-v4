"""
Rule-based Safety Validator for AI Decisions.
Ensures zero-lookahead bias, absolute risk boundaries, and non-bypassable guardrails.
"""

import logging
from abc import ABC, abstractmethod
from typing import List, Optional

from ai.models import SafetyCheckResult, TradeAction, TradeContext, TradeDecision

logger = logging.getLogger(__name__)


class SafetyRule(ABC):
    """Abstract base class for all hard safety rules."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Rule name identifier."""
        pass

    @abstractmethod
    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        """Evaluate trade decision against this rule."""
        pass


class MaxRiskPerTradeRule(SafetyRule):
    """Hard limit on maximum risk per trade (strictly <= 1.0% equity)."""

    def __init__(self, max_risk_pct: float = 1.0, extreme_risk_threshold: float = 3.0):
        self.max_risk_pct = max_risk_pct
        self.extreme_risk_threshold = extreme_risk_threshold

    @property
    def name(self) -> str:
        return "MaxRiskPerTrade"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        if decision.position_size_pct > self.extreme_risk_threshold:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Extreme risk proposed ({decision.position_size_pct:.2f}% > {self.extreme_risk_threshold:.2f}%). Rejected.",
                action="REJECT",
            )

        if decision.position_size_pct > self.max_risk_pct:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Risk {decision.position_size_pct:.2f}% exceeds {self.max_risk_pct:.2f}%. Clamped to {self.max_risk_pct:.2f}%.",
                action="MODIFY",
                adjusted_fields={"position_size_pct": self.max_risk_pct},
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Risk within safe limit")


class MinConfidenceRule(SafetyRule):
    """AI confidence must be at least min_confidence (default 0.60) to enter trades."""

    def __init__(self, min_confidence: float = 0.60):
        self.min_confidence = min_confidence

    @property
    def name(self) -> str:
        return "MinConfidence"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        if decision.confidence < self.min_confidence:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Confidence {decision.confidence:.2f} below threshold {self.min_confidence:.2f}. Forcing SKIP.",
                action="REJECT",
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Confidence threshold met")


class MaxDrawdownHaltRule(SafetyRule):
    """Circuit breaker: Halts all new entries if portfolio drawdown >= 5.0%."""

    def __init__(self, max_dd_pct: float = 5.0):
        self.max_dd_pct = max_dd_pct

    @property
    def name(self) -> str:
        return "MaxDrawdownHalt"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        if context.current_drawdown_pct >= self.max_dd_pct:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Portfolio drawdown {context.current_drawdown_pct:.2f}% >= {self.max_dd_pct:.2f}%. Trading halted.",
                action="REJECT",
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Drawdown within limit")


class MaxOpenPositionsRule(SafetyRule):
    """Limits the number of concurrent open positions (default 5)."""

    def __init__(self, max_positions: int = 5):
        self.max_positions = max_positions

    @property
    def name(self) -> str:
        return "MaxOpenPositions"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        if context.open_positions_count >= self.max_positions:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Open positions ({context.open_positions_count}) reached maximum limit ({self.max_positions}).",
                action="REJECT",
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Open positions within limit")


class MaxCorrelatedExposureRule(SafetyRule):
    """Limits total portfolio exposure across highly correlated assets (default 3.0%)."""

    def __init__(self, max_exposure_pct: float = 3.0):
        self.max_exposure_pct = max_exposure_pct

    @property
    def name(self) -> str:
        return "MaxCorrelatedExposure"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        if context.total_exposure_pct >= self.max_exposure_pct:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Portfolio exposure {context.total_exposure_pct:.2f}% >= {self.max_exposure_pct:.2f}%.",
                action="REJECT",
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Exposure within limit")


class StopLossSanityRule(SafetyRule):
    """Ensures stop loss and take profit are placed on the correct side of entry."""

    @property
    def name(self) -> str:
        return "StopLossSanity"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        entry = decision.entry_price or context.current_price
        stop = decision.stop_loss
        tp1 = decision.take_profit_1

        if entry <= 0 or stop <= 0:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason="Invalid price parameters: entry and stop_loss must be positive.",
                action="REJECT",
            )

        if decision.action == TradeAction.ENTER_LONG.value:
            if stop >= entry:
                return SafetyCheckResult(
                    violated=True,
                    rule_name=self.name,
                    reason=f"LONG Stop loss ({stop}) must be strictly below entry price ({entry}).",
                    action="REJECT",
                )
            if tp1 > 0 and tp1 <= entry:
                return SafetyCheckResult(
                    violated=True,
                    rule_name=self.name,
                    reason=f"LONG Take profit ({tp1}) must be strictly above entry price ({entry}).",
                    action="REJECT",
                )

        elif decision.action == TradeAction.ENTER_SHORT.value:
            if stop <= entry:
                return SafetyCheckResult(
                    violated=True,
                    rule_name=self.name,
                    reason=f"SHORT Stop loss ({stop}) must be strictly above entry price ({entry}).",
                    action="REJECT",
                )
            if tp1 > 0 and tp1 >= entry:
                return SafetyCheckResult(
                    violated=True,
                    rule_name=self.name,
                    reason=f"SHORT Take profit ({tp1}) must be strictly below entry price ({entry}).",
                    action="REJECT",
                )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Stop loss geometry valid")


class MaxDCAStepsRule(SafetyRule):
    """Retired DCA fields are normalized to disabled for legacy callers."""

    def __init__(self, max_steps: int = 0):
        self.max_steps = 0

    @property
    def name(self) -> str:
        return "MaxDCASteps"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.max_dca_steps != 0 or decision.dca_strategy != "NONE":
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"DCA steps ({decision.max_dca_steps}) exceeds max allowed ({self.max_steps}). Clamped.",
                action="MODIFY",
                adjusted_fields={"max_dca_steps": 0, "dca_strategy": "NONE"},
            )
        return SafetyCheckResult(violated=False, rule_name=self.name, reason="DCA steps within limit")


class SafetyValidator:
    """
    Central safety validator executing hard rules with absolute veto power.
    No AI decision can bypass this layer.
    """

    def __init__(self, custom_rules: Optional[List[SafetyRule]] = None):
        if custom_rules is not None:
            self.rules = custom_rules
        else:
            self.rules = [
                MaxDrawdownHaltRule(max_dd_pct=5.0),
                MaxOpenPositionsRule(max_positions=5),
                MaxCorrelatedExposureRule(max_exposure_pct=3.0),
                MinConfidenceRule(min_confidence=0.60),
                MaxRiskPerTradeRule(max_risk_pct=1.0, extreme_risk_threshold=3.0),
                StopLossSanityRule(),
                MaxDCAStepsRule(max_steps=0),
            ]

    def validate(self, decision: TradeDecision, context: TradeContext) -> TradeDecision:
        """
        Validate decision against all hard rules.
        Modifies or vetoes decision if rules are violated.
        """
        veto_reasons: List[str] = []
        modifications: List[str] = []
        is_rejected = False

        for rule in self.rules:
            result = rule.evaluate(decision, context)
            if not result.violated:
                continue

            if result.action == "REJECT":
                is_rejected = True
                veto_reasons.append(f"[{rule.name}] {result.reason}")
                logger.warning("SafetyValidator VETO: %s - %s", rule.name, result.reason)
            elif result.action == "MODIFY":
                for field_name, value in result.adjusted_fields.items():
                    setattr(decision, field_name, value)
                    msg = f"[{rule.name}] Adjusted {field_name} -> {value}: {result.reason}"
                    modifications.append(msg)
                    logger.info("SafetyValidator MODIFY: %s", msg)

        if is_rejected:
            decision.action = TradeAction.SKIP.value
            decision.is_approved = False
            decision.veto_reasons = veto_reasons
            decision.modifications = modifications
            return decision

        # If not rejected, approve if actionable or non-actionable skip
        decision.is_approved = True
        decision.veto_reasons = veto_reasons
        decision.modifications = modifications
        return decision
