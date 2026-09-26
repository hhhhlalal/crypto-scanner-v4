"""
tests/test_auto_scalp_dca.py
============================
Tests for:
1. Short-term wave scalping indicators (Fair Value Gaps, Micro-VWAP bands).
2. Institutional safe DCA / scale-in eligibility logic (Bounded Pullback vs Trend Pyramiding).
3. Live price matching with autonomous DCA execution and average price blending.
4. Auto-scalp cycle and Web API endpoints.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd

from agent_wave_tracker import WaveTrackerAgent
from agent_web.server import create_agent_app
from config import PAPER_TRACKER, SCALP
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from scalp_engine import (
    ScalpRSISnapshot,
    ScalpSignal,
    ScalpTradePlan,
    compute_fair_value_gaps,
    compute_micro_ema,
    compute_micro_vwap,
    evaluate_dca_eligibility,
)

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = TestServer = None


class AutoScalpAndDcaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = f"{self.tmp.name}/test_scalp.db"
        self.store = LearningStore(self.db_path)
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER)
        self.tracker.portfolio.initialize()
        self.agent = WaveTrackerAgent(capital=100.0, database_path=self.db_path)

        if TestClient is not None:
            app = create_agent_app(self.agent, start_live_prices=False, start_auto_scalp=False)
            self.client = TestClient(TestServer(app))
            await self.client.start_server()
        else:
            self.client = None

    async def asyncTearDown(self):
        if self.client is not None:
            await self.client.close()
        self.tmp.cleanup()

    def test_compute_fair_value_gaps(self):
        # 1. Bullish FVG (needs len >= 5):
        # Bar 2 high=100, Bar 3 big push, Bar 4 low=102 -> Gap is 100 to 102
        df_bullish = pd.DataFrame({
            "high": [98.0, 99.0, 100.0, 105.0, 106.0, 107.0],
            "low": [96.0, 97.0, 98.0, 101.0, 102.0, 103.0],
            "close": [97.5, 98.5, 99.5, 104.5, 105.5, 106.5],
        })
        fvgs_bull = compute_fair_value_gaps(df_bullish, min_gap_pct=0.01)
        self.assertTrue(len(fvgs_bull) >= 1)
        self.assertEqual(fvgs_bull[-1]["type"], "BULLISH")
        self.assertAlmostEqual(fvgs_bull[-1]["bottom"], 100.0)
        self.assertAlmostEqual(fvgs_bull[-1]["top"], 102.0)

        # 2. Bearish FVG:
        # Bar 2 low=100, Bar 3 dump, Bar 4 high=97 -> Gap is 97 to 100
        df_bearish = pd.DataFrame({
            "high": [108.0, 107.0, 105.0, 99.0, 97.0, 96.0],
            "low": [104.0, 103.0, 100.0, 94.0, 93.0, 92.0],
            "close": [106.0, 105.0, 101.0, 95.0, 94.0, 93.0],
        })
        fvgs_bear = compute_fair_value_gaps(df_bearish, min_gap_pct=0.01)
        self.assertTrue(len(fvgs_bear) >= 1)
        self.assertEqual(fvgs_bear[-1]["type"], "BEARISH")
        self.assertAlmostEqual(fvgs_bear[-1]["bottom"], 97.0)
        self.assertAlmostEqual(fvgs_bear[-1]["top"], 100.0)

    def test_compute_micro_vwap(self):
        n = 30
        close = np.linspace(100, 110, n)
        high = close + 0.5
        low = close - 0.5
        volume = np.full(n, 1000.0)
        df = pd.DataFrame({"high": high, "low": low, "close": close, "volume": volume})

        vwap_res = compute_micro_vwap(df, num_bars=20)
        self.assertIn("vwap", vwap_res)
        self.assertIn("upper_band", vwap_res)
        self.assertIn("lower_band", vwap_res)
        self.assertTrue(vwap_res["upper_band"] > vwap_res["vwap"])
        self.assertTrue(vwap_res["lower_band"] < vwap_res["vwap"])

    def test_dca_eligibility_bounded_pullback(self):
        # Long trade: entry 100, stop 90 (risk R = 10)
        trade = {
            "status": "OPEN",
            "side": "LONG",
            "entry_price": 100.0,
            "dca_avg_entry_price": 100.0,
            "stop_loss": 90.0,
            "dca_count": 0,
        }

        # 1. Price is at 96 (pullback of -4 / 10 = -0.4R) -> Eligible for Pullback DCA
        res = evaluate_dca_eligibility(trade, live_price=96.0)
        self.assertTrue(res["eligible"])
        self.assertEqual(res["mode"], "BOUNDED_PULLBACK")

        # 2. Price is at 89 (breached initial SL) -> NOT eligible
        res_sl = evaluate_dca_eligibility(trade, live_price=89.0)
        self.assertFalse(res_sl["eligible"])
        self.assertIn("breached", res_sl["reason"].lower())

        # 3. Max DCA steps reached (already dca_count = 2)
        trade_max = dict(trade, dca_count=2)
        res_max = evaluate_dca_eligibility(trade_max, live_price=96.0)
        self.assertFalse(res_max["eligible"])
        self.assertIn("max_dca", res_max["reason"].lower())

    def test_dca_eligibility_trend_pyramiding(self):
        # Long trade: entry 100, stop 90 (risk R = 10)
        trade = {
            "status": "OPEN",
            "side": "LONG",
            "entry_price": 100.0,
            "dca_avg_entry_price": 100.0,
            "stop_loss": 90.0,
            "dca_count": 0,
        }
        # Price moves up to 106 (+0.6R in profit) -> Eligible for Pyramiding
        res = evaluate_dca_eligibility(trade, live_price=106.0)
        self.assertTrue(res["eligible"])
        self.assertEqual(res["mode"], "TREND_PYRAMIDING")
        # In pyramiding, stop should trail up to at least entry
        self.assertGreaterEqual(res["new_stop_loss"], 100.0)

    def test_paper_trade_tracker_scalp_registration_and_dca_live_matching(self):
        # 1. Register a scalp setup
        plan = ScalpTradePlan(
            side="LONG",
            entry=100.0,
            stop_loss=90.0,
            take_profit=115.0,
            risk_reward=1.5,
            basis="fvg",
            entry_low=99.0,
            entry_high=101.0,
            take_profit_2=125.0,
        )
        signal = ScalpSignal(
            symbol="BTC/USDT",
            tide="BULLISH",
            rsi=ScalpRSISnapshot(rsi_5m=35.0),
            trade_plan=plan,
            confluence_factors=["BULLISH_FVG", "VWAP_OVERSOLD"],
            dca_eligible=True,
        )

        reg_res = self.tracker.register_scalp_setups(
            exchange="binance",
            scalp_signals=[signal],
        )
        self.assertEqual(reg_res["registered"], 1)

        # Verify trade is WAIT_ENTRY in DB
        with self.store._connect() as conn:
            trade = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertIsNotNone(trade)
            self.assertEqual(trade["status"], "WAIT_ENTRY")
            self.assertEqual(trade["strategy_type"], "SCALP")

        # 2. Live price tick enters entry range (e.g. 99.5) -> Fills the entry
        live_tick_entry = {
            "BTC/USDT": {
                "price": 99.5,
                "event_ms": 1000,
                "source": "mark_ws",
            }
        }
        res1 = self.tracker.update_with_live_prices(live_tick_entry)
        self.assertEqual(res1["filled"], 1)

        # Trade is now OPEN
        with self.store._connect() as conn:
            trade = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade["status"], "OPEN")
            self.assertEqual(trade["dca_count"], 0)

        # 3. Price pulls back to 96.0 (-0.37R) -> DCA scale-in triggers
        live_tick_dca = {
            "BTC/USDT": {
                "price": 96.0,
                "event_ms": 2000,
                "source": "mark_ws",
            }
        }
        res2 = self.tracker.update_with_live_prices(live_tick_dca)
        self.assertEqual(res2["dca_count"], 1)

        # Verify trade average entry and dca_count updated
        with self.store._connect() as conn:
            trade_dca = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade_dca["dca_count"], 1)
            # 1.0 unit @ 99.5 + 0.5 unit @ 96.0 -> (99.5 + 48.0)/1.5 = 147.5 / 1.5 = 98.3333
            self.assertAlmostEqual(trade_dca["dca_avg_entry_price"], 98.3333, places=2)

            # Verify lifecycle log has DCA_SCALE_IN event
            events = conn.execute("SELECT * FROM paper_trade_events WHERE paper_trade_id=?", (trade["paper_trade_id"],)).fetchall()
            event_types = [e["event_type"] for e in events]
            self.assertIn("DCA_SCALE_IN", event_types)

        # 4. Price surges to TP1 (115.5) -> Partial TP triggers and SL moves to break-even
        live_tick_tp1 = {
            "BTC/USDT": {
                "price": 115.5,
                "event_ms": 3000,
                "source": "mark_ws",
            }
        }
        res3 = self.tracker.update_with_live_prices(live_tick_tp1)
        self.assertTrue(any(t.get("event_type") == "PARTIAL_TP" for t in res3["transitions"]))
        with self.store._connect() as conn:
            trade_partial = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade_partial["status"], "PARTIAL_OPEN")

        # 5. Price surges to TP2 (125.5) -> Final runner exit
        live_tick_tp2 = {
            "BTC/USDT": {
                "price": 125.5,
                "event_ms": 4000,
                "source": "mark_ws",
            }
        }
        res4 = self.tracker.update_with_live_prices(live_tick_tp2)
        self.assertEqual(res4["exited"], 1)

        # Position is closed with positive realized net_r
        with self.store._connect() as conn:
            closed = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT' AND status='TP1'").fetchone()
            self.assertIsNotNone(closed)
            self.assertGreater(closed["net_r"], 0)
            self.assertIn(closed["dca_count"], (1, 2))

    async def test_scan_scalp_method_calls_compute_ta_pool(self):
        # Verify scan_scalp calls real _compute_ta_pool and _run_scalp_pass on scanner
        self.agent.scanner.collector.fetch_universe = AsyncMock(return_value={})
        self.agent.scanner._compute_ta_pool = AsyncMock(return_value={})
        self.agent.scanner._run_scalp_pass = AsyncMock(return_value=[])

        signals, results = await self.agent.scan_scalp(["BTC/USDT"])
        self.assertEqual(signals, [])
        self.assertEqual(results, [])
        self.agent.scanner.collector.fetch_universe.assert_called_once_with(["BTC/USDT"], include_derivatives=False)
        self.agent.scanner._compute_ta_pool.assert_called_once()
        self.agent.scanner._run_scalp_pass.assert_called_once()

    async def test_run_auto_scalp_cycle(self):
        # Mock scan_scalp so test doesn't depend on network
        self.agent.scan_scalp = AsyncMock(return_value=([], []))
        res = await self.agent.run_auto_scalp_cycle(["BTC/USDT"])
        self.assertEqual(res["status"], "success")
        self.assertIn("symbols_scanned", res)
        self.assertIn("matching", res)

    async def test_web_api_auto_scalp_endpoints(self):
        if self.client is None:
            self.skipTest("aiohttp client not available")

        # 1. GET /api/scalp_status
        resp = await self.client.get("/api/scalp_status")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertIn("auto_scalp", data)
        self.assertFalse(data["auto_scalp"]["running"])

        # 2. POST /api/auto_scalp/toggle
        resp_toggle = await self.client.post("/api/auto_scalp/toggle", json={"enabled": True, "interval": 10})
        self.assertEqual(resp_toggle.status, 200)
        data_toggle = await resp_toggle.json()
        self.assertEqual(data_toggle["status"], "success")
        self.assertTrue(data_toggle["running"])
        self.assertEqual(data_toggle["interval"], 10)

        # 3. POST /api/scan_scalp
        self.agent.scan_scalp = AsyncMock(return_value=([], []))
        resp_scan = await self.client.post("/api/scan_scalp", json={"symbols": "BTC/USDT", "execute": False})
        self.assertEqual(resp_scan.status, 200)
        data_scan = await resp_scan.json()
        self.assertEqual(data_scan["status"], "success")
        self.assertIn("scalp_results", data_scan)


if __name__ == "__main__":
    unittest.main()
