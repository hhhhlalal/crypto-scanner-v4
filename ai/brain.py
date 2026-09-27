"""
Central AI Brain Coordinator.
Orchestrates Context Builder, Decision Engine, Safety Validator, and EventBus integration.
"""

import logging
import time
from typing import Any, Dict, Optional

from ai.context_builder import ContextBuilder
from ai.decision_engine import AIDecisionEngine
from ai.memory.trade_memory import TradeMemory
from ai.models import TradeAction, TradeContext, TradeDecision
from ai.safety_validator import SafetyValidator
from core.event_bus import Event, EventBus, get_event_bus

logger = logging.getLogger(__name__)


class AIBrain:
    """
    Central AI reasoning coordinator.
    Evaluates market signals, coordinates memory recall, invokes LLM with fallback,
    enforces hard safety vetoes, and communicates via the EventBus.
    """

    def __init__(
        self,
        event_bus: Optional[EventBus] = None,
        context_builder: Optional[ContextBuilder] = None,
        decision_engine: Optional[AIDecisionEngine] = None,
        safety_validator: Optional[SafetyValidator] = None,
        trade_memory: Optional[TradeMemory] = None,
        auto_subscribe: bool = True,
    ):
        self.event_bus = event_bus or get_event_bus()
        self.trade_memory = trade_memory or TradeMemory()
        self.safety_validator = safety_validator or SafetyValidator()
        self.context_builder = context_builder or ContextBuilder(trade_memory=self.trade_memory)
        self.decision_engine = decision_engine or AIDecisionEngine(
            safety_validator=self.safety_validator
        )
        self._subscribed = False

        if auto_subscribe and self.event_bus:
            self.subscribe_events()

    def subscribe_events(self) -> None:
        """Subscribe to system events on the EventBus."""
        if self._subscribed or not self.event_bus:
            return

        self._subscriptions = [
            self.event_bus.subscribe("signal.*", self._handle_signal_event),
            self.event_bus.subscribe("trade.closed", self._handle_trade_closed_event),
        ]
        self._subscribed = True
        logger.info("AIBrain subscribed to signal.* and trade.closed events.")

    def unsubscribe_events(self) -> None:
        """Unsubscribe from EventBus."""
        if not self._subscribed or not self.event_bus:
            return

        for sub in getattr(self, "_subscriptions", []):
            self.event_bus.unsubscribe(sub)
        self._subscriptions = []
        self._subscribed = False

    async def evaluate_symbol(
        self,
        symbol: str,
        current_price: float,
        timeframe: str = "5m",
        ta_indicators: Optional[Dict[str, Any]] = None,
        scalp_setup: Optional[Dict[str, Any]] = None,
        volume_profile: Optional[Dict[str, Any]] = None,
        liquidity: Optional[Dict[str, Any]] = None,
        macro_correlation: Optional[Dict[str, Any]] = None,
        market_regime: str = "ranging",
        portfolio_state: Optional[Dict[str, Any]] = None,
    ) -> TradeDecision:
        """
        Full 3-layer evaluation pipeline:
        1. Context Builder aggregates multi-source intelligence.
        2. Decision Engine generates decision (LLM or rule fallback).
        3. Safety Validator enforces non-bypassable guardrails.
        4. Publishes audit events to EventBus.
        """
        # Publish evaluation started
        if self.event_bus:
            await self.event_bus.publish(
                Event(
                    type="ai.eval_started",
                    payload={"symbol": symbol, "price": current_price, "timestamp": time.time()},
                    source="ai_brain",
                ),
                inline=True,
            )

        # 1. Build Context
        context = await self.context_builder.build(
            symbol=symbol,
            current_price=current_price,
            timeframe=timeframe,
            ta_indicators=ta_indicators,
            scalp_setup=scalp_setup,
            volume_profile=volume_profile,
            liquidity=liquidity,
            macro_correlation=macro_correlation,
            market_regime=market_regime,
            portfolio_state=portfolio_state,
        )

        # 2 & 3. Evaluate & Safety Validate
        decision = await self.decision_engine.evaluate(context)

        # 4. Audit events dispatch
        if self.event_bus:
            # Emit fallback notice if rule fallback was used
            if decision.source == "rule_fallback":
                await self.event_bus.publish(
                    Event(
                        type="ai.fallback_used",
                        payload={"symbol": symbol, "reason": decision.reasoning},
                        source="ai_brain",
                    ),
                    inline=True,
                )

            # Emit safety veto if vetoed
            if decision.veto_reasons:
                await self.event_bus.publish(
                    Event(
                        type="ai.safety_veto",
                        payload={
                            "symbol": symbol,
                            "veto_reasons": decision.veto_reasons,
                            "modifications": decision.modifications,
                        },
                        source="ai_brain",
                    ),
                    inline=True,
                )

            # Emit final decision
            await self.event_bus.publish(
                Event(
                    type="ai.decision_complete",
                    payload={
                        "symbol": symbol,
                        "action": decision.action,
                        "confidence": decision.confidence,
                        "is_approved": decision.is_approved,
                        "entry_price": decision.entry_price,
                        "stop_loss": decision.stop_loss,
                        "take_profit_1": decision.take_profit_1,
                        "position_size_pct": decision.position_size_pct,
                        "reasoning": decision.reasoning,
                        "source": decision.source,
                    },
                    source="ai_brain",
                ),
                inline=True,
            )

        return decision

    async def record_trade_outcome(
        self,
        trade_id: str,
        symbol: str,
        direction: str,
        entry_price: float,
        exit_price: float,
        pnl_r: float,
        outcome: str,
        duration_bars: int = 0,
        regime: str = "ranging",
        session: str = "asia",
        features: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record completed trade into TradeMemory for continuous RAG learning."""
        self.trade_memory.store(
            trade_id=trade_id,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            exit_price=exit_price,
            pnl_r=pnl_r,
            outcome=outcome,
            duration_bars=duration_bars,
            regime=regime,
            session=session,
            features=features,
        )
        logger.info("Recorded trade %s into TradeMemory (pnl_r=%.2f, outcome=%s)", trade_id, pnl_r, outcome)

    async def _handle_signal_event(self, event: Event) -> None:
        """Handle incoming signal from Rule Engine or Scanner."""
        payload = event.payload or {}
        symbol = payload.get("symbol")
        if not symbol:
            return

        price = float(payload.get("price") or payload.get("entry_price") or 0.0)
        setup = payload.get("setup") or payload
        regime = payload.get("regime", "ranging")

        try:
            await self.evaluate_symbol(
                symbol=symbol,
                current_price=price,
                scalp_setup=setup,
                market_regime=regime,
            )
        except Exception as exc:
            logger.error("Error in AIBrain signal handler for %s: %s", symbol, exc)

    async def _handle_trade_closed_event(self, event: Event) -> None:
        """Handle closed trade event to update TradeMemory."""
        payload = event.payload or {}
        trade_id = str(payload.get("trade_id") or payload.get("id") or "")
        if not trade_id:
            return

        await self.record_trade_outcome(
            trade_id=trade_id,
            symbol=payload.get("symbol", "UNKNOWN"),
            direction=payload.get("direction", "LONG"),
            entry_price=float(payload.get("entry_price", 0.0)),
            exit_price=float(payload.get("exit_price", 0.0)),
            pnl_r=float(payload.get("pnl_r", 0.0)),
            outcome=payload.get("outcome", "BREAK_EVEN"),
            duration_bars=int(payload.get("duration_bars", 0)),
            regime=payload.get("regime", "ranging"),
            session=payload.get("session", "asia"),
            features=payload.get("features"),
        )
