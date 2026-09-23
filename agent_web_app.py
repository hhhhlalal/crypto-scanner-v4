"""
agent_web_app.py
================
Entrypoint to run the autonomous Wave Tracker Agent Web Dashboard.

Sử dụng:
    python agent_web_app.py
    python agent_web_app.py --port 8766 --capital 100
    python agent_web_app.py --no-browser
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
import webbrowser

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from aiohttp import web

from agent_wave_tracker import WaveTrackerAgent
from agent_web.server import create_agent_app
from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crypto Scanner Wave Tracker Agent Web App")
    parser.add_argument("--host", default="127.0.0.1", help="Host lắng nghe (mặc định: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8766, help="Port máy chủ web (mặc định: 8766)")
    parser.add_argument("--capital", type=float, default=None, help="Số vốn cố định khởi tạo (USDT)")
    parser.add_argument("--database", default=LEARNING.database_path, help="Đường dẫn file database SQLite")
    parser.add_argument("--no-browser", action="store_true", help="Không tự động mở trình duyệt")
    parser.add_argument("--version", action="version", version=f"Wave Tracker Web App {APP_VERSION}")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if not (1 <= args.port <= 65535):
        raise SystemExit("--port phải nằm trong khoảng 1..65535")

    capital = args.capital if args.capital is not None else float(PAPER_PORTFOLIO.initial_balance_usdt)
    agent = WaveTrackerAgent(capital=capital, database_path=args.database)

    app = create_agent_app(agent)
    url = f"http://{args.host}:{args.port}"

    print("=" * 80)
    print(f"🚀 CRYPTO SCANNER WAVE TRACKER AGENT WEB APP v{APP_VERSION}")
    print(f"🌐 Giao diện Web: {url}")
    print(f"💰 Vốn kiểm thử: {agent.capital:g} USDT | Tài khoản: {agent.portfolio.account_id}")
    print(f"📂 Cơ sở dữ liệu: {args.database}")
    print("🔒 Chế độ: PAPER TESTING / READ-ONLY & CAUSAL EXECUTION")
    print("💡 Nhấn Ctrl+C để dừng máy chủ web.")
    print("=" * 80)

    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    try:
        web.run_app(app, host=args.host, port=args.port, print=None)
    except KeyboardInterrupt:
        print("\nĐang tắt máy chủ Wave Tracker Agent...")
    finally:
        asyncio.run(agent.close())


if __name__ == "__main__":
    main()
