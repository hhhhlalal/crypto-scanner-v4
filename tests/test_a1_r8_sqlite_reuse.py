"""R8 (sqlite-reuse-v1): dùng lại kết nối SQLite không đổi giao dịch hay kết quả tài chính."""

import importlib.util
from pathlib import Path
import sqlite3
import threading

import pytest

from learning.research import economic_portfolio
from learning.store import LearningStore

ROOT = Path(__file__).resolve().parents[1]


def _store(tmp_path, reuse=True):
    return LearningStore(str(tmp_path / "reuse.db"), reuse_connections=reuse)


def test_default_store_still_closes_every_connection(tmp_path):
    store = _store(tmp_path, reuse=False)
    with store._connect() as first:
        pass
    with pytest.raises(sqlite3.ProgrammingError):
        first.execute("SELECT 1")


def test_reuse_keeps_one_configured_connection_per_thread(tmp_path):
    store = _store(tmp_path)
    with store._connect() as first:
        assert first.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with store._connect() as again:
        assert again is first and again.row_factory is sqlite3.Row
        with store._connect() as nested:          # lồng nhau: kết nối khác, transaction khác
            assert nested is not again
    store.close()


def test_each_use_is_still_its_own_transaction(tmp_path):
    store = _store(tmp_path)
    with store._connect() as conn:
        conn.execute("CREATE TABLE t(x)")
    with pytest.raises(RuntimeError), store._connect() as conn:
        conn.execute("INSERT INTO t VALUES (1)")
        raise RuntimeError("rollback")
    with store._connect() as conn:
        conn.execute("INSERT INTO t VALUES (2)")
    # Một kết nối mới, không qua bể, thấy đúng dữ liệu đã commit.
    plain = sqlite3.connect(store.database_path)
    assert plain.execute("SELECT x FROM t").fetchall() == [(2,)]
    plain.close()
    store.close()


def test_failed_transaction_drops_its_connection(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(RuntimeError), store._connect() as broken:
        raise RuntimeError("drop")
    with store._connect() as fresh:
        assert fresh is not broken
    with pytest.raises(sqlite3.ProgrammingError):
        broken.execute("SELECT 1")
    store.close()


def test_threads_do_not_share_connections_and_close_releases_all(tmp_path):
    store = _store(tmp_path)
    seen = {}

    def work(name):
        with store._connect() as conn:
            seen[name] = conn

    threads = [threading.Thread(target=work, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen["a"] is not seen["b"]
    store.close()
    for conn in seen.values():
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
    with store._connect() as conn:                 # vẫn dùng được sau khi đóng
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    store.close()


def test_funded_replay_is_identical_with_and_without_reuse(tmp_path, monkeypatch):
    from tests import test_p9_portfolio_replay as p
    initial = p.setup()
    initial["plan"].update(take_profit=101, take_profit_2=103)
    events = [initial, p.setup("ETH/USDT", 1), p.quote(100, 2), p.quote(100, 3, "ETH/USDT"),
              p.quote(101.5, 4), p.quote(98, 5, "ETH/USDT"), p.quote(103, 6)]
    reused = p.replay(tmp_path, events, name="reused")

    class Plain(LearningStore):
        def __init__(self, path, **_):
            super().__init__(path)

    monkeypatch.setattr(economic_portfolio, "LearningStore", Plain)
    plain = p.replay(tmp_path, events, name="plain")
    assert reused == plain


def test_replay_branch_closes_its_store_when_the_branch_fails(tmp_path, monkeypatch):
    stores = []

    class Tracked(LearningStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            super().close()

    def boom(store, *args, **kwargs):
        with store._connect() as conn:
            conn.execute("SELECT 1")
        raise RuntimeError("branch failed")

    monkeypatch.setattr(economic_portfolio, "LearningStore", Tracked)
    monkeypatch.setattr(economic_portfolio, "_run_branch", boom)
    with pytest.raises(RuntimeError):
        economic_portfolio._run([], tmp_path, {}, "baseline", None, {}, 0, 0, 1.0)
    assert len(stores) == 1 and stores[0].closed
    (tmp_path / "ledger.db").unlink()  # nothing left open on the file


def _benchmark():
    spec = importlib.util.spec_from_file_location("r8_bench", ROOT / "benchmarks" / "r8_paper_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_benchmark_money_positions_and_decisions_match_with_reuse_and_after_restart(tmp_path):
    bench = _benchmark()
    from types import SimpleNamespace
    states = []
    for reuse in (False, True):
        args = SimpleNamespace(symbols=5, setup_every=10, seed=3, reuse_connections=reuse)
        directory = tmp_path / str(reuse)
        directory.mkdir()
        result, store = bench.run_once(args, 400, directory, True)
        store.close() if reuse else None
        states.append(result["state"])
        assert result["sqlite"]["statements"] > 0
        if reuse:
            assert result["sqlite"]["connections_per_event"] < 0.1
    assert states[0] == states[1]
    assert sum(states[0]["decisions"].values()) > 0
