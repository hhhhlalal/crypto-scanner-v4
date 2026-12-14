"""Giai đoạn B: bộ lệnh deploy/phase-b chạy được ngoại tuyến, không ghép lô, không bỏ qua quarantine."""
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from learning.research_cohort import freeze_cohort
from tests import test_a1_capital_efficiency as eff
from tests import test_p9_portfolio_replay as p

KIT = Path(__file__).resolve().parents[1] / "deploy" / "phase-b"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"phase_b_{name}", KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cohort(folder):
    events = eff._events()
    freeze_cohort(events, p.contract(events), folder)
    return folder


def test_four_levels_replay_one_frozen_batch_with_separate_ledgers(tmp_path):
    levels = _load("capital_levels")
    report = levels.replay_batch(_cohort(tmp_path / "cohort"), tmp_path / "out")
    assert [row["capital_usdt"] for row in report["levels"]] == [2.0, 10.0, 50.0, 100.0]
    assert report["reconciled"] and report["only_changed"] == "portfolio.initial_balance_usdt"
    ledgers = sorted(tmp_path.glob("out/capital_*/base/*/ledger.db"))
    assert len(ledgers) == 8  # bốn mức vốn x hai nhánh, mỗi sổ riêng


def test_quarantined_batch_is_never_replayed(tmp_path, monkeypatch):
    levels = _load("capital_levels")
    run = tmp_path / "run"
    _cohort(run / "batch-001" / "cohort")
    (run / "batch-002" / "cohort").mkdir(parents=True)
    status = {"batch-001": "replay_input_only", "batch-002": "quarantine"}
    monkeypatch.setattr(levels, "_quality", lambda folder: {"status": status[folder.name],
                                                            "blocking_reasons": ["no_book_quotes"]})
    assert levels.main(["--run", str(run), "--output", str(tmp_path / "levels")]) == 0
    summary = json.loads((tmp_path / "levels" / "summary.json").read_text())
    assert [row["replayed"] for row in summary["batches"]] == [True, False]
    assert summary["batches"][1]["blocking_reasons"] == ["no_book_quotes"]
    assert summary["all_reconciled"] is True


def test_capture_batches_keep_their_gaps_and_refuse_an_existing_run(tmp_path, monkeypatch):
    hour = _load("capture_hour")
    clock = iter([(1_000, 61_000), (65_000, 125_000)])

    class Done:
        def __init__(self, stdout="", code=0):
            self.stdout, self.stderr, self.returncode = stdout, "", code

    def fake(command, log):
        if command[2] == "portfolio_research":
            folder = Path(command[-1])
            folder.mkdir(parents=True)
            start, end = next(clock)
            (folder / "receipt.json").write_text(json.dumps(
                {"received_start_ms": start, "received_end_ms": end, "quotes": 7, "opportunities": 0}))
            return Done()
        status = "replay_input_only" if command[-1].endswith("001") else "quarantine"
        return Done(json.dumps({"status": status, "blocking_reasons": [] if status != "quarantine" else ["recorded_gap"]}),
                    0 if status != "quarantine" else 1)

    monkeypatch.setattr(hour, "_run", fake)
    run = tmp_path / "hour"
    assert hour.main(["--run", str(run), "--batches", "2", "--batch-seconds", "60"]) == 1
    summary = json.loads((run / "summary.json").read_text())
    assert summary["gaps"] == [{"after": "batch-001", "before": "batch-002", "gap_ms": 4_000}]
    assert summary["replay_input_only"] == ["batch-001"] and summary["quarantined"] == 1
    assert summary["quotes"] == 14
    try:
        hour.main(["--run", str(run)])
    except SystemExit as stop:
        assert stop.code == 2
    else:
        raise AssertionError("an existing run folder must be refused")


