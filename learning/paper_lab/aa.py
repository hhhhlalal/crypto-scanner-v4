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
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from config import EXCHANGE
from learning.capture.aa_identity import identity
from learning.capture.paper_observer import APP
from learning.evaluation.paper_observations import pct
from learning.wave.health import BUCKET

from . import registry, trial
from .health import missing_intervals
from .journal import DAY, Observations

VERSION = "paper-aa-v1"
TABLES = (
    "paper_trades",
    "paper_portfolio_positions",
    "paper_account_ledger",
    "paper_accounts",
    "paper_rr_opportunities",
    "paper_signal_decisions",
)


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
            result = subprocess.run(
                cmd, cwd=root, env=env, check=False, capture_output=True, timeout=180
            )
            if result.returncode:
                raise ValueError(f"Failed isolated PAPER replay ({mode})")
            runs.append(json.loads(result.stdout))
    return [
        key
        for key in TABLES
        if not runs[0].get(key) or runs[0][key] != runs[1].get(key)
    ]


def read_cycles(path, recording, now):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    groups = defaultdict(list)
    stamps = []
    issues = set()
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP:
            raise ValueError("Expected a dedicated cycle database")
        if (
            not recording
            and db.execute(
                "SELECT 1 FROM observations WHERE kind='wave' LIMIT 1"
            ).fetchone()
        ):
            issues.add("baseline_recorded_wave")
        for stamp, raw in db.execute(
            "SELECT stamp,payload FROM observations WHERE kind='cycle' ORDER BY stamp"
        ):
            row = json.loads(raw)
            total = row["phases"]["total"]
            symbols = row["symbols"]
            if (
                type(stamp) is not int
                or not 0 < stamp <= now
                or stamp != row["stamp"]
                or type(symbols) is not int
                or symbols <= 0
                or type(total) not in (int, float)
                or not math.isfinite(total)
                or total <= 0
            ):
                raise ValueError("Invalid cycle measurement")
            if row.get("aa") != identity() or row.get("recording") is not recording:
                issues.add("source_or_mode_mismatch")
            if any(row["losses"].values()):
                issues.add("observer_loss")
            if stamps and stamp <= stamps[-1]:
                issues.add("duplicate_cycle")
            stamps.append(stamp)
            group = "zero" if stamp // 60000 % 15 == 0 else "other"
            groups[f"{group}:{symbols}"].append(total)
    if not stamps:
        raise ValueError("No measured cycles")
    if any(b // BUCKET - a // BUCKET > 1 for a, b in pairwise(stamps)):
        issues.add("unobserved_interval")
    return {
        "first_ms": stamps[0],
        "last_ms": stamps[-1],
        "cycles": len(stamps),
        "issues": sorted(issues),
        "groups": {k: pct(v) for k, v in groups.items()},
    }


def assess(baseline, observed, differences, journal_issues):
    errors = set(baseline["issues"] + observed["issues"] + journal_issues)
    if differences:
        errors.add("parity_mismatch")
    short = [
        key
        for key, x in (("baseline", baseline), ("observed", observed))
        if x["last_ms"] - x["first_ms"] < DAY
    ]
    groups = {}
    for key in sorted(baseline["groups"].keys() | observed["groups"].keys()):
        off, on = baseline["groups"].get(key), observed["groups"].get(key)
        enough = bool(off and on and min(off["n"], on["n"]) >= 20)
        if not enough:
            short.append(key)
        elif Decimal(str(on["p95"])) > Decimal("1.10") * Decimal(str(off["p95"])):
            errors.add("p95_regression")
        groups[key] = {
            "baseline": off,
            "observed": on,
            "change_pct": 100 * (on["p95"] / off["p95"] - 1) if enough else None,
        }
    return {
        "status": "stop" if errors else "collect" if short or not groups else "ready",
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


def verify(receipt, now):
    report = receipt["report"]
    for arm in (report["baseline"], report["observed"]):
        if (
            not 0 < arm["first_ms"] < arm["last_ms"] <= report["created_ms"]
            or arm["cycles"] != sum(group["n"] for group in arm["groups"].values())
            or any(
                type(group["n"]) is not int
                or not 0 < group["p50"] <= group["p95"] <= group["p99"]
                or not math.isfinite(group["p99"])
                for group in arm["groups"].values()
            )
        ):
            raise ValueError("Invalid A/A measurements")
    expected = assess(report["baseline"], report["observed"], [], [])
    if (
        trial.digest(report) != receipt["sha256"]
        or report["version"] != VERSION
        or report["source"] != trial.configuration()
        or report["identity"] != identity()
        or not 0 < report["created_ms"] <= now
        or report["status"] != "ready"
        or report["blockers"]
        or report["insufficient"]
        or report["different_tables"]
        or not re.fullmatch("[0-9a-f]{64}", report["journal_sha256"])
        or any(report[k] != v for k, v in expected.items())
    ):
        raise ValueError("A/A evidence is incomplete or settings changed")
    return receipt["sha256"]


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
