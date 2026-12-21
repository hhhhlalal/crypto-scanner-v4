"""Linux deployment entry point: preflight, run, status. No exchange calls in checks."""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app_version import APP_VERSION
from ops.runtime import RuntimeSession, inspect_status, process_identity


def prepare_environment(env_file, state_dir):
    from dotenv import load_dotenv
    if not Path(env_file).is_file():
        raise ValueError("Missing environment file")
    load_dotenv(env_file, override=True, interpolate=False)
    # Avoid discovery of an unrelated .env through config's compatibility loader.
    os.environ["SCANNER_SKIP_DOTENV"] = "1"
    os.chdir(state_dir)


def preflight():
    if sys.version_info < (3, 10) or sys.version_info >= (3, 14):
        raise ValueError("Use Python 3.10 through 3.13; Ubuntu 24.04 Python 3.12 recommended")
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise ValueError("Service deployment requires Linux x86_64/aarch64")
    for name in ("ccxt.async_support", "aiohttp", "numpy", "pandas", "pandas_ta_classic",
                 "lightgbm", "sklearn", "dotenv", "loguru", "packaging"):
        importlib.import_module(name)
    from config import LEARNING, ECONOMIC_LEARNING, TRAINING_APP
    from utils.paths import log_dir
    # Confine mutable artifacts to the persistent state directory.
    base = Path.cwd().resolve()
    paths = [LEARNING.database_path, LEARNING.active_model_path, LEARNING.candidate_dir,
             ECONOMIC_LEARNING.active_fill_model_path, ECONOMIC_LEARNING.active_profit_model_path,
             log_dir()]
    for raw in paths:
        target = Path(raw).resolve()
        if not target.is_relative_to(base):
            raise ValueError("Deployment data paths must stay inside state-dir")
        if target.exists() and not os.access(target, os.W_OK):
            raise ValueError("Existing artifact is not writable by service user")
        parent = target if target.is_dir() else target.parent
        while not parent.exists():
            parent = parent.parent
        with tempfile.TemporaryFile(dir=parent):
            pass
    database = Path(LEARNING.database_path).resolve()
    if database.exists():
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite quick_check failed")
        finally:
            connection.close()
    return {
        "status": "ready", "version": APP_VERSION, "architecture": platform.machine(),
        "python": platform.python_version(), "database": "existing" if database.exists() else "new",
        "disk_free_bytes": shutil.disk_usage(base).free,
        "dashboard_loopback": TRAINING_APP.host in {"127.0.0.1", "::1", "localhost"},
        "scope": "local dependencies/config/storage only; exchange, saved models and load not verified",
    }


def sample_process(pid, seconds):
    """One CPU core = 100%; report measured RSS, not a VPS sizing promise."""
    identity = process_identity(pid)
    def read():
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12]), int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
    ticks, _ = read()
    started = time.monotonic()
    time.sleep(seconds)
    end_ticks, rss = read()
    if process_identity(pid) != identity:
        raise ValueError("Process changed during sample")
    cpu = 100 * (end_ticks - ticks) / os.sysconf("SC_CLK_TCK") / (time.monotonic() - started)
    return {"cpu_percent_one_core": round(cpu, 1), "rss_bytes": rss}


def launch_web():
    from agent_web_app import main as web_main
    return web_main()


def launch_board():
    from paper_board import main as board_main
    sys.argv = [sys.argv[0], "--watch", "--interval-seconds", "5"]
    return board_main()


def launch_account():
    """One read transaction. Never construct LearningStore, sync or migrate here."""
    os.environ["LOG_FILE_ENABLED"] = "false"
    from config import LEARNING, PAPER_PORTFOLIO
    from ops.paper_snapshot import read_snapshot
    from learning.paper_lab.registry import guard
    guard()
    result = read_snapshot(LEARNING.database_path, PAPER_PORTFOLIO.account_id)
    print(json.dumps(result, allow_nan=False))
    return 0 if result["ledger"]["ok"] else 2


