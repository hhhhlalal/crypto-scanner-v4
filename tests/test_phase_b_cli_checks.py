"""Check the documented entry points in a clean subprocess and with failed child processes."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from learning.capture.market_producers import observe_market
from ops.capture_quality import audit_capture
from ops.research_capture import capture_public_market
from tests.test_a1_phase_b_kit import _load
from tests.test_research_capture import CaptureHarness, SYMBOLS


@pytest.mark.parametrize("capture_code,quality_code,quality", [
    (1, 0, {"status": "replay_input_only", "blocking_reasons": []}),
    (0, 1, {"status": "replay_input_only", "blocking_reasons": []}),
    (0, 0, {"status": "replay_input_only", "blocking_reasons": ["inconsistent"]}),
    (0, 0, []),
])
def test_capture_does_not_trust_a_success_label(tmp_path, monkeypatch, capture_code, quality_code, quality):
    hour = _load("capture_hour")

    def run(cmd, log):
        if cmd[2] == "portfolio_research":
            path = Path(cmd[-1])
            path.mkdir()
            (path / "receipt.json").write_text(json.dumps(
                {"quotes": 3, "received_start_ms": 1000, "received_end_ms": 61000}))
            return subprocess.CompletedProcess(cmd, capture_code, "", "")
        return subprocess.CompletedProcess(cmd, quality_code, json.dumps(quality), "")

    monkeypatch.setattr(hour, "_run", run)
    path = tmp_path / "run"
    assert hour.main(["--run", str(path), "--batches", "1"]) == 1
    summary = json.loads((path / "summary.json").read_text(encoding="utf-8"))
    assert not summary["replay_input_only"]
    assert summary["batches"][0]["blocking_reasons"]


def test_replay_requires_successful_quality_process(tmp_path, monkeypatch):
    levels = _load("capital_levels")
    result = subprocess.CompletedProcess([], 1, '{"status":"replay_input_only","blocking_reasons":[]}', "")
    monkeypatch.setattr(levels.subprocess, "run", lambda *a, **kw: result)
    assert levels._quality(tmp_path)["status"] != "replay_input_only"


def test_empty_run_cannot_reconcile(tmp_path):
    levels = _load("capital_levels")
    out = tmp_path / "out"
    assert levels.main(["--run", str(tmp_path), "--output", str(out)]) == 1
    assert json.loads((out / "summary.json").read_text())["all_reconciled"] is False


def test_script_without_pythonpath_verifies_independent_batches(tmp_path):
    run = tmp_path / "lô thử"
    batch = run / "batch-001"
    with CaptureHarness().patches(), patch("learning.capture.market_router.observe_market", observe_market):
        asyncio.run(capture_public_market(batch, SYMBOLS, duration_seconds=1))
    quality = audit_capture(batch)
    assert quality["status"] == "replay_input_only"
    record = dict(batch=batch.name, capture_exit=0, quality_exit=0, status=quality["status"],
                  cohort_hash=quality["cohort_hash"], blocking_reasons=[])
    (run / "summary.json").write_text(json.dumps({"batches": [record]}), encoding="utf-8")
    output = tmp_path / "kết quả"
    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    command = [sys.executable, "deploy/phase-b/capital_levels.py", "--run", str(run),
               "--output", str(output), "--expected-batches", "1"]
    result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=env,
                            capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    assert result.returncode == 0, result.stderr
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert summary["all_reconciled"] and summary["all_batches_verified"]
    assert summary["continuous_session"] is False and summary["eligible_for_economic_evidence"] is False
    assert len(list(output.glob("batch-001/capital_*/base/*/ledger.db"))) == 8


@pytest.mark.parametrize("failure", ["missing", "extra", "quarantine", "capture_exit", "hash", "no_summary"])
def test_expected_batches_detects_partial_runs(tmp_path, monkeypatch, failure):
    levels = _load("capital_levels")
    run = tmp_path / "data"
    rows = []
    for name in ["batch-001", "batch-002"]:
        (run / name).mkdir(parents=True)
        rows.append(dict(batch=name, status="replay_input_only", capture_exit=0, quality_exit=0,
                         cohort_hash=name, blocking_reasons=[]))
    if failure == "missing":
        (run / "batch-002").rmdir()
    elif failure == "extra":
        (run / "batch-003").mkdir()
    elif failure == "capture_exit":
        rows[1]["capture_exit"] = 1
    elif failure == "hash":
        rows[1]["cohort_hash"] = "other"
    if failure != "no_summary":
        (run / "summary.json").write_text(json.dumps({"batches": rows}), encoding="utf-8")

    def quality(folder):
        if folder.name == "batch-002" and failure == "quarantine":
            return {"status": "quarantine", "blocking_reasons": ["recorded_gap"]}
        return {"status": "replay_input_only", "cohort_hash": folder.name, "blocking_reasons": []}

    monkeypatch.setattr(levels, "_quality", quality)
    monkeypatch.setattr(levels, "replay_batch", lambda *args: {"reconciled": True, "levels": [{"capital_usdt": 2}]})
    out = tmp_path / "out"
    assert levels.main(["--run", str(run), "--output", str(out), "--expected-batches", "2", "--levels", "2"]) == 1
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["all_batches_verified"] is False
    assert summary["blocking_reasons"]
