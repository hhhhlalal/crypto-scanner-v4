import asyncio
import json
import math
import pathlib
import tempfile
import unittest
from dataclasses import replace

from config import DERIBIT_DVOL
from market.deribit_dvol import DeribitDvol, parse_dvol_payload, realized_vol_pct, HOUR_MS, DAY_MS
from learning.store import LearningStore
from learning_cli import build_parser
from test_market_observatory import add_bar

NOW = 1_780_000_000_000 - (1_780_000_000_000 % HOUR_MS)


class _Content:
    def __init__(self, body):
        self.body = body

    async def iter_chunked(self, _size):
        yield self.body


class _Response:
    def __init__(self, payload):
        self.content = _Content(json.dumps(payload).encode())

    def raise_for_status(self):
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Serves Deribit-shaped pages newest-first with a continuation cursor."""

    def __init__(self, rows_by_currency, page_size=100, fail=()):
        self.rows = rows_by_currency
        self.page_size = page_size
        self.fail = set(fail)
        self.calls = []

    def get(self, url, params=None):
        self.calls.append((url, dict(params)))
        currency = params["currency"]
        if currency in self.fail:
            return _Response({"error": {"message": "boom", "code": 10000}})
        start, end = int(params["start_timestamp"]), int(params["end_timestamp"])
        rows = [r for r in self.rows[currency] if start <= r[0] <= end]
        page = rows[-self.page_size:]
        cont = page[0][0] if len(rows) > len(page) else None
        return _Response({"result": {"data": [list(r) for r in page], "continuation": cont}})


def hourly(n, base=50.0, step=0.1, end=NOW):
    out = []
    for i in range(n):
        ts = end - (n - i) * HOUR_MS
        v = base + step * i
        out.append((ts, v, v + 0.5, v - 0.5, v))
    return out


class DeribitDvolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(self.tmp.name + "/learning.db")
        self.dvol = DeribitDvol(self.store, "binance", replace(DERIBIT_DVOL, lookback_days=10, zscore_window_days=5))

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_rejects_errors_and_bad_rows(self):
        rows, cont = parse_dvol_payload({"result": {"data": [[1, 50, 51, 49, 50.5]], "continuation": 7}})
        self.assertEqual(rows, [(1, 50.0, 51.0, 49.0, 50.5)])
        self.assertEqual(cont, 7)
        for bad in ({"error": {"code": 1}}, {"result": {}}, {"result": {"data": [[1, 50, 49, 48, 50]]}},
                    {"result": {"data": [[1, float("nan"), 51, 49, 50]]}}):
            with self.assertRaises(ValueError):
                parse_dvol_payload(bad)

    def test_collect_pages_back_and_keeps_only_closed_bars(self):
        rows = hourly(300) + [(NOW, 80.0, 81.0, 79.0, 80.0)]  # last bar still open at NOW
        session = FakeSession({"BTC": rows, "ETH": hourly(50)}, page_size=100)
        report = asyncio.run(self.dvol.collect(now_ms=NOW, session=session))
        self.assertFalse(report["used_for_scoring"])
        btc = next(r for r in report["results"] if r["currency"] == "BTC")
        self.assertEqual(btc["status"], "ok")
        self.assertEqual(btc["skipped_open"], 1)
        stored = self.dvol.load("BTC")
        self.assertEqual(len(stored), 240)  # 10-day lookback, open bar dropped
        self.assertNotIn(NOW, [ts for ts, _ in stored])
        self.assertGreater(sum(1 for url, p in session.calls if p["currency"] == "BTC"), 1)
        self.assertTrue(all(url.startswith("https://www.deribit.com/api/v2/public/") for url, _ in session.calls))
        # idempotent
        asyncio.run(self.dvol.collect(now_ms=NOW, session=session))
        self.assertEqual(len(self.dvol.load("BTC")), 240)

    def test_provider_error_is_reported_not_filled(self):
        session = FakeSession({"BTC": hourly(30), "ETH": hourly(30)}, fail={"ETH"})
        report = asyncio.run(self.dvol.collect(now_ms=NOW, session=session))
        eth = next(r for r in report["results"] if r["currency"] == "ETH")
        self.assertEqual(eth["status"], "unavailable")
        self.assertEqual(self.dvol.load("ETH"), [])

    def test_status_reports_change_zscore_and_implied_minus_realized(self):
        self.dvol.ingest("BTC", hourly(200), now_ms=NOW)
        for i in range(200):
            close = 100.0 * math.exp(0.002 * (1 if i % 2 else -1) * (i % 5))
            add_bar(self.store, NOW - (200 - i) * HOUR_MS, close, tf="1h", symbol="BTC/USDT:USDT")
        status = self.dvol.status(as_of_ms=NOW)
        self.assertFalse(status["used_for_scoring"])
        btc = status["currencies"][0]
        self.assertEqual(btc["status"], "ok")
        self.assertAlmostEqual(btc["dvol"], 50.0 + 0.1 * 199, places=2)
        self.assertAlmostEqual(btc["change_24h"], 2.4, places=2)
        self.assertGreater(btc["zscore"], 1.0)
        self.assertEqual(btc["realized"]["symbol"], "BTC/USDT:USDT")
        self.assertAlmostEqual(btc["implied_minus_realized"], btc["dvol"] - btc["realized"]["realized_vol_pct"], places=1)
        later = self.dvol.status(as_of_ms=NOW + 10 * HOUR_MS)["currencies"][0]
        self.assertEqual(later["status"], "stale")
        self.assertEqual(status["currencies"][1], {"currency": "ETH", "status": "no_data"})

    def test_realized_vol_matches_annualised_std(self):
        closes = [100 * math.exp(0.01 * (i % 2)) for i in range(50)]
        returns = [math.log(closes[i + 1] / closes[i]) for i in range(len(closes) - 1)]
        mean = sum(returns) / len(returns)
        std = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1))
        expected = std * math.sqrt(24 * 365) * 100
        self.assertAlmostEqual(realized_vol_pct(closes, 24 * 365), expected, places=6)
        self.assertIsNone(realized_vol_pct([100] * 10, 24 * 365))

    def test_no_scoring_module_imports_dvol_and_cli_is_wired(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        allowed = {"market/deribit_dvol.py", "learning/cli/status.py"}
        for path in root.rglob("*.py"):
            if "tests" in path.parts or path.relative_to(root).as_posix() in allowed or ".venv" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("deribit_dvol", text, f"{path} must not read DVOL")
        args = build_parser().parse_args(["dvol-status"])
        self.assertEqual(args.command, "dvol-status")
        self.assertEqual(build_parser().parse_args(["dvol-collect"]).command, "dvol-collect")

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            replace(DERIBIT_DVOL, currencies=("SOL",)).validate()
        with self.assertRaises(ValueError):
            replace(DERIBIT_DVOL, base_url="http://www.deribit.com").validate()
        with self.assertRaises(ValueError):
            replace(DERIBIT_DVOL, resolution_seconds=7).validate()


if __name__ == "__main__":
    unittest.main()
