"""
core/commands/trigger_dca.py
============================
CQRS Command and Handler for triggering DCA Scale-in steps on active positions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.event_bus import Event, EventBus, get_event_bus
from utils.logger import get_logger

log = get_logger("cmd.trigger_dca")


@dataclass
class TriggerDCACommand:
    """Command requesting a DCA scale-in step execution."""

    paper_trade_id: str
    symbol: str
    current_price: float
    step: int
    added_risk_usd: float
    reason: str = "bounded_pullback"
    exchange: str = "binance"

    def __post_init__(self):
        if self.current_price <= 0:
            raise ValueError("current_price must be positive")
        if self.step < 1:
            raise ValueError("DCA step must be >= 1")
        if self.added_risk_usd <= 0:
            raise ValueError("added_risk_usd must be positive")


class TriggerDCAHandler:
    """Executes TriggerDCACommand and publishes trade.dca_triggered event."""

    def __init__(
        self,
        portfolio: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self.portfolio = portfolio
        self.event_bus = event_bus if event_bus is not None else get_event_bus()

    async def handle(self, cmd: TriggerDCACommand) -> Dict[str, Any]:
        log.info(f"Handling TriggerDCACommand: Trade {cmd.paper_trade_id} ({cmd.symbol}) Step {cmd.step} @ {cmd.current_price}")

        event = Event(
            type="trade.dca_triggered",
            payload={
                "paper_trade_id": cmd.paper_trade_id,
                "symbol": cmd.symbol,
                "step": cmd.step,
                "current_price": cmd.current_price,
                "added_risk_usd": cmd.added_risk_usd,
                "reason": cmd.reason,
                "exchange": cmd.exchange,
            },
            source="commands.trigger_dca",
        )
        if self.event_bus:
            await self.event_bus.publish(event, inline=True)

        return {
            "status": "success",
            "paper_trade_id": cmd.paper_trade_id,
            "step": cmd.step,
            "correlation_id": event.correlation_id,
        }
