"""Paper account, trade history and position board commands."""

from __future__ import annotations

import time

from config import (
    PAPER_TRACKER,
)
from learning.cli.output import print_json as _print
from learning.store import LearningStore


def run_paper_command(args, store: LearningStore, parser) -> None:
    from learning.paper_trade_tracker import PaperTradeTracker

    tracker = PaperTradeTracker(store, PAPER_TRACKER)
    if args.command == "paper-update":
        _print({"update": tracker.update_active(), "status": tracker.status()})
    elif args.command == "paper-status":
        _print(tracker.status())
    elif args.command == "paper-trades":
        if args.limit < 1:
            parser.error("--limit phải >= 1")
        trades = tracker.list_trades(status=args.status, side=args.side, limit=args.limit)
        _print(
            {
                "count": len(trades),
                "trades": trades,
            }
        )
    elif args.command == "paper-events":
        _print(
            {
                "paper_trade_id": args.paper_trade_id,
                "events": tracker.events(args.paper_trade_id),
            }
        )
    elif args.command == "paper-account":
        tracker.portfolio.sync()
        payload = tracker.portfolio.snapshot()
        payload.pop("positions_by_trade_id", None)
        _print(payload)
    elif args.command == "paper-account-history":
        if args.limit < 1:
            parser.error("--limit phải >= 1")
        tracker.portfolio.sync()
        history = tracker.portfolio.history(args.limit)
        _print({"count": len(history), "trades": history})
    else:
        from learning.tracking.dashboard import format_paper_board_lines

        if args.waiting_limit < 1 or args.position_limit < 1:
            parser.error("--waiting-limit và --position-limit phải >= 1")
        if args.interval_seconds < 1:
            parser.error("--interval-seconds phải >= 1")
        try:
            while True:
                board = tracker.active_board(
                    waiting_limit=args.waiting_limit,
                    position_limit=args.position_limit,
                )
                if args.watch:
                    # ANSI clear + cursor home hoạt động trong VS Code
                    # PowerShell/Windows Terminal, không sinh log lặp.
                    print("\033[2J\033[H", end="")
                print("\n".join(format_paper_board_lines(board)), flush=True)
                if not args.watch:
                    break
                time.sleep(args.interval_seconds)
        except KeyboardInterrupt:
            print("\nĐã dừng Paper Position Board.")
