"""Read-only operational diagnostics for a verified, static PAPER archive before G0."""

import json
import math
import os
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from config import EXCHANGE, LEARNING, TRADE_LIFECYCLE
from learning.wave.health import BUCKET

from . import aa, archive, trial
from .continuity import Continuity
from .health import reconciliation
from .journal import DAY

MIB = 1024**2
CLOCK_ERRORS = {
    "missing_clock",
    "missing_input_clock",
    "clock_mismatch",
    "input_clock_mismatch",
}
LOSS_KEYS = ("queue", "write", "seal", "cycle", "start", "wave")


def _capacity(paper_size, days, budget_days, limit_mib, storage_dir, growth_mib):
    """Single-volume planning estimate. No probes that allocate files or reserve storage."""
    if limit_mib is None:
        limit_mib = int(os.getenv("PAPER_OBSERVATION_MAX_MIB", "4096"))
    if (
        type(limit_mib) is not int
        or not 1 <= limit_mib <= 65536
        or type(growth_mib) is not int
        or growth_mib < 0
        or type(budget_days) is not int
        or not 30 <= budget_days <= 60
    ):
        raise ValueError("Invalid journal limit, daily growth or 30–60 day budget")
    # A checkpoint contains a cumulative journal, including days already backed up.
    peak_day = max(d["wave_bytes"] for d in days.values())
    peak_batch = max(d["peak_batch_bytes"] for d in days.values())
    daily = max(math.ceil(1.34 * 36 * 24 * MIB), peak_day)
    journal = daily * budget_days
    paper = paper_size + growth_mib * MIB * budget_days
    checkpoints = [14, 28] + ([budget_days] if budget_days > 30 else [])
    backups = sum(daily * d + paper_size + growth_mib * MIB * d for d in checkpoints)
    restore = paper + journal
    # A long-lived reader can pin WAL up to the configured cap plus a transaction.
    wal = limit_mib * MIB + max(math.ceil(1.34 * MIB), peak_batch)
    total = paper + journal + wal + backups + restore
    if storage_dir is not None and not Path(storage_dir).is_dir():
        raise ValueError("Expected a directory on the intended storage volume")
    free = None if storage_dir is None else shutil.disk_usage(storage_dir).free
    return {
        "budget_days": budget_days,
        "projected_daily_bytes": daily,
        "journal_limit_mib": limit_mib,
        "journal_bytes": journal,
        "paper_bytes": paper,
        "paper_growth_mib_day": growth_mib,
        "checkpoint_days": checkpoints,
        "backup_bytes": backups,
        "restore_bytes": restore,
        "journal_wal_bytes": wal,
        "estimated_total_bytes": total,
        "free_bytes": free,
        "within_journal_limit": journal <= limit_mib * MIB,
        "within_free_space": None if free is None else total <= free,
        "retention_plan_needed": budget_days >= 35,
    }


def _cycles(path, journal, now, start, end, days):
    # A cumulative counter is not a per-cycle count. The seal may carry a final
    # loss absent from every stored cycle. Do not infer which bucket lost it.
    maxima = Counter()
    sealed = False
    for kind, stamp, raw in journal.execute(
        "SELECT kind,stamp,payload FROM observations WHERE kind IN ('cycle','cycle_end')"
    ):
        if kind == "cycle" and start <= stamp < end:
            days[stamp // DAY]["cycles"] += 1
        counters = json.loads(raw).get("losses")
        if isinstance(counters, dict):
            sealed |= kind == "cycle_end"
            for key in LOSS_KEYS:
                n = counters.get(key, 0)
                if type(n) is not int or n < 0:
                    raise ValueError("Invalid observer counter")
                maxima[key] = max(maxima[key], n)
    try:
        arm = aa.read_cycles(path, True, now)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"issues": ["unverifiable_cycles"], "losses": None}
    return {
        "issues": arm["issues"],
        "different_settings": arm["different_settings"],
        "cycles": arm["cycles"],
        "losses": dict(maxima) if sealed or any(maxima.values()) else None,
    }


