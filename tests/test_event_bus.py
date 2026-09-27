"""
tests/test_event_bus.py
=======================
Unit tests for core/event_bus.py:
- Event creation and serialization
- Topic pattern matching (exact and wildcard)
- Hybrid dispatching (inline vs background async)
- Error isolation and fault tolerance
- In-memory ring buffer
- Persistent SQLite audit logging (system_events table)
- Metrics and subscription lifecycle
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import time
import unittest

from core.event_bus import Event, EventBus, get_event_bus, reset_event_bus


class EventBusTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        try:
            self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        except TypeError:
            self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "test_events.db")
        self.bus = EventBus(history_size=10, database_path=self.db_path)

    async def asyncTearDown(self):
        await asyncio.sleep(0.02)
        self.bus.close()
        import gc
        gc.collect()
        try:
            self.tmp.cleanup()
        except (PermissionError, OSError):
            pass

    async def test_event_envelope(self):
        evt = Event(type="price.tick", payload={"symbol": "BTC/USDT", "price": 65000.0}, source="binance")
        self.assertEqual(evt.type, "price.tick")
        self.assertEqual(evt.payload["symbol"], "BTC/USDT")
        self.assertEqual(evt.source, "binance")
        self.assertTrue(evt.timestamp_ms > 0)
        self.assertTrue(len(evt.correlation_id) > 0)

        d = evt.to_dict()
        self.assertEqual(d["type"], "price.tick")
        self.assertEqual(d["payload"]["price"], 65000.0)

    async def test_exact_topic_subscription_and_dispatch(self):
        received = []

        def sync_handler(event: Event):
            received.append(("sync", event.payload["symbol"]))

        async def async_handler(event: Event):
            received.append(("async", event.payload["price"]))

        self.bus.subscribe("price.tick", sync_handler)
        self.bus.subscribe("price.tick", async_handler)

        evt = Event("price.tick", {"symbol": "ETH/USDT", "price": 3500.0})
        await self.bus.publish(evt, inline=True)

        self.assertIn(("sync", "ETH/USDT"), received)
        self.assertIn(("async", 3500.0), received)

    async def test_wildcard_pattern_matching(self):
        received_all = []
        received_price = []

        self.bus.subscribe("*", lambda e: received_all.append(e.type))
        self.bus.subscribe("price.*", lambda e: received_price.append(e.type))

        await self.bus.publish(Event("price.tick", {"p": 100}), inline=True)
        await self.bus.publish(Event("price.candle_close", {"p": 101}), inline=True)
        await self.bus.publish(Event("trade.filled", {"id": 1}), inline=True)

        self.assertEqual(received_price, ["price.tick", "price.candle_close"])
        self.assertEqual(received_all, ["price.tick", "price.candle_close", "trade.filled"])

    async def test_hybrid_dispatch_inline_vs_background(self):
        flag = asyncio.Event()

        async def slow_background_handler(event: Event):
            await asyncio.sleep(0.05)
            flag.set()

        self.bus.subscribe("telemetry.heartbeat", slow_background_handler)

        # 1. Non-blocking (inline=False): publish returns immediately before handler finishes
        start_time = time.monotonic()
        await self.bus.publish(Event("telemetry.heartbeat", {"ping": 1}), inline=False)
        elapsed = time.monotonic() - start_time
        self.assertLess(elapsed, 0.04)
        self.assertFalse(flag.is_set())

        # Wait for background task to complete
        await asyncio.wait_for(flag.wait(), timeout=1.0)
        self.assertTrue(flag.is_set())

        # 2. Blocking (inline=True): publish waits for completion
        flag.clear()
        start_time = time.monotonic()
        await self.bus.publish(Event("telemetry.heartbeat", {"ping": 2}), inline=True)
        elapsed = time.monotonic() - start_time
        self.assertGreaterEqual(elapsed, 0.04)
        self.assertTrue(flag.is_set())

    async def test_error_isolation(self):
        received_good = []

        def failing_handler(event: Event):
            raise ValueError("Simulated fault in subscriber!")

        def succeeding_handler(event: Event):
            received_good.append(event.payload["val"])

        self.bus.subscribe("test.error", failing_handler)
        self.bus.subscribe("test.error", succeeding_handler)

        # Bus must not raise exception even when subscriber crashes
        results = await self.bus.publish(Event("test.error", {"val": 42}), inline=True)
        self.assertEqual(received_good, [42])
        self.assertEqual(self.bus.metrics()["errors"], 1)

    async def test_unsubscribe(self):
        calls = []
        handler = lambda e: calls.append(1)
        sub = self.bus.subscribe("ping", handler)

        await self.bus.publish(Event("ping"), inline=True)
        self.assertEqual(len(calls), 1)

        # Unsubscribe by Subscription object
        self.assertTrue(self.bus.unsubscribe(sub))
        await self.bus.publish(Event("ping"), inline=True)
        self.assertEqual(len(calls), 1)

        # Re-subscribe and unsubscribe by pattern and handler
        self.bus.subscribe("pong", handler)
        self.assertTrue(self.bus.unsubscribe("pong", handler))
        await self.bus.publish(Event("pong"), inline=True)
        self.assertEqual(len(calls), 1)

    async def test_in_memory_ring_buffer(self):
        for i in range(15):
            await self.bus.publish(Event("seq", {"i": i}), inline=True)

        # Capacity was configured to 10
        history = self.bus.get_history(limit=20)
        self.assertEqual(len(history), 10)
        self.assertEqual(history[0]["payload"]["i"], 5)
        self.assertEqual(history[-1]["payload"]["i"], 14)

    async def test_sqlite_audit_logging(self):
        evt = Event("audit.risk", {"account": "U123", "action": "HALT"}, source="risk_guard")
        await self.bus.publish(evt, inline=True)

        records = self.bus.query_audit_log(limit=5, event_type="audit.risk")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["event_type"], "audit.risk")
        self.assertEqual(records[0]["source"], "risk_guard")
        self.assertEqual(records[0]["payload"]["account"], "U123")
        self.assertEqual(records[0]["payload"]["action"], "HALT")

    async def test_global_singleton(self):
        bus1 = get_event_bus()
        bus2 = get_event_bus()
        self.assertIs(bus1, bus2)

        bus3 = reset_event_bus()
        self.assertIsNot(bus1, bus3)


if __name__ == "__main__":
    unittest.main()
