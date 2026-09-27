"""
core/commands/update_stop.py
============================
CQRS Command and Handler for updating Stop Loss (e.g. Break-Even, Trailing Stop).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.event_bus import Event, EventBus, get_event_bus
from utils.logger import get_logger

log = get_logger("cmd.update_stop")


@dataclass
class UpdateStopCommand:
    """Command requesting a stop loss level adjustment."""

    paper_trade_id: str
    symbol: str
    new_stop_loss: float
    reason: str = "break_even"
    exchange: str = "binance"

    def __post_init__(self):
        if self.new_stop_loss <= 0:
            raise ValueError("new_stop_loss must be positive")


class UpdateStopHandler:
    """Executes UpdateStopCommand and publishes trade.stop_updated event."""

    def __init__(
        self,
        tracker: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self.tracker = tracker
        self.event_bus = event_bus if event_bus is not None else get_event_bus()

    async def handle(self, cmd: UpdateStopCommand) -> Dict[str, Any]:
        log.info(f"Handling UpdateStopCommand: Trade {cmd.paper_trade_id} -> Stop {cmd.new_stop_loss} ({cmd.reason})")

        event = Event(
            type="trade.stop_updated",
            payload={
                "paper_trade_id": cmd.paper_trade_id,
                "symbol": cmd.symbol,
                "new_stop_loss": cmd.new_stop_loss,
                "reason": cmd.reason,
                "exchange": cmd.exchange,
            },
            source="commands.update_stop",
        )
        if self.event_bus:
            await self.event_bus.publish(event, inline=True)

        return {
            "status": "success",
            "paper_trade_id": cmd.paper_trade_id,
            "new_stop_loss": cmd.new_stop_loss,
            "correlation_id": event.correlation_id,
        }