@pytest.mark.parametrize("backup_fails", [False, True])
def test_probe_closes_databases_before_removing_temporary_files(monkeypatch, backup_fails):
    env = _load("check_env")
    connect = sqlite3.connect
    opened = []
    closed_before_cleanup = []

    class ProbeConnection(sqlite3.Connection):
        def backup(self, target, **kwargs):
            if backup_fails:
                raise sqlite3.OperationalError("probe backup failed")
            return super().backup(target, **kwargs)

    def track(path):
        connection = connect(path, factory=ProbeConnection)
        opened.append(connection)
        return connection

    class ProbeDirectory(env.tempfile.TemporaryDirectory):
        def __exit__(self, *args):
            # Linux allows deleting open files. Check the handles before cleanup
            # so this catches the Windows WinError 32 regression on either OS.
            for connection in opened:
                try:
                    connection.execute("SELECT 1")
                except sqlite3.ProgrammingError:
                    closed_before_cleanup.append(True)
                else:
                    closed_before_cleanup.append(False)
                    connection.close()
            return super().__exit__(*args)

    monkeypatch.setattr(env.tempfile, "TemporaryDirectory", ProbeDirectory)
    monkeypatch.setattr(env.sqlite3, "connect", track)
    if backup_fails:
        with pytest.raises(sqlite3.OperationalError, match="probe backup failed"):
            env.sqlite_check()
    else:
        assert env.sqlite_check() == {"ok": True, "rows": 1000, "integrity": "ok"}
    assert len(closed_before_cleanup) >= 2 and all(closed_before_cleanup)


def test_environment_check_fails_closed_without_the_exchange(monkeypatch, capsys):
    env = _load("check_env")
    monkeypatch.setattr(env, "rest_check", lambda: {"time_status": 451, "time_error": "HTTP 451"})
    monkeypatch.setattr(env, "dns_check", lambda: {})

    async def no_socket(seconds):
        return {"ok": False, "error": "WSServerHandshakeError", "quotes": {}}

    monkeypatch.setattr(env, "_ws", no_socket)
    monkeypatch.setattr(env, "running_scanners", lambda: [])
    assert env.main(["--ws-seconds", "0"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["failures"] == ["rest_time:451", "usdm_perpetual_not_confirmed", "websocket_no_quotes"]
    assert report["sqlite"]["ok"] is True

def test_environment_websocket_matches_capture_and_observes_after_subscribe(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import aiohttp
    from scalp_execution import ScalpExecutionService

    for both, disconnect in ((True, False), (False, False), (True, True)):
        env = _load("check_env")
        clock = [0.0]
        requests = []
        valid = {"e": "bookTicker", "E": 1700000000000, "b": "10", "a": "11", "B": "2", "A": "3"}
        frames = [
            {"result": None, "id": 1},
            {"stream": "btcusdt@bookTicker", "data": dict(valid, s="BTCUSDT")},
            dict(valid, s="ETHUSDT", A="0"),
        ] + ([dict(valid, s="ETHUSDT")] if both else [])

        class Socket:
            async def send_json(self, payload):
                requests.append(payload)
                clock[0] += 4

            async def receive(self, timeout):
                assert 0 < timeout <= 10
                if not frames:
                    if disconnect:
                        return SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)
                    raise asyncio.TimeoutError()
                return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(frames.pop(0)))

            async def close(self):
                requests.append("closed")

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def ws_connect(self, url, heartbeat):
                assert url == ScalpExecutionService.stream_url
                clock[0] += 13
                return Socket()

        monkeypatch.setattr(env, "monotonic", lambda: clock[0])
        monkeypatch.setattr(aiohttp, "ClientSession", lambda **kwargs: Session())
        result = asyncio.run(env._ws(10))
        assert requests == [{"method": "SUBSCRIBE", "params": ["btcusdt@bookTicker", "ethusdt@bookTicker"],
                              "id": 1}, "closed"]
        assert result["stage"] == "observe"
        assert result["quotes"] == {"BTCUSDT": 1, "ETHUSDT": int(both)}
        assert result["ok"] is (both and not disconnect)


def test_environment_websocket_reports_connect_failure(monkeypatch):
    import asyncio

    import aiohttp

    env = _load("check_env")

    class FailedSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def ws_connect(self, url, heartbeat):
            raise OSError("DNS probe failure")

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kwargs: FailedSession())
    report = asyncio.run(env._ws(10))
    assert report["stage"] == "connect"
    assert report["ok"] is False and "DNS probe failure" in report["error"]
    assert report["quotes"] == {"BTCUSDT": 0, "ETHUSDT": 0}
