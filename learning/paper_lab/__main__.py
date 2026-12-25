"""Offline PAPER experiments. All account writes are confined to temporary backups."""

import argparse
import json
import sqlite3
import time
from pathlib import Path

from config import EXCHANGE, LEARNING, TRADE_LIFECYCLE
from learning.wave.snapshot import snapshot

from . import registry, trial
from .books import PAIRS, run_books
from .journal import DAY, Observations


def arguments():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="action", required=True)
    commands.add_parser("periods")
    health = commands.add_parser("health")
    health.add_argument("--db", required=True)
    preflight = commands.add_parser("preflight", help="Read-only checks on a static PAPER archive")
    preflight.add_argument("--directory", required=True)
    preflight.add_argument("--start-ms", type=int, required=True)
    preflight.add_argument("--end-ms", type=int, required=True)
    preflight.add_argument("--budget-days", type=int, default=30)
    preflight.add_argument("--journal-max-mib", type=int)
    preflight.add_argument("--storage-dir")
    preflight.add_argument("--paper-growth-mib-day", type=int, default=0)
    for action in ("restore-lock", "export-result"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--digest", required=True)
        cmd.add_argument("--output", required=True)
    backup = commands.add_parser("archive")
    backup.add_argument("--db", required=True)
    backup.add_argument("--journal", required=True)
    backup.add_argument("--directory", required=True)
    check = commands.add_parser("verify-archive")
    check.add_argument("--directory", required=True)
    check.add_argument("--restore-to")
    for name in ("register", "quality", "evaluate", "report", "ml", "cache"):
        parser = commands.add_parser(name)
        if name != "register":
            parser.add_argument("--db", required=True)
        if name not in ("register", "cache"):
            parser.add_argument("--journal", action="append", required=name != "report")
        if name in ("quality", "evaluate", "register"):
            parser.add_argument("--lock", required=True)
            if name != "register":
                parser.add_argument("--digest", required=True)
        if name in ("register", "report", "ml", "cache"):
            parser.add_argument("--start-ms", type=int, required=True)
            parser.add_argument("--end-ms", type=int, required=True)
        if name in ("register", "report"):
            parser.add_argument(
                "--daily-cost", type=float, required=name == "register", default=0.0
            )
        if name == "register":
            parser.add_argument("--min-lift", type=float, required=True)
        if name == "report":
            parser.add_argument("--only", choices=PAIRS)
            parser.add_argument("--stress", action="store_true")
        if name in ("report", "ml"):
            parser.add_argument("--strategy", default=LEARNING.strategy_version)
            parser.add_argument("--policy", default=TRADE_LIFECYCLE.policy_version)
        if name == "cache":
            parser.add_argument("--cycles", type=int, default=24)
            parser.add_argument("--symbols", type=int, default=8)
    return root


def run(args, now):
    exchange = EXCHANGE.exchange_id
    action = args.action
    if action == "periods":
        return {"periods": registry.periods()}
    if action == "preflight":
        from .preflight import report

        return report(
            args.directory, args.start_ms, args.end_ms, now,
            budget_days=args.budget_days, limit_mib=args.journal_max_mib,
            storage_dir=args.storage_dir, growth_mib=args.paper_growth_mib_day,
        )
    if action == "health":
        from .health import operational
        with snapshot(args.db, fingerprint=True) as store, store._connect() as db:
            return dict(operational(db, now), snapshot_sha256=store.snapshot_sha256)
    if action in ("restore-lock", "export-result"):
        plan = registry.registered(args.digest)
        if trial.digest(plan) != args.digest:
            raise ValueError("Registry digest mismatch")
        value = ({"terms": plan, "sha256": args.digest} if action == "restore-lock"
                 else registry.result(args.digest))
        trial.exclusive(args.output, value)
        return {"written": args.output, "sha256": args.digest}
    if action == "archive":
        from .archive import archive

        return archive(args.db, args.journal, args.directory, now)
    if action == "verify-archive":
        from .archive import verify_archive

        return verify_archive(args.directory, args.restore_to)
    if action == "register":
        return trial.register(
            args.lock,
            start=args.start_ms,
            end=args.end_ms,
            lift=args.min_lift,
            exchange=exchange,
            opex=args.daily_cost,
            now=now,
        )
    if action in ("evaluate", "quality"):
        plan = trial.load(args.lock, args.digest)
        start, end = plan["start_ms"], plan["end_ms"]
        if action == "quality":
            end = start + 14 * DAY
        if now < end:
            raise ValueError("Observation window still open")
        receipt = Path(args.lock).with_name(args.digest + ".result.json")
        if action == "evaluate" and receipt.exists():
            raise ValueError("Review already recorded")
        strategy, policy = plan["source"]["strategy"], plan["source"]["policy"]
        exchange, expense = plan["exchange"], plan["daily_cost"]
    else:
        start, end = args.start_ms, args.end_ms
        if not 0 <= start < end <= now:
            raise ValueError("Expected a historical window in milliseconds")
        if action in ("report", "ml"):
            registry.guard_replay(start, end)
        if action != "cache":
            strategy, policy = args.strategy, args.policy
        expense = getattr(args, "daily_cost", 0.0)
    with snapshot(args.db, fingerprint=True) as store:
        if action == "cache":
            from .experiments import benchmark

            with store._connect() as conn:
                return benchmark(
                    conn, start, end, cycles=args.cycles, limit=args.symbols
                )
        journal = (
            Observations(
                args.journal,
                strategy,
                policy,
                exchange,
                start,
                end,
                features=action == "ml",
            )
            if args.journal
            else None
        )
        if action == "ml":
            from .experiments import ml

            return ml(store, journal, start, end, strategy, policy, exchange=exchange)

        def replay(stress):
            return run_books(
                store,
                journal,
                strategy,
                policy,
                start,
                end,
                expense,
                stress=stress,
                only=getattr(args, "only", None),
                exchange=exchange,
            )

        if action == "evaluate":
            evidence = trial.digest([store.snapshot_sha256, journal.fingerprint, journal.continuity])
            attempt = registry.claim(args.digest, evidence)
        result = replay(getattr(args, "stress", False))
        if action == "quality":
            return trial.quality(result)
        if action == "report":
            return dict(result, snapshot_sha256=store.snapshot_sha256)
        stress = replay(True)
        final = dict(
            trial.evaluate(plan, result, stress),
            snapshot_sha256=store.snapshot_sha256,
            trial_sha256=args.digest,
            reviewed_ms=now,
            base=result,
            stress=stress,
        )
        registry.finish(args.digest, attempt, final)
        trial.exclusive(receipt, final)
        return {
            "receipt": str(receipt),
            "verdicts": final["verdicts"],
            "calibration": final["calibration"],
            "auto_promote": False,
        }


def main(argv=None):
    parser = arguments()
    args = parser.parse_args(argv)
    try:
        print(
            json.dumps(run(args, time.time_ns() // 1000000), allow_nan=False, indent=2)
        )
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
