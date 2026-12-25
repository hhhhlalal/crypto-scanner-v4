"""Verified, read-only preflight. No real scanner, account or research period."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from learning.capture import paper_observer
from learning.paper_lab import aa, archive, preflight
from learning.paper_lab.__main__ import arguments, run
from learning.paper_lab.journal import DAY
from learning.wave.health import BUCKET
from tests.test_alpha44a import cycle
from tests.test_vps_snapshot import _tracker

START = 20000 * DAY
END = START + DAY
WHO = (
    preflight.EXCHANGE.exchange_id,
    preflight.LEARNING.strategy_version,
    preflight.TRADE_LIFECYCLE.policy_version,
)


@pytest.fixture
def sources(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    tracker.store.close()
    paper, journal = tmp_path / "paper.db", tmp_path / "events.db"
    monkeypatch.setattr(preflight.trial, "configuration", dict)
    monkeypatch.setenv("PAPER_REVIEW_REGISTRY", str(tmp_path / "never.db"))
    monkeypatch.setattr(
        preflight.shutil, "disk_usage", lambda _: SimpleNamespace(free=2**42)
    )
    with closing(sqlite3.connect(paper)) as db, db:
        db.executemany(
            "INSERT INTO wave_scan_intervals VALUES(?,?,?,?)",
            [(*WHO, START + i * BUCKET) for i in range(96)],
        )
    scope = ":".join(WHO) + ":15m"
    template = cycle(START, True, True)
    run_id = template["aa_run"]
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute(f"PRAGMA application_id={paper_observer.APP}")
        db.execute(
            "CREATE TABLE observations(kind,id,stamp,payload,PRIMARY KEY(kind,id))"
        )

        def put(kind, key, t, body):
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?)",
                (kind, key, t, json.dumps(body)),
            )

        for n in range(1, 97):
            stamp = START + (n - 1) * BUCKET + 3000
            key = f"{scope}:{stamp}"
            put(
                "wave",
                key,
                stamp,
                {"scope": scope, "scan_id": key, "rows": [], "losses": {}},
            )
            put(
                "wave_receipt",
                key,
                stamp,
                {
                    "scope": scope,
                    "batch_id": key,
                    "run": "wave",
                    "seq": n,
                    "previous_ms": stamp - BUCKET if n > 1 else None,
                },
            )
            put("cycle", str(stamp), stamp, dict(template, stamp=stamp, cycle_seq=n))
        put("wave_end", "wave", stamp, {"run": "wave", "seq": 96, "scope": scope})
        put(
            "cycle_end",
            run_id,
            stamp,
            {
                "aa_run": run_id,
                "first_ms": START + 3000,
                "last_ms": stamp,
                "attempted": 96,
                "losses": {},
                "recording": True,
                "settings": aa.setting_hashes(),
            },
        )
    return paper, journal


def save(sources):
    root = sources[0].parent / "archive"
    archive.archive(*sources, root, END + DAY)
    return root


def inspect(root, start=START, end=END, **options):
    return preflight.report(
        root, start, end, END + 2 * DAY, limit_mib=49152, storage_dir=root, **options
    )


def test_cli_empty_day_no_mutations_or_registry(sources):
    root = save(sources)
    original = {p.name: p.read_bytes() for p in root.iterdir()}
    result = run(
        arguments().parse_args(
            [
                "preflight",
                "--directory",
                str(root),
                "--start-ms",
                str(START),
                "--end-ms",
                str(END),
                "--journal-max-mib",
                "49152",
                "--storage-dir",
                str(root),
            ]
        ),
        END + DAY,
    )
    assert result["status"] == "no_issues_detected", result["issues"]
    (day,) = result["days"]
    assert day["coverage"] == "complete" and day["unique"] == day["expected"] == 96
    assert (
        day["registered"] == 0
        and day["issues"] == []
        and day["cycles"] == day["wave_batches"] == 96
    )
    assert result["mode"] == "quality_only" and not result["auto_promote"]
    assert result["continuity"] == {"runs": 1, "issues": {}}
    assert original == {p.name: p.read_bytes() for p in root.iterdir()}
    assert not (root.parent / "never.db").exists()


@pytest.mark.parametrize("keep", [0, 1, 95])
def test_missing_is_not_zero_or_filled_from_another_policy(sources, keep):
    with closing(sqlite3.connect(sources[0])) as db, db:
        db.execute(
            "UPDATE wave_scan_intervals SET policy='wrong' WHERE bucket_ms>=?",
            (START + keep * BUCKET,),
        )
    result = inspect(save(sources))
    assert result["status"] == "review" and "missing_intervals" in result["issues"]
    (day,) = result["days"]
    assert day["coverage"] == "incomplete" and day["unique"] == keep
    assert day["registered"] is None and day["missing_ms"] == list(
        range(START + keep * BUCKET, END, BUCKET)
    )


def test_duplicated_interval_does_not_replace_missing_quarter_hour(sources):
    with closing(sqlite3.connect(sources[0])) as db, db:
        db.execute("ALTER TABLE wave_scan_intervals RENAME TO original")
        db.execute("CREATE TABLE wave_scan_intervals AS SELECT * FROM original")
        db.execute(
            "UPDATE wave_scan_intervals SET bucket_ms=? WHERE bucket_ms=?",
            (START, START + BUCKET),
        )
    (day,) = inspect(save(sources))["days"]
    assert day["duplicates"] == 1 and day["missing_ms"] == [START + BUCKET]
    assert day["unique"] == 95 and day["registered"] is None


def test_partial_days_and_exclusive_end(sources):
    root = save(sources)
    result = inspect(root, END - BUCKET - 1, END + BUCKET - 1)
    left, right = result["days"]
    assert left["expected"] == left["unique"] == 1
    assert right["expected"] == right["unique"] == 0
    assert left["coverage"] == right["coverage"] == "partial_day"
    assert left["utc"] != right["utc"] and "no_complete_day" in result["issues"]
    assert left["missing_ms"] == right["missing_ms"] == []
    assert left["registered"] is right["registered"] is None


def test_late_bars_clock_losses_funding_and_redaction(sources):
    paper, journal = sources
    with closing(sqlite3.connect(paper)) as db, db:
        for n, arrival in enumerate((END, END + 1, START)):
            db.execute(
                "INSERT INTO bars VALUES(?,?,?,?,1,1,1,1,1,?)",
                (WHO[0], "private-symbol", "15m", START + n * BUCKET, arrival),
            )
        db.execute(
            """INSERT INTO paper_account_ledger(entry_id,account_id,paper_trade_id,kind,leg,
             source,occurred_at_ms,known_at_ms,version) SELECT 'x', account_id, 'private-trade',
             'FUNDING','estimate','private-source',?,?,'v1' FROM paper_accounts LIMIT 1""",
            (START, START),
        )
        db.execute("UPDATE paper_accounts SET realized_balance_usdt=12345678")
    with closing(sqlite3.connect(journal)) as db, db:
        for kind, key, raw in db.execute(
            "SELECT kind,id,payload FROM observations WHERE kind IN ('cycle','cycle_end','wave')"
        ).fetchall():
            body = json.loads(raw)
            if kind == "wave":
                if body["scan_id"].endswith(str(START + 3000)):
                    body["rows"] = [
                        {
                            "decision_ms": START + 3000,
                            "symbol": "private-symbol",
                            "price": 987654321,
                            "invalid": "clock_mismatch",
                            "outcome": "registered",
                        }
                    ]
            else:
                body["losses"] = {"queue": 2, "private-field": 42}
            db.execute(
                "UPDATE observations SET payload=? WHERE kind=? AND id=?",
                (json.dumps(body), kind, key),
            )
    result = inspect(save(sources))
    (day,) = result["days"]
    assert (
        day["bars_after_cutoff"] == day["invalid_bar_clock"] == day["clock_errors"] == 1
    )
    assert day["ledger"]["pending_funding"] == {"current": 1}
    assert not day["ledger"]["ledger_ok"] and result["cycles"]["losses"]["queue"] == 2
    assert {"observer_loss", "pending_funding", "ledger_or_coverage"} <= set(
        result["issues"]
    )
    for name in (
        "private-",
        "12345678",
        "987654321",
        "pnl",
        "balance",
        "amount_usdt",
        "price",
        "win_rate",
    ):
        assert name not in json.dumps(result).lower()


def test_missing_wave_is_separate_from_independent_coverage(sources):
    with closing(sqlite3.connect(sources[1])) as db, db:
        db.execute(
            "DELETE FROM observations WHERE kind='wave' AND stamp=?", (START + 3000,)
        )
    result = inspect(save(sources))
    (day,) = result["days"]
    assert day["unique"] == 96 and day["unobserved_ms"] == [START]
    assert day["registered"] is None
    assert result["continuity"]["issues"] == {"missing_batch": 1}
    assert "missing_wave_evidence" in result["issues"]


@pytest.mark.parametrize("kind", ["cycle_end", "wave_end"])
def test_unsealed_archive_keeps_registration_unknown(sources, kind):
    with closing(sqlite3.connect(sources[1])) as db, db:
        db.execute("DELETE FROM observations WHERE kind=?", (kind,))
    result = inspect(save(sources))
    assert result["status"] == "review"
    assert result["days"][0]["registered"] is None
    if kind == "cycle_end":
        assert "missing_cycle_end" in result["issues"]
        assert result["cycles"]["losses"] is None
    else:
        assert "journal_continuity" in result["issues"]


def test_invalid_archive_or_window_is_rejected(sources):
    root = save(sources)
    for begin, end in ((START, START), (END, START), (START, END + DAY + 1)):
        with pytest.raises(ValueError):
            inspect(root, begin, end)
    (root / "journal.db-wal").touch()
    with pytest.raises(ValueError, match="sidecar"):
        inspect(root)
    (root / "journal.db-wal").unlink()
    with (root / "paper.db").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="integrity"):
        inspect(root)


def test_capacity_keeps_backups_wal_and_restore_separate(sources, monkeypatch):
    root = save(sources)
    cap = inspect(root, growth_mib=100)["capacity"]
    assert cap["checkpoint_days"] == [14, 28] and cap["within_journal_limit"]
    assert cap["journal_wal_bytes"] > 49152 * 2**20
    assert cap["restore_bytes"] == cap["paper_bytes"] + cap["journal_bytes"]
    assert (
        cap["estimated_total_bytes"]
        == 2 * cap["restore_bytes"] + cap["journal_wal_bytes"] + cap["backup_bytes"]
    )
    monkeypatch.setattr(
        preflight.shutil, "disk_usage", lambda _: SimpleNamespace(free=1)
    )
    long = inspect(root, budget_days=60)
    assert {"storage_capacity", "journal_capacity", "retention_plan"} <= set(
        long["issues"]
    )
    assert long["capacity"]["checkpoint_days"] == [14, 28, 60]
    other = preflight.report(root, START, END, END + DAY, limit_mib=4096)
    assert {"storage_unchecked", "journal_capacity"} <= set(other["issues"])
    assert other["capacity"]["within_free_space"] is None
    for limit in (0, 65537):
        with pytest.raises(ValueError):
            preflight.report(root, START, END, END + DAY, limit_mib=limit)
