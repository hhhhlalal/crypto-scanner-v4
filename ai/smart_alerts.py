"""
Intelligent Alert System.
Curates, prioritizes, and rate-limits system and trade notifications to prevent spam.
Guarantees < 20 alerts/day under normal conditions (AC-4.3).
"""

from __future__ import annotations

import logging
import time
from collections import deque
from enum import IntEnum
from typing import Any, Callable, Dict, List, Optional

from core.event_bus import Event, EventBus, get_event_bus
from notifier import NtfyNotifier

logger = logging.getLogger(__name__)


class AlertPriority(IntEnum):
    """Notification priority hierarchy."""
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4


TOPIC_PRIORITY_MAP: Dict[str, AlertPriority] = {
    "system.error": AlertPriority.CRITICAL,
    "portfolio.drawdown_halt": AlertPriority.CRITICAL,
    "portfolio.drawdown_5pct": AlertPriority.CRITICAL,
    "trade.filled": AlertPriority.HIGH,
    "trade.sl_hit": AlertPriority.HIGH,
    "ai.safety_veto": AlertPriority.HIGH,
    "ai.regime_shift": AlertPriority.HIGH,
    "trade.tp_hit": AlertPriority.MEDIUM,
    "trade.be_hit": AlertPriority.MEDIUM,
    "trade.dca_triggered": AlertPriority.MEDIUM,
    "signal.scalp_entry": AlertPriority.MEDIUM,
    "signal.detected": AlertPriority.LOW,
    "price.tick": AlertPriority.LOW,
}


