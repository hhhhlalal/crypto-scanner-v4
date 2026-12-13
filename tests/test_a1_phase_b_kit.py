"""Giai đoạn B: bộ lệnh deploy/phase-b chạy được ngoại tuyến, không ghép lô, không bỏ qua quarantine."""
import importlib.util
import json
from pathlib import Path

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
