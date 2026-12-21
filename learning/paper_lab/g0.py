"""Blind, prospective PAPER G0. Only run reviews offline on preserved copies."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from config import EXCHANGE
from learning.wave.snapshot import snapshot

from . import aa, g0_registry, registry, trial
from .books import STRESS
from .g0_report import COMPARISONS, blinded, feasibility
from .journal import DAY, Observations
from .probe import probe


def program_hash():
    """Freeze exporter and replay code, independent of checkout path and line endings."""
    root = Path(__file__).resolve().parents[1]
    files = {}
    for path in root.rglob("*.py"):
        name = path.relative_to(root).as_posix()
        files[name] = hashlib.sha256(
            path.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
    return trial.digest(files)


def terms(start, budget, created, aa_sha):
    if (
        type(start) is not int
        or not 0 < created < start
        or start % DAY
        or type(budget) is not int
        or not 30 <= budget <= 60
    ):
        raise ValueError(
            "Expected a future UTC midnight and a fixed budget of 30–60 days"
        )
    return {
        "version": g0_registry.VERSION,
        "start_ms": start,
        "end_ms": start + budget * DAY,
        "created_ms": created,
        "budget_days": budget,
        "milestones": sorted({14, 28, 30, budget}),
        "aa_sha256": aa_sha,
        "identity": aa.identity(),
        "source": trial.configuration(),
        "exchange": EXCHANGE.exchange_id,
        "program_sha256": program_hash(),
        "stress": dict(STRESS),
        "comparisons": list(COMPARISONS),
        "baseline": "A",
        "auto_promote": False,
        "primary_diagnostic": "K2_vs_A",
    }


def register(path, receipt, start, budget=30):
    now = registry.now_ms()
    plan = terms(start, budget, now, aa.verify(receipt, now))
    path = Path(path)
    if path.exists() or not path.parent.is_dir():
        raise ValueError("Use a new lock path in an existing directory")
    lock = {"terms": plan, "sha256": trial.digest(plan)}
    registry.reserve(lock)
    trial.exclusive(path, lock)
    return lock


def load(path, key):
    lock = json.loads(Path(path).read_text(encoding="utf-8"))
    p = lock["terms"]
    if (
        key != lock["sha256"]
        or key != trial.digest(p)
        or p.get("version") != g0_registry.VERSION
        or registry.registered(key) != p
    ):
        raise ValueError("G0 lock mismatch")
    if terms(p["start_ms"], p["budget_days"], p["created_ms"], p["aa_sha256"]) != p:
        raise ValueError("G0 program or configuration changed")
    return p


def review(path, key, day, db=None, journals=None):
    plan = load(path, key)
    history = g0_registry.history(key)
    for previous in history:
        if previous.get("day") == day:
            return previous
    start = plan["start_ms"]
    if history and history[-1]["status"] in g0_registry.FINAL:
        raise ValueError("G0 closed")
    if day != plan["milestones"][len(history)] or registry.now_ms() < start + day * DAY:
        raise ValueError("Unexpected or premature G0 checkpoint")
    if day == 30:
        # Feasibility is a decision about the frozen 28 days, not a new replay.
        if db or journals:
            raise ValueError("Day 30 reads the stored day-28 observation only")
        observation = history[-1]
        evidence = trial.digest(observation)
        attempt = g0_registry.claim(key, day, evidence)
        report = feasibility(observation["scenarios"], day == plan["budget_days"])
        report["observed_days"] = 28
    else:
        if not db or not journals:
            raise ValueError("Need a PAPER snapshot and journals")
        source, exchange = plan["source"], plan["exchange"]
        end = start + day * DAY
        prefixes = {
            start + r["day"] * DAY: r["journal_sha256"]
            for r in history
            if "journal_sha256" in r
        }
        with snapshot(db, fingerprint=True) as store:
            journal = Observations(
                journals,
                source["strategy"],
                source["policy"],
                exchange,
                start,
                end,
                checkpoints=prefixes,
                expected_identity=plan["identity"],
            )
            evidence = trial.digest(
                [day, store.snapshot_sha256, journal.fingerprint, journal.continuity]
            )
            attempt = g0_registry.claim(key, day, evidence)
            if journal.prefixes != prefixes:
                report = {"status": "stop", "reason": "journal_changed"}
            else:
                try:
                    report = blinded(
                        probe(store, journal, source, start, end, exchange), start, day
                    )
                except (ValueError, TypeError, KeyError, ArithmeticError, IndexError):
                    # Never echo a raw trade or exception into a G0 receipt.
                    report = {"status": "stop", "reason": "invalid_replay"}
                if day > 30 and report["status"] != "stop":
                    report.update(feasibility(report["scenarios"], True))
            report.update(
                observed_days=day,
                journal_sha256=journal.fingerprint,
                snapshot_sha256=store.snapshot_sha256,
            )
    report.update(
        day=day,
        trial_sha256=key,
        evidence=evidence,
        reviewed_ms=registry.now_ms(),
        auto_promote=False,
    )
    g0_registry.finish(key, attempt, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("register")
    create.add_argument("--aa", required=True)
    create.add_argument("--lock", required=True)
    create.add_argument("--start-ms", type=int, required=True)
    create.add_argument("--budget-days", type=int, default=30)
    check = commands.add_parser("review")
    check.add_argument("--day", type=int, required=True)
    check.add_argument("--lock", required=True)
    check.add_argument("--db")
    check.add_argument("--journal", action="append")
    for cmd in (check, commands.add_parser("history"), commands.add_parser("abort")):
        cmd.add_argument("--digest", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "register":
            receipt = json.loads(Path(args.aa).read_text(encoding="utf-8"))
            result = register(args.lock, receipt, args.start_ms, args.budget_days)
        elif args.action == "history":
            result = {"history": g0_registry.history(args.digest)}
        elif args.action == "abort":
            result = g0_registry.abort(args.digest)
        else:
            result = review(args.lock, args.digest, args.day, args.db, args.journal)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 3 if result.get("status") == "stop" else 0
    except (
        OSError,
        sqlite3.Error,
        KeyError,
        TypeError,
        IndexError,
        ValueError,
        AttributeError,
        ArithmeticError,
    ):
        # Do not include exceptions with potentially sensitive row data in CLI output.
        parser.error(
            "Invalid G0 input or storage error. Check the preserved files and registry."
        )


if __name__ == "__main__":
    raise SystemExit(main())
