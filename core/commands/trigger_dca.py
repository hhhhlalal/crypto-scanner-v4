"""
core/commands/trigger_dca.py
============================
Compatibility tombstone for retired DCA commands. Always rejects without mutation.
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
    """Reject legacy scale-in requests without publishing trading events."""

    def __init__(
        self,
        portfolio: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self.portfolio = portfolio
        self.event_bus = event_bus if event_bus is not None else get_event_bus()

    async def handle(self, cmd: TriggerDCACommand) -> Dict[str, Any]:
        return {"status": "rejected", "reason": "DCA_REMOVED", "paper_trade_id": cmd.paper_trade_id}
