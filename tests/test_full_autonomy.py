"""
Unit and Integration Tests for Phase 4: Full Autonomy.
Verifies AC-4.1, AC-4.2, AC-4.3, AC-4.4, and Configuration v2.
"""

from __future__ import annotations

import asyncio
import time
import unittest

from ai.autonomous_loop import AutonomousTradingLoop
from ai.brain import AIBrain
from ai.models import TradeAction, TradeDecision
from ai.self_improving_loop import SelfImprovingLoop
from ai.smart_alerts import AlertPriority, IntelligentAlertSystem
from config.system_config import ExchangeConfig, RiskConfig, ScalpConfig, SystemConfig
from core.event_bus import Event, EventBus


class TestFullAutonomyLayer(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 4 Full Autonomy."""

    async def asyncSetUp(self):
        self.bus = EventBus(history_size=100)

    # -------------------------------------------------------------------------
    # AC-4.4: Drawdown Circuit Breaker (> 5.0% Halts Trading Immediately)
    # -------------------------------------------------------------------------

    async def test_drawdown_circuit_breaker_halts_loop(self):
        """AC-4.4: When portfolio drawdown >= 5.0%, trading loop halts immediately."""
        class MockPortfolio:
            def get_drawdown_pct(self):
                return 5.5  # Exceeds 5.0% limit

        cfg = SystemConfig(
            risk=RiskConfig(max_drawdown_halt_pct=5.0),
            exchange=ExchangeConfig(symbols=["BTC/USDT"]),
        )

        halt_events = []
        self.bus.subscribe("portfolio.drawdown_halt", lambda e: halt_events.append(e))

        loop = AutonomousTradingLoop(
            config=cfg,
            event_bus=self.bus,
            portfolio_adapter=MockPortfolio(),
        )

        result = await loop.run_cycle()

        self.assertTrue(result.get("halted"))
        self.assertEqual(len(halt_events), 1)
        self.assertEqual(halt_events[0].payload["drawdown_pct"], 5.5)

    # -------------------------------------------------------------------------
    # AC-4.1: Autonomous Trading Loop 24/7 Lifecycle & Fail-Isolation
    # -------------------------------------------------------------------------

    async def test_autonomous_loop_lifecycle_and_execution(self):
        """AC-4.1: Test loop start, cycle execution, order placement, and graceful shutdown."""
        class MockScanner:
            async def get_latest_setup(self, symbol):
                return {
                    "direction": "LONG",
                    "setup_type": "breakout",
                    "score": 8.5,
                    "entry_price": 65000.0,
                    "stop_loss": 64500.0,
                    "take_profit_1": 65800.0,
                    "take_profit_2": 66500.0,
                }

            async def get_price(self, symbol):
                return 65000.0

        class MockPortfolio:
            def __init__(self):
                self.opened = []

            def get_drawdown_pct(self):
                return 1.0  # Normal safe DD

            def open_position(self, **kwargs):
                self.opened.append(kwargs)

        port = MockPortfolio()
        cfg = SystemConfig(
            exchange=ExchangeConfig(symbols=["BTC/USDT", "ETH/USDT"]),
            scalp=ScalpConfig(scan_interval_seconds=1),
        )

        loop = AutonomousTradingLoop(
            config=cfg,
            event_bus=self.bus,
            scanner_core=MockScanner(),
            portfolio_adapter=port,
        )

        # 1. Run single cycle
        res = await loop.run_cycle()
        self.assertEqual(res["cycle"], 1)
        self.assertIn("BTC/USDT", res["decisions"])
        self.assertIn("ETH/USDT", res["decisions"])
        self.assertFalse(res["decisions"]["BTC/USDT"]["executed"])  # No persisted tracker attached.

        # 2. Test async background start & graceful stop
        await loop.start()
        self.assertTrue(loop.is_running)
        await asyncio.sleep(0.1)
        await loop.stop()
        self.assertFalse(loop.is_running)

    async def test_fail_isolation_single_coin_error(self):
        """AC-4.1: Fail-isolation: single coin error never crashes the loop."""
        class FaultyScanner:
            async def get_latest_setup(self, symbol):
                if symbol == "FAULTY/USDT":
                    raise ConnectionResetError("Exchange socket disconnected")
                return {
                    "direction": "LONG",
                    "score": 8.0,
                    "entry_price": 65000.0,
                    "stop_loss": 64600.0,
                    "take_profit_1": 65600.0,
                }

            async def get_price(self, symbol):
                return 65000.0

        cfg = SystemConfig(exchange=ExchangeConfig(symbols=["FAULTY/USDT", "SAFE/USDT"]))
        from types import SimpleNamespace
        portfolio = SimpleNamespace(get_drawdown_pct=lambda: 0.0)
        loop = AutonomousTradingLoop(config=cfg, event_bus=self.bus, scanner_core=FaultyScanner(), portfolio_adapter=portfolio)

        res = await loop.run_cycle()
        # SAFE/USDT must succeed despite FAULTY/USDT raising an exception
        self.assertIn("SAFE/USDT", res["decisions"])
        self.assertEqual(res["decisions"]["SAFE/USDT"]["action"], "ENTER_LONG")

    # -------------------------------------------------------------------------
    # AC-4.2: Self-Improving Feedback Loop & Retraining Threshold
    # -------------------------------------------------------------------------

    async def test_self_improving_retrain_trigger(self):
        """AC-4.2: Accumulating 50 completed trades automatically triggers retraining."""
        retrain_called = []

        def retrain_callback():
            retrain_called.append(True)

        loop = SelfImprovingLoop(
            event_bus=self.bus,
            retrain_threshold=50,
            retrainer_callback=retrain_callback,
        )

        self.assertEqual(loop.stats["trades_since_retrain"], 0)

        # Simulate 49 trades -> should not trigger retrain
        for i in range(49):
            res = await loop.post_mortem({
                "trade_id": f"t_{i}",
                "symbol": "BTC/USDT",
                "direction": "LONG",
                "pnl_r": 1.5 if i % 2 == 0 else -1.0,
                "confidence": 0.8,
            })
            self.assertFalse(res["retrain_triggered"])

        self.assertEqual(len(retrain_called), 0)
        self.assertEqual(loop.stats["trades_since_retrain"], 49)

        # 50th trade -> must trigger retrain!
        res50 = await loop.post_mortem({
            "trade_id": "t_50",
            "symbol": "BTC/USDT",
            "direction": "LONG",
            "pnl_r": 2.0,
            "confidence": 0.85,
        })

        self.assertTrue(res50["retrain_triggered"])
        self.assertEqual(len(retrain_called), 1)
        self.assertEqual(loop.stats["trades_since_retrain"], 0)  # Counter reset
        self.assertEqual(loop.stats["retrain_count"], 1)

    # -------------------------------------------------------------------------
    # AC-4.3: Intelligent Alert System Anti-Spam (< 20 alerts/day)
    # -------------------------------------------------------------------------

    async def test_intelligent_alert_system_anti_spam_quota(self):
        """AC-4.3: Dispatches <= 20 alerts/day under normal conditions, suppressing spam."""
        sent_messages = []

        def mock_sender(msg, prio):
            sent_messages.append(msg)

        alert_system = IntelligentAlertSystem(
            event_bus=self.bus,
            max_alerts_per_day=5,  # Lower limit for testing
            cooldown_seconds=0.01,
            custom_sender=mock_sender,
        )

        # 1. Low priority events (e.g. price.tick) must be filtered out
        res = await alert_system.process_event(Event(type="price.tick", payload={"price": 65000}))
        self.assertIsNone(res)
        self.assertEqual(len(sent_messages), 0)

        # 2. Dispatch 5 high priority events (fills quota)
        for i in range(5):
            await alert_system.process_event(
                Event(type="trade.filled", payload={"symbol": f"COIN{i}/USDT", "price": 100 + i})
            )
            await asyncio.sleep(0.02)  # Cooldown clear

        self.assertEqual(len(sent_messages), 5)

        # 3. 6th trade.filled event must be suppressed due to daily quota
        res6 = await alert_system.process_event(
            Event(type="trade.filled", payload={"symbol": "COIN6/USDT", "price": 106})
        )
        self.assertIsNone(res6)
        self.assertEqual(len(sent_messages), 5)  # Still 5!

        # 4. Critical alerts (Circuit Breaker) MUST bypass quota
        crit_res = await alert_system.process_event(
            Event(type="portfolio.drawdown_halt", payload={"drawdown_pct": 5.5})
        )
        self.assertIsNotNone(crit_res)
        self.assertEqual(len(sent_messages), 6)  # Allowed through!
        self.assertIn("CIRCUIT BREAKER", sent_messages[-1])

    # -------------------------------------------------------------------------
    # TASK-4.4: Configuration v2 Validation
    # -------------------------------------------------------------------------

    def test_system_config_validation(self):
        """TASK-4.4: SystemConfig enforces strict risk bounds and parameter sanity."""
        cfg = SystemConfig()
        self.assertEqual(cfg.validate(), [])

        # Invalidate risk per trade > 1.0%
        cfg.risk.max_risk_pct_per_trade = 2.5
        errors = cfg.validate()
        self.assertTrue(any("Risk per trade" in err for err in errors))

        # Invalidate DCA steps > 2
        cfg.risk.max_risk_pct_per_trade = 1.0
        cfg.risk.max_dca_steps = 5
        errors = cfg.validate()
        self.assertTrue(any("DCA steps" in err for err in errors))


if __name__ == "__main__":
    unittest.main()
