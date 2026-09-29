"""
tests/test_cqrs.py
==================
Unit tests for CQRS Commands and Queries in core layer:
- PlaceOrderCommand, TriggerDCACommand, UpdateStopCommand
- GetPositionsQuery, GetSignalsQuery, GetPerformanceQuery
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from core.commands import (
    PlaceOrderCommand,
    PlaceOrderHandler,
    TriggerDCACommand,
    TriggerDCAHandler,
    UpdateStopCommand,
    UpdateStopHandler,
)
from core.event_bus import EventBus
from core.queries import (
    GetPositionsQuery,
    GetPositionsHandler,
    GetSignalsQuery,
    GetSignalsHandler,
    GetPerformanceQuery,
    GetPerformanceHandler,
)
from learning.store import LearningStore
from learning.paper_trade_tracker import PaperTradeTracker


class CQRSTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "test_cqrs.db")
        self.store = LearningStore(self.db_path)
        self.bus = EventBus(database_path=self.db_path)

    async def asyncTearDown(self):
        try:
            self.tmp.cleanup()
        except Exception:
            pass

    async def test_place_order_command_and_event(self):
        events = []
        self.bus.subscribe("trade.pending", lambda e: events.append(e))

        cmd = PlaceOrderCommand(
            symbol="BTC/USDT",
            side="LONG",
            entry_price=65000.0,
            stop_loss=64000.0,
            take_profit_1=67000.0,
        )
        handler = PlaceOrderHandler(event_bus=self.bus, tracker=PaperTradeTracker(self.store))
        res = await handler.handle(cmd)

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["symbol"], "BTC/USDT")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].payload["entry_price"], 65000.0)

        # Validation test
        with self.assertRaises(ValueError):
            PlaceOrderCommand("BTC/USDT", "LONG", 65000.0, 66000.0, 67000.0)

    async def test_trigger_dca_command_and_event(self):
        events = []
        self.bus.subscribe("trade.dca_triggered", lambda e: events.append(e))

        cmd = TriggerDCACommand(
            paper_trade_id="TR-101",
            symbol="ETH/USDT",
            current_price=3400.0,
            step=1,
            added_risk_usd=10.0,
        )
        handler = TriggerDCAHandler(event_bus=self.bus)
        res = await handler.handle(cmd)

        self.assertEqual(res["status"], "rejected")
        self.assertEqual(res["reason"], "DCA_REMOVED")
        self.assertEqual(len(events), 0)

    async def test_update_stop_command_and_event(self):
        events = []
        self.bus.subscribe("trade.stop_updated", lambda e: events.append(e))

        cmd = UpdateStopCommand(
            paper_trade_id="TR-101",
            symbol="SOL/USDT",
            new_stop_loss=145.5,
            reason="break_even",
        )
        handler = UpdateStopHandler(event_bus=self.bus)
        res = await handler.handle(cmd)

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["new_stop_loss"], 145.5)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].payload["reason"], "break_even")

    def test_queries_read_empty_db_safely(self):
        # 1. GetPositionsHandler
        pos_handler = GetPositionsHandler(self.db_path)
        positions = pos_handler.handle(GetPositionsQuery())
        self.assertEqual(positions, [])

        # 2. GetSignalsHandler
        sig_handler = GetSignalsHandler(self.db_path)
        signals = sig_handler.handle(GetSignalsQuery())
        self.assertEqual(signals, [])

        # 3. GetPerformanceHandler
        perf_handler = GetPerformanceHandler(self.db_path)
        perf = perf_handler.handle(GetPerformanceQuery())
        self.assertIn("performance", perf)
        self.assertEqual(perf["performance"]["total_trades"], 0)
        self.assertEqual(perf["performance"]["win_rate"], 0.0)


if __name__ == "__main__":
    unittest.main()
