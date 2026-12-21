"""Màn hình riêng chỉ hiển thị tổng tài sản paper giả định.

Chạy:
    python paper_account.py
    python paper_account.py --watch
"""

from __future__ import annotations

import argparse
import time

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO
from learning.tracking.dashboard import format_paper_account_lines
from learning.paper_portfolio import PaperPortfolio
from learning.store import LearningStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Paper Account — tài sản giả định")
    parser.add_argument("--watch", action="store_true", help="Tự làm mới liên tục")
    parser.add_argument("--interval-seconds", type=float, default=5.0)
    parser.add_argument(
        "--version", action="version", version=f"Crypto Scanner {APP_VERSION}"
    )
    args = parser.parse_args()
    if args.interval_seconds < 1:
        parser.error("--interval-seconds phải >= 1")

    portfolio = PaperPortfolio(
        LearningStore(LEARNING.database_path), PAPER_PORTFOLIO
    )
    try:
        from learning.paper_lab.registry import guard
        while True:
            guard()
            if args.watch:
                print("\033[2J\033[H", end="")
            # Chỉ đồng bộ lifecycle đã có trong SQLite; không gọi sàn, không
            # đặt lệnh và có thể gọi lặp mà không cộng PnL hai lần.
            portfolio.sync()
            print(f"Crypto Scanner v{APP_VERSION} | DB: {LEARNING.database_path}")
            print("=" * 100)
            print("\n".join(format_paper_account_lines(portfolio.snapshot())), flush=True)
            print("=" * 100)
            if not args.watch:
                break
            time.sleep(args.interval_seconds)
    except KeyboardInterrupt:
        print("\nĐã dừng Paper Account.")


if __name__ == "__main__":
    main()
