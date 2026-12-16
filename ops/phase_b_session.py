"""Collect one public BTC/ETH stream or replay a sealed session into isolated ledgers."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import sqlite3
import subprocess


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("directory", type=Path)
    capture.add_argument("--seconds", type=int, default=60)
    capture.add_argument("--part-events", type=int, default=50_000)
    capture.add_argument("--max-events", type=int, default=2_000_000)
    replay = commands.add_parser("replay")
    replay.add_argument("directory", type=Path)
    replay.add_argument("--output", required=True, type=Path)
    replay.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)

    from learning.research.cohort import encode
    from ops.capture_quality import audit_capture

    try:
        if args.action == "capture":
            from ops.research_capture import capture_public_market
            asyncio.run(capture_public_market(
                args.directory, ["BTC/USDT", "ETH/USDT"], duration_seconds=args.seconds,
                max_events=args.max_events, part_events=args.part_events))
            quality = audit_capture(args.directory)
            print(encode(quality))
            return int(quality["status"] != "replay_input_only")
        from learning.capture.session_replay import replay_session
        report = replay_session(args.directory, args.output, resume=args.resume)
        print(encode(dict(source=report["quality"]["status"], report_hash=report["report_hash"],
                          ledgers=len(report["ledgers"]), reconciled=report["reconciled"],
                          eligible_for_economic_evidence=False, blocking_reasons=report["blocking_reasons"])))
        return 0
    except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError,
            sqlite3.Error, subprocess.SubprocessError) as error:
        print(encode(dict(status="blocked", error=type(error).__name__, reason=str(error),
                          eligible_for_economic_evidence=False)))
        return 1


if __name__ == "__main__":
    os.environ["SCANNER_SKIP_DOTENV"] = "1"
    for key in ("NTFY_ENABLED", "LEARNING_AUTO_TRAIN", "LEARNING_AUTO_PROMOTE",
                "META_LABEL_AUTO_TRAIN", "ECONOMIC_AUTO_TRAIN", "ECONOMIC_AUTO_PROMOTE_SHADOW",
                "ACTIVE_LEARNING_TRAINING_ENABLED"):
        os.environ[key] = "false"
    raise SystemExit(main())
