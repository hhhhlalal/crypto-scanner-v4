"""
tests/test_auto_scalp_dca.py
============================
Tests for (single-entry execution regressions live in test_single_entry_execution.py):
1. Short-term wave scalping indicators (Fair Value Gaps, Micro-VWAP bands).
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
from scanner.scalp_engine import (
    ScalpRSISnapshot,
    ScalpSignal,
    ScalpTradePlan,
    compute_fair_value_gaps,
    compute_micro_ema,
    compute_micro_vwap,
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
