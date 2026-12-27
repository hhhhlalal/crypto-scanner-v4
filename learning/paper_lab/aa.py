"""Offline G0 preflight. Same-input functional parity and measured full-cycle load are separate."""

import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from config import EXCHANGE
from learning.capture.aa_identity import identity, legacy_identity, setting_hashes
from learning.capture.paper_observer import APP
from learning.evaluation.paper_observations import pct
from learning.wave.health import BUCKET

from . import registry, trial
from .health import missing_intervals
from .journal import DAY, Observations

VERSION = "paper-aa-v3"
GROUPS = ("first", "rest")
TABLES = (
    "paper_trades",
    "paper_portfolio_positions",
    "paper_account_ledger",
    "paper_accounts",
    "paper_rr_opportunities",
    "paper_signal_decisions",
)


def _replay_error(mode, stderr):
    # Bound the diagnostic even if the child printed a long single line.
    tail = (stderr or b"")[-1200:].decode("utf-8", errors="replace").strip()
    lines = "\n".join(tail.splitlines()[-5:])
    return ValueError(f"Failed isolated PAPER replay ({mode})" + (f"\n{lines}" if lines else ""))


def functional():
    """Two fresh processes to isolate the observer queue and all global state."""
    root = Path(__file__).resolve().parents[2]
    runs = []
    with TemporaryDirectory() as tmp:
        for mode in ("baseline", "observed"):
            env = dict(
                os.environ,
                LEARNING_DB_PATH=str(Path(tmp) / (mode + ".db")),
                LOG_FILE_ENABLED="false",
                NTFY_ENABLED="false",
                PYTHONPATH=str(root),
            )
            for key in ("PAPER_OBSERVATION_PATH", "PAPER_METRICS_PATH"):
                env.pop(key, None)
            cmd = [sys.executable, str(root / "benchmarks/paper_observer_check.py")]
            if mode == "observed":
                cmd.append("--observe")
            try:
                result = subprocess.run(
                    cmd, cwd=root, env=env, check=False, capture_output=True, timeout=180
                )
            except subprocess.TimeoutExpired as exc:
                raise _replay_error(f"{mode}, timeout", exc.stderr) from exc
            if result.returncode:
                raise _replay_error(mode, result.stderr)
            runs.append(json.loads(result.stdout))
    return [
        key
        for key in TABLES
        if not runs[0].get(key) or runs[0][key] != runs[1].get(key)
    ]


def _symbol_stats(counts):
    """Nearest ranks, as in pct(), without expanding counts from a receipt."""
    n = sum(counts.values())
    stats = {"n": n}
    cumulative = 0
    for symbols, count in sorted(counts.items()):
        cumulative += count
        for p in (5, 50, 95):
            if 100 * cumulative >= n * p:
                stats.setdefault(f"p{p:02}", symbols)
    return stats


def _load_summary(key, loads, pooled):
    # Retain a compact joint histogram so verify() can recompute both guards.
    counts = {}
    mismatches = 0
    previous = 0
    for symbols, count, heavy in loads:
        if (
            any(type(x) is not int for x in (symbols, count, heavy))
            or symbols <= previous or count <= 0 or not 0 <= heavy <= count
        ):
            raise ValueError("Invalid A/A load histogram")
        previous = symbols
        counts[symbols] = count
        pooled[symbols] += count
        mismatches += count - heavy if key == "first" else heavy
    return {"symbols": _symbol_stats(counts), "cache_mismatches": mismatches}


def _heavy(cache):
    if not isinstance(cache, dict):
        raise ValueError("Missing A/A ta_cache")
    total, reused = cache.get("total"), cache.get("reused")
    if (
        type(total) is not int or type(reused) is not int
        or total <= 0 or not 0 <= reused <= total
    ):
        raise ValueError("Invalid A/A ta_cache")
    return 2 * (total - reused) >= total


def _complete_cycles(arm, recording):
    seq = arm["cycle_sequence"]
    if (
        not isinstance(seq, list) or len(seq) != arm["cycles"]
        or any(type(n) is not int or n != i for i, n in enumerate(seq, 1))
    ):
        return False
    expected = {
        "aa_run": arm["run_id"],
        "recording": recording,
        "first_ms": arm["first_ms"],
        "last_ms": arm["last_ms"],
        "attempted": arm["cycles"],
        "losses": {},
    }
    # Canonical JSON distinguishes booleans and floats from integer counts.
    return trial.digest(arm["cycle_end"]) == trial.digest(expected)


