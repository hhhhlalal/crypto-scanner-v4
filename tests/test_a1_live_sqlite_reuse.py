"""R8 sqlite-reuse-v2: the live service keeps SQLite connections between transactions.

The service calls the store from many threads (``asyncio.to_thread``, the matching
executor, training). These tests pin what makes that safe: no thread shares a
connection, ``close`` from another thread never closes a connection mid-transaction,
connections of finished threads are released, concurrent writes are not lost, and the
switch turns it off.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from learning.store import LearningStore


def _store(tmp_path, reuse=True):
    return LearningStore(str(tmp_path / "learning.db"), reuse_connections=reuse)


def test_close_from_another_thread_waits_for_the_open_transaction(tmp_path):
    store = _store(tmp_path)
    inside, release = threading.Event(), threading.Event()
    seen = {}

    def worker():
        with store._connect() as conn:
            seen["conn"] = conn
            conn.execute("INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES ('a', '1', 1)")
            inside.set()
            release.wait(5)
            conn.execute("INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES ('b', '2', 2)")

    thread = threading.Thread(target=worker)
    thread.start()
    assert inside.wait(5)
    store.close()                                  # the service stopping
    release.set()
    thread.join(5)
    with pytest.raises(sqlite3.ProgrammingError):  # closed once its transaction ended
        seen["conn"].execute("SELECT 1")
    with store._connect() as conn:
        keys = [row[0] for row in conn.execute("SELECT key FROM learning_metadata WHERE key IN ('a','b')")]
    assert sorted(keys) == ["a", "b"]
    store.close()
    assert store.open_connection_count() == 0


def test_connections_of_finished_threads_are_released(tmp_path):
    store = _store(tmp_path)

    def touch():
        with store._connect() as conn:
            conn.execute("SELECT 1")

    for _ in range(20):                            # short-lived threads, one after another
        thread = threading.Thread(target=touch)
        thread.start()
        thread.join()
    touch()
    assert store.open_connection_count() <= 2
    store.close()


def test_to_thread_pool_keeps_one_connection_per_worker(tmp_path):
    store = _store(tmp_path)

    def touch():
        with store._connect() as conn:
            return conn.execute("SELECT 1").fetchone()[0]

    async def run():
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=4) as pool:
            loop.set_default_executor(pool)
            results = await asyncio.gather(*(asyncio.to_thread(touch) for _ in range(400)))
            return results, store.open_connection_count()

    results, count = asyncio.run(run())
    assert results == [1] * 400
    assert 1 <= count <= 5               # 4 workers + the one initialize() left in this thread
    store.close()


@pytest.mark.parametrize("reuse", [False, True])
def test_concurrent_writers_lose_nothing(tmp_path, reuse):
    store = _store(tmp_path, reuse)

    def write(worker):
        for i in range(60):
            with store._connect() as conn:
                conn.execute("INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES (?, ?, ?)",
                             (f"w{worker}-{i}", str(i), i))
                if i % 7 == 0:
                    conn.execute("SELECT COUNT(*) FROM learning_metadata").fetchone()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(6)))
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_metadata WHERE key LIKE 'w%'").fetchone()[0] == 360
    store.close()


def test_failed_transaction_in_a_thread_is_rolled_back_and_dropped(tmp_path):
    store = _store(tmp_path)
    seen = {}

    def fail():
        with pytest.raises(RuntimeError):
            with store._connect() as conn:
                seen["conn"] = conn
                conn.execute("INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES ('x', '1', 1)")
                raise RuntimeError("boom")

    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_metadata WHERE key='x'").fetchone()[0] == 0
    with pytest.raises(sqlite3.ProgrammingError):
        seen["conn"].execute("SELECT 1")
    store.close()


@pytest.mark.parametrize("flag, expected", [(True, True), (False, False)])
def test_coordinator_follows_the_switch_and_closes(tmp_path, monkeypatch, flag, expected):
    from dataclasses import replace
    from config import LEARNING
    from learning import pipeline

    config = replace(LEARNING, database_path=str(tmp_path / "learning.db"),
                     sqlite_reuse_connections=flag)
    coordinator = pipeline.AdaptiveLearningCoordinator(None, config=config)
    assert coordinator.store._reuse is expected
    with coordinator.store._connect() as conn:
        conn.execute("SELECT 1")
    coordinator.close()
    assert coordinator.store.open_connection_count() == 0


def test_switch_defaults_on_and_reads_the_environment(monkeypatch):
    import importlib
    import config.base as base
    monkeypatch.delenv("LEARNING_SQLITE_REUSE_CONNECTIONS", raising=False)
    assert base.LearningConfig().sqlite_reuse_connections is True
    monkeypatch.setenv("LEARNING_SQLITE_REUSE_CONNECTIONS", "false")
    importlib.reload(base)
    try:
        assert base.LearningConfig().sqlite_reuse_connections is False
    finally:
        monkeypatch.delenv("LEARNING_SQLITE_REUSE_CONNECTIONS", raising=False)
        importlib.reload(base)


def test_scanner_close_closes_the_learning_store():
    import scanner_core
    closed = []

    async def nothing():
        return None

    fake = SimpleNamespace(
        collector=SimpleNamespace(close=nothing), sentiment=SimpleNamespace(close=nothing),
        market_data=SimpleNamespace(close=nothing),
        _executor=SimpleNamespace(shutdown=lambda wait: None),
        learning=SimpleNamespace(close=lambda: closed.append(True)))
    asyncio.run(scanner_core.ScannerCore.close(fake))
    assert closed == [True]
    fake.learning = None
    asyncio.run(scanner_core.ScannerCore.close(fake))   # learning disabled: nothing to close
