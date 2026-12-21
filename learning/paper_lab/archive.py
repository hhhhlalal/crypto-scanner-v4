"""Offline backups for a quiescent PAPER pair. Never restore over a running store."""

import hashlib
import json
import os
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from learning.capture.paper_observer import APP


FILES = {
    "paper.db": ("paper_trades", "paper_signal_decisions", "bars"),
    "journal.db": ("observations",),
}
FORMAT = "paper-pair-v1"


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _reader(stack, path, name):
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    conn = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    # Establish the read transaction before either backup begins.
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(FILES[name]) <= tables:
        raise ValueError(f"Missing required tables for {name}")
    if name == "journal.db" and conn.execute("PRAGMA application_id").fetchone()[0] != APP:
        raise ValueError("Expected a PAPER observation journal")
    return conn


def _inspect(path, name, *, digest=None):
    with ExitStack() as stack:
        conn = _reader(stack, path, name)
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite check failed for {name}")
        # Names come only from the fixed FILES mapping.
        counts = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in FILES[name]}
    return {"sha256": digest or _digest(path), "size": path.stat().st_size, "rows": counts}


def archive(db, journal, directory, now):
    """Publish the manifest last. An interrupted directory is never reusable."""
    files = {"paper.db": Path(db), "journal.db": Path(journal)}
    root = Path(directory)
    with ExitStack() as stack:
        sources = {name: _reader(stack, path, name) for name, path in files.items()}
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, source in sources.items():
            with closing(sqlite3.connect(root / name)) as dest:
                source.backup(dest, pages=512)
                dest.execute("PRAGMA journal_mode=DELETE")
    manifest = {
        "format": FORMAT,
        "started_ms": now,
        "files": {name: _inspect(root / name, name) for name in FILES},
    }
    with (root / "manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, allow_nan=False, sort_keys=True, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    return manifest


def verify_archive(directory, restore_to=None):
    """Check fixed paths and optionally rehearse restoration to a fresh directory."""
    root = Path(directory)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
            or not isinstance(manifest.get("files"), dict) or manifest["files"].keys() != FILES.keys()):
        raise ValueError("Invalid PAPER archive manifest")
    for name in FILES:
        path = root / name
        if path.is_symlink() or any(Path(str(path) + suffix).exists()
                                    for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError(f"Unexpected link or SQLite sidecar for {name}")
        expected = manifest["files"][name]
        digest = _digest(path)
        if (not isinstance(expected, dict) or digest != expected.get("sha256")
                or _inspect(path, name, digest=digest) != expected):
            raise ValueError(f"Archive integrity mismatch for {name}")
    if restore_to is not None:
        target = Path(restore_to)
        target.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name in FILES:
            # The archive contains closed, standalone SQLite files. Byte-for-byte
            # restoration also makes the second checksum independently useful.
            with (root / name).open("rb") as source, (target / name).open("xb") as dest:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    dest.write(block)
            if _inspect(target / name, name) != manifest["files"][name]:
                raise ValueError(f"Restore integrity mismatch for {name}")
    return {"verified": True, "restored": restore_to is not None, "files": manifest["files"]}