def _cycle_end(db, run, last, issues):
    seals = db.execute(
        "SELECT id,stamp,payload FROM observations WHERE kind='cycle_end' LIMIT 2"
    ).fetchall()
    if len(seals) != 1:
        issues.add("missing_cycle_end" if not seals else "multiple_cycle_ends")
        return None
    key, stamp, raw = seals[0]
    seal = json.loads(raw)
    if key != run or stamp != last or not isinstance(seal, dict):
        issues.add("invalid_cycle_end")
    if isinstance(seal, dict) and seal.get("losses"):
        issues.add("observer_loss")
    return seal


def _settings(seal, issues):
    # Only names from our local allowlist and a compact digest may reach the report.
    saved = seal.pop("settings", None) if isinstance(seal, dict) else None
    if not isinstance(saved, dict):
        if seal is not None:
            issues.add("invalid_settings_manifest")
        return None, []
    expected = setting_hashes()
    if saved.keys() != expected.keys():
        issues.add("invalid_settings_manifest")
    changed = sorted(k for k, v in expected.items() if saved.get(k) != v)
    if changed:
        issues.add("source_or_mode_mismatch")
    return trial.digest(saved), changed


def read_cycles(path, recording, now, *, archived_v2=False):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    durations = defaultdict(list)
    loads = defaultdict(Counter)
    heavy = defaultdict(Counter)
    expected = legacy_identity() if archived_v2 else identity()
    grace = expected["candle_close_grace_ms"]
    first = previous = startup = run = None
    issues = set()
    sequence = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP:
            raise ValueError("Expected a dedicated cycle database")
        if not recording and db.execute(
            "SELECT 1 FROM observations WHERE kind='wave' LIMIT 1"
        ).fetchone():
            issues.add("baseline_recorded_wave")
        for stamp, raw in db.execute(
            "SELECT stamp,payload FROM observations WHERE kind='cycle' ORDER BY stamp"
        ):
            row = json.loads(raw)
            if not archived_v2:
                seq = row.get("cycle_seq")
                sequence.append(seq if type(seq) is int else None)
            total = row["phases"]["total"]
            symbols = row["symbols"]
            if (
                type(stamp) is not int
                or not 0 < stamp <= now
                or type(row["stamp"]) is not int or stamp != row["stamp"]
                or type(symbols) is not int or symbols <= 0
                or type(total) not in (int, float)
                or not math.isfinite(total) or total <= 0
            ):
                raise ValueError("Invalid cycle measurement")
            if row.get("aa") != expected or row.get("recording") is not recording:
                issues.add("source_or_mode_mismatch")
            if any(row["losses"].values()):
                issues.add("observer_loss")
            run_id = row.get("aa_run")
            if not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
                raise ValueError("Missing or invalid A/A run ID")
            if previous is None:
                first, startup, run = stamp, total, run_id
                key = "first"
            else:
                if run_id != run:
                    issues.add("multiple_startups")
                if stamp <= previous:
                    issues.add("duplicate_cycle")
                steps = (stamp - grace) // BUCKET - (previous - grace) // BUCKET
                if stamp // BUCKET - previous // BUCKET > 1 or steps > 1:
                    issues.add("unobserved_interval")
                key = "first" if steps > 0 else "rest"
            previous = stamp
            durations[key].append(total)
            loads[key][symbols] += 1
            heavy[key][symbols] += int(_heavy(row.get("ta_cache")))
        if not archived_v2:
            seal = _cycle_end(db, run, previous, issues)
            configuration, changes = _settings(seal, issues)
    if first is None:
        raise ValueError("No measured cycles")
    pooled = Counter()
    groups = {}
    for key, times in durations.items():
        histogram = [[n, count, heavy[key][n]] for n, count in sorted(loads[key].items())]
        groups[key] = {
            **pct(times),
            "loads": histogram,
            **_load_summary(key, histogram, pooled),
        }
    arm = {
        "first_ms": first,
        "last_ms": previous,
        "startup_ms": startup,
        "run_id": run,
        "candle_close_grace_ms": grace,
        "cycles": sum(pooled.values()),
        "issues": sorted(issues),
        "symbols": _symbol_stats(pooled),
        "groups": groups,
    }
    if not archived_v2:
        arm.update(cycle_sequence=sequence, cycle_end=seal,
                   capture_configuration=configuration, different_settings=changes)
        if not _complete_cycles(arm, recording):
            issues.add("incomplete_cycles")
            arm["issues"] = sorted(issues)
            # Do not copy arbitrary data from a malformed seal into reports.
            arm["cycle_end"] = None
    return arm


