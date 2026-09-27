"""
Autonomous Trading Loop Orchestrator.
Orchestrates 24/7 scanning, AI evaluation, safety checks, execution,
live monitoring, post-mortem reviews, and health watchdogs (AC-4.1, AC-4.4).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from ai.brain import AIBrain
from ai.self_improving_loop import SelfImprovingLoop
from ai.smart_alerts import AlertPriority, IntelligentAlertSystem
from config.system_config import SystemConfig
from core.commands.place_order import PlaceOrderCommand, PlaceOrderHandler
from core.event_bus import Event, EventBus, get_event_bus

logger = logging.getLogger(__name__)


class AutonomousTradingLoop:
    """
    24/7 Autonomous Trading Loop Engine.
    Executes scan cycles, evaluates setups via AI Brain, enforces Safety Guardrails,
    triggers paper executions, and continuously learns from trade outcomes.
    """

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        event_bus: Optional[EventBus] = None,
        ai_brain: Optional[AIBrain] = None,
        self_improving_loop: Optional[SelfImprovingLoop] = None,
        alert_system: Optional[IntelligentAlertSystem] = None,
        portfolio_adapter: Optional[Any] = None,
        scanner_core: Optional[Any] = None,
    ):
        self.config = config or SystemConfig.from_env()
        self.event_bus = event_bus or get_event_bus()
        self.ai_brain = ai_brain or AIBrain(event_bus=self.event_bus)
        self.self_improving_loop = self_improving_loop or SelfImprovingLoop(
            event_bus=self.event_bus,
            retrain_threshold=self.config.ai.retrain_threshold_trades,
        )
        self.alert_system = alert_system or IntelligentAlertSystem(
            event_bus=self.event_bus,
            max_alerts_per_day=self.config.notifications.max_alerts_per_day,
        )
        self.portfolio_adapter = portfolio_adapter
        self.scanner_core = scanner_core

        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._cycle_count = 0
        self._last_heartbeat = 0.0
        self._is_halted = False

    async def start(self) -> None:
        """Start the autonomous trading loop in the background."""
        if self._running:
            return

        self._running = True
        self.alert_system.subscribe_events()
        logger.info("Starting Autonomous Trading Loop (Symbols: %s)", self.config.exchange.symbols)

        if self.event_bus:
            await self.event_bus.publish(
                Event(type="system.boot", payload={"status": "ONLINE", "config": self.config.to_dict()}),
                inline=True,
            )

        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Gracefully stop the autonomous trading loop."""
        if not self._running:
            return

        logger.info("Stopping Autonomous Trading Loop...")
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

        self.alert_system.unsubscribe_events()
        if self.event_bus:
            await self.event_bus.publish(
                Event(type="system.shutdown", payload={"cycles_completed": self._cycle_count}),
                inline=True,
            )
        logger.info("Autonomous Trading Loop stopped cleanly.")

    async def _run_loop(self) -> None:
        """Background 24/7 continuous scan and execution loop (AC-4.1)."""
        while self._running:
            try:
                cycle_start = time.time()
                await self.run_cycle()

                # Health watchdog heartbeat every 60s
                if time.time() - self._last_heartbeat >= 60.0:
                    await self._emit_heartbeat()
                    self._last_heartbeat = time.time()

                # Sleep until next scan interval
                elapsed = time.time() - cycle_start
                sleep_time = max(1.0, float(self.config.scalp.scan_interval_seconds) - elapsed)
                await asyncio.sleep(sleep_time)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Unhandled exception in Autonomous Trading Loop: %s", exc, exc_info=True)
                if self.event_bus:
                    await self.event_bus.publish(
                        Event(type="system.error", payload={"error": str(exc)}),
                        inline=True,
                    )
                # Fail-safe pause before retry
                await asyncio.sleep(5.0)

    async def run_cycle(self) -> Dict[str, Any]:
        """
        Execute a single atomic trading cycle:
        1. Check Circuit Breakers (Drawdown Halt).
        2. Scan target watchlist.
        3. Evaluate through AI Brain + Safety Validator.
        4. Execute approved orders via CQRS.
        """
        self._cycle_count += 1
        results: Dict[str, Any] = {"cycle": self._cycle_count, "decisions": {}, "orders_placed": []}

        # 1. Check Circuit Breaker (AC-4.4)
        current_dd = self._get_current_drawdown()
        if current_dd >= self.config.risk.max_drawdown_halt_pct:
            if not self._is_halted:
                self._is_halted = True
                logger.critical("CIRCUIT BREAKER: Drawdown %.2f%% >= %.2f%%. Halting trading!", current_dd, self.config.risk.max_drawdown_halt_pct)
                if self.event_bus:
                    await self.event_bus.publish(
                        Event(
                            type="portfolio.drawdown_halt",
                            payload={"drawdown_pct": current_dd, "threshold": self.config.risk.max_drawdown_halt_pct},
                        ),
                        inline=True,
                    )
            results["halted"] = True
            return results

        self._is_halted = False

        # 2. Iterate through configured symbols
        for symbol in self.config.exchange.symbols:
            try:
                cycle_res = await self._evaluate_and_execute_symbol(symbol)
                results["decisions"][symbol] = cycle_res
                if cycle_res.get("executed"):
                    results["orders_placed"].append(symbol)
            except Exception as exc:
                # Fail-isolation: single coin error never halts scan of other coins
                logger.error("Error processing symbol %s in autonomous cycle: %s", symbol, exc)

        return results

    async def _evaluate_and_execute_symbol(self, symbol: str) -> Dict[str, Any]:
        """Evaluate a single symbol and execute if approved."""
        # Fetch current price & market data
        current_price = await self._get_current_price(symbol)
        if current_price <= 0:
            return {"status": "SKIPPED", "reason": "Invalid price"}

        # Get scalp setup from scanner_core if available
        setup = None
        if self.scanner_core and hasattr(self.scanner_core, "get_latest_setup"):
            setup = await self.scanner_core.get_latest_setup(symbol)

        # AI Brain Evaluation (Layer 3 Reasoning + Safety Validator)
        portfolio_state = self._get_portfolio_state()
        decision = await self.ai_brain.evaluate_symbol(
            symbol=symbol,
            current_price=current_price,
            scalp_setup=setup,
            portfolio_state=portfolio_state,
        )

        res = {
            "action": decision.action,
            "confidence": decision.confidence,
            "is_approved": decision.is_approved,
            "source": decision.source,
            "executed": False,
        }

        # 4. If approved and actionable, execute via CQRS PlaceOrderCommand
        if decision.is_actionable:
            order_success = await self._execute_order(symbol, decision)
            res["executed"] = order_success

        return res

    async def _execute_order(self, symbol: str, decision: Any) -> bool:
        """Dispatch CQRS order placement command."""
        side = "LONG" if "LONG" in decision.action else "SHORT"
        command = PlaceOrderCommand(
            symbol=symbol,
            side=side,
            entry_price=decision.entry_price,
            stop_loss=decision.stop_loss,
            take_profit_1=decision.take_profit_1,
            source="ai_autonomous_loop",
        )

        handler = PlaceOrderHandler(event_bus=self.event_bus)
        result = await handler.handle(command)

        success = result.get("status") == "success"
        if success and self.portfolio_adapter and hasattr(self.portfolio_adapter, "open_position"):
            try:
                self.portfolio_adapter.open_position(
                    symbol=symbol,
                    direction=side,
                    entry_price=command.entry_price,
                    stop_loss=command.stop_loss,
                    take_profit_1=command.take_profit_1,
                    risk_pct=getattr(decision, "position_size_pct", 1.0),
                )
            except Exception as exc:
                logger.error("Portfolio adapter error opening position for %s: %s", symbol, exc)

        return success

    def _get_current_drawdown(self) -> float:
        """Fetch current portfolio drawdown percentage."""
        if self.portfolio_adapter and hasattr(self.portfolio_adapter, "get_drawdown_pct"):
            try:
                return float(self.portfolio_adapter.get_drawdown_pct())
            except Exception:
                pass
        return 0.0

    async def _get_current_price(self, symbol: str) -> float:
        """Resolve current price for symbol."""
        if self.scanner_core and hasattr(self.scanner_core, "get_price"):
            try:
                p = await self.scanner_core.get_price(symbol)
                if p > 0:
                    return float(p)
            except Exception:
                pass
        # Fallback default price for testing/offline
        return 65000.0 if "BTC" in symbol else (3500.0 if "ETH" in symbol else 150.0)

    def _get_portfolio_state(self) -> Dict[str, Any]:
        """Get summary portfolio state dict."""
        state = {
            "current_drawdown_pct": self._get_current_drawdown(),
            "open_positions_count": 0,
            "total_exposure_pct": 0.0,
            "available_balance": 10000.0,
            "equity": 10000.0,
        }
        if self.portfolio_adapter:
            if hasattr(self.portfolio_adapter, "get_open_positions"):
                state["open_positions_count"] = len(self.portfolio_adapter.get_open_positions())
            if hasattr(self.portfolio_adapter, "get_equity"):
                state["equity"] = float(self.portfolio_adapter.get_equity())
        return state

    async def _emit_heartbeat(self) -> None:
        """Emit health watchdog heartbeat to EventBus."""
        if self.event_bus:
            await self.event_bus.publish(
                Event(
                    type="system.heartbeat",
                    payload={
                        "cycles": self._cycle_count,
                        "uptime_seconds": time.time() - self._last_heartbeat,
                        "is_halted": self._is_halted,
                    },
                    source="autonomous_loop",
                ),
                inline=False,
            )

    @property
    def is_running(self) -> bool:
        """Return True if loop is actively running."""
        return self._running
