import tempfile
import unittest

try:
    from aiohttp.test_utils import TestClient, TestServer
    from app_dashboard.web import create_web_app
except (ImportError, AttributeError):
    TestClient = TestServer = create_web_app = None

from app_dashboard.service import DashboardService


@unittest.skipUnless(TestClient is not None, "aiohttp chưa được cài trong test runtime")
class TrainingDashboardWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        service = DashboardService(f"{self.tmp.name}/learning.db", cache_seconds=0)
        self.client = TestClient(TestServer(create_web_app(service)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_static_app_and_api_contract(self):
        for path in ("/", "/assets/app.css", "/assets/app.js", "/assets/market_charts.js"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

        response = await self.client.get("/api/v1/dashboard?fresh=1")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        payload = await response.json()
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["account"]["initial_balance_usdt"], 100.0)
        self.assertIn("automation", payload)
        self.assertEqual(payload['learning']['forward_trial']['status'], 'not_started')
        self.assertEqual(payload['learning']['paper_recovery']['pending_trades'], 0)
        self.assertIn("schedule", payload["automation"])

        response = await self.client.get('/api/v1/live-board')
        self.assertEqual(response.status,200)
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        fast = await response.json()
        self.assertTrue(fast['read_only'])
        self.assertEqual(fast['refresh_seconds'],1)
        self.assertNotIn('learning',fast)
        self.assertEqual(fast['board']['recent_events'],[])
        self.assertEqual(payload['learning']['model_governance']['status'],'not_started')

        response = await self.client.get("/api/v1/training/jobs?fresh=1")
        self.assertEqual(response.status, 200)
        jobs_payload = await response.json()
        self.assertIn("schedule", jobs_payload)
        self.assertEqual(jobs_payload["jobs"], [])

    async def test_invalid_trade_id_returns_safe_400(self):
        response = await self.client.get(
            "/api/v1/trades/%3Cpaper_trade_id%3E/events"
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        body = await response.text()
        self.assertIn("không hợp lệ", body)

    async def test_observatory_routes_are_read_only_and_handle_empty_data(self):
        for path in ('/api/v1/market-chart','/api/v1/market-benchmark'):
            response = await self.client.get(path)
            self.assertEqual(response.status,200)
            self.assertEqual(response.headers['Cache-Control'],'no-store')
            self.assertTrue((await response.json())['read_only'])
            response = await self.client.post(path,json={})
            self.assertEqual(response.status,405)


if __name__ == "__main__":
    unittest.main()