def _drift(a, b, percent):
    return abs(a - b) * 100 > percent * min(a, b)


def assess(baseline, observed, differences, journal_issues):
    errors = set(baseline["issues"] + observed["issues"] + journal_issues)
    if differences:
        errors.add("parity_mismatch")
    if baseline["run_id"] == observed["run_id"]:
        errors.add("same_startup")
    short = []
    for side, arm in (("baseline", baseline), ("observed", observed)):
        if arm["last_ms"] - arm["first_ms"] < DAY:
            short.append(side)
        if arm["candle_close_grace_ms"] != identity()["candle_close_grace_ms"]:
            errors.add("source_or_mode_mismatch")
        if set(arm["groups"]) - set(GROUPS):
            raise ValueError("Unexpected A/A group")
        for key, group in arm["groups"].items():
            if group["cache_mismatches"] * 100 > 2 * group["n"]:
                short.append(f"cache_mismatch:{side}:{key}")
    if _drift(baseline["symbols"]["p50"], observed["symbols"]["p50"], 1):
        short.append("symbols:all:p50")
    groups = {}
    for key in GROUPS:
        off, on = baseline["groups"].get(key), observed["groups"].get(key)
        enough = bool(off and on and min(off["n"], on["n"]) >= 20)
        if not enough:
            short.append(key)
        elif Decimal(str(on["p95"])) > Decimal("1.10") * Decimal(str(off["p95"])):
            errors.add("p95_regression")
        if off and on:
            for p, limit in (("p05", 2), ("p50", 1), ("p95", 2)):
                if _drift(off["symbols"][p], on["symbols"][p], limit):
                    short.append(f"symbols:{key}:{p}")
        groups[key] = {
            "baseline": off,
            "observed": on,
            "change_pct": 100 * (on["p95"] / off["p95"] - 1) if enough else None,
        }
    return {
        "status": "stop" if errors else "collect" if short else "ready",
        "blockers": sorted(errors),
        "insufficient": short,
        "different_tables": differences,
        "groups": groups,
        "auto_promote": False,
    }


def check(baseline, observed, paper, now):
    source = trial.configuration()
    if os.path.samefile(baseline, observed):
        raise ValueError("Expected independent measurement files")
    off, on = read_cycles(baseline, False, now), read_cycles(observed, True, now)
    start, end = on["first_ms"], on["last_ms"] + 1
    registry.guard(min(start, off["first_ms"]), max(end, off["last_ms"] + 1))
    # A decision and its final seal can follow the last cycle start.
    journal = Observations(
        observed,
        source["strategy"],
        source["policy"],
        EXCHANGE.exchange_id,
        start,
        now + 1,
    )
    issues = []
    if (
        not journal.count
        or journal.losses
        or not journal.continuity["runs"]
        or journal.continuity["issues"]
    ):
        issues.append("incomplete_journal")
    uri = Path(paper).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        scope = (
            EXCHANGE.exchange_id,
            source["strategy"],
            source["policy"],
            start,
            end - BUCKET,
        )
        if not db.execute(
            """SELECT 1 FROM wave_scan_intervals WHERE exchange=? AND strategy=?
            AND policy=? AND bucket_ms BETWEEN ? AND ? LIMIT 1""",
            scope,
        ).fetchone():
            issues.append("no_independent_intervals")
        if missing_intervals(db, journal, *scope[:3], start, end):
            issues.append("missing_wave_intervals")
    report = assess(off, on, functional(), issues)
    report.update(
        version=VERSION,
        source=source,
        identity=identity(),
        created_ms=now,
        baseline=off,
        observed=on,
        journal_sha256=journal.fingerprint,
    )
    return {"report": report, "sha256": trial.digest(report)}


