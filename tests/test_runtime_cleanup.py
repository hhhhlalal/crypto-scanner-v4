"""Runtime shutdown regressions with fake workers and HTTP resources only."""
import asyncio
import sqlite3
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import main
from ops import local_system


@contextmanager
def scanner_runtime(*, worker_error=None, news_error=None, scanner_error=None,
                    cycle_error=None, block_cycle=False):
    events = []
    entered = asyncio.Event()
    initial_started = asyncio.Event()
    started = set()
    state = SimpleNamespace(events=events, entered=entered, stop=None)

    def worker(name):
        async def run(*args):
            stop = args[-1]
            state.stop = stop
            started.add(name)
            if len(started) >= 6:
                initial_started.set()
            try:
                await stop.wait()
                await asyncio.sleep(0)
                if name == "execution" and worker_error is not None:
                    raise worker_error
            finally:
                events.append(name)
        return run

    async def run_cycle(**kwargs):
        await initial_started.wait()
        entered.set()
        if block_cycle:
            await asyncio.Event().wait()
        return SimpleNamespace(symbols_scanned=1)

    async def maintenance():
        await asyncio.sleep(0)
        events.append("learning")

    async def close_news():
        events.append("news.close")
        if news_error is not None:
            raise news_error

    async def close_scanner():
        events.append("scanner.close")
        if scanner_error is not None:
            raise scanner_error

    scanner = SimpleNamespace(
        learning=SimpleNamespace(store=object(), paper_tracker=object()),
        collector=SimpleNamespace(), last_universe={}, last_ta_by_symbol={},
        paper_board=dict, run_cycle=run_cycle,
        run_learning_maintenance=maintenance, close=AsyncMock(side_effect=close_scanner),
    )
    ntfy = SimpleNamespace(send_report=AsyncMock(return_value=True),
                           send_setup_updates=AsyncMock(), send_paper_updates=AsyncMock())
    news = SimpleNamespace(close=AsyncMock(side_effect=close_news))
    monitor = SimpleNamespace(observe_cycle=Mock())

    def record_cycle(phase, *args):
        if phase == "waiting" and cycle_error is not None:
            raise cycle_error

    with ExitStack() as stack:
        patches = (
            patch("main.ScannerCore", return_value=scanner),
            patch("main.NtfyNotifier", return_value=ntfy),
            patch("main.NewsMonitor", return_value=news),
            patch("main.SCANNER_HEALTH", SimpleNamespace(enabled=True)),
            patch("main.ScannerHealthMonitor.from_config", return_value=monitor),
            patch("main.NEWS_MONITOR", SimpleNamespace(enabled=True)),
            patch("main.PAPER_TRACKER", SimpleNamespace(intrabar_alert_enabled=True)),
            patch("main.EXECUTION", SimpleNamespace(trading_mode="HYBRID")),
            patch("main.SCANNER", SimpleNamespace(scan_interval_seconds=60)),
            patch("main._print_version_banner"), patch("main._print_paper_dashboard"),
            patch("main._print_summary", side_effect=lambda cycle: state.stop.set()),
            patch("main.record_cycle", side_effect=record_cycle),
            patch("main._run_scanner_health_loop", side_effect=worker("health")),
            patch("main._run_model_governance_loop", side_effect=worker("governance")),
            patch("main._run_news_monitor_loop", side_effect=worker("news")),
            patch("main._run_paper_intrabar_loop", side_effect=worker("intrabar")),
            patch("market.derivative_observer.DerivativeObserver",
                  return_value=SimpleNamespace(run=worker("derivative"))),
            patch("market.live_prices.LivePriceService", return_value=SimpleNamespace(run=worker("price"))),
            patch("scanner.scalp_execution.ScalpExecutionService",
                  return_value=SimpleNamespace(run=worker("execution"))),
            patch("learning.capture.market_observatory.run_market_observatory", side_effect=worker("chart")),
            patch.object(asyncio.get_running_loop(), "add_signal_handler"),
            patch("main.log"),
        )
        for item in patches:
            stack.enter_context(item)
        yield state


@contextmanager
def launcher_runtime(scanner, stop, *, cleanup_error=None):
    events = []

    async def cleanup():
        events.append("runner.cleanup")
        if cleanup_error is not None:
            raise cleanup_error

    runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock(side_effect=cleanup))
    args = SimpleNamespace(host="127.0.0.1", port=8766, control_file=Path("unused-control"))
    with (patch("agent_wave_tracker.WaveTrackerAgent", return_value=object()),
          patch("agent_web.server.create_agent_app", return_value=object()),
          patch("aiohttp.web.AppRunner", return_value=runner),
          patch("aiohttp.web.TCPSite", return_value=SimpleNamespace(start=AsyncMock())),
          patch("main.run_forever", side_effect=scanner),
          patch("ops.local_system.wait_for_stop", side_effect=stop),
          patch("builtins.print"), patch("ops.local_system.traceback.print_exception")):
        yield args, events, runner


class ScannerCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_worker_drains_every_service_before_closing_resources(self):
        failure = sqlite3.OperationalError("fixture database is locked")
        with (scanner_runtime(worker_error=failure) as state,
              self.assertRaises(sqlite3.OperationalError) as caught):
            await main.run_forever()
        self.assertIs(caught.exception, failure)
        self.assertEqual(set(state.events[:-2]), {
            "derivative", "health", "price", "execution", "chart", "governance",
            "news", "intrabar", "learning",
        })
        self.assertEqual(state.events[-2:], ["news.close", "scanner.close"])

    async def test_news_close_failure_still_closes_scanner_and_propagates_first_error(self):
        failure = RuntimeError("fixture news close failure")
        with (scanner_runtime(news_error=failure, scanner_error=ValueError("second close")) as state,
              self.assertRaises(RuntimeError) as caught):
            await main.run_forever()
        self.assertIs(caught.exception, failure)
        self.assertEqual(state.events[-2:], ["news.close", "scanner.close"])

    async def test_active_scan_error_survives_worker_and_resource_close_failures(self):
        failure = ValueError("fixture cycle telemetry failure")
        with scanner_runtime(cycle_error=failure, worker_error=RuntimeError("worker"),
                             news_error=RuntimeError("news close")) as state:
            with self.assertRaises(ValueError) as caught:
                await main.run_forever()
            self.assertGreaterEqual(main.log.opt.call_count, 1)
        self.assertIs(caught.exception, failure)
        self.assertEqual(state.events[-2:], ["news.close", "scanner.close"])

    async def test_cancellation_drains_workers_and_closes_resources(self):
        with scanner_runtime(block_cycle=True, news_error=RuntimeError("news close")) as state:
            task = asyncio.create_task(main.run_forever())
            await asyncio.wait_for(state.entered.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(set(state.events[:-2]), {
            "derivative", "health", "price", "execution", "chart", "governance",
        })
        self.assertEqual(state.events[-2:], ["news.close", "scanner.close"])


class LauncherCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_scanner_failure_retains_origin_traceback_and_cleans_runner(self):
        failure = sqlite3.OperationalError("fixture database is locked")

        async def scanner_origin():
            raise failure

        async def stop(_control_file):
            await asyncio.Event().wait()

        with launcher_runtime(scanner_origin, stop, cleanup_error=RuntimeError("HTTP cleanup")) as (
            args, events, runner
        ):
            try:
                await local_system.run(args)
            except sqlite3.OperationalError as exc:
                self.assertIs(exc, failure)
                names = []
                tb = exc.__traceback__
                while tb is not None:
                    names.append(tb.tb_frame.f_code.co_name)
                    tb = tb.tb_next
                self.assertIn("scanner_origin", names)
            else:
                self.fail("Scanner failure was swallowed")
        runner.cleanup.assert_awaited_once()
        self.assertEqual(events, ["runner.cleanup"])

    async def test_control_stop_awaits_pending_scanner_drain_before_runner_cleanup(self):
        entered = asyncio.Event()
        events = []

        async def scanner():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                events.append("scanner.drained")

        async def stop(_control_file):
            await entered.wait()

        with launcher_runtime(scanner, stop) as (args, launcher_events, runner):
            runner.cleanup.side_effect = lambda: events.append("runner.cleanup")
            await local_system.run(args)
        self.assertEqual(events, ["scanner.drained", "runner.cleanup"])
        self.assertEqual(launcher_events, [])

    async def test_external_cancellation_is_preserved_after_scanner_and_runner_cleanup(self):
        entered = asyncio.Event()
        drained = asyncio.Event()

        async def scanner():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                drained.set()

        async def stop(_control_file):
            await asyncio.Event().wait()

        with launcher_runtime(scanner, stop, cleanup_error=RuntimeError("HTTP cleanup")) as (
            args, events, runner
        ):
            task = asyncio.create_task(local_system.run(args))
            await asyncio.wait_for(entered.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(drained.is_set())
        runner.cleanup.assert_awaited_once()
        self.assertEqual(events, ["runner.cleanup"])
