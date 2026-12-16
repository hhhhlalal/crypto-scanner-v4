"""Retry display metadata contention without hiding execution or database failures."""
import asyncio
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import LIVE_PRICES
from config.execution import EXECUTION
from learning.store import LearningStore
from scanner.scalp_execution import ScalpExecutionService, _database_busy

BUSY_CODES = (
    getattr(sqlite3, 'SQLITE_BUSY', 5),
    getattr(sqlite3, 'SQLITE_LOCKED', 6),
    getattr(sqlite3, 'SQLITE_BUSY_SNAPSHOT', 517),
    getattr(sqlite3, 'SQLITE_LOCKED_SHAREDCACHE', 262),
)
OTHER_CODES = (
    getattr(sqlite3, 'SQLITE_ERROR', 1),
    getattr(sqlite3, 'SQLITE_READONLY', 8),
    None,
)


def database_error(code):
    error = sqlite3.OperationalError('database is locked')
    if code is not None:
        error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize('message', (
    'database is locked',
    'database table is locked',
    'database schema is locked',
    ' database IS LOCKED ',
    'database table is locked: learning_metadata',
    'database schema is locked: main',
))
def test_python_310_retries_only_canonical_code_less_contention(message):
    with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=(3, 10))):
        assert _database_busy(sqlite3.OperationalError(message))


@pytest.mark.parametrize('message', (
    'database is locked by another process',
    'database is locked-ish',
    'unable to open database: database is locked',
    'database table was locked',
    'database schema is locked invalid',
    'no such table: learning_metadata',
))
def test_python_310_does_not_retry_similar_or_unrelated_code_less_errors(message):
    with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=(3, 10))):
        assert not _database_busy(sqlite3.OperationalError(message))


@pytest.mark.parametrize('version', ((3, 11), (3, 13)))
@pytest.mark.parametrize('message', (
    'database is locked',
    'database table is locked: learning_metadata',
    'database schema is locked: main',
))
def test_newer_python_does_not_retry_without_a_sqlite_result_code(version, message):
    with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=version)):
        assert not _database_busy(sqlite3.OperationalError(message))


@pytest.mark.parametrize('version', ((3, 10), (3, 13)))
@pytest.mark.parametrize(('code', 'message', 'expected'), (
    (1, 'database is locked', False),
    (8, 'database table is locked: learning_metadata', False),
    (0, 'database schema is locked: main', False),
    (5, 'no such table: learning_metadata', True),
    (262, 'unable to open database', True),
))
def test_sqlite_result_code_takes_precedence_over_error_message(version, code, message, expected):
    error = sqlite3.OperationalError(message)
    error.sqlite_errorcode = code
    with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=version)):
        assert _database_busy(error) is expected


@pytest.fixture
def service(tmp_path):
    store = LearningStore(str(tmp_path / 'execution.db'))
    instance = ScalpExecutionService(
        store, SimpleNamespace(), tracker=SimpleNamespace(store=store),
        config=replace(LIVE_PRICES, enabled=True),
        exchange=SimpleNamespace(exchange_id='binance', testnet=False),
    )
    try:
        yield instance
    finally:
        instance._shutdown_executor()


@contextmanager
def idle_workers(instance):
    async def wait_for_stop(stop, *_args):
        await stop.wait()

    session = MagicMock()
    session.__aenter__.return_value = SimpleNamespace()
    with patch('scanner.scalp_execution.aiohttp.ClientSession', return_value=session), \
            patch.object(instance, '_start_tape'), \
            patch.object(instance, '_stream', new=AsyncMock(side_effect=wait_for_stop)), \
            patch.object(instance, 'consume', new=AsyncMock(side_effect=wait_for_stop)), \
            patch.object(instance, '_publish_metrics', new=AsyncMock()):
        yield


def test_metrics_retry_after_real_sqlite_writer_releases_lock(service):
    store = service.tracker.store

    @contextmanager
    def immediate_connection():
        connection = sqlite3.connect(store.database_path, timeout=0)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    async def check():
        writer = sqlite3.connect(store.database_path, timeout=0)
        try:
            writer.execute('BEGIN IMMEDIATE')
            with patch.object(store, '_connect', immediate_connection), \
                    patch('scanner.scalp_execution.time.monotonic', return_value=100):
                await service._publish_metrics()
                assert service._last_metrics_saved is None
                assert store.get_metadata('scalp_execution_metrics') is None
                writer.rollback()
                await service._publish_metrics()
            assert service._last_metrics_saved == 100
            assert json.loads(store.get_metadata('scalp_execution_metrics'))['processed'] == 0
        finally:
            writer.close()

    asyncio.run(check())


