"""Use temporary SQLite files. No network, VPS settings or production data."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from learning.paper_lab import registry, trial
from learning.paper_lab.__main__ import arguments, run
from learning.paper_lab.health import missing_intervals, reconciliation
from learning.wave.health import BUCKET


@pytest.fixture
def period(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_REVIEW_REGISTRY", str(tmp_path / "review.db"))
    terms = {"start_ms": 100, "end_ms": 200}
    lock = {"terms": terms, "sha256": trial.digest(terms)}
    registry.reserve(lock)
    return lock["sha256"]


def test_concurrent_claim_and_fenced_recovery(period, monkeypatch, tmp_path):
    t = 500
    monkeypatch.setattr(registry, "now_ms", lambda: t)
    barrier = Barrier(2)

    def race():
        barrier.wait(timeout=10)
        try:
            return registry.claim(period, "same")
        except ValueError as exc:
            assert "in progress" in str(exc)
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: race(), range(2))) == [0, 1]
    t += registry.LEASE_MS
    with pytest.raises(ValueError, match="Different"):
        registry.claim(period, "other")
    with pytest.raises(ValueError, match="lease lost"):
        registry.finish(period, 1, {})
    attempt = registry.claim(period, "same")
    assert attempt == 2
    with pytest.raises(ValueError, match="lease lost"):
        registry.finish(period, 1, {"stale": True})
    with pytest.raises(ValueError, match="No completed"):
        registry.result(period)
    registry.finish(period, attempt, {"ok": True})
    with pytest.raises(ValueError, match="recorded"):
        registry.claim(period, "same")
    # A failed export after the SQLite commit must never re-run the replay.
    out = tmp_path / "receipt.json"
    args = arguments().parse_args(["export-result", "--digest", period, "--output", str(out)])
    run(args, t)
    assert json.loads(out.read_text()) == {"ok": True}
    with pytest.raises(FileExistsError):
        run(args, t)
    assert not registry.protected()
    with pytest.raises(ValueError, match="Overlapping"):
        registry.reserve({"sha256": "other", "terms": {"start_ms": 199, "end_ms": 250}})


def test_sealed_window_blocks_before_database_open_and_restores_lock(period, tmp_path):
    assert not registry.protected(0, 100)
    assert not registry.protected(200, 300)
    assert registry.protected(100, 200)
    for action in ("report", "ml"):
        args = arguments().parse_args([action, "--db", "absent", "--journal", "absent",
                                      "--start-ms", "50", "--end-ms", "101"])
        with pytest.raises(ValueError, match="Protected"):
            run(args, 9999)
    out = tmp_path / "lock.json"
    run(arguments().parse_args(["restore-lock", "--digest", period, "--output", str(out)]), 9999)
    assert json.loads(out.read_text())["terms"] == registry.registered(period)
    assert "result" not in registry.periods()[0]
    registry.path().write_bytes(b"broken")
    assert registry.protected()


def test_both_dashboard_namespaces_hide_outputs(period):
    from aiohttp.test_utils import TestClient, TestServer

    from app_dashboard.web import create_web_app

    class Service:
        def health(self):
            return {"status": "ok"}

    async def check():
        async with TestClient(TestServer(create_web_app(Service()))) as client:
            for prefix in ("/api/v1", "/api/ml"):
                assert (await client.get(prefix + "/health")).status == 200
                for endpoint in ("dashboard", "live-board", "account/history"):
                    response = await client.get(prefix + "/" + endpoint)
                    assert response.status == 423 and "pnl" not in await response.text()
    asyncio.run(check())


def test_interval_without_decisions_and_carried_funding(tmp_path):
    from types import SimpleNamespace

    from learning.store import LearningStore
    from tests.test_paper_lab import NOW, database
    with closing(LearningStore(str(database(tmp_path)))) as store, store._connect() as db:
        bucket = NOW
        db.execute("INSERT OR IGNORE INTO wave_scan_intervals VALUES (?,?,?,?)", ("e", "s", "p", bucket))
        obs = SimpleNamespace(scan_buckets=set())
        args = (db, obs, "e", "s", "p", bucket, bucket + BUCKET)
        assert missing_intervals(*args) == 1
        obs.scan_buckets.add(bucket)
        assert missing_intervals(*args) == 0
        account = db.execute("SELECT account_id FROM paper_accounts").fetchone()[0]
        db.execute("""INSERT INTO paper_account_ledger
            (entry_id,account_id,paper_trade_id,kind,leg,source,occurred_at_ms,known_at_ms,version)
            VALUES ('test',?,'earlier','FUNDING','estimate','fixture',1,2,'test')""", (account,))
        check = reconciliation(db, 3, 4)
        assert check["pending_funding"] == {"carry": 1}
        assert "balance" not in json.dumps(check)
        db.execute("UPDATE paper_accounts SET realized_balance_usdt=realized_balance_usdt+10")
        assert not reconciliation(db, 3, 4)["ledger_ok"]


def test_exit_before_commit_leaves_exactly_one_recoverable_attempt(period, monkeypatch):
    import subprocess
    import sys
    script = """
import os, sys
from learning.paper_lab import registry
registry.claim(sys.argv[1], "snapshot")
os._exit(17)
"""
    child = subprocess.run([sys.executable, "-c", script, period], check=False, timeout=60)
    assert child.returncode == 17
    with pytest.raises(ValueError, match="in progress"):
        registry.claim(period, "snapshot")
    expires = registry.periods()[0]["lease_until"]
    monkeypatch.setattr(registry, "now_ms", lambda: expires)
    assert registry.claim(period, "snapshot") == 2