def _verify_arm(arm, created, grace):
    first, last = arm["first_ms"], arm["last_ms"]
    groups = arm["groups"]
    if (
        any(type(arm[k]) is not int for k in (
            "first_ms", "last_ms", "cycles", "candle_close_grace_ms"
        ))
        or not 0 < first < last <= created
        or not re.fullmatch("[0-9a-f]{32}", arm["run_id"])
        or arm["candle_close_grace_ms"] != grace
        or type(arm["startup_ms"]) not in (int, float)
        or not 0 < arm["startup_ms"] < math.inf
        or arm["issues"] != []
        or set(groups) != set(GROUPS)
        or groups["first"]["n"] != 1 + (last - grace) // BUCKET - (first - grace) // BUCKET
    ):
        raise ValueError("Invalid A/A measurements")
    pooled = Counter()
    for key, group in groups.items():
        summary = _load_summary(key, group["loads"], pooled)
        if (
            type(group["n"]) is not int or group["n"] < 20
            or group["n"] != summary["symbols"]["n"]
            or any(type(group[p]) not in (int, float) for p in ("p50", "p95", "p99"))
            or not 0 < group["p50"] <= group["p95"] <= group["p99"] < math.inf
            or any(type(v) is not int for v in group["symbols"].values())
            or group["symbols"] != summary["symbols"]
            or type(group["cache_mismatches"]) is not int
            or group["cache_mismatches"] != summary["cache_mismatches"]
        ):
            raise ValueError("Inconsistent A/A group")
    if (
        arm["cycles"] != sum(pooled.values())
        or any(type(v) is not int for v in arm["symbols"].values())
        or arm["symbols"] != _symbol_stats(pooled)
    ):
        raise ValueError("Inconsistent A/A sample counts or symbols")


def verify(receipt, now, *, archived_v2=False):
    """Only explicit offline inspection can accept historical v2 receipts."""
    try:
        report = receipt["report"]
        if report["version"] != ("paper-aa-v2" if archived_v2 else VERSION):
            raise ValueError("Unsupported A/A version")
        created = report["created_ms"]
        expected_identity = legacy_identity() if archived_v2 else identity()
        grace = expected_identity["candle_close_grace_ms"]
        if (
            trial.digest(report) != receipt["sha256"]
            or type(created) is not int or not 0 < created <= now
            or report["source"] != (trial.legacy_configuration() if archived_v2 else trial.configuration())
            or report["identity"] != expected_identity
            or type(report["identity"]["candle_close_grace_ms"]) is not int
            or not re.fullmatch("[0-9a-f]{64}", report["journal_sha256"])
        ):
            raise ValueError("A/A evidence is incomplete or settings changed")
        for side in ("baseline", "observed"):
            _verify_arm(report[side], created, grace)
            if not archived_v2 and not _complete_cycles(report[side], side == "observed"):
                raise ValueError("Incomplete A/A cycle sequence or end marker")
            if not archived_v2 and (
                report[side]["capture_configuration"] != expected_identity["configuration"]
                or report[side]["different_settings"] != []
            ):
                raise ValueError("A/A settings changed")
        expected = assess(report["baseline"], report["observed"], [], [])
        actual = {key: report[key] for key in expected}
        if expected["status"] != "ready" or trial.digest(actual) != trial.digest(expected):
            raise ValueError("Inconsistent A/A decision")
        return receipt["sha256"]
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Invalid A/A receipt") from exc


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "observed", "paper", "output"):
        cli.add_argument("--" + name, required=True)
    args = cli.parse_args()
    try:
        receipt = check(
            args.baseline, args.observed, args.paper, time.time_ns() // 1_000_000
        )
        trial.exclusive(args.output, receipt)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as exc:
        cli.error(str(exc))
    print(json.dumps(receipt, sort_keys=True, allow_nan=False))
    return {"ready": 0, "collect": 2, "stop": 3}[receipt["report"]["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