@pytest.mark.parametrize('code', BUSY_CODES)
def test_failed_metrics_save_preserves_timestamp_and_retries_next_cycle(service, code):
    async def check():
        service._last_metrics_saved = 100
        clock = 100 + EXECUTION.metrics_interval_seconds
        with patch.object(service, '_save_metrics', side_effect=[database_error(code), None]) as save, \
                patch('scanner.scalp_execution.time.monotonic', return_value=clock):
            await service._publish_metrics()
            assert service._last_metrics_saved == 100
            await service._publish_metrics()
            assert save.call_count == 2
            assert service._last_metrics_saved == clock

    asyncio.run(check())


@pytest.mark.parametrize('code', OTHER_CODES)
def test_non_contention_metrics_errors_propagate(service, code):
    async def check():
        error = database_error(code)
        with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=(3, 11))), \
                patch.object(service, '_save_metrics', side_effect=error), \
                pytest.raises(sqlite3.OperationalError) as caught:
            await service._publish_metrics()
        assert caught.value is error
        assert service._last_metrics_saved is None

    asyncio.run(check())


@pytest.mark.parametrize('code', BUSY_CODES)
def test_busy_watchlist_keeps_subscriptions_then_refreshes_next_cycle(service, code):
    async def check():
        service.watched = {'BTCUSDT'}
        stop = asyncio.Event()
        observed = []

        async def next_cycle(_stop, _seconds):
            observed.append(set(service.watched))
            if len(observed) == 2:
                _stop.set()

        with idle_workers(service), \
                patch.object(service.prices, 'watchlist', side_effect=[database_error(code), {'ETHUSDT'}]) as watchlist, \
                patch.object(service, '_wait', new=AsyncMock(side_effect=next_cycle)):
            await asyncio.wait_for(service.run(stop), timeout=2)
        assert observed == [{'BTCUSDT'}, {'ETHUSDT'}]
        assert watchlist.call_count == 2
        assert all(call.kwargs['for_execution'] for call in watchlist.call_args_list)
        assert service._matching_executor is None

    asyncio.run(check())


@pytest.mark.parametrize('code', OTHER_CODES)
def test_non_contention_watchlist_errors_propagate_and_stop_service(service, code):
    async def check():
        service.watched = {'BTCUSDT'}
        stop = asyncio.Event()
        error = database_error(code)
        with patch('scanner.scalp_execution.sys', SimpleNamespace(version_info=(3, 11))), \
                idle_workers(service), patch.object(service.prices, 'watchlist', side_effect=error), \
                pytest.raises(sqlite3.OperationalError) as caught:
            await asyncio.wait_for(service.run(stop), timeout=2)
        assert caught.value is error
        assert stop.is_set()
        assert service.watched == {'BTCUSDT'}
        assert service._matching_executor is None

    asyncio.run(check())


@pytest.mark.parametrize('code', (*BUSY_CODES, OTHER_CODES[0]))
def test_matching_database_failures_remain_fatal_even_when_busy(service, code):
    async def check():
        service.tape = SimpleNamespace(error=None)
        await service.queue.put(({}, 0))
        stop = asyncio.Event()
        error = database_error(code)
        with patch.object(service, '_match_batch', side_effect=error), \
                pytest.raises(sqlite3.OperationalError) as caught:
            await asyncio.wait_for(service.consume(stop), timeout=2)
        assert caught.value is error
        assert stop.is_set()
        assert service.last_error == 'OperationalError'
        assert service.tape.error == 'Execution batch failed: OperationalError'
        await asyncio.wait_for(service.queue.join(), timeout=1)

    asyncio.run(check())


@pytest.mark.parametrize('pragma', (
    'PRAGMA journal_mode=WAL',
    'PRAGMA synchronous=NORMAL',
    'PRAGMA busy_timeout=60000',
    'PRAGMA foreign_keys=ON',
))
def test_store_closes_connection_when_pragma_setup_fails(tmp_path, pragma):
    store = object.__new__(LearningStore)
    store.database_path = str(tmp_path / 'setup.db')
    connection = MagicMock(spec=sqlite3.Connection)
    error = database_error(BUSY_CODES[0])

    def execute(statement):
        if statement == pragma:
            raise error

    connection.execute.side_effect = execute
    with patch('learning.store.sqlite3.connect', return_value=connection), \
            pytest.raises(sqlite3.OperationalError) as caught, store._connect():
        pytest.fail('An unconfigured connection must not be yielded')
    assert caught.value is error
    connection.close.assert_called_once_with()
    connection.__enter__.assert_not_called()
