"""
AI Decision Engine Module.
Executes LLM structured evaluation with automatic, fail-safe degradation
to the Layer 2 Rule Engine when LLM is unavailable or times out.
"""

import json
import logging
import os
from typing import Any, Callable, Dict, Optional

from ai.models import (
    DCAStrategy,
    TradeAction,
    TradeContext,
    TradeDecision,
    TradeDecisionSchema,
)
from ai.prompts.trade_analysis import build_trade_analysis_prompt
from ai.safety_validator import SafetyValidator

logger = logging.getLogger(__name__)


class AIDecisionEngine:
    """
    LLM-powered decision engine with structured output and rule-based fallback.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = "gemini-2.5-flash",
        temperature: float = 0.1,
        safety_validator: Optional[SafetyValidator] = None,
        llm_caller: Optional[Callable[[str], Any]] = None,
    ):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.model_name = model_name
        self.temperature = temperature
        self.safety_validator = safety_validator or SafetyValidator()
        self.llm_caller = llm_caller
        self._client: Optional[Any] = None

        if self.api_key and not self.llm_caller:
            self._init_genai_client()

    def _init_genai_client(self) -> None:
        """Initialize Google GenAI client if available and api_key is set."""
        try:
            from google import genai
            self._client = genai.Client(api_key=self.api_key)
            logger.info("Initialized Google GenAI client for model %s", self.model_name)
        except Exception as exc:
            logger.warning("Could not initialize Google GenAI client: %s. Using rule fallback.", exc)
            self._client = None

    async def evaluate(self, context: TradeContext) -> TradeDecision:
        """
        Evaluate market context and produce a trade decision.
        Always routes through SafetyValidator for hard risk verification.
        """
        decision: Optional[TradeDecision] = None

        # 1. Attempt LLM evaluation if available
        if self.llm_caller or self._client:
            try:
                decision = await self._call_llm(context)
            except Exception as exc:
                logger.warning("LLM evaluation failed (%s). Falling back to Rule Engine.", exc)
                decision = None

        # 2. Fallback to Layer 2 Rule Engine if LLM was skipped or failed (AC-3.5)
        if decision is None:
            decision = self._fallback_rule_decision(context)

        # 3. MANDATORY: Safety validation with absolute veto power (AC-3.1, AC-3.2)
        final_decision = self.safety_validator.validate(decision, context)
        return final_decision

    async def _call_llm(self, context: TradeContext) -> TradeDecision:
        """Call LLM and parse structured JSON decision."""
        prompt = build_trade_analysis_prompt(context)

        raw_text = ""
        if self.llm_caller:
            # Custom callable / mock injected
            res = self.llm_caller(prompt)
            if hasattr(res, "__await__"):
                res = await res
            raw_text = str(res)
        elif self._client:
            from google.genai import types

            response = self._client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=self.temperature,
                ),
            )
            raw_text = response.text or "{}"

        # Clean JSON markdown if wrapped in ```json ... ```
        clean_json = raw_text.strip()
        if clean_json.startswith("```json"):
            clean_json = clean_json[7:]
        elif clean_json.startswith("```"):
            clean_json = clean_json[3:]
        if clean_json.endswith("```"):
            clean_json = clean_json[:-3]
        clean_json = clean_json.strip()

        parsed_data = json.loads(clean_json)
        validated_schema = TradeDecisionSchema(**parsed_data)

        # Map to internal TradeDecision
        return TradeDecision(
            action=validated_schema.action.upper(),
            confidence=float(validated_schema.confidence),
            reasoning=validated_schema.reasoning,
            entry_price=float(validated_schema.entry_price or context.current_price),
            stop_loss=float(validated_schema.stop_loss),
            take_profit_1=float(validated_schema.take_profit_1),
            take_profit_2=float(validated_schema.take_profit_2),
            position_size_pct=float(validated_schema.position_size_pct),
            dca_strategy=validated_schema.dca_strategy.upper(),
            max_dca_steps=int(validated_schema.max_dca_steps),
            key_risks=list(validated_schema.key_risks),
            source="ai",
        )

    def _fallback_rule_decision(self, context: TradeContext) -> TradeDecision:
        """
        Derive a safe decision from Layer 2 Rule Engine outputs.
        Ensures system continuity even when offline.
        """
        setup = context.scalp_setup or {}
        if not setup:
            return TradeDecision(
                action=TradeAction.SKIP.value,
                confidence=0.0,
                reasoning="Rule fallback: No scalp setup detected",
                entry_price=context.current_price,
                source="rule_fallback",
            )

        direction = str(setup.get("direction", "")).upper()
        if "LONG" in direction or direction == "BUY":
            action = TradeAction.ENTER_LONG.value
        elif "SHORT" in direction or direction == "SELL":
            action = TradeAction.ENTER_SHORT.value
        else:
            action = TradeAction.SKIP.value

        score = float(setup.get("score", 7.0))
        # Normalize score (e.g. 7.5/10 -> 0.75)
        confidence = max(0.0, min(1.0, score / 10.0 if score > 1.0 else score))

        entry = float(setup.get("entry_price") or setup.get("entry") or context.current_price)
        stop = float(setup.get("stop_loss") or setup.get("stop") or 0.0)
        tp1 = float(setup.get("take_profit_1") or setup.get("tp1") or 0.0)
        tp2 = float(setup.get("take_profit_2") or setup.get("tp2") or 0.0)

        # Fallback conservative stop if not provided
        if stop <= 0 and entry > 0:
            atr = float(context.ta_indicators.get("atr", entry * 0.01))
            if action == TradeAction.ENTER_LONG.value:
                stop = round(entry - 1.5 * atr, 4)
                tp1 = round(entry + 2.0 * atr, 4)
            elif action == TradeAction.ENTER_SHORT.value:
                stop = round(entry + 1.5 * atr, 4)
                tp1 = round(entry - 2.0 * atr, 4)

        dca_mode = str(setup.get("dca_mode", "NONE")).upper()
        dca_strategy = DCAStrategy.NONE.value
        if "PULLBACK" in dca_mode or "BOUNDED" in dca_mode:
            dca_strategy = DCAStrategy.BOUNDED_PULLBACK.value
        elif "PYRAMID" in dca_mode:
            dca_strategy = DCAStrategy.TREND_PYRAMID.value

        return TradeDecision(
            action=action,
            confidence=confidence,
            reasoning=f"Rule fallback: Executing {setup.get('setup_type', 'scalp')} setup (score={score:.1f})",
            entry_price=entry,
            stop_loss=stop,
            take_profit_1=tp1,
            take_profit_2=tp2,
            position_size_pct=1.0,
            dca_strategy=dca_strategy,
            max_dca_steps=min(2, int(setup.get("max_dca_steps", 1))),
            key_risks=["LLM offline fallback - executed via deterministic rule engine"],
            source="rule_fallback",
        )
