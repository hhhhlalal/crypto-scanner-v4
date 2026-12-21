"""WAVE receipt continuity is independent of virtual positions and PnL."""

import queue
import sqlite3
from contextlib import closing

import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab.journal import Observations


SCOPE = "binance:strategy:policy:15m"
EMPTY = {"scope": SCOPE, "rows": [], "losses": {}}


def read(path, start=10, end=100):
    return Observations(path, "strategy", "policy", "binance", start, end)


def add(path, seq, stamp, previous=None, run="r"):
    trace = dict(run=run, seq=seq, scope=SCOPE, previous_ms=previous)
    observer.write(path, "wave", f"scan-{stamp}", stamp, EMPTY, trace=trace)


def seal(path, seq, stamp, run="r"):
    observer.write(path, "wave_end", run, stamp, dict(scope=SCOPE, run=run, seq=seq))


def test_same_file_retries_and_durable_conflict(tmp_path):
    path = tmp_path / "observer.db"
    observer.write(path, "wave", "same", 20, EMPTY)
    observer.write(path, "wave", "same", 20, dict(reversed(list(EMPTY.items()))))
    assert read(path).count == 1
    assert read(path).continuity["issues"] == {"untraced_batches": 1}
    with pytest.raises(ValueError, match="Conflicting"):
        observer.write(path, "wave", "same", 20, dict(EMPTY, losses={"write": 1}))
    assert list(observer.read(path, "wave")) == [EMPTY]
    with pytest.raises(ValueError, match="Conflicting"):
        read(path)
    assert read(path, start=21).continuity["issues"] == {}


def test_timestamp_collision_blocks_both_windows_and_archives(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    observer.write(a, "wave", "id", 20, EMPTY)
    observer.write(b, "wave", "id", 50, EMPTY)
    with pytest.raises(ValueError, match="Conflicting"):
        read([a, b])
    with pytest.raises(ValueError, match="Conflicting"):
        observer.write(a, "wave", "id", 50, EMPTY)
    for start, end in ((10, 25), (40, 60)):
        with pytest.raises(ValueError, match="Conflicting"):
            read(a, start, end)


def test_empty_scans_cross_archive_and_crash_tail(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    add(a, 1, 20)
    assert read(a).continuity["issues"] == {"unsealed_run": 1}
    add(b, 2, 30, 20)
    seal(b, 2, 30)
    assert read(b).continuity["issues"] == {"missing_prefix": 1}
    for paths in ([a, b], [b, a, a]):
        journal = read(paths)
        assert journal.count == 2 and not journal.registered
        assert journal.continuity == {"runs": 1, "issues": {}}
    # The next receipt proves the preceding boundary without including
    # the first scan on the right in the population.
    assert read([a, b], end=30).continuity["issues"] == {}
    assert read([a, b], end=30).count == 1


def test_middle_gap_and_restart_are_scoped(tmp_path):
    path = tmp_path / "journal.db"
    add(path, 1, 10)
    add(path, 3, 30, 20)
    seal(path, 3, 30)
    assert read(path).continuity["issues"] == {"sequence_gap": 1}
    add(path, 1, 40, run="fresh")
    seal(path, 1, 40, run="fresh")
    assert read(path, start=40).continuity == {"runs": 1, "issues": {}}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM observations WHERE kind='wave' AND stamp=40")
    assert read(path, start=40).continuity["issues"] == {"missing_batch": 1}


@pytest.mark.parametrize("failure", ["queue", "write"])
def test_final_lost_attempt_is_still_counted(tmp_path, monkeypatch, failure):
    path = tmp_path / "observer.db"
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    monkeypatch.setattr(observer, "_wave_runs", {})
    observer.emit("wave", "first", 20, EMPTY)
    observer.flush()
    with monkeypatch.context() as m:
        def fail(*args, **kwargs):
            if failure == "queue":
                raise queue.Full
            raise sqlite3.OperationalError("disk full")

        if failure == "queue":
            m.setattr(observer._pending, "put_nowait", fail)
        else:
            m.setattr(observer, "write", fail)
        observer.emit("wave", "lost", 30, EMPTY)
        observer.flush()
    observer.finish_runs()
    journal = read(path)
    assert journal.count == 1
    assert journal.continuity["issues"] == {"incomplete_tail": 1}
