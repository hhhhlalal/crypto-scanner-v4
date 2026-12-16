"""
Rule-based Safety Validator for AI Decisions.
Ensures zero-lookahead bias, absolute risk boundaries, and non-bypassable guardrails.
"""

import logging
import math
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


class ConfidenceCalibratedSizingRule(SafetyRule):
    """Adjusts position size based on AI confidence (Pseudo-Kelly)."""

    def __init__(self, base_risk_pct: float = 1.0, kelly_multiplier: float = 0.5):
        self.base_risk_pct = base_risk_pct
        self.kelly_multiplier = kelly_multiplier

    @property
    def name(self) -> str:
        return "ConfidenceCalibratedSizing"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        p = decision.confidence
        if p <= 0:
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="No confidence value")

        q = 1.0 - p
        b = 1.5 # Conservative reward:risk ratio
        
        kelly_f = (p * b - q) / b
        
        if kelly_f <= 0:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Negative Kelly Fraction ({kelly_f:.2f}). Confidence {p:.2f} too low. Forcing SKIP.",
                action="REJECT",
            )
            
        target_risk = min(self.base_risk_pct, kelly_f * self.base_risk_pct * self.kelly_multiplier)
        target_risk = max(0.1, target_risk)

        if abs(decision.position_size_pct - target_risk) > 0.01:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"Adjusted risk to {target_risk:.2f}% based on confidence {p:.2f} (Kelly)",
                action="MODIFY",
                adjusted_fields={"position_size_pct": target_risk},
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Size aligns with Kelly fraction")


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

        risk = context.correlated_stop_risk_pct
        if risk is None:
            # Legacy callers lack stop budgets. Preserve the conservative legacy
            # cap for those callers only, never mix it into scanner risk metrics.
            risk = context.total_exposure_pct
            metric = "Legacy gross exposure"
        else:
            metric = "Correlated stop risk"
        if isinstance(risk, bool) or not isinstance(risk, (int, float)) or not math.isfinite(risk) or risk < 0:
            return SafetyCheckResult(violated=True, rule_name=self.name,
                                     reason="Invalid exposure evidence", action="REJECT")
        if risk >= self.max_exposure_pct:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=f"{metric} {risk:.2f}% >= {self.max_exposure_pct:.2f}%.",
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


# ============================================================================
# SAFE-001: Volatility Regime Rule
# ============================================================================
class VolatilityRegimeRule(SafetyRule):
    """Giảm size khi ATR hiện tại vượt quá bội số ATR trung bình.

    Trong điều kiện biến động cực đoan (flash crash, FOMC spike),
    slippage và stop-hunt tăng mạnh. Rule này KHÔNG reject lệnh
    mà MODIFY position_size_pct xuống mức an toàn hơn.
    """

    def __init__(
        self,
        atr_extreme_multiplier: float = 2.5,
        size_reduction_pct: float = 0.5,
    ):
        self.atr_extreme_multiplier = atr_extreme_multiplier
        self.size_reduction_pct = size_reduction_pct

    @property
    def name(self) -> str:
        return "VolatilityRegime"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        # Fail-open: nếu không có dữ liệu ATR, cho qua (không block).
        if context.atr_current is None or context.atr_average is None:
            return SafetyCheckResult(
                violated=False, rule_name=self.name, reason="ATR data unavailable; skipping check"
            )
        if context.atr_average <= 0:
            return SafetyCheckResult(
                violated=False, rule_name=self.name, reason="ATR average non-positive; skipping check"
            )

        atr_ratio = context.atr_current / context.atr_average
        if atr_ratio >= self.atr_extreme_multiplier:
            reduced_size = round(decision.position_size_pct * self.size_reduction_pct, 4)
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=(
                    f"Extreme volatility detected: ATR ratio {atr_ratio:.2f}x "
                    f"(>= {self.atr_extreme_multiplier:.1f}x). "
                    f"Size reduced from {decision.position_size_pct:.2f}% to {reduced_size:.2f}%."
                ),
                action="MODIFY",
                adjusted_fields={"position_size_pct": reduced_size},
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Volatility within normal range")


