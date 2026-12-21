"""Durable, single-review state shared by PAPER research processes on one host."""

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from config import LEARNING

SCHEMA = """CREATE TABLE IF NOT EXISTS paper_review_periods(
    digest TEXT PRIMARY KEY, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
    plan TEXT NOT NULL, evidence TEXT, attempt INTEGER NOT NULL DEFAULT 0,
    lease_until INTEGER, result TEXT, CHECK (start_ms < end_ms)
)"""
LEASE_MS = 60 * 60 * 1000


def path():
    # All consumers must share this location, independent of --db and --lock.
    default = Path(LEARNING.database_path).with_name("paper-review.sqlite3")
    return Path(os.environ.get("PAPER_REVIEW_REGISTRY") or default).expanduser().resolve()


def now_ms():
    return time.time_ns() // 1_000_000


def canonical(data):
    return json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def _transaction(*, create=False, write=False):
    target = path()
    if create:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = "rwc" if create else "rw" if write else "ro"
    with closing(sqlite3.connect(target.as_uri() + "?mode=" + mode, uri=True, timeout=2)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if create:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT IN "
                          "('paper_review_periods','sqlite_sequence') LIMIT 1").fetchone():
                raise ValueError("Expected a dedicated PAPER registry")
            db.execute(SCHEMA)
        yield db


def protected(start=0, end=2**63 - 1):
    """Protect pending and expired-but-unreviewed windows. Fail closed on errors."""
    try:
        if not path().exists():
            return bool(os.environ.get("PAPER_REVIEW_REGISTRY"))
        with _transaction() as db:
            return db.execute(
                "SELECT 1 FROM paper_review_periods WHERE result IS NULL "
                "AND start_ms < ? AND end_ms > ? LIMIT 1", (end, start)
            ).fetchone() is not None
    except (sqlite3.Error, OSError, ValueError):
        return True


def guard(start=0, end=2**63 - 1):
    if protected(start, end):
        raise ValueError("Protected PAPER window. Only operational health is available.")


def guard_replay(start, end):
    """Dated research must not unblind even a completed G0 cohort."""
    guard(start, end)
    if path().exists():
        with _transaction() as db:
            plans = db.execute("SELECT plan FROM paper_review_periods WHERE start_ms < ? AND end_ms > ?",
                               (end, start))
            if any(json.loads(row[0]).get("version") == "paper-g0-v1" for row in plans):
                raise ValueError("Protected G0 research window")


def reserve(lock):
    p = lock["terms"]
    with _transaction(create=True, write=True) as db:
        if db.execute(
            "SELECT 1 FROM paper_review_periods WHERE start_ms < ? AND end_ms > ?",
            (p["end_ms"], p["start_ms"]),
        ).fetchone():
            raise ValueError("Overlapping or already used PAPER period")
        db.execute("INSERT INTO paper_review_periods(digest,start_ms,end_ms,plan) VALUES(?,?,?,?)",
                   (lock["sha256"], p["start_ms"], p["end_ms"], canonical(p)))


def _get(db, digest):
    row = db.execute("SELECT * FROM paper_review_periods WHERE digest=?", (digest,)).fetchone()
    if row is None:
        raise ValueError("Unregistered period. Preserve legacy locks with the original revision.")
    return row


def registered(digest):
    with _transaction() as db:
        return json.loads(_get(db, digest)["plan"])


def claim(digest, evidence):
    """Fence retries by attempt number, including after the former process dies."""
    with _transaction(write=True) as db:
        row = _get(db, digest)
        if json.loads(row["plan"]).get("version") == "paper-g0-v1":
            raise ValueError("Use G0 checkpoints")
        now = now_ms()
        if row["result"] is not None:
            raise ValueError("Review already recorded")
        if row["evidence"] not in (None, evidence):
            raise ValueError("Different PAPER snapshot or journal")
        if (row["lease_until"] or 0) > now:
            raise ValueError("Review in progress")
        attempt = row["attempt"] + 1
        db.execute("UPDATE paper_review_periods SET evidence=?,attempt=?,lease_until=? WHERE digest=?",
                   (evidence, attempt, now + LEASE_MS, digest))
        return attempt


def finish(digest, attempt, result):
    encoded = canonical(result)
    with _transaction(write=True) as db:
        if json.loads(_get(db, digest)["plan"]).get("version") == "paper-g0-v1":
            raise ValueError("Use G0 checkpoints")
        changed = db.execute(
            "UPDATE paper_review_periods SET result=?,lease_until=NULL WHERE digest=? "
            "AND attempt=? AND lease_until>? AND result IS NULL",
            (encoded, digest, attempt, now_ms()),
        ).rowcount
        if changed != 1:
            raise ValueError("Review lease lost")


def result(digest):
    with _transaction() as db:
        raw = _get(db, digest)["result"]
    if raw is None:
        raise ValueError("No completed review")
    return json.loads(raw)


def periods():
    with _transaction() as db:
        return [dict(row) for row in db.execute(
            "SELECT digest,start_ms,end_ms,attempt,lease_until,result IS NOT NULL AS completed "
            "FROM paper_review_periods ORDER BY start_ms"
        )]
