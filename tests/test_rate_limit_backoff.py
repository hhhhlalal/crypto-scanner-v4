"""Chờ và thử lại khi sàn trả 429/418; dùng exchange giả, không gọi mạng."""
import asyncio
import types
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import ccxt.async_support as ccxt_async

import data_collector
from data_collector import DataCollector
from utils.http_backoff import (
    IP_BANNED,
    RATE_LIMITED,
    RateLimitPolicy,
    backoff_seconds,
    ban_seconds,
    classify_status,
    header_value,
    is_read_method,
    parse_retry_after,
    parse_used_weight,
    weight_pause_seconds,
)
from utils.rate_limiter import AsyncRateLimiter

ROOT = Path(__file__).resolve().parents[1]
POLICY = RateLimitPolicy(max_retries=3, backoff_max_seconds=60, ban_min_cooldown_seconds=300,
                         weight_soft_limit_pct=80, weight_limit_1m=2400)


class BackoffPolicyTests(unittest.TestCase):
    def test_headers_are_case_insensitive_and_parsed_defensively(self):
        headers = {"Retry-After": "7", "X-MBX-USED-WEIGHT-1M": "2000"}
        self.assertEqual(header_value(headers, "retry-after"), "7")
        self.assertEqual(parse_retry_after(headers), 7.0)
        self.assertEqual(parse_used_weight(headers), 2000)
        self.assertIsNone(parse_retry_after({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertIsNone(parse_retry_after({"Retry-After": "-3"}))
        self.assertIsNone(parse_retry_after({"Retry-After": "nan"}))
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_used_weight({"x-mbx-used-weight-1m": "abc"}))

    def test_classify_only_rate_limit_codes(self):
        self.assertEqual(classify_status(429), RATE_LIMITED)
        self.assertEqual(classify_status("418"), IP_BANNED)
        for value in (200, 500, None, True, "x"):
            self.assertIsNone(classify_status(value))

    def test_backoff_grows_is_capped_and_respects_retry_after(self):
        no_jitter = lambda: 0.0
        self.assertEqual(backoff_seconds(1, POLICY, rng=no_jitter), 2.0)
        self.assertEqual(backoff_seconds(2, POLICY, rng=no_jitter), 5.0)
        self.assertEqual(backoff_seconds(3, POLICY, rng=no_jitter), 10.0)
        self.assertEqual(backoff_seconds(20, POLICY, rng=no_jitter), 60.0)
        self.assertLessEqual(backoff_seconds(20, POLICY, rng=lambda: 1.0), 60.0)
        self.assertEqual(backoff_seconds(1, POLICY, retry_after=90, rng=no_jitter), 90.0)
        self.assertEqual(backoff_seconds(1, POLICY, retry_after=10**9), POLICY.retry_after_max_seconds)

    def test_ban_never_shorter_than_minimum(self):
        self.assertEqual(ban_seconds(POLICY), 300.0)
        self.assertEqual(ban_seconds(POLICY, retry_after=5), 300.0)
        self.assertEqual(ban_seconds(POLICY, retry_after=1200), 1200.0)

    def test_weight_pause_waits_for_next_minute_only_above_soft_limit(self):
        self.assertEqual(weight_pause_seconds(None, POLICY, 1_000_000.0), 0.0)
        self.assertEqual(weight_pause_seconds(1919, POLICY, 1_000_000.0), 0.0)
        # 1_000_040 giây là giây thứ 20 của phút -> chờ 41 giây.
        self.assertEqual(weight_pause_seconds(1920, POLICY, 1_000_040.0), 41.0)
        # Đúng đầu phút vẫn chờ trọn sang phút sau.
        self.assertEqual(weight_pause_seconds(2400, POLICY, 1_000_020.0), 61.0)

    def test_only_read_methods_are_retried(self):
        async def fetch_ohlcv():
            return None

        async def load_markets():
            return None

        async def create_order():
            return None

        self.assertTrue(is_read_method(fetch_ohlcv))
        self.assertTrue(is_read_method(load_markets))
        self.assertFalse(is_read_method(create_order))
        self.assertFalse(is_read_method(object()))

    def test_policy_validation(self):
        POLICY.validate()
        for bad in (dict(max_retries=-1), dict(max_retries=True), dict(backoff_max_seconds=0),
                    dict(ban_min_cooldown_seconds=1), dict(weight_soft_limit_pct=5),
                    dict(weight_limit_1m=0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(POLICY, **bad).validate()


class LimiterPauseTests(unittest.IsolatedAsyncioTestCase):
    async def test_pause_blocks_every_new_request(self):
        limiter = AsyncRateLimiter(max_concurrent=5, min_interval_ms=0)
        limiter.pause(0.2, "http_429")
        self.assertEqual(limiter.pause_reason, "http_429")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(limiter.__aenter__(), 0.05)
        # Lần chờ bị huỷ không được giữ slot của semaphore.
        await asyncio.sleep(0.2)
        await asyncio.wait_for(limiter.__aenter__(), 1)
        await limiter.__aexit__(None, None, None)

    async def test_concurrent_pauses_take_the_max_and_never_shorten(self):
        limiter = AsyncRateLimiter(max_concurrent=20, min_interval_ms=0)
        for _ in range(20):
            limiter.pause(5, "http_429")
        self.assertLessEqual(limiter.paused_for(), 5.0)
        limiter.pause(1, "shorter")
        self.assertGreater(limiter.paused_for(), 4.0)
        self.assertEqual(limiter.pause_reason, "http_429")
        for bad in (0, -1, float("nan"), "x", None):
            limiter.pause(bad)
        self.assertLessEqual(limiter.paused_for(), 5.0)

    async def test_wait_turn_does_not_take_a_semaphore_slot(self):
        limiter = AsyncRateLimiter(max_concurrent=1, min_interval_ms=0)
        async with limiter:
            limiter.pause(0.05, "http_429")
            await asyncio.wait_for(limiter.wait_turn(), 1)
        self.assertEqual(limiter.paused_for(), 0.0)


def make_collector(policy=POLICY):
    collector = DataCollector.__new__(DataCollector)
    collector._limiter = AsyncRateLimiter(max_concurrent=5, min_interval_ms=0)
    collector._rate_limit_policy = policy
    collector.exchange = types.SimpleNamespace(last_response_headers={})
    statuses = []
    collector.health_monitor = types.SimpleNamespace(record_http_status=statuses.append)
    return collector, statuses


def binance_error(code):
    # Binance handle_errors đưa mã HTTP vào message của DDoSProtection.
    return ccxt_async.DDoSProtection(f"binance {code} Too Many Requests {{}}")


class ExchangeCallBackoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Không chờ thật trong test: thay thời gian chờ bằng 10 ms.
        self.delays = []

        def fast_backoff(attempt, policy, retry_after=None, **_):
            self.delays.append((attempt, retry_after))
            return 0.01

        patcher = patch.object(data_collector, "backoff_seconds", side_effect=fast_backoff)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_429_then_success_is_retried(self):
        # Code cũ ném lỗi ngay ở lần 429 đầu tiên.
        collector, statuses = make_collector()
        calls = []

        async def fetch_ohlcv(symbol):
            calls.append(symbol)
            if len(calls) == 1:
                collector.exchange.last_response_headers = {"Retry-After": "3"}
                raise ccxt_async.RateLimitExceeded("binance 429 Too Many Requests")
            return [[1, 2, 3, 4, 5, 6]]

        result = await collector._exchange_call(fetch_ohlcv, "BTC/USDT")
        self.assertEqual(result, [[1, 2, 3, 4, 5, 6]])
        self.assertEqual(calls, ["BTC/USDT", "BTC/USDT"])
        self.assertEqual(statuses, [429])
        self.assertEqual(self.delays, [(1, 3.0)])

    async def test_binance_429_as_ddos_protection_is_retried(self):
        collector, statuses = make_collector()
        attempts = []

        async def fetch_tickers():
            attempts.append(1)
            if len(attempts) < 3:
                raise binance_error(429)
            return {"BTC/USDT": {}}

        self.assertEqual(await collector._exchange_call(fetch_tickers), {"BTC/USDT": {}})
        self.assertEqual(statuses, [429, 429])
        self.assertEqual([attempt for attempt, _ in self.delays], [1, 2])

    async def test_418_is_never_retried_and_pauses_everyone(self):
        collector, statuses = make_collector()
        collector.exchange.last_response_headers = {"Retry-After": "600"}
        calls = []

        async def fetch_ohlcv():
            calls.append(1)
            raise binance_error(418)

        with self.assertRaises(ccxt_async.DDoSProtection):
            await collector._exchange_call(fetch_ohlcv)
        self.assertEqual(len(calls), 1)
        self.assertEqual(statuses, [418])
        self.assertGreater(collector._limiter.paused_for(), 590)
        self.assertEqual(collector._limiter.pause_reason, "http_418")
        # Một coroutine khác cũng phải chờ, không gọi được sàn.
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(collector._limiter.__aenter__(), 0.05)

    async def test_retries_are_bounded(self):
        collector, statuses = make_collector(replace(POLICY, max_retries=2))
        calls = []

        async def fetch_ticker():
            calls.append(1)
            raise ccxt_async.RateLimitExceeded("binance 429")

        with self.assertRaises(ccxt_async.RateLimitExceeded):
            await collector._exchange_call(fetch_ticker)
        self.assertEqual(len(calls), 3)
        self.assertEqual(statuses, [429, 429, 429])

    async def test_non_read_method_is_not_retried(self):
        collector, _ = make_collector()
        calls = []

        async def create_order():
            calls.append(1)
            raise ccxt_async.RateLimitExceeded("binance 429")

        with self.assertRaises(ccxt_async.RateLimitExceeded):
            await collector._exchange_call(create_order)
        self.assertEqual(len(calls), 1)

    async def test_other_errors_pass_through_unchanged(self):
        collector, statuses = make_collector()

        async def fetch_ticker():
            raise ccxt_async.ExchangeNotAvailable("binance 503")

        with self.assertRaises(ccxt_async.ExchangeNotAvailable):
            await collector._exchange_call(fetch_ticker)
        self.assertEqual(statuses, [None])
        self.assertEqual(collector._limiter.paused_for(), 0.0)

    async def test_concurrent_429s_create_one_shared_pause(self):
        collector, statuses = make_collector()
        state = {"failed": set()}

        async def fetch_ticker(symbol):
            if symbol not in state["failed"]:
                state["failed"].add(symbol)
                raise ccxt_async.RateLimitExceeded("binance 429")
            return symbol

        symbols = [f"S{i}" for i in range(20)]
        results = await asyncio.gather(*(collector._exchange_call(fetch_ticker, s) for s in symbols))
        self.assertEqual(results, symbols)
        self.assertEqual(statuses.count(429), 20)
        self.assertLessEqual(collector._limiter.paused_for(), 0.01)

    async def test_collector_built_without_init_still_works(self):
        # Một số test cũ tạo collector bằng __new__ với limiter giả.
        collector = DataCollector.__new__(DataCollector)

        async def fetch_time():
            return 123

        self.assertEqual(await collector._exchange_call(fetch_time), 123)


class RawHttpObserverTests(unittest.IsolatedAsyncioTestCase):
    async def observe(self, collector, status, headers):
        response = types.SimpleNamespace(status=status, headers=headers)
        await collector._observe_http_response(None, None, types.SimpleNamespace(response=response))

    async def test_raw_429_pauses_shared_limiter(self):
        collector, statuses = make_collector()
        await self.observe(collector, 429, {"Retry-After": "4"})
        self.assertEqual(statuses, [429])
        self.assertGreater(collector._limiter.paused_for(), 3.5)

    async def test_raw_418_uses_ban_minimum(self):
        collector, statuses = make_collector()
        await self.observe(collector, 418, {})
        self.assertEqual(statuses, [418])
        self.assertGreater(collector._limiter.paused_for(), 290)

    async def test_weight_near_limit_slows_down_and_ok_does_not(self):
        collector, _ = make_collector()
        await self.observe(collector, 200, {"x-mbx-used-weight-1m": "100"})
        self.assertEqual(collector._limiter.paused_for(), 0.0)
        await self.observe(collector, 200, {"x-mbx-used-weight-1m": "2300"})
        self.assertGreater(collector._limiter.paused_for(), 0.0)
        self.assertEqual(collector._limiter.pause_reason, "weight_soft_limit")


class PublicOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_only_collector_never_loads_api_keys(self):
        fake = replace(data_collector.EXCHANGE, api_key="unit-test-key", api_secret="unit-test-secret")
        with patch.object(data_collector, "EXCHANGE", fake):
            collector = DataCollector(public_only=True)
        try:
            self.assertFalse(getattr(collector.exchange, "apiKey", None))
            self.assertFalse(getattr(collector.exchange, "secret", None))
        finally:
            await collector.close()

    def test_runtime_entry_points_use_public_only(self):
        for path in ("scanner/core.py", "learning/sources/historical.py", "learning_cli.py",
                     "scripts/check_exchange_pairs.py"):
            text = (ROOT / path).read_text(encoding="utf-8")
            with self.subTest(path=path):
                self.assertIn("DataCollector(public_only=True)", text)
                self.assertNotIn("DataCollector()", text)


if __name__ == "__main__":
    unittest.main()
