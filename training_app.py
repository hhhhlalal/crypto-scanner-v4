"""Launch the local browser dashboard for daily paper-training operations."""

from __future__ import annotations

import argparse
import threading
import webbrowser

from app_version import APP_VERSION
from config import LEARNING, TRAINING_APP


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crypto Scanner Training App")
    parser.add_argument("--host", default=TRAINING_APP.host)
    parser.add_argument("--port", type=int, default=TRAINING_APP.port)
    parser.add_argument("--database", default=LEARNING.database_path)
    parser.add_argument(
        "--no-browser", action="store_true", help="Không tự mở trình duyệt"
    )
    parser.add_argument(
        "--version", action="version", version=f"Crypto Scanner {APP_VERSION}"
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if not 1 <= args.port <= 65_535:
        raise SystemExit("--port phải nằm trong 1..65535")

    try:
        from aiohttp import web
        from app_dashboard.service import DashboardService
        from app_dashboard.web import create_web_app
    except ImportError as exc:
        raise SystemExit(
            "Thiếu aiohttp. Hãy chạy: pip install -r requirements.txt"
        ) from exc

    service = DashboardService(
        args.database,
        cache_seconds=TRAINING_APP.cache_seconds,
        refresh_seconds=TRAINING_APP.refresh_seconds,
    )
    app = create_web_app(service)
    browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{browser_host}:{args.port}"
    print("=" * 72)
    print(f"Crypto Scanner Training App {APP_VERSION}")
    print(f"Dashboard: {url}")
    print(f"Database: {args.database}")
    print("Chế độ: PAPER / READ-ONLY — không đặt lệnh thật")
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        print("CẢNH BÁO: host hiện có thể truy cập từ thiết bị khác trong mạng.")
    print("Nhấn Ctrl+C để dừng.")
    print("=" * 72)

    if not args.no_browser:
        timer = threading.Timer(1.0, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()
    web.run_app(app, host=args.host, port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
