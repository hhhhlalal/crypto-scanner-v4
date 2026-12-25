"""Cycle evidence for both OFF and ON. Uses the production queue and SQLite worker."""

import os
import queue
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from types import SimpleNamespace

import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab import aa, archive
from tests.test_alpha44a import metrics


@pytest.fixture(params=[False, True], ids=["off", "on"])
def arm(tmp_path, monkeypatch, request):
    observer.flush()
    path = tmp_path / "cycles.db"
    monkeypatch.setattr(observer, "losses", Counter())
    monkeypatch.setattr(observer, "_cycle_runs", {})
    monkeypatch.setattr(observer, "_wave_runs", {})
    monkeypatch.delenv("PAPER_OBSERVATION_PATH", raising=False)
    monkeypatch.setenv(
        "PAPER_OBSERVATION_PATH" if request.param else "PAPER_METRICS_PATH", str(path)
    )
    yield path, request.param
    observer.finish_runs()


def submit(stamp):
    scanner = SimpleNamespace(
        collector=None, last_scalp_funnel={}, _paper_ta={"total": 1, "reused": 0}
    )
    result = SimpleNamespace(
        as_of_ms=stamp, phase_ms={}, duration_seconds=1, scores=[1], learning_summary={}
    )
    observer.cycle(result, scanner, 0)


@pytest.mark.parametrize("fault", ["queue", "write"])
@pytest.mark.parametrize("index", [1, 2, 3])
def test_attempt_count_survives_losses(arm, monkeypatch, fault, index):
    path, recording = arm

    def fail(*args, **kw):
        if fault == "queue":
            raise queue.Full
        raise sqlite3.OperationalError("disk full")

    for n in range(1, 4):
        with monkeypatch.context() as m:
            if n == index:
                if fault == "queue":
                    m.setattr(observer._pending, "put_nowait", fail)
                else:
                    m.setattr(observer, "write", fail)
            submit(n)
            observer.flush()
    observer.finish_runs()
    report = aa.read_cycles(path, recording, 3)
    assert report["cycles"] == 2
    assert {"incomplete_cycles", "observer_loss"} <= set(report["issues"])
    assert report["cycle_sequence"] == [n for n in range(1, 4) if n != index]
    (seal,) = observer.read(path, "cycle_end")
    assert seal["attempted"] == 3 and seal["losses"] == {fault: 1}


def test_failed_last_preparation_and_duplicate_stamp(arm):
    path, recording = arm
    submit(1)
    submit(1)
    observer.cycle(None, None, 0)
    observer.finish_runs()
    report = aa.read_cycles(path, recording, 2)
    assert (
        "observer_loss" in report["issues"] and "incomplete_cycles" in report["issues"]
    )
    assert report["cycles"] == 1


def test_missing_corrupt_and_duplicate_seals(arm):
    path, recording = arm
    submit(1)
    submit(2)
    observer.flush()
    assert "missing_cycle_end" in aa.read_cycles(path, recording, 2)["issues"]
    observer.finish_runs()
    observer.finish_runs()
    assert aa.read_cycles(path, recording, 2)["issues"] == []
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE observations SET stamp=1 WHERE kind='cycle_end'")
    assert "invalid_cycle_end" in aa.read_cycles(path, recording, 2)["issues"]
    observer.write(path, "cycle_end", "extra", 2, {})
    assert "multiple_cycle_ends" in aa.read_cycles(path, recording, 2)["issues"]


def test_hard_exit_after_flush_cannot_approve(arm):
    path, recording = arm
    # No normal Python shutdown. All rows are present, but a seal must be absent.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os; from tests.test_alpha44e_cycles import submit, observer; "
                "submit(1); submit(2); observer.flush(); os._exit(0)"
            ),
        ],
        env=dict(os.environ, SCANNER_SKIP_DOTENV="1"),
        check=True,
        timeout=90,
    )
    assert "missing_cycle_end" in aa.read_cycles(path, recording, 2)["issues"]


def test_restored_cycle_end_and_sequence(arm, tmp_path):
    path, recording = arm
    submit(1)
    submit(2)
    observer.finish_runs()
    paper = tmp_path / "paper.db"
    with closing(sqlite3.connect(paper)) as db:
        for table in archive.FILES["paper.db"]:
            db.execute(f"CREATE TABLE {table}(x)")
    saved, restored = tmp_path / "saved", tmp_path / "restored"
    archive.archive(paper, path, saved, 3)
    archive.verify_archive(saved, restore_to=restored)
    for root in (saved, restored):
        result = aa.read_cycles(root / "journal.db", recording, 3)
        assert result["issues"] == [] and result["cycle_sequence"] == [1, 2]
        assert result["cycle_end"]["attempted"] == 2
        assert not list(root.glob("journal.db-*"))


def test_archived_v2_read_only_opt_in(monkeypatch):
    monkeypatch.setattr(aa.trial, "configuration", dict)
    off, on = metrics(100), metrics(100, recording=True)
    for side in (off, on):
        del side["cycle_end"], side["cycle_sequence"], side["different_settings"]
        del side["capture_configuration"]
    report = dict(
        aa.assess(off, on, [], []),
        version="paper-aa-v2",
        identity=aa.legacy_identity(),
        source={},
        created_ms=aa.DAY + 2,
        baseline=off,
        observed=on,
        journal_sha256="0" * 64,
    )
    receipt = {"report": report, "sha256": aa.trial.digest(report)}
    assert aa.verify(receipt, aa.DAY + 3, archived_v2=True) == receipt["sha256"]
    with pytest.raises(ValueError, match="version"):
        aa.verify(receipt, aa.DAY + 3)
    report["version"] = aa.VERSION
    receipt["sha256"] = aa.trial.digest(report)
    with pytest.raises(ValueError):
        aa.verify(receipt, aa.DAY + 3)
