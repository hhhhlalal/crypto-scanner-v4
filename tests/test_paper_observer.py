"""Capacity, concurrent readers and recovery of dedicated PAPER journals."""

import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab import aa, archive
from tests.test_alpha44a import cycle
from tests.test_paper_continuity import EMPTY, read


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_OBSERVATION_MAX_MIB", raising=False)
    monkeypatch.setattr(observer, "_wave_runs", {})
    monkeypatch.setattr(observer, "_cycle_runs", {})
    monkeypatch.setattr(observer, "losses", Counter())
    # Free the large fixture immediately, including on failure.
    with TemporaryDirectory(dir=tmp_path) as tmp:
        path = Path(tmp) / "on.db"
        monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
        yield path


def test_one_day_at_36_wave_batches_per_hour(recorder, monkeypatch):
    off = recorder.with_name("off.db")
    first = 10 * aa.DAY + aa.identity()["candle_close_grace_ms"]
    batch = dict(EMPTY, pad="x" * int(1.34 * 2**20))
    stamps = []
    for n in range(24 * 36 + 1):
        bucket, j = divmod(n, 9)
        stamp = first + bucket * aa.BUCKET + (350000 + j * 50000 if j else 0)
        stamps.append((stamp, j == 0))
    with monkeypatch.context() as m:
        m.delenv("PAPER_OBSERVATION_PATH")
        m.setenv("PAPER_METRICS_PATH", str(off))
        for stamp, heavy in stamps:
            observer.emit("cycle", str(stamp), stamp, cycle(stamp, heavy))
            observer.flush()
        observer.finish_runs()
    for stamp, heavy in stamps:
        observer.emit("wave", str(stamp), stamp, batch)
        observer.emit("cycle", str(stamp), stamp, cycle(stamp, heavy, recording=True))
        observer.flush()
    observer.finish_runs()
    assert not observer.losses
    baseline = aa.read_cycles(off, False, stamp)
    observed = aa.read_cycles(recorder, True, stamp)
    assert observed["cycles"] == 865
    assert observed["cycle_end"]["attempted"] == baseline["cycle_end"]["attempted"] == 865
    assert observed["last_ms"] - observed["first_ms"] == aa.DAY
    journal = read(recorder, first, stamp + 1)
    assert journal.count == 865
    assert journal.continuity == {"runs": 1, "issues": {}}
    assert aa.assess(baseline, observed, [], [])["status"] == "ready"


def test_configured_limit_reports_loss_and_seals_attempt(recorder, monkeypatch):
    monkeypatch.setenv("PAPER_OBSERVATION_MAX_MIB", "1")
    observer.emit("wave", "first", 20, EMPTY)
    observer.emit("wave", "large", 30, dict(EMPTY, pad="x" * 2**20))
    observer.finish_runs()
    assert observer.losses == {"write": 1}
    assert read(recorder).continuity["issues"] == {"incomplete_tail": 1}
    assert list(observer.read(recorder, "wave")) == [EMPTY]


def test_pinned_wal_cannot_grow_indefinitely(recorder, monkeypatch):
    monkeypatch.setenv("PAPER_OBSERVATION_MAX_MIB", "1")
    observer.write(recorder, "cycle", "0", 1, {})
    with closing(sqlite3.connect(recorder.as_uri() + "?mode=ro", uri=True)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM observations").fetchall()
        # Reuse the same database pages, but the reader keeps old WAL frames.
        with pytest.raises(sqlite3.OperationalError, match="WAL full"):
            for n in range(2, 10):
                observer.write(
                    recorder, "cycle", str(n), n, {"pad": "x" * 300000}, retain_ms=0
                )


@pytest.mark.parametrize("limit", ["0", "-1", "65537", "1.5", "abc"])
def test_invalid_limit_cannot_disable_cap(recorder, monkeypatch, limit):
    monkeypatch.setenv("PAPER_OBSERVATION_MAX_MIB", limit)
    with pytest.raises(ValueError):
        observer.write(recorder, "cycle", "bad", 10, {})
    assert not recorder.exists()


def test_archive_while_writing_and_restore_sealed_snapshot(
    recorder, tmp_path, monkeypatch
):
    paper = tmp_path / "paper.db"
    with closing(sqlite3.connect(paper)) as db:
        for table in archive.FILES["paper.db"]:
            db.execute(f"CREATE TABLE {table}(x)")
    observer.emit("wave", "first", 20, EMPTY)
    observer.flush()

    # The real worker commits while archive() holds a snapshot, without sleeps.
    original = archive._reader

    def overlap(stack, path, name):
        conn = original(stack, path, name)
        if path == recorder:
            observer.emit("wave", "second", 30, EMPTY)
            observer.flush()
        return conn

    with monkeypatch.context() as m:
        m.setattr(archive, "_reader", overlap)
        archive.archive(paper, recorder, tmp_path / "mid", 25)
    assert not observer.losses
    assert read(tmp_path / "mid/journal.db").continuity["issues"] == {"unsealed_run": 1}
    with closing(sqlite3.connect(recorder.as_uri() + "?mode=ro", uri=True)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM observations").fetchone() == (4,)
        observer.emit("wave", "third", 40, EMPTY)
        observer.finish_runs()
        assert not observer.losses
        assert reader.execute("SELECT COUNT(*) FROM observations").fetchone() == (4,)
        archive.archive(paper, recorder, tmp_path / "final", 50)

    restored = tmp_path / "restored"
    archive.verify_archive(tmp_path / "final", restore_to=restored)
    for folder in (tmp_path / "final", restored):
        path = folder / "journal.db"
        journal = read(path)
        assert journal.count == 3
        assert journal.continuity == {"runs": 1, "issues": {}}
        assert [r["seq"] for r in observer.read(path, "wave_end")] == [3]
        assert not list(folder.glob("journal.db-*"))
