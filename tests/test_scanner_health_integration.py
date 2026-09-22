"""Operational integration regressions; fake exchange/notifier, no live pushes."""
import asyncio
from dataclasses import replace
import types
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import ccxt.async_support as ccxt

from config import SCANNER_HEALTH
from data_collector import DataCollector
from main import _apply_health_decision, _run_scanner_health_loop
from notifier import NtfyNotifier
from scanner_core import ScanCycleResult
from scanner_health import ScannerHealthMonitor


class HealthIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0.0
        self.monitor = ScannerHealthMonitor(3, 1800, 3600, _now=lambda: self.now)
        self.notifier = NtfyNotifier(topic='unit-test-only')
        self.notifier.health_monitor = self.monitor
        self.notifier._post_text = AsyncMock(return_value=True)

    async def test_false_report_result_survives_noop_and_successful_health_message(self):
        self.notifier._post_text.side_effect = [True, False]
        self.assertFalse(await self.notifier.send_report(ScanCycleResult()))
        self.now = 600
        self.notifier._post_text.side_effect = None
        self.assertEqual(await self.notifier.send_setup_updates(ScanCycleResult()), 0)
        self.assertEqual(await self.notifier.send_paper_updates(ScanCycleResult()), 0)
        self.assertTrue(await self.notifier.send_system_alert('test', 'test'))
        decision = self.monitor.poll()
        self.assertTrue(decision.send_report_failure_alert)
        self.assertTrue(await self.notifier.send_report(ScanCycleResult()))
        self.assertIsNone(self.monitor._deliveries['report']['failed'])

    async def test_failed_retries_cannot_reset_report_deadline(self):
        self.notifier._post_text.return_value = False
        for now in (0, 200, 400):
            self.now = now
            self.assertFalse(await self.notifier.send_report(ScanCycleResult()))
        self.now = 600
        self.assertTrue(self.monitor.poll().send_report_failure_alert)

    async def test_pending_report_alert_and_cancellation_cleanup(self):
        entered = asyncio.Event()
        async def hang(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        self.notifier._post_text = hang
        task = asyncio.create_task(self.notifier.send_report(ScanCycleResult()))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.now = 600
            self.assertTrue(self.monitor.poll().send_report_failure_alert)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.monitor._deliveries['report']['pending'], {})

    async def test_disabled_channel_and_silent_updates_do_not_create_delivery_failures(self):
        await self.notifier.send_setup_updates(ScanCycleResult())
        await self.notifier.send_paper_updates(ScanCycleResult())
        self.assertEqual(self.monitor._deliveries, {})
        self.notifier._enabled = False
        await self.notifier.send_report(ScanCycleResult())
        self.now = 3600
        await _apply_health_decision(self.notifier, self.monitor.poll(), SCANNER_HEALTH)
        self.notifier._post_text.assert_not_awaited()
        self.assertEqual(self.monitor._deliveries, {})

    async def test_429_before_cache_fallback_and_unrelated_success_does_not_reset(self):
        collector = DataCollector.__new__(DataCollector)
        collector.health_monitor = self.monitor
        collector._limiter = asyncio.Semaphore(1)
        collector._latest_tickers = {'BTC/USDT': {'last': 10}}
        collector._latest_tickers_at = -1e9
        fetch = AsyncMock(side_effect=ccxt.RateLimitExceeded('fixture'))
        collector.exchange = types.SimpleNamespace(fetch_tickers=fetch)
        for now in (0, 120, 240, 300):
            self.now = now
            self.assertIs(await collector._fetch_tickers_snapshot(), collector._latest_tickers)
            self.monitor.record_http_status(200)
        self.assertEqual(fetch.await_count, 4)
        self.assertTrue(self.monitor.poll().send_rate_limit_alert)
        self.now = 481
        self.assertFalse(self.monitor.poll().degraded)

    async def test_single_429_does_not_turn_into_a_persistent_outage(self):
        self.monitor.record_http_status(429)
        self.now = 300
        self.assertFalse(self.monitor.poll().send_rate_limit_alert)
        self.monitor.record_http_status(418)
        self.assertFalse(self.monitor.poll().send_rate_limit_alert)

    async def test_http_trace_observes_rate_limit_without_extra_requests(self):
        calls = []
        async def blocked(request):
            calls.append(request.path)
            return web.Response(status=429)
        app = web.Application()
        app.router.add_get('/funding', blocked)
        server = TestServer(app)
        await server.start_server()
        collector = DataCollector.__new__(DataCollector)
        collector._session = None
        collector.health_monitor = self.monitor
        collector._limiter = asyncio.Semaphore(1)
        collector._funding_snapshot_cache = {'cached': {'markPrice': '1'}}
        collector._funding_snapshot_cache_at = -1e9
        try:
            with (patch('data_collector.EXCHANGE', types.SimpleNamespace(exchange_id='binance')),
                  patch('data_collector.BINANCE_FUTURES_MARK_FUNDING_URL', str(server.make_url('/funding')))):
                for now in (0, 120, 240, 300):
                    self.now = now
                    self.assertIs(await collector._fetch_binance_funding_snapshot(), collector._funding_snapshot_cache)
            self.assertTrue(self.monitor.poll().send_rate_limit_alert)
            self.assertEqual(len(calls), 4)
        finally:
            if collector._session:
                await collector._session.close()
            await server.close()

    async def test_heartbeat_degraded_during_error_cooldown(self):
        for _ in range(3):
            self.monitor.observe_cycle(cycle_ok=False)
        self.now = 3600
        self.monitor._last_failure_alert_at = self.now
        decision = self.monitor.poll()
        self.assertTrue(decision.send_heartbeat)
        await _apply_health_decision(self.notifier, decision, SCANNER_HEALTH)
        self.assertIn('DEGRADED', self.notifier._post_text.call_args.args[0])
        self.assertNotIn('bình thường', self.notifier._post_text.call_args.args[0])

    async def test_background_monitor_does_not_need_a_completed_scan(self):
        stop = asyncio.Event()
        self.now = 3600
        async def delivered(*args, **kwargs):
            stop.set()
            return True
        self.notifier._post_text.side_effect = delivered
        await asyncio.wait_for(_run_scanner_health_loop(self.notifier, self.monitor, SCANNER_HEALTH, stop), 2)
        self.notifier._post_text.assert_awaited_once()
        self.assertIn('Chưa hoàn tất', self.notifier._post_text.call_args.args[0])

    async def test_background_notification_timeout_and_clean_cancellation(self):
        stop = asyncio.Event()
        cancelled = asyncio.Event()
        self.now = 3600
        async def hang(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        self.notifier._post_text = hang
        cfg = replace(SCANNER_HEALTH, notification_timeout_seconds=0.02)
        task = asyncio.create_task(_run_scanner_health_loop(self.notifier, self.monitor, cfg, stop))
        try:
            await asyncio.wait_for(cancelled.wait(), 2)
            await asyncio.sleep(0)
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)
        self.assertIsNotNone(self.monitor._retry_at)

    async def test_health_config_rejects_nan_and_polling_slower_than_windows(self):
        for changes in ({'rate_limit_after_seconds': float('nan')},
                        {'notification_timeout_seconds': 0},
                        {'check_interval_seconds': 3601}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(SCANNER_HEALTH, **changes).validate()

    async def test_format_error_is_observed_even_before_first_http_attempt(self):
        with patch('notifier.build_market_news_text', side_effect=ValueError('fixture')):
            with self.assertRaises(ValueError):
                await self.notifier.send_report(ScanCycleResult())
        self.notifier._post_text.assert_not_awaited()
        self.now = 600
        self.assertTrue(self.monitor.poll().send_report_failure_alert)

    async def test_main_tracks_zero_symbol_scan_retries_startup_and_cleans_monitor(self):
        import main
        stop = asyncio.Event()
        records = []
        closed = []
        self.monitor.observe_cycle = observed = lambda **kw: records.append(kw)
        scanner = types.SimpleNamespace(
            learning=None, collector=types.SimpleNamespace(), last_universe={},
            last_ta_by_symbol={}, paper_board=lambda: {}, close=AsyncMock(),
            run_learning_maintenance=AsyncMock())
        cycles = iter((ScanCycleResult(), ScanCycleResult(symbols_scanned=2)))
        async def run_cycle():
            await asyncio.sleep(0)
            return next(cycles)
        scanner.run_cycle = run_cycle
        ntfy = types.SimpleNamespace(enabled=True, send_report=AsyncMock(),
            send_setup_updates=AsyncMock(), send_paper_updates=AsyncMock())
        results = iter((False, True))
        async def report(cycle):
            ok = next(results)
            if ok:
                stop.set()
            return ok
        ntfy.send_report.side_effect = report
        async def monitor_task(*args):
            try:
                await stop.wait()
            finally:
                closed.append(True)
        async def no_delay(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError
        news = types.SimpleNamespace(close=AsyncMock())
        with (patch('main.ScannerCore', return_value=scanner),
              patch('main.NtfyNotifier', return_value=ntfy),
              patch('main.NewsMonitor', return_value=news),
              patch('main.NEWS_MONITOR', types.SimpleNamespace(enabled=False)),
              patch('main.ScannerHealthMonitor.from_config', return_value=self.monitor),
              patch('main._run_scanner_health_loop', side_effect=monitor_task),
              patch('main._print_version_banner'), patch('main._print_paper_dashboard'),
              patch('main._print_summary'),
              patch('main.record_cycle') as progress,
              patch('main.asyncio.Event', return_value=stop),
              patch('main.asyncio.wait_for', side_effect=no_delay),
              patch.object(asyncio.get_running_loop(), 'add_signal_handler')):
            await main.run_forever()
        self.assertEqual(records, [{'cycle_ok': False, 'decide': False},
                                   {'cycle_ok': True, 'decide': False}])
        self.assertEqual([call.args for call in progress.call_args_list],
                         [('scanning',), ('waiting', False),
                          ('scanning',), ('waiting', True)])
        self.assertEqual(ntfy.send_report.await_count, 2)
        ntfy.send_setup_updates.assert_not_awaited()
        self.assertIs(scanner.collector.health_monitor, self.monitor)
        self.assertEqual(closed, [True])
        scanner.close.assert_awaited_once()
