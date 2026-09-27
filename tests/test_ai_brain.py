"""
Unit and Integration Tests for AI Brain Layer (Phase 3).
Verifies AC-3.1, AC-3.2, AC-3.3, AC-3.4, AC-3.5, and EventBus integration.
Uses unittest.IsolatedAsyncioTestCase for native async execution without pytest-asyncio plugin dependency.
"""

from __future__ import annotations

import asyncio
import json
import time
import unittest

from ai.brain import AIBrain
from ai.context_builder import ContextBuilder, detect_trading_session
from ai.decision_engine import AIDecisionEngine
from ai.memory.trade_memory import TradeMemory, encode_features
from ai.models import PastTrade, TradeAction, TradeContext, TradeDecision
from ai.safety_validator import (
    MaxCorrelatedExposureRule,
    MaxDCAStepsRule,
    MaxDrawdownHaltRule,
    MaxOpenPositionsRule,
    MaxRiskPerTradeRule,
    MinConfidenceRule,
    SafetyValidator,
    StopLossSanityRule,
)
from core.event_bus import Event, EventBus


def create_sample_context() -> TradeContext:
    """Create a standard market context for testing."""
    return TradeContext(
        symbol="BTC/USDT",
        timeframe="5m",
        current_price=65000.0,
        ta_indicators={"rsi": 58.0, "adx": 26.0, "atr": 250.0, "atr_pct": 0.0038},
        scalp_setup={
            "direction": "LONG",
            "setup_type": "breakout_pullback",
            "score": 8.0,
            "entry_price": 65000.0,
            "stop_loss": 64600.0,
            "take_profit_1": 65600.0,
            "take_profit_2": 66200.0,
            "dca_mode": "BOUNDED_PULLBACK",
            "max_dca_steps": 1,
        },
        volume_profile={"poc": 64900.0, "vah": 65300.0, "val": 64500.0},
        liquidity={"imbalance": 0.25},
        macro_correlation={"btc_corr": 1.0},
        market_regime="trending_up",
        session_name="london",
        open_positions_count=1,
        total_exposure_pct=1.0,
        current_drawdown_pct=0.5,
        available_balance=9000.0,
        equity=10000.0,
    )


