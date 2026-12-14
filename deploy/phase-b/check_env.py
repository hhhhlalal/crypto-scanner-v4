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
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from time import monotonic

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    os.environ.setdefault("SCANNER_SKIP_DOTENV", "1")

REST = "https://fapi.binance.com"
# Match ScalpExecutionService.stream_url in the public research collector.
WS = "wss://fstream.binance.com/public/stream"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
SCANNER_MARKERS = ("ops.local_system", "ops.service", "ops.phase_b_session", "ops/service.py", "ops\\service.py", "main.py", "portfolio_research", "agent_wave_tracker")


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
    # A slow response cannot distinguish network delay from clock skew.
    # Retry uncertain samples only, then keep the tightest interval.
    samples = []
    for _ in range(3):
        before = time.time() * 1000
        start = monotonic()
        status, body, seconds, error = _get("/fapi/v1/time")
        after = time.time() * 1000
        elapsed = (monotonic() - start) * 1000
        out = {"time_status": status, "time_error": error, "time_seconds": round(seconds, 3)}
        stamp = body.get("serverTime") if isinstance(body, dict) else None
        if status != 200 or type(stamp) is not int or stamp <= 0:
            break
        if after < before or abs(after - before - elapsed) > 100:
            out["time_error"] = "local_clock_changed"
            break
        offset = (before + after) / 2 - stamp
        radius = (after - before) / 2
        out.update(clock_offset_ms=round(offset, 2), round_trip_ms=round(2 * radius, 2),
                   clock_bound_ms=math.ceil(abs(offset) + radius))
        samples.append(out)
        if abs(offset) + radius <= 1000:
            break
    if out.get("clock_bound_ms", 0) > 1000:
        out = min(samples, key=lambda row: row["round_trip_ms"])
    out["clock_samples"] = len(samples)
    status, body, seconds, error = _get("/fapi/v1/exchangeInfo")
    out["exchange_info_status"] = status
    out["exchange_info_error"] = error
    if status == 200 and isinstance(body, dict) and isinstance(body.get("symbols"), list):
        contracts = {row["symbol"]: row for row in body["symbols"]
                     if isinstance(row, dict) and row.get("symbol") in SYMBOLS}
        out["contracts"] = {
            symbol: {"contractType": row.get("contractType"), "status": row.get("status"),
                     "marginAsset": row.get("marginAsset"),
                     "filters": sorted(f["filterType"] for f in (row.get("filters") or [])
                                       if isinstance(f, dict) and isinstance(f.get("filterType"), str))}
            for symbol, row in contracts.items()}
    return out


async def _ws(seconds: float) -> dict:
    import aiohttp

    from ops.research_capture import book_event

    contracts = {symbol: symbol.removesuffix("USDT") + "/USDT" for symbol in SYMBOLS}
    counts = dict.fromkeys(SYMBOLS, 0)
    rejected = dict.fromkeys(SYMBOLS, 0)
    previous = {}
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
                            received = int(time.time() * 1000)
                            quote = book_event(row, contracts, received)
                        except (ValueError, KeyError, TypeError, OverflowError):
                            continue
                        symbol = row["s"]
                        seq, stamp = previous.get(symbol, (0, 0))
                        if (not quote or quote["update_id"] <= seq
                                or not stamp <= quote["event_ms"] <= received):
                            rejected[symbol] += 1
                            continue
                        previous[symbol] = (quote["update_id"], quote["event_ms"])
                        counts[symbol] += 1
                        lags.append(received - quote["event_ms"])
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
    return {"ok": all(counts.values()) and not any(rejected.values()), "stage": stage,
            "quotes": counts, "rejected_quotes": rejected, "seconds": seconds,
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
    if os.name == "nt":
        # Only return matching PIDs. Never emit a process command line or secrets.
        query = r"""
        $ErrorActionPreference = "Stop"
        Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" |
          Where-Object { $_.CommandLine -match 'ops\.(local_system|service|phase_b_session)|ops[\\/]service\.py|agent_wave_tracker|portfolio_research|\bmain\.py\b' } |
          ForEach-Object { $_.ProcessId }
        """
        try:
            output = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
                                    capture_output=True, check=True, timeout=15)
            return [{"pid": int(pid)} for pid in output.stdout.split()]
        except (OSError, ValueError, subprocess.SubprocessError):
            return ["not_checked: windows_process_query_failed"]
    if not proc.is_dir():
        return ["not_checked: no process list"]
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            args = (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if Path(args[0]).name.startswith("python") and any(
                arg == marker or arg.endswith("/" + marker) or arg.endswith("/" + marker + ".py")
                or arg == marker + ".py" for arg in args[1:] for marker in SCANNER_MARKERS):
            found.append({"pid": int(entry.name)})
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
    if not math.isfinite(args.ws_seconds) or args.ws_seconds < 0:
        parser.error("--ws-seconds must be finite and non-negative")
    report = {"checked_at_ms": int(time.time() * 1000), "system": system_info(), "dns": dns_check(),
              "rest": rest_check(), "websocket": asyncio.run(_ws(args.ws_seconds)),
              "sqlite": sqlite_check(), "running_scanners": running_scanners(),
              "persistence": persistence()}
    rest = report["rest"]
    contracts = rest.get("contracts", {})
    failures = []
    if rest.get("time_status") != 200:
        failures.append(f"rest_time:{rest.get('time_status') or rest.get('time_error')}")
    elif "clock_bound_ms" not in rest:
        failures.append("clock_not_measured")
    elif abs(rest["clock_offset_ms"]) - rest["round_trip_ms"] / 2 > 1000:
        failures.append("clock_offset_over_1000ms")
    elif rest["clock_bound_ms"] > 1000:
        failures.append("clock_uncertain")
    if sorted(contracts) != sorted(SYMBOLS) or any(
            row["contractType"] != "PERPETUAL" or row["marginAsset"] != "USDT"
            or row["status"] != "TRADING" for row in contracts.values()):
        failures.append("usdm_perpetual_not_confirmed")
    if not report["websocket"]["ok"]:
        failures.append("websocket_invalid_quotes" if any(report["websocket"].get("rejected_quotes", {}).values())
                        else "websocket_no_quotes")
    if not report["sqlite"]["ok"]:
        failures.append("sqlite_backup_restore")
    if any(isinstance(row, dict) for row in report["running_scanners"]):
        failures.append("scanner_already_running")
    if any(isinstance(row, str) for row in report["running_scanners"]):
        failures.append("scanner_status_unknown")
    if any(str(value).startswith("missing:") for value in report["system"].values()):
        failures.append("missing_dependency")
    report["failures"] = failures
    report["ok"] = not failures
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
