"""P3 contracts: isolation, bounded work, quote freshness and orderly shutdown."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
from dataclasses import replace
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from ai.shadow_review import ShadowReviewWorker
from config.execution import ExecutionConfig
from config.performance import PerformanceConfig
from learning.tracking.live_matching import update_with_live_prices
from scanner.scalp_execution import ScalpExecutionService
from scanner.core import ScannerCore
from test_p1_correctness import score, board
import test_single_entry_execution as fixtures


@pytest.fixture
def fx():
    item = fixtures.SingleEntryExecutionTests()
    item.setUp()
    try:
        yield item
    finally:
        item.doCleanups()


def service(fx):
    result = ScalpExecutionService(fx.store, SimpleNamespace(), tracker=fx.tracker)
    result.watched = {'BTCUSDT'}
    return result


def test_shadow_detaches_result_bounds_concurrency_and_skips_busy():
    async def check():
        entered = asyncio.Event()
        release = asyncio.Event()
        inflight = peak = 0

        async def evaluate(**kwargs):
            nonlocal inflight, peak
            inflight += 1
            peak = max(peak, inflight)
            entered.set()
            await release.wait()
            inflight -= 1
            return SimpleNamespace(action='SKIP', is_actionable=False, is_approved=False,
                                   veto_reasons=['fixture'], modifications=[])

        worker = ShadowReviewWorker(concurrency=2)
        scores = [score() for _ in range(6)]
        for i, item in enumerate(scores):
            item.symbol = str(i)
        before = copy.deepcopy(scores[0].trade_plan)
        store = SimpleNamespace(set_metadata=Mock())
        assert worker.submit(SimpleNamespace(evaluate_symbol=evaluate), scores, board, store)
        # No provider/AI awaited by submit; caller gets its executable setup now.
        assert scores[0].ai_review['state'] == 'queued'
        await asyncio.wait_for(entered.wait(), 2)
        assert not worker.submit(None, [score()], board)
        scores[0].trade_plan.entry = 100.5
        release.set()
        await asyncio.wait_for(worker.task, 2)
        assert peak == 2 and all(item.actionable for item in scores)
        assert scores[0].ai_review['state'] == 'queued'  # never retroactively mutate a scan
        assert scores[0].trade_plan.entry == 100.5 and before.entry == 100
        payload = json.loads(store.set_metadata.call_args.args[1])
        assert len(payload['audits']) == 6 and payload['audit_only']
        assert all(item['would_veto'] for item in payload['audits'].values())
        assert worker.status()['skipped'] == 1 and worker.completed == 1
        await worker.close()
        assert not worker.submit(None, [score()], board)
    asyncio.run(check())


def test_shadow_error_and_cancel_are_contained():
    async def check():
        worker = ShadowReviewWorker()
        worker.submit(None, [score()], Mock(side_effect=RuntimeError('unavailable')))
        await worker.task
        assert worker.failed == 1 and worker.last_error == 'RuntimeError'
        entered = asyncio.Event()
        async def evaluate(**kwargs):
            entered.set()
            await asyncio.Event().wait()
        worker.submit(SimpleNamespace(evaluate_symbol=evaluate), [score()], board)
        await asyncio.wait_for(entered.wait(), 2)
        await worker.close()
        assert worker.task.done() and not worker.status()['busy']
    asyncio.run(check())


@pytest.mark.parametrize('mode', ['shadow', 'veto', 'bad_mode'])
def test_scanner_routes_shadow_and_keeps_veto_synchronous(mode):
    async def check():
        scanner = ScannerCore.__new__(ScannerCore)
        scanner.learning = None
        scanner.collector = SimpleNamespace(fetch_order_books=AsyncMock(return_value={}),
            fetch_taker_volume_flows=AsyncMock(return_value={}))
        scanner.economic_predictor = SimpleNamespace(annotate=lambda s: s)
        scanner.paper_board = Mock(return_value=board())
        entered, release = asyncio.Event(), asyncio.Event()
        async def evaluate(**kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(action='SKIP', is_actionable=False, is_approved=False,
                                   veto_reasons=[], modifications=[])
        scanner.ai_brain = SimpleNamespace(evaluate_symbol=evaluate)
        item = score()
        with patch.dict('os.environ', {'AI_REVIEW_MODE': mode}), \
                patch('scanner.core.finalize_setup_score', side_effect=lambda s, *a: s):
            task = asyncio.create_task(scanner._finalize_trade_setups({item.symbol: item}))
            if mode == 'shadow':
                assert await asyncio.wait_for(task, 2) == [item]
                await asyncio.wait_for(entered.wait(), 2)
                assert item.actionable
                release.set()
                await scanner._shadow_review.task
                await scanner._shadow_review.close()
            elif mode == 'veto':
                await asyncio.wait_for(entered.wait(), 2)
                assert not task.done()
                release.set()
                assert await asyncio.wait_for(task, 2) == []
            else:
                assert await asyncio.wait_for(task, 2) == []
    asyncio.run(check())


def test_execution_runs_with_default_pool_saturated(fx):
    async def check():
        instance = service(fx)
        release = threading.Event()
        busy = threading.Event()
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        def blocker():
            busy.set()
            release.wait(5)
        background = loop.run_in_executor(None, blocker)
        try:
            while not busy.is_set():
                await asyncio.sleep(0)
            name = await asyncio.wait_for(instance._execute(lambda: threading.current_thread().name), 2)
            assert name.startswith('paper-execution')
            assert not background.done()
        finally:
            release.set()
            await background
            instance._shutdown_executor()
    asyncio.run(check())


def test_cancel_waits_for_inflight_writer(fx):
    async def check():
        instance = service(fx)
        release = threading.Event()
        entered = threading.Event()
        finished = threading.Event()
        def writer():
            entered.set()
            release.wait(5)
            finished.set()
        task = asyncio.create_task(instance._execute(writer))
        try:
            while not entered.is_set():
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and not finished.is_set()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert finished.is_set()
        finally:
            release.set()
            instance._shutdown_executor()
    asyncio.run(check())


def test_batch_failure_stops_execution_and_reports_error(fx):
    async def check():
        instance = service(fx)
        instance._match_batch = Mock(side_effect=RuntimeError('DB unavailable'))
        await instance.queue.put(({}, 0))
        stop = asyncio.Event()
        try:
            with pytest.raises(RuntimeError, match='DB unavailable'):
                await instance.consume(stop)
            assert stop.is_set() and instance.last_error == 'RuntimeError'
            await asyncio.wait_for(instance.queue.join(), 1)
        finally:
            instance._shutdown_executor()
    asyncio.run(check())


def test_startup_failure_closes_tape_and_executor(fx):
    async def check():
        instance = service(fx)
        instance.tape = SimpleNamespace(closed=False, error=None)
        def close():
            instance.tape.closed = True
        instance.tape.close = close
        instance.tracker.execution_audit = instance.tape
        instance._run = AsyncMock(side_effect=RuntimeError('startup'))
        with pytest.raises(RuntimeError, match='startup'):
            await instance.run(asyncio.Event())
        assert instance.tape.closed and instance.tape.error
        assert instance.tracker.execution_audit is None
        assert instance._matching_executor is None
    asyncio.run(check())


def test_backpressure_preserves_touch_and_drain_order(fx):
    async def check():
        instance = service(fx)
        instance.queue = asyncio.Queue(maxsize=1)
        def tick(i, bid):
            return dict(e='bookTicker', s='BTCUSDT', E=fx.stamp+i, u=i, b=str(bid), a=str(bid+.01))
        with patch('scanner.scalp_execution.now_ms', return_value=fx.stamp+10), \
                patch('learning.tracking.live_matching._now_ms', return_value=fx.stamp+10):
            await instance.accept(tick(1, 100))
            stop_quote = asyncio.create_task(instance.accept(tick(2, 98)))
            await asyncio.sleep(0)
            assert not stop_quote.done() and instance.backpressure == 1
            stop = asyncio.Event()
            consumer = asyncio.create_task(instance.consume(stop))
            try:
                await stop_quote
                await instance.accept(tick(3, 100))
                await asyncio.wait_for(instance.queue.join(), 3)
                stop.set()
                await asyncio.wait_for(consumer, 2)
                assert fx.row()['status'] == 'SL'
                assert fx.row()['exit_price'] == 98
                metrics = instance.metrics()
                assert metrics['processed'] == 3 and metrics['queue_high_water'] == 1
                assert metrics['timings']['db_wait_ms']['count'] == 3
            finally:
                stop.set()
                await consumer
                instance._shutdown_executor()
    asyncio.run(check())


def test_live_quote_expires_while_waiting_for_database(fx):
    original = fx.store._connect
    clock = [fx.stamp+1]
    @contextmanager
    def delayed_connection():
        with original() as conn:
            clock[0] = fx.stamp+5000
            yield conn
    with patch.object(fx.store, '_connect', delayed_connection), \
            patch('learning.tracking.live_matching._now_ms', side_effect=lambda: clock[0]):
        result = update_with_live_prices(fx.tracker, {'BTC/USDT': dict(
            bid=100, ask=100.01, event_ms=fx.stamp+1, update_id=1)})
    assert result['filled'] == 0 and result['rejected_quotes'] == 1
    assert fx.row()['status'] == 'WAIT_ENTRY'
    # Explicit replay time must not be replaced by the machine clock.
    with patch('learning.tracking.live_matching._now_ms', side_effect=AssertionError('wall clock')):
        assert fx.tick(100, 100.01)['filled'] == 1


def test_metrics_are_throttled_and_shutdown_flushes(fx):
    async def check():
        instance = service(fx)
        instance._save_metrics = Mock()
        with patch('scanner.scalp_execution.time.monotonic', return_value=10) as clock:
            for stamp in (10, 11, 14, 15):
                clock.return_value = stamp
                await instance._publish_metrics()
            assert instance._save_metrics.call_count == 2
            await instance._publish_metrics(force=True)
            assert instance._save_metrics.call_count == 3
    asyncio.run(check())


@pytest.mark.parametrize('kwargs', [dict(queue_capacity=0), dict(queue_capacity=True),
    dict(batch_size=1.5), dict(batch_size=1025), dict(metrics_interval_seconds=float('nan')),
    dict(metrics_interval_seconds=0), dict(metrics_interval_seconds=True)])
def test_execution_capacity_validation(kwargs):
    with pytest.raises(ValueError):
        ExecutionConfig(**kwargs)


@pytest.mark.parametrize('kwargs', [dict(ta_workers=0), dict(training_threads=True), dict(training_threads=33)])
def test_cpu_budget_validation(kwargs):
    with pytest.raises(ValueError):
        PerformanceConfig(**kwargs)


def test_training_caps_both_model_libraries_and_matrix_threads():
    import numpy as np
    from learning.trainer import AdaptiveTrainer
    lgb, xgb = Mock(), Mock()
    with patch('learning.trainer.PERFORMANCE', PerformanceConfig(training_threads=2)):
        AdaptiveTrainer._fit_ensemble(lgb, xgb, np.array([[0], [1]]),
                                     np.array([0, 1]), np.array([1, 1]))
    assert lgb.train.call_args.args[0]['num_threads'] == 2
    assert xgb.train.call_args.args[0]['nthread'] == 2
    assert xgb.DMatrix.call_args.kwargs['nthread'] == 2
