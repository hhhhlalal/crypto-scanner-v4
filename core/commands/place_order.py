"""
core/commands/place_order.py
============================
CQRS Command and Handler for placing paper trading orders.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
import math
import time
from typing import Any, Dict, Optional

from core.event_bus import Event, EventBus, get_event_bus
from utils.logger import get_logger

log = get_logger("cmd.place_order")


@dataclass
class PlaceOrderCommand:
    """Command requesting an order placement or setup registration."""

    symbol: str
    side: str
    entry_price: float
    stop_loss: float
    take_profit_1: float
    exchange: str = "binance"
    timeframe: str = "15m"
    capital: Optional[float] = None
    strategy_version: str = "wave-tracker-v1"
    source: str = "manual_agent"

    def __post_init__(self):
        self.side = self.side.upper()
        if self.side not in ("LONG", "SHORT"):
            raise ValueError(f"Invalid order side: {self.side}")
        if any(not math.isfinite(v) or v <= 0 for v in (self.entry_price, self.stop_loss, self.take_profit_1)):
            raise ValueError("All price levels must be positive numbers")
        if self.side == "LONG" and self.stop_loss >= self.entry_price:
            raise ValueError("LONG stop_loss must be lower than entry_price")
        if self.side == "SHORT" and self.stop_loss <= self.entry_price:
            raise ValueError("SHORT stop_loss must be higher than entry_price")
        if (self.take_profit_1 - self.entry_price) * (1 if self.side == "LONG" else -1) <= 0:
            raise ValueError("Take profit must be on the profitable side of entry")


class PlaceOrderHandler:
    """Executes PlaceOrderCommand against portfolio/tracker and emits events."""

    def __init__(
        self,
        portfolio: Optional[Any] = None,
        tracker: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self.portfolio = portfolio
        self.tracker = tracker
        self.event_bus = event_bus if event_bus is not None else get_event_bus()

    async def handle(self, cmd: PlaceOrderCommand) -> Dict[str, Any]:
        log.info(f"Handling PlaceOrderCommand: {cmd.symbol} {cmd.side} @ {cmd.entry_price}")
        if self.tracker is None:
            return {"status": "rejected", "reason": "TRACKER_REQUIRED"}
        stamp = int(time.time() * 1000)
        plan = SimpleNamespace(side=cmd.side, entry=cmd.entry_price,
            entry_low=cmd.entry_price, entry_high=cmd.entry_price,
            stop_loss=cmd.stop_loss, take_profit_1=cmd.take_profit_1, take_profit_2=None)
        try:
            registered = self.tracker.register_setups(exchange=cmd.exchange,
                setups=[SimpleNamespace(symbol=cmd.symbol, trade_plan=plan)],
                ta_by_symbol={cmd.symbol: SimpleNamespace(as_of_ms=stamp, atr_primary=abs(cmd.entry_price-cmd.stop_loss))},
                strategy_version=cmd.strategy_version, timeframe=cmd.timeframe)
        except Exception as exc:
            log.exception("Paper setup registration failed")
            return {"status": "error", "reason": type(exc).__name__}
        if not registered.get("registered"):
            return {"status": "rejected", "reason": "SETUP_NOT_REGISTERED", "tracker_result": registered}

        # Publish trade.pending event
        pending_event = Event(
            type="trade.pending",
            payload={
                "exchange": cmd.exchange,
                "symbol": cmd.symbol,
                "side": cmd.side,
                "entry_price": cmd.entry_price,
                "stop_loss": cmd.stop_loss,
                "take_profit_1": cmd.take_profit_1,
                "strategy_version": cmd.strategy_version,
                "source": cmd.source,
            },
            source="commands.place_order",
        )
        if self.event_bus:
            await self.event_bus.publish(pending_event, inline=True)

        result: Dict[str, Any] = {
            "status": "success",
            "symbol": cmd.symbol,
            "side": cmd.side,
            "entry_price": cmd.entry_price,
            "correlation_id": pending_event.correlation_id,
        }

        result["tracker_result"] = registered

        return result
