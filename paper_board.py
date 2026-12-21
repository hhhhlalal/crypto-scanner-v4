"""Mở Paper Position Board trực tiếp, không cần nhớ subcommand learning_cli.

Ví dụ:
    python paper_board.py
    python paper_board.py --watch
"""

from __future__ import annotations

import argparse
import time

from app_version import APP_VERSION
from config import LEARNING, PAPER_TRACKER
from learning.tracking.dashboard import format_paper_board_lines
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Paper Position Board")
    parser.add_argument("--watch", action="store_true", help="Tự làm mới liên tục")
    parser.add_argument("--interval-seconds", type=float, default=5.0)
    parser.add_argument(
        "--waiting-limit", type=int, default=PAPER_TRACKER.board_waiting_limit
    )
    parser.add_argument(
        "--position-limit", type=int, default=PAPER_TRACKER.board_position_limit
    )
    parser.add_argument(
        "--version", action="version", version=f"Crypto Scanner {APP_VERSION}"
    )
    args = parser.parse_args()
    if args.interval_seconds < 1:
        parser.error("--interval-seconds phải >= 1")
    if args.waiting_limit < 1 or args.position_limit < 1:
        parser.error("--waiting-limit và --position-limit phải >= 1")

    tracker = PaperTradeTracker(LearningStore(LEARNING.database_path), PAPER_TRACKER)
    try:
        from learning.paper_lab.registry import guard
        while True:
            guard()
            if args.watch:
                print("\033[2J\033[H", end="")
            print(f"Crypto Scanner v{APP_VERSION} | DB: {LEARNING.database_path}")
            board = tracker.active_board(
                waiting_limit=args.waiting_limit,
                position_limit=args.position_limit,
            )
            print("\n".join(format_paper_board_lines(board)), flush=True)
            if not args.watch:
                break
            time.sleep(args.interval_seconds)
    except KeyboardInterrupt:
        print("\nĐã dừng Paper Position Board.")


if __name__ == "__main__":
    main()