class IntelligentAlertSystem:
    """
    Intelligent notification curator and rate-limiter.
    Only dispatches alerts meeting priority thresholds and enforces daily quotas.
    """

    def __init__(
        self,
        event_bus: Optional[EventBus] = None,
        notifier: Optional[NtfyNotifier] = None,
        min_priority: AlertPriority = AlertPriority.MEDIUM,
        max_alerts_per_day: int = 20,
        cooldown_seconds: float = 60.0,
        custom_sender: Optional[Callable[[str, AlertPriority], Any]] = None,
    ):
        self.event_bus = event_bus or get_event_bus()
        self.notifier = notifier
        self.min_priority = min_priority
        self.max_alerts_per_day = max_alerts_per_day
        self.cooldown_seconds = cooldown_seconds
        self.custom_sender = custom_sender

        self._alert_timestamps: deque[float] = deque()
        self._topic_last_sent: Dict[str, float] = {}
        self._sent_count = 0
        self._suppressed_count = 0
        self._subscriptions: List[Any] = []

    def subscribe_events(self) -> None:
        """Subscribe to system topics for curated alerting."""
        if not self.event_bus:
            return

        topics = ["trade.*", "portfolio.*", "system.*", "ai.*"]
        for topic in topics:
            sub = self.event_bus.subscribe(topic, self.process_event)
            self._subscriptions.append(sub)
        logger.info("IntelligentAlertSystem subscribed to topics: %s", topics)

    def unsubscribe_events(self) -> None:
        """Unsubscribe from all events."""
        if not self.event_bus:
            return
        for sub in self._subscriptions:
            self.event_bus.unsubscribe(sub)
        self._subscriptions.clear()

    async def process_event(self, event: Event) -> Optional[str]:
        """
        Process incoming system event, evaluate priority, apply rate limits,
        and dispatch formatted alert if approved.
        """
        priority = self._classify_priority(event)

        # 1. Filter out low priority unless critical or meets threshold
        if priority < self.min_priority and priority != AlertPriority.CRITICAL:
            self._suppressed_count += 1
            return None

        # 2. Check deduplication & topic cooldown
        now = time.time()
        dedup_key = f"{event.type}:{event.payload.get('symbol', '')}"
        last_sent = self._topic_last_sent.get(dedup_key, 0.0)
        if (now - last_sent < self.cooldown_seconds) and priority < AlertPriority.CRITICAL:
            self._suppressed_count += 1
            logger.debug("Alert cooldown active for %s, skipping.", dedup_key)
            return None

        # 3. Daily rate limit check (Critical alerts always bypass limit)
        self._prune_daily_timestamps(now)
        if len(self._alert_timestamps) >= self.max_alerts_per_day and priority < AlertPriority.CRITICAL:
            self._suppressed_count += 1
            logger.warning(
                "Daily alert limit reached (%d/%d). Suppressing non-critical alert: %s",
                len(self._alert_timestamps),
                self.max_alerts_per_day,
                event.type,
            )
            return None

        # 4. Format curated message
        message = self.format_alert_message(event, priority)
        if not message:
            return None

        # 5. Dispatch
        await self._dispatch(message, priority)
        self._alert_timestamps.append(now)
        self._topic_last_sent[dedup_key] = now
        self._sent_count += 1

        return message

    def format_alert_message(self, event: Event, priority: AlertPriority) -> str:
        """Create a succinct, high-context alert message."""
        payload = event.payload or {}
        symbol = payload.get("symbol", "PORTFOLIO")
        evt_type = event.type

        if evt_type in ("portfolio.drawdown_halt", "portfolio.drawdown_5pct"):
            dd = payload.get("drawdown_pct", 5.0)
            return f"🚨 [CIRCUIT BREAKER] Trading Halted! Portfolio Drawdown {dd:.2f}% >= 5.0% limit."

        if evt_type == "ai.safety_veto":
            reasons = ", ".join(payload.get("veto_reasons", ["Risk gate triggered"]))
            return f"🛡️ [SAFETY VETO] {symbol} trade blocked by Safety Validator: {reasons}"

        if evt_type == "trade.filled":
            direction = payload.get("direction", "ENTRY")
            price = payload.get("price", 0.0)
            sl = payload.get("stop_loss", 0.0)
            tp = payload.get("take_profit_1", 0.0)
            return f"⚡ [TRADE FILLED] {direction} {symbol} @ {price:.4f} | SL: {sl:.4f} | TP: {tp:.4f}"

        if evt_type == "trade.sl_hit":
            pnl_r = payload.get("pnl_r", -1.0)
            return f"🔴 [STOP LOSS HIT] {symbol} stopped out. PnL: {pnl_r:.2f}R"

        if evt_type == "trade.tp_hit":
            pnl_r = payload.get("pnl_r", 1.5)
            step = payload.get("step", "TP1")
            return f"🟢 [TAKE PROFIT {step}] {symbol} hit target! PnL: +{pnl_r:.2f}R"

        if evt_type == "ai.regime_shift":
            regime = payload.get("regime", "UNKNOWN")
            return f"🌐 [REGIME SHIFT] Market shifted to: {regime.upper()}"

        if evt_type == "system.error":
            err = payload.get("error", "Unknown system fault")
            return f"⚠️ [SYSTEM ERROR] {err}"

        # Generic fallback format
        return f"ℹ️ [{evt_type.upper()}] {symbol}: {payload}"

    async def _dispatch(self, message: str, priority: AlertPriority) -> None:
        """Send message via custom sender or NtfyNotifier."""
        if self.custom_sender:
            res = self.custom_sender(message, priority)
            if hasattr(res, "__await__"):
                await res
            return

        if self.notifier and hasattr(self.notifier, "send"):
            try:
                # Map priority to ntfy priority (1-5)
                ntfy_priority = 4 if priority == AlertPriority.CRITICAL else (3 if priority == AlertPriority.HIGH else 2)
                res = self.notifier.send(message, priority=ntfy_priority)
                if hasattr(res, "__await__"):
                    await res
            except Exception as exc:
                logger.error("Failed to send alert via notifier: %s", exc)

    def _classify_priority(self, event: Event) -> AlertPriority:
        """Classify event priority based on topic and payload."""
        if event.type in TOPIC_PRIORITY_MAP:
            return TOPIC_PRIORITY_MAP[event.type]
        # Wildcard topic matches
        for prefix, prio in [("system.", AlertPriority.HIGH), ("trade.", AlertPriority.MEDIUM), ("portfolio.", AlertPriority.HIGH)]:
            if event.type.startswith(prefix):
                return prio
        return AlertPriority.LOW

    def _prune_daily_timestamps(self, now: float) -> None:
        """Remove timestamps older than 24 hours (86,400s)."""
        cutoff = now - 86400.0
        while self._alert_timestamps and self._alert_timestamps[0] < cutoff:
            self._alert_timestamps.popleft()

    @property
    def metrics(self) -> Dict[str, Any]:
        """Return operational metrics for alerting."""
        return {
            "sent_count": self._sent_count,
            "suppressed_count": self._suppressed_count,
            "active_daily_count": len(self._alert_timestamps),
            "max_daily_limit": self.max_alerts_per_day,
        }
