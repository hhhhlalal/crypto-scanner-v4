"""Giai đoạn B · bước 1: kiểm tra môi trường trước khi chạy paper dài hạn.

Chỉ đọc dữ liệu công khai của Binance USD-M (thời gian sàn, exchangeInfo, bookTicker).
Không dùng khóa API, không gửi lệnh, không ghi vào cơ sở dữ liệu nào ngoài thư mục tạm.
In một JSON; mã thoát 0 khi mọi mục bắt buộc đạt, 1 khi có mục không đạt.

    python deploy/phase-b/check_env.py [--ws-seconds 10] [--output env.json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from time import monotonic

REST = "https://fapi.binance.com"
# Match ScalpExecutionService.stream_url in the public research collector.
WS = "wss://fstream.binance.com/public/stream"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
SCANNER_MARKERS = ("ops/service.py", "ops\\service.py", "main.py", "portfolio_research", "agent_wave_tracker")


def _get(path: str, timeout: float = 10.0):
    started = time.time()
    try:
        with urllib.request.urlopen(REST + path, timeout=timeout) as response:
            body = response.read()
            return response.status, json.loads(body), time.time() - started, None
    except urllib.error.HTTPError as error:
        return error.code, None, time.time() - started, f"HTTP {error.code}"
    except Exception as error:  # noqa: BLE001 - báo nguyên văn loại lỗi mạng
        return None, None, time.time() - started, type(error).__name__ + ": " + str(error)[:200]


def system_info() -> dict:
    info = {"os": platform.platform(), "python": sys.version.split()[0], "cpu_count": os.cpu_count()}
    try:
        import ccxt
        info["ccxt"] = ccxt.__version__
    except Exception as error:  # noqa: BLE001
        info["ccxt"] = f"missing: {type(error).__name__}"
    for module in ("aiohttp", "pandas", "numpy"):
        try:
            info[module] = __import__(module).__version__
        except Exception as error:  # noqa: BLE001
            info[module] = f"missing: {type(error).__name__}"
    info["sqlite"] = sqlite3.sqlite_version
    try:
        pages = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        info["ram_gib"] = round(pages / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        info["ram_gib"] = None
    usage = shutil.disk_usage(Path.cwd())
    info["disk_free_gib"] = round(usage.free / 2**30, 1)
    return info


def dns_check() -> dict:
    result = {}
    for host in ("fapi.binance.com", "fstream.binance.com"):
        try:
            result[host] = sorted({row[4][0] for row in socket.getaddrinfo(host, 443)})[:3]
        except OSError as error:
            result[host] = f"error: {error}"
    return result


def rest_check() -> dict:
    before = time.time() * 1000
    status, body, seconds, error = _get("/fapi/v1/time")
    after = time.time() * 1000
    out = {"time_status": status, "time_error": error, "time_seconds": round(seconds, 3)}
    if status == 200 and body:
        # Lệch đồng hồ ước theo điểm giữa của yêu cầu; dương nghĩa là máy chạy nhanh hơn sàn.
        out["clock_offset_ms"] = round((before + after) / 2 - body["serverTime"])
        out["round_trip_ms"] = round(after - before)
    status, body, seconds, error = _get("/fapi/v1/exchangeInfo")
    out["exchange_info_status"] = status
    out["exchange_info_error"] = error
    if status == 200 and body:
        contracts = {row["symbol"]: row for row in body.get("symbols", []) if row["symbol"] in SYMBOLS}
        out["contracts"] = {
            symbol: {"contractType": row.get("contractType"), "status": row.get("status"),
                     "marginAsset": row.get("marginAsset"),
                     "filters": sorted(f["filterType"] for f in row.get("filters", []))}
            for symbol, row in contracts.items()}
    return out


async def _ws(seconds: float) -> dict:
    import aiohttp

    counts = {symbol: 0 for symbol in SYMBOLS}
    lags = []
    stage = "connect"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as session:
            socket_ = await asyncio.wait_for(session.ws_connect(WS, heartbeat=20), timeout=20)
            try:
                stage = "subscribe"
                await asyncio.wait_for(socket_.send_json({
                    "method": "SUBSCRIBE",
                    "params": [symbol.lower() + "@bookTicker" for symbol in SYMBOLS],
                    "id": 1,
                }), timeout=5)
                stage = "observe"
                deadline = monotonic() + seconds
                while (remaining := deadline - monotonic()) > 0:
                    try:
                        message = await socket_.receive(timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    if message.type == aiohttp.WSMsgType.TEXT:
                        try:
                            payload = json.loads(message.data)
                            row = payload.get("data", payload) if isinstance(payload, dict) else None
                            if not isinstance(row, dict) or row.get("e") != "bookTicker" or row.get("s") not in counts:
                                continue
                            bid, ask, bid_qty, ask_qty = (float(row[k]) for k in ("b", "a", "B", "A"))
                            event_ms = int(row["E"])
                        except (ValueError, KeyError, TypeError, OverflowError):
                            continue
                        if not all(math.isfinite(v) and v > 0 for v in (bid, ask, bid_qty, ask_qty)):
                            continue
                        if ask < bid or event_ms <= 0:
                            continue
                        counts[row["s"]] += 1
                        lags.append(time.time() * 1000 - event_ms)
                    elif message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                          aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR):
                        raise ConnectionError(f"WebSocket ended during observation: {message.type.name}")
            finally:
                await socket_.close()
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "stage": stage, "error": type(error).__name__ + ": " + str(error)[:200],
                "quotes": counts}
    lags.sort()
    pick = (lambda q: round(lags[min(len(lags) - 1, int(q * len(lags)))])) if lags else (lambda q: None)
    return {"ok": all(counts.values()), "stage": stage, "quotes": counts, "seconds": seconds,
            "missing_symbols": [symbol for symbol, count in counts.items() if not count],
            "receive_lag_ms": {"p50": pick(.5), "p95": pick(.95), "p99": pick(.99)}}


def sqlite_check() -> dict:
    with tempfile.TemporaryDirectory() as folder:
        path, copy = Path(folder) / "probe.db", Path(folder) / "restore.db"
        # A connection's context manager ends the transaction, but does not
        # close the file. Release both handles before Windows deletes the folder.
        with closing(sqlite3.connect(path)) as source:
            with source:
                source.execute("PRAGMA journal_mode=WAL")
                source.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v TEXT)")
                source.executemany("INSERT INTO t VALUES (?, ?)", [(i, str(i)) for i in range(1000)])
            with closing(sqlite3.connect(copy)) as target:
                source.backup(target)
                rows = target.execute("SELECT COUNT(*), SUM(k) FROM t").fetchone()
                check = target.execute("PRAGMA integrity_check").fetchone()[0]
        return {"ok": rows == (1000, 499500) and check == "ok", "rows": rows[0], "integrity": check}


def running_scanners() -> list:
    found = []
    proc = Path("/proc")
    if not proc.exists():
        return ["not_checked: no /proc (Windows: dùng ops/windows.ps1 -Action Status)"]
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if "python" in command and any(marker in command for marker in SCANNER_MARKERS):
            found.append({"pid": int(entry.name), "command": command.strip()[:200]})
    return found


def persistence() -> dict:
    return {"systemd": Path("/run/systemd/system").is_dir(),
            "note": "Tiến trình chỉ sống qua lúc đóng terminal khi chạy bằng systemd, "
                    "Task Scheduler/ops/windows.ps1 hoặc tmux trên máy luôn bật."}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ws-seconds", type=float, default=10.0)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    report = {"checked_at_ms": int(time.time() * 1000), "system": system_info(), "dns": dns_check(),
              "rest": rest_check(), "websocket": asyncio.run(_ws(args.ws_seconds)),
              "sqlite": sqlite_check(), "running_scanners": running_scanners(),
              "persistence": persistence()}
    rest = report["rest"]
    contracts = rest.get("contracts", {})
    failures = []
    if rest.get("time_status") != 200:
        failures.append(f"rest_time:{rest.get('time_status') or rest.get('time_error')}")
    if abs(rest.get("clock_offset_ms") or 0) > 1000:
        failures.append("clock_offset_over_1000ms")
    if sorted(contracts) != sorted(SYMBOLS) or any(
            row["contractType"] != "PERPETUAL" or row["marginAsset"] != "USDT" for row in contracts.values()):
        failures.append("usdm_perpetual_not_confirmed")
    if not report["websocket"]["ok"]:
        failures.append("websocket_no_quotes")
    if not report["sqlite"]["ok"]:
        failures.append("sqlite_backup_restore")
    if any(isinstance(row, dict) for row in report["running_scanners"]):
        failures.append("scanner_already_running")
    report["failures"] = failures
    report["ok"] = not failures
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
