"""
core/commands/place_order.py
============================
CQRS Command and Handler for placing paper trading orders.
"""

from __future__ import annotations

from dataclasses import dataclass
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
        if self.entry_price <= 0 or self.stop_loss <= 0 or self.take_profit_1 <= 0:
            raise ValueError("All price levels must be positive numbers")
        if self.side == "LONG" and self.stop_loss >= self.entry_price:
            raise ValueError("LONG stop_loss must be lower than entry_price")
        if self.side == "SHORT" and self.stop_loss <= self.entry_price:
            raise ValueError("SHORT stop_loss must be higher than entry_price")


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

        # If tracker is available, register setup or trade
        if self.tracker and hasattr(self.tracker, "register_setups"):
            try:
                # Sizing & allocation logic through portfolio if available
                res = self.tracker.register_setups(
                    exchange=cmd.exchange,
                    setups=[cmd],
                    strategy_version=cmd.strategy_version,
                )
                result["tracker_result"] = res
            except Exception as exc:
                log.warning(f"Tracker registration skipped or returned error: {exc}")
                result["tracker_note"] = str(exc)

        return result