class TestAIBrainLayer(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 3 AI Brain Layer."""

    def setUp(self):
        self.context = create_sample_context()
        self.bus = EventBus(history_size=100)

    # -------------------------------------------------------------------------
    # AC-3.1 & AC-3.2: Safety Validator Non-Bypassable Hard Guardrails
    # -------------------------------------------------------------------------

    def test_safety_validator_clamps_excessive_risk(self):
        """AC-3.1 & AC-3.2: Risk > 1.0% is clamped down to 1.0%."""
        validator = SafetyValidator()
        decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.85,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            position_size_pct=2.0,  # Exceeds 1.0%
            source="ai",
        )

        validated = validator.validate(decision, self.context)

        self.assertTrue(validated.is_approved)
        self.assertEqual(validated.position_size_pct, 1.0)
        self.assertTrue(any("Clamped to 1.00%" in m for m in validated.modifications))

    def test_safety_validator_rejects_extreme_risk(self):
        """AC-3.2: Extreme risk (> 3.0%) is completely rejected (vetoed)."""
        validator = SafetyValidator()
        decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.90,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            position_size_pct=4.5,  # Extreme risk
            source="ai",
        )

        validated = validator.validate(decision, self.context)

        self.assertFalse(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.SKIP.value)
        self.assertTrue(any("Extreme risk proposed" in r for r in validated.veto_reasons))

    def test_safety_validator_rejects_inverted_stop_loss(self):
        """AC-3.2: LONG order with stop loss >= entry price must be vetoed."""
        validator = SafetyValidator()
        # Inverted: Stop loss 66000 > Entry 65000 for LONG
        bad_decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.85,
            entry_price=65000.0,
            stop_loss=66000.0,
            take_profit_1=67000.0,
            position_size_pct=1.0,
            source="ai",
        )

        validated = validator.validate(bad_decision, self.context)

        self.assertFalse(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.SKIP.value)
        self.assertTrue(any("Stop loss" in r for r in validated.veto_reasons))

    def test_safety_validator_drawdown_circuit_breaker(self):
        """AC-3.2: When portfolio drawdown >= 5.0%, all entries are halted."""
        validator = SafetyValidator()
        self.context.current_drawdown_pct = 5.2  # Exceeds 5.0%

        decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.95,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            position_size_pct=1.0,
        )

        validated = validator.validate(decision, self.context)

        self.assertFalse(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.SKIP.value)
        self.assertTrue(any("Trading halted" in r for r in validated.veto_reasons))

    def test_safety_validator_max_open_positions_limit(self):
        """AC-3.2: Reaching 5 open positions prevents taking new entries."""
        validator = SafetyValidator()
        self.context.open_positions_count = 5  # At capacity

        decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.85,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
        )

        validated = validator.validate(decision, self.context)

        self.assertFalse(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.SKIP.value)
        self.assertTrue(any("reached maximum limit" in r for r in validated.veto_reasons))

    def test_safety_validator_clamps_dca_steps(self):
        """AC-3.2: Max DCA steps > 2 is clamped to 2."""
        validator = SafetyValidator()
        decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.85,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            max_dca_steps=4,  # Exceeds 2
        )

        validated = validator.validate(decision, self.context)
        self.assertEqual(validated.max_dca_steps, 2)
        self.assertTrue(any("max_dca_steps" in m for m in validated.modifications))

    # -------------------------------------------------------------------------
    # AC-3.3: Minimum Confidence Threshold (> 0.60)
    # -------------------------------------------------------------------------

    def test_min_confidence_threshold_rejection(self):
        """AC-3.3: AI confidence < 0.60 forces SKIP."""
        validator = SafetyValidator()
        low_conf_decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.55,  # Below 0.60
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            position_size_pct=1.0,
        )

        validated = validator.validate(low_conf_decision, self.context)

        self.assertFalse(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.SKIP.value)
        self.assertTrue(any("below threshold 0.60" in r for r in validated.veto_reasons))

    def test_sufficient_confidence_approval(self):
        """AC-3.3: AI confidence >= 0.60 is approved when all other rules pass."""
        validator = SafetyValidator()
        good_decision = TradeDecision(
            action=TradeAction.ENTER_LONG.value,
            confidence=0.72,
            entry_price=65000.0,
            stop_loss=64600.0,
            take_profit_1=65600.0,
            position_size_pct=1.0,
        )

        validated = validator.validate(good_decision, self.context)

        self.assertTrue(validated.is_approved)
        self.assertEqual(validated.action, TradeAction.ENTER_LONG.value)
        self.assertTrue(validated.is_actionable)

    # -------------------------------------------------------------------------
    # AC-3.4: Trade Memory Performance (< 500ms recall latency)
    # -------------------------------------------------------------------------

    def test_trade_memory_recall_performance(self):
        """AC-3.4: Recalling similar trades must be well below 500ms (tested with 500 historical trades)."""
        memory = TradeMemory()

        for i in range(500):
            memory.store(
                trade_id=f"trade_{i}",
                symbol="BTC/USDT" if i % 2 == 0 else "ETH/USDT",
                direction="LONG" if i % 3 == 0 else "SHORT",
                entry_price=60000.0 + i,
                exit_price=61000.0 + i,
                pnl_r=1.5 if i % 2 == 0 else -1.0,
                outcome="WIN" if i % 2 == 0 else "LOSS",
                duration_bars=12,
                regime="trending_up" if i % 2 == 0 else "ranging",
                session="london",
                features={"rsi": 40.0 + (i % 30), "adx": 20.0 + (i % 20), "atr_pct": 0.005},
            )

        self.assertEqual(memory.count(), 500)

        start_time = time.perf_counter()
        results = memory.recall(
            symbol="BTC/USDT",
            features={"rsi": 55.0, "adx": 25.0, "atr_pct": 0.005, "regime": "trending_up", "session": "london"},
            k=5,
        )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        # AC-3.4: Must be under 500ms
        self.assertLess(elapsed_ms, 500.0)
        self.assertEqual(len(results), 5)
        self.assertTrue(all(isinstance(r, PastTrade) for r in results))
        self.assertGreaterEqual(results[0].similarity_score, results[-1].similarity_score)

    # -------------------------------------------------------------------------
    # AC-3.5: Fail-Safe Offline Mode (Graceful Fallback to Rule Engine)
    # -------------------------------------------------------------------------

    async def test_decision_engine_fallback_on_llm_failure(self):
        """AC-3.5: If LLM raises error or times out, fallback to Layer 2 Rule Engine."""
        def failing_llm(prompt: str):
            raise ConnectionError("LLM API network timeout")

        engine = AIDecisionEngine(llm_caller=failing_llm)
        decision = await engine.evaluate(self.context)

        self.assertIsNotNone(decision)
        self.assertEqual(decision.source, "rule_fallback")
        self.assertEqual(decision.action, TradeAction.ENTER_LONG.value)
        self.assertTrue(decision.is_approved)
        self.assertEqual(decision.entry_price, 65000.0)
        self.assertEqual(decision.stop_loss, 64600.0)
        self.assertIn("Rule fallback", decision.reasoning)

    async def test_decision_engine_offline_when_no_api_key(self):
        """AC-3.5: No API key configured cleanly falls back to Rule Engine."""
        engine = AIDecisionEngine(api_key="")
        decision = await engine.evaluate(self.context)

        self.assertEqual(decision.source, "rule_fallback")
        self.assertEqual(decision.action, TradeAction.ENTER_LONG.value)
        self.assertEqual(decision.confidence, 0.8)

    async def test_decision_engine_llm_success_path(self):
        """Test standard structured JSON generation path when LLM succeeds."""
        mock_response = json.dumps({
            "action": "ENTER_LONG",
            "confidence": 0.88,
            "reasoning": "Strong bullish breakout above POC with London session volume",
            "entry_price": 65000.0,
            "stop_loss": 64600.0,
            "take_profit_1": 65600.0,
            "take_profit_2": 66200.0,
            "position_size_pct": 1.0,
            "dca_strategy": "BOUNDED_PULLBACK",
            "max_dca_steps": 1,
            "key_risks": ["BTC high volatility wick"],
        })

        engine = AIDecisionEngine(llm_caller=lambda p: mock_response)
        decision = await engine.evaluate(self.context)

        self.assertEqual(decision.source, "ai")
        self.assertEqual(decision.action, TradeAction.ENTER_LONG.value)
        self.assertEqual(decision.confidence, 0.88)
        self.assertTrue(decision.is_approved)
        self.assertEqual(decision.dca_strategy, "BOUNDED_PULLBACK")

    # -------------------------------------------------------------------------
    # EventBus Integration & Coordinator Tests
    # -------------------------------------------------------------------------

    async def test_ai_brain_full_pipeline_with_event_bus(self):
        """Test AIBrain coordinator full pipeline emitting audit events to EventBus."""
        brain = AIBrain(event_bus=self.bus, auto_subscribe=False)

        published_events = []

        async def event_collector(event: Event):
            published_events.append(event)

        self.bus.subscribe("ai.*", event_collector)

        # Evaluate symbol
        decision = await brain.evaluate_symbol(
            symbol="BTC/USDT",
            current_price=65000.0,
            scalp_setup=self.context.scalp_setup,
            ta_indicators=self.context.ta_indicators,
            market_regime="trending_up",
        )

        await asyncio.sleep(0.05)

        self.assertTrue(decision.is_approved)
        types = [e.type for e in published_events]
        self.assertIn("ai.eval_started", types)
        self.assertIn("ai.decision_complete", types)

    async def test_ai_brain_records_trade_outcome(self):
        """Test trade outcome recording in AIBrain updates TradeMemory."""
        brain = AIBrain(auto_subscribe=False)
        self.assertEqual(brain.trade_memory.count(), 0)

        await brain.record_trade_outcome(
            trade_id="trade_1001",
            symbol="BTC/USDT",
            direction="LONG",
            entry_price=65000.0,
            exit_price=65800.0,
            pnl_r=2.0,
            outcome="WIN",
            duration_bars=15,
            regime="trending_up",
        )

        self.assertEqual(brain.trade_memory.count(), 1)
        recalled = brain.trade_memory.recall(symbol="BTC/USDT", k=1)
        self.assertEqual(len(recalled), 1)
        self.assertEqual(recalled[0].trade_id, "trade_1001")
        self.assertEqual(recalled[0].outcome, "WIN")


if __name__ == "__main__":
    unittest.main()
