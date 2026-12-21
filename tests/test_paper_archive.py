"""Run the archive CLI on temporary databases, including committed WAL frames."""

import sqlite3
from contextlib import closing

import pytest

from learning.capture import paper_observer
from learning.paper_lab.__main__ import arguments, run
from learning.paper_lab.archive import archive, verify_archive
from tests.test_paper_lab import NOW, database


def pair(tmp_path):
    paper = database(tmp_path)
    journal = tmp_path / "observer.db"
    paper_observer.write(journal, "wave", "first", NOW, {"scope": "s", "rows": [], "losses": {}})
    return paper, journal


def test_backup_wal_and_restore_with_no_overwrite(tmp_path):
    paper, journal = pair(tmp_path)
    root, target = tmp_path / "archive", tmp_path / "restored"
    with closing(sqlite3.connect(journal)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO observations VALUES ('cycle','latest',?, '{}')", (NOW,))
        writer.commit()
        result = run(arguments().parse_args([
            "archive", "--db", str(paper), "--journal", str(journal), "--directory", str(root),
        ]), NOW)
        assert result["files"]["journal.db"]["rows"]["observations"] == 2
    with pytest.raises(FileExistsError):
        archive(paper, journal, root, NOW)
    restored = run(arguments().parse_args([
        "verify-archive", "--directory", str(root), "--restore-to", str(target),
    ]), NOW)
    assert restored["restored"] and restored["verified"]
    assert restored["files"] == result["files"]
    for name in ("paper.db", "journal.db"):
        assert (root / name).read_bytes() == (target / name).read_bytes()
    with pytest.raises(FileExistsError):
        verify_archive(root, restore_to=target)


def test_invalid_or_incomplete_pair_never_restored(tmp_path):
    paper, journal = pair(tmp_path)
    root = tmp_path / "archive"
    with pytest.raises(ValueError):
        archive(paper, paper, root, NOW)
    assert not root.exists()
    archive(paper, journal, root, NOW)
    (root / "journal.db").write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="integrity mismatch"):
        verify_archive(root, restore_to=tmp_path / "restore")
    assert not (tmp_path / "restore").exists()
    (root / "manifest.json").unlink()
    with pytest.raises(FileNotFoundError):
        verify_archive(root)
