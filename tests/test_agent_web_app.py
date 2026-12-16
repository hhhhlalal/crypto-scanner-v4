"""
tests/test_agent_web_app.py
===========================
Integration tests for Wave Tracker Agent Web Dashboard.
"""

from __future__ import annotations

import tempfile
import unittest

try:
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    TestClient = TestServer = None

from agent_wave_tracker import WaveTrackerAgent
from agent_web.server import create_agent_app


@unittest.skipUnless(TestClient is not None, "aiohttp chưa sẵn sàng trong test runtime")
class AgentWebAppTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = f"{self.tmp.name}/test_learning.db"
        self.agent = WaveTrackerAgent(capital=250.0, database_path=self.db_path)
        self.agent.portfolio.initialize()

        # HTTP fixtures own the feed. A real WS worker would overwrite the
        # injected streaming state with "starting" while the request is in flight.
        app = create_agent_app(self.agent, start_live_prices=False)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_static_routes(self):
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("AI Wave Tracker & Paper Trading Lab", text)
        self.assertIn("symbolsInput", text)
        self.assertIn("capitalInput", text)

        resp_css = await self.client.get("/static/style.css")
        self.assertEqual(resp_css.status, 200)

        resp_js = await self.client.get("/static/app.js")
        self.assertEqual(resp_js.status, 200)

    async def test_api_status(self):
        resp = await self.client.get("/api/status")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["capital"], 250.0)
        self.assertIn("version", data)

    async def test_market_observations_endpoint_is_empty_until_scan(self):
        resp = await self.client.get('/api/market_observations')
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data['is_shadow_mode'])
        self.assertEqual(data['rows'], [])

    async def test_api_pnl(self):
        resp = await self.client.get("/api/pnl")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertIn("portfolio", data)
        self.assertIn("board", data)
        self.assertEqual(data["capital"], 250.0)

    async def test_api_errors(self):
        resp = await self.client.get("/api/errors?limit=5")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertIn("trades", data)

    async def test_api_capital_update(self):
        resp = await self.client.post("/api/capital", json={"capital": 500.0})
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["capital"], 500.0)
        self.assertEqual(self.agent.capital, 500.0)

    async def test_invalid_payloads_fail_without_scanning(self):
        from unittest.mock import AsyncMock
        self.agent.scan_waves = AsyncMock()
        for body in ([], None, {"symbols": []}, {"symbols": [1]}, {"symbols": "<script>"}, {"capital": 100}):
            resp = await self.client.post("/api/scan", json=body)
            self.assertIn(resp.status, (400, 415))
        self.agent.scan_waves.assert_not_awaited()
        for value in (-1, 0, float("nan"), float("inf"), True):
            resp = await self.client.post("/api/capital", json={"capital": value})
            self.assertEqual(resp.status, 400)
        self.assertEqual(self.agent.capital, 250)
        for limit in ("-1", "100000", "abc"):
            resp = await self.client.get("/api/errors?limit=" + limit)
            self.assertEqual(resp.status, 400)

    async def test_concurrent_mutation_is_rejected(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_scan(*args, **kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(symbols_scanned=0), []
        self.agent.scan_waves = AsyncMock(side_effect=slow_scan)
        task = asyncio.create_task(self.client.post("/api/scan", json={"symbols": "BTC"}))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            resp = await self.client.post("/api/capital", json={"capital": 600})
            self.assertEqual(resp.status, 409)
            self.assertEqual(self.agent.capital, 250)
        finally:
            release.set()
            self.assertEqual((await task).status, 200)

    async def test_scan_and_trade_have_distinct_effects(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        self.agent.scan_waves = AsyncMock(return_value=(SimpleNamespace(symbols_scanned=0, learning_summary={}), []))
        for path, execute in (("scan", False), ("trade", True)):
            resp = await self.client.post("/api/" + path, json={"symbols": "BTC,BTC"})
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertEqual(data["symbols_scanned"], 0)
            self.agent.scan_waves.assert_awaited_with(["BTC/USDT"], execute=execute)

    async def test_pnl_get_does_not_sync_ledger(self):
        from unittest.mock import MagicMock
        self.agent.portfolio.sync = MagicMock(side_effect=AssertionError("GET mutated ledger"))
        resp = await self.client.get("/api/pnl")
        self.assertEqual(resp.status, 200)
        self.agent.portfolio.sync.assert_not_called()

    async def test_cross_origin_capital_update_is_rejected(self):
        resp = await self.client.post("/api/capital", json={"capital": 500}, headers={"Origin": "https://other.example"})
        self.assertEqual(resp.status, 403)

    async def test_api_focus_symbols_and_xau_mapping(self):
        # 1. GET default focus symbols
        resp = await self.client.get("/api/focus_symbols")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertIn("symbols", data)

        # 2. POST update focus symbols with XAU (should map to PAXG/USDT)
        resp_post = await self.client.post(
            "/api/focus_symbols",
            json={"symbols": "BTC, ETH, XAU, SOL"},
        )
        self.assertEqual(resp_post.status, 200)
        data_post = await resp_post.json()
        self.assertEqual(data_post["status"], "success")
        self.assertEqual(
            data_post["symbols"],
            ["BTC/USDT", "ETH/USDT", "PAXG/USDT", "SOL/USDT"],
        )

        # 3. GET verify persistence
        resp_get2 = await self.client.get("/api/focus_symbols")
        self.assertEqual(resp_get2.status, 200)
        data_get2 = await resp_get2.json()
        self.assertEqual(
            data_get2["symbols"],
            ["BTC/USDT", "ETH/USDT", "PAXG/USDT", "SOL/USDT"],
        )

    async def test_api_live_prices(self):
        from market.live_prices import PriceStore, now_ms
        stamp = now_ms()
        prices = PriceStore(self.agent.store)
        prices.write(
            "binance",
            [
                {
                    "contract": "BTCUSDT",
                    "price": 68500.5,
                    "event_ms": stamp,
                    "received_ms": stamp,
                    "source": "mark_ws",
                },
                {
                    "contract": "PAXGUSDT",
                    "price": 2680.0,
                    "event_ms": stamp,
                    "received_ms": stamp,
                    "source": "mark_ws",
                },
            ],
            {"mode": "streaming"},
        )
        resp = await self.client.get("/api/live_prices")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["status"], "success")
        self.assertIn("prices", data)
        self.assertIn("BTC/USDT", data["prices"])
        self.assertEqual(data["prices"]["BTC/USDT"]["price"], 68500.5)
        self.assertIn("XAU/USDT", data["prices"])
        self.assertEqual(data["prices"]["XAU/USDT"]["price"], 2680.0)

        # The same endpoint must drop both aliases as soon as the socket is lost.
        prices.write("binance", [], {"mode": "reconnecting", "last_disconnect_ms": stamp})
        response = await self.client.get("/api/live_prices")
        self.assertEqual(response.status, 200)
        after_disconnect = await response.json()
        self.assertEqual(after_disconnect["prices"], {})
        self.assertIsNone(after_disconnect["matching"])

    async def test_unified_ml_dashboard_routes(self):
        # 1. UI static HTML routes
        for path in ("/ml", "/ml/"):
            resp = await self.client.get(path)
            self.assertEqual(resp.status, 200)
            text = await resp.text()
            self.assertIn("Crypto Scanner", text)
            self.assertIn("Training Console", text)

        # 2. Static assets
        for asset in ("/assets/app.css", "/assets/app.js", "/assets/market_charts.js"):
            resp = await self.client.get(asset)
            self.assertEqual(resp.status, 200)

        # 3. Core ML API endpoints
        resp_v1 = await self.client.get("/api/v1/dashboard")
        self.assertEqual(resp_v1.status, 200)
        data_v1 = await resp_v1.json()
        self.assertTrue(data_v1["read_only"])
        self.assertIn("account", data_v1)

        # 4. Aliases under /api/ml/*
        resp_ml = await self.client.get("/api/ml/dashboard")
        self.assertEqual(resp_ml.status, 200)
        data_ml = await resp_ml.json()
        self.assertTrue(data_ml["read_only"])
        self.assertEqual(data_v1["account"], data_ml["account"])

        # 5. Health & Live-board
        for prefix in ("/api/v1", "/api/ml"):
            resp_health = await self.client.get(f"{prefix}/health")
            self.assertEqual(resp_health.status, 200)
            resp_live = await self.client.get(f"{prefix}/live-board")
            self.assertEqual(resp_live.status, 200)

    async def test_unified_ml_routes_bypass_mutation_lock(self):
        from agent_web.server import LOCK_KEY
        lock = self.client.app[LOCK_KEY]
        # Simulate active mutation lock during scanning/trading
        await lock.acquire()
        try:
            # ML queries should NOT be blocked by the mutation lock
            resp = await self.client.get("/api/v1/dashboard")
            self.assertEqual(resp.status, 200)
            resp_ml = await self.client.get("/api/ml/live-board")
            self.assertEqual(resp_ml.status, 200)
        finally:
            lock.release()