# ============================================================================
# SAFE-002: Spread Sanity Rule
# ============================================================================
class SpreadSanityRule(SafetyRule):
    """Reject entry khi bid-ask spread quá rộng.

    Spread rộng = thanh khoản mỏng → slippage cao → SL có thể bị
    trượt vượt mức risk cho phép. Reject hoàn toàn thay vì modify
    vì slippage không thể kiểm soát bằng giảm size.
    """

    def __init__(self, max_spread_pct: float = 0.5):
        self.max_spread_pct = max_spread_pct

    @property
    def name(self) -> str:
        return "SpreadSanity"

    def evaluate(self, decision: TradeDecision, context: TradeContext) -> SafetyCheckResult:
        if decision.action not in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value):
            return SafetyCheckResult(violated=False, rule_name=self.name, reason="Non-entry action")

        # Fail-open: nếu không có dữ liệu spread, cho qua.
        if context.bid_ask_spread_pct is None:
            return SafetyCheckResult(
                violated=False, rule_name=self.name, reason="Spread data unavailable; skipping check"
            )

        if context.bid_ask_spread_pct > self.max_spread_pct:
            return SafetyCheckResult(
                violated=True,
                rule_name=self.name,
                reason=(
                    f"Bid-ask spread {context.bid_ask_spread_pct:.3f}% "
                    f"exceeds max {self.max_spread_pct:.2f}%. "
                    f"Slippage risk too high."
                ),
                action="REJECT",
            )

        return SafetyCheckResult(violated=False, rule_name=self.name, reason="Spread within acceptable range")


class SafetyValidator:
    """
    Central safety validator executing hard rules with absolute veto power.
    No AI decision can bypass this layer.
    """

    def __init__(self, custom_rules: Optional[List[SafetyRule]] = None, config=None):
        if custom_rules is not None:
            self.rules = custom_rules
        else:
            # SAFE-003: Đọc thresholds từ config thay vì hardcode.
            if config is None:
                try:
                    from config import SAFETY
                    config = SAFETY
                except ImportError:
                    config = None

            if config is not None:
                self.rules = [
                    MaxDrawdownHaltRule(max_dd_pct=config.max_drawdown_pct),
                    MaxOpenPositionsRule(max_positions=config.max_positions),
                    MaxCorrelatedExposureRule(max_exposure_pct=config.max_correlated_exposure_pct),
                    MinConfidenceRule(min_confidence=config.min_confidence),
                    MaxRiskPerTradeRule(
                        max_risk_pct=config.max_risk_pct,
                        extreme_risk_threshold=config.extreme_risk_threshold,
                    ),
                    StopLossSanityRule(),
                    MaxDCAStepsRule(max_steps=0),
                ]
                # SAFE-001: Volatility Regime Rule (conditional)
                if config.volatility_rule_enabled:
                    self.rules.append(VolatilityRegimeRule(
                        atr_extreme_multiplier=config.atr_extreme_multiplier,
                        size_reduction_pct=config.volatile_size_reduction_pct,
                    ))
                # SAFE-002: Spread Sanity Rule (conditional)
                if config.spread_rule_enabled:
                    self.rules.append(SpreadSanityRule(
                        max_spread_pct=config.max_spread_pct,
                    ))
            else:
                # Fallback: giữ default cũ nếu config không khả dụng.
                self.rules = [
                    MaxDrawdownHaltRule(max_dd_pct=5.0),
                    MaxOpenPositionsRule(max_positions=5),
                    MaxCorrelatedExposureRule(max_exposure_pct=3.0),
                    MinConfidenceRule(min_confidence=0.60),
                    ConfidenceCalibratedSizingRule(base_risk_pct=1.0, kelly_multiplier=0.5),
                    MaxRiskPerTradeRule(max_risk_pct=1.0, extreme_risk_threshold=3.0),
                    StopLossSanityRule(),
                    MaxDCAStepsRule(max_steps=0),
                    VolatilityRegimeRule(),
                    SpreadSanityRule(),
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