def launch_scanner():
    import asyncio
    from main import run_forever
    return asyncio.run(run_forever())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="menu",
        choices=("preflight", "run", "status", "web", "board", "account", "scanner", "menu"),
        help="Hành động dịch vụ: web, board, account, scanner, status, run, preflight, menu",
    )
    parser.add_argument("--env-file", default="/etc/crypto-scanner/scanner.env")
    parser.add_argument("--state-dir", default="/var/lib/crypto-scanner")
    parser.add_argument("--runtime-dir", default="/run/crypto-scanner")
    parser.add_argument("--stale-seconds", type=float, default=900)
    parser.add_argument("--startup-seconds", type=float, default=900)
    parser.add_argument("--sample-seconds", type=int, choices=range(1, 11))
    args = parser.parse_args(argv)

    if args.action == "menu":
        print("=" * 64)
        print(f"🚀 Crypto Scanner Cross-Platform Service Manager v{APP_VERSION}")
        print("=" * 64)
        print("1) web     - Unified Web Application (Port 8766)")
        print("2) board   - Paper Position Board (Live Watcher)")
        print("3) account - Paper Account (read-only snapshot)")
        print("4) scanner - Main Scanner Engine Loop")
        print("5) status  - Check System & Database Status")
        print("=" * 64)
        try:
            choice = input("Chọn dịch vụ cần chạy [1-5 / action] (mặc định: web): ").strip().lower()
            if not choice:
                choice = "web"
            mapping = {"1": "web", "2": "board", "3": "account", "4": "scanner", "5": "status"}
            args.action = mapping.get(choice, choice)
        except (EOFError, KeyboardInterrupt):
            return 0

    if args.action == "web":
        return launch_web()
    if args.action == "board":
        return launch_board()
    if args.action == "account":
        if Path(args.env_file).is_file():
            prepare_environment(args.env_file, args.state_dir)
        elif sys.platform == "linux" and Path(args.runtime_dir).exists():
            print(json.dumps({"status": "error", "reason": "missing_service_env"}))
            return 2
        return launch_account()
    if args.action == "scanner":
        return launch_scanner()

    try:
        if args.action == "status":
            if Path(args.runtime_dir).exists():
                result, code = inspect_status(args.runtime_dir, args.stale_seconds, args.startup_seconds)
                if args.sample_seconds and "pid" in result:
                    try:
                        result.update(sample_process(result["pid"], args.sample_seconds))
                        # Re-evaluate after sampling so a stopped process cannot report healthy.
                        latest, code = inspect_status(args.runtime_dir, args.stale_seconds, args.startup_seconds)
                        result.update(latest)
                    except (OSError, ValueError, IndexError):
                        result.update(status="unknown", reason="process_changed_during_sample")
                        code = 2
                print(json.dumps(result))
                return code

            # Local fallback for non-systemd environments (Windows/macOS/Local)
            from config import LEARNING
            db_path = Path(LEARNING.database_path)
            local_res = {
                "status": "local_ready",
                "version": APP_VERSION,
                "platform": sys.platform,
                "database": str(db_path),
                "database_exists": db_path.exists(),
            }
            print(json.dumps(local_res))
            return 0

        prepare_environment(args.env_file, args.state_dir)
        if args.action == "preflight":
            print(json.dumps(preflight()))
            return 0
        with RuntimeSession(args.runtime_dir, APP_VERSION):
            preflight()
            import asyncio
            from main import run_forever
            asyncio.run(run_forever())
        return 0
    except BlockingIOError:
        print(json.dumps({"status": "blocked", "reason": "scanner_already_running"}))
        return 73
    except Exception as exc:
        # Never echo environment values, URLs, credentials or database contents.
        print(json.dumps({"status": "error", "error_type": type(exc).__name__,
                          "reason": "check_local_config_dependencies_and_permissions"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