def _waves(journal, scope, start, end, days):
    # Stream one batch at a time, including empty scans. Keep only bucket keys
    # and receipt timestamps, never features, symbols or monetary values.
    audit = Continuity(scope, start, end)
    audit.consume(journal)
    seen = {}
    scanned = set()
    for key, stamp, raw in journal.execute(
        """SELECT id,stamp,payload FROM observations
           WHERE kind='wave' AND stamp>=? AND stamp<?""",
        (start, end),
    ):
        wave = json.loads(raw)
        if wave["scope"] != scope:
            continue
        seen[key] = (stamp,)
        day = days[stamp // DAY]
        day["wave_batches"] += 1
        size = len(raw.encode())
        day["wave_bytes"] += size
        day["peak_batch_bytes"] = max(day["peak_batch_bytes"], size)
        day["wave_errors"] += int(any(wave["losses"].values()))
        prefix, _, stamp_text = wave["scan_id"].rpartition(":")
        if prefix == scope and stamp_text.isdecimal() and 0 < int(stamp_text) <= stamp:
            scanned.add(int(stamp_text) // BUCKET * BUCKET)
        else:
            day["clock_errors"] += 1
        for row in wave["rows"]:
            day["registered"] += int(row.get("outcome") == "registered")
            day["clock_errors"] += int(
                row.get("invalid") in CLOCK_ERRORS or row.get("decision_ms") != stamp
            )
    return scanned, audit.report(seen)


def _paper(db, who, start, end, days):
    buckets = Counter()
    for (stamp,) in db.execute(
        """SELECT bucket_ms FROM wave_scan_intervals
           WHERE exchange=? AND strategy=? AND policy=? AND bucket_ms>=? AND bucket_ms<?""",
        (*who, start, end),
    ):
        if type(stamp) is not int or stamp % BUCKET:
            raise ValueError("Invalid quarter-hour timestamp")
        buckets[stamp] += 1
    # Use close time, not open time. Report only evidence observable in the
    # backup. Local ingestion time does not measure network latency.
    for day, count, invalid, late in db.execute(
        """SELECT (event_time_ms+?)/?, COUNT(*),
           SUM(typeof(ingested_at_ms)!='integer' OR ingested_at_ms<event_time_ms+?),
           SUM(ingested_at_ms>MIN(?, ((event_time_ms+?)/?+1)*?))
           FROM bars WHERE exchange=? AND timeframe='15m'
           AND event_time_ms>=? AND event_time_ms<? GROUP BY 1""",
        (
            BUCKET,
            DAY,
            BUCKET,
            end,
            BUCKET,
            DAY,
            DAY,
            who[0],
            start - BUCKET,
            end - BUCKET,
        ),
    ):
        days[day].update(bars=count, invalid_bar_clock=invalid, bars_after_cutoff=late)
    return buckets


def _days(db, days, start, end, buckets, scanned):
    result = []
    for day, counts in days.items():
        midnight = day * DAY
        lo, hi = max(midnight, start), min(midnight + DAY, end)
        slots = range((lo + BUCKET - 1) // BUCKET * BUCKET, hi - BUCKET + 1, BUCKET)
        missing = [t for t in slots if not buckets[t]]
        duplicates = sum(max(0, buckets[t] - 1) for t in slots)
        unobserved = [t for t in slots if buckets[t] and t not in scanned]
        ledger = reconciliation(db, lo, hi)
        problems = []
        if missing:
            problems.append("missing_intervals")
        if duplicates:
            problems.append("duplicate_intervals")
        if unobserved:
            problems.append("missing_wave_evidence")
        if not ledger["ledger_ok"]:
            problems.append("ledger_or_coverage")
        if ledger["pending_funding"]:
            problems.append("pending_funding")
        for name in (
            "clock_errors",
            "bars_after_cutoff",
            "invalid_bar_clock",
            "wave_errors",
        ):
            if counts[name]:
                problems.append(name)
        full = hi - lo == DAY
        if full and not counts["cycles"]:
            problems.append("missing_cycles")
        coverage = "incomplete" if missing or duplicates else "complete"
        if not full:
            coverage = "partial_day"
        complete = (
            coverage == "complete" and not unobserved and not counts["wave_errors"]
        )
        result.append(
            {
                "utc": (date(1970, 1, 1) + timedelta(days=day)).isoformat(),
                "coverage": coverage,
                "expected": len(slots),
                "unique": len(slots) - len(missing),
                "missing_ms": missing,
                "duplicates": duplicates,
                "unobserved_ms": unobserved,
                "cycles": counts["cycles"],
                "wave_batches": counts["wave_batches"],
                "wave_errors": counts["wave_errors"],
                "registered": counts["registered"] if complete else None,
                "clock_errors": counts["clock_errors"],
                "bars": counts["bars"],
                "bars_after_cutoff": counts["bars_after_cutoff"],
                "invalid_bar_clock": counts["invalid_bar_clock"],
                "ledger": ledger,
                "issues": problems,
            }
        )
    return result


def report(
    directory,
    start,
    end,
    now,
    *,
    budget_days=30,
    limit_mib=None,
    storage_dir=None,
    growth_mib=0,
):
    """Diagnostics only. No registry, locks, replay, results or promotion."""
    root = Path(directory)
    manifest = root / "manifest.json"
    if manifest.is_symlink():
        raise ValueError("Expected a static archive manifest")
    captured = json.loads(manifest.read_text(encoding="utf-8"))["started_ms"]
    if (
        any(type(t) is not int for t in (start, end, captured, now))
        or not 0 < start < end <= captured <= now
        or end - start > 60 * DAY
    ):
        raise ValueError(
            "Use a past interval up to 60 days ending by the archive timestamp"
        )
    files = archive.verify_archive(root)["files"]
    who = (
        EXCHANGE.exchange_id,
        LEARNING.strategy_version,
        TRADE_LIFECYCLE.policy_version,
    )
    scope = ":".join(who) + ":15m"
    days = {i: Counter() for i in range(start // DAY, (end - 1) // DAY + 1)}
    path = root / "journal.db"
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as journal:
        cycles = _cycles(path, journal, captured, start, end, days)
        scanned, continuity = _waves(journal, scope, start, end, days)
    with closing(
        sqlite3.connect(
            (root / "paper.db").resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
    ) as db:
        db.row_factory = sqlite3.Row
        buckets = _paper(db, who, start, end, days)
        daily = _days(db, days, start, end, buckets, scanned)
    capacity = _capacity(
        files["paper.db"]["size"],
        days,
        budget_days,
        limit_mib,
        storage_dir,
        growth_mib,
    )
    issues = set(cycles["issues"])
    try:
        trial.configuration()
    except ValueError:
        issues.add("unverified_settings")
    if not any(row["coverage"] == "complete" for row in daily):
        issues.add("no_complete_day")
    if not continuity["runs"] or continuity["issues"]:
        issues.add("journal_continuity")
    if not capacity["within_journal_limit"]:
        issues.add("journal_capacity")
    if capacity["within_free_space"] is None:
        issues.add("storage_unchecked")
    elif not capacity["within_free_space"]:
        issues.add("storage_capacity")
    if capacity["retention_plan_needed"]:
        issues.add("retention_plan")
    for row in daily:
        issues.update(row["issues"])
        # A missing receipt or lost final cycle cannot safely be attributed
        # to a particular UTC day. Do not turn uncertainty into zero signals.
        if cycles["issues"] or "journal_continuity" in issues or not row["cycles"]:
            row["registered"] = None
    return {
        "version": "paper-preflight-v1",
        "mode": "quality_only",
        "status": "review" if issues else "no_issues_detected",
        "start_ms": start,
        "end_ms": end,
        "archive_ms": captured,
        "issues": sorted(issues),
        "days": daily,
        "cycles": cycles,
        "continuity": continuity,
        "capacity": capacity,
        "auto_promote": False,
    }
