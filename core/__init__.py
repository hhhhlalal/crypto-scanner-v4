"""
core
====
Core foundational architecture for Crypto Scanner v5.
Provides EventBus pub/sub, unified event taxonomy, and CQRS commands/queries.
"""

from __future__ import annotations

from core.event_bus import Event, EventBus, get_event_bus, reset_event_bus

__all__ = [
    "Event",
    "EventBus",
    "get_event_bus",
    "reset_event_bus",
]
