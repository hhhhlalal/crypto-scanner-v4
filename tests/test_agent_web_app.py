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

        app = create_agent_app(self.agent)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.agent.close()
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
