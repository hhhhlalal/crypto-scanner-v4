#!/usr/bin/env python3
"""Self-contained forward paper trial: 20-day time-series momentum on USD-M perpetuals.

Paper only. It reads public archives on data.binance.vision, records the rule's
target weights, and keeps a ledger of what those paper positions would have
earned after fees, slippage and real funding. It sends no orders, uses no API
key and needs only the Python 3 standard library.

    python3 paper_momentum.py [--dir DIR]

Run it once or several times a day; every run is safe to repeat.

How a run works
1. Download the newest published daily candles (1d for the signal, 1h for fill
   prices) and the monthly funding files. Files are checked against their
   SHA-256 checksum. data.binance.vision publishes a day's file roughly 10 to 18
   hours after that day ends, so the newest signal day is usually 1 to 2 days old.
2. Signal: for the newest day L with closes for the basket, weight each coin
   sign(close_L / close_{L-20} - 1) / n. A decision is recorded once per signal
   day, with the time it was recorded. Days are never backfilled.
3. Paper fill: the open of the first 1h candle that starts at or after the
   moment the decision was recorded plus a fixed latency (``latency_ms``,
   default one minute). A decision at 11:37 fills at the 12:00 open, never at a
   price from before the decision. That candle is published a day or so later,
   so a fill is "pending" until then.
4. Ledger: from one fill to the next, P&L = weights x price change, minus
   (fee + slippage) x traded weight, minus funding paid by longs / plus funding
   received by shorts. Funding comes from monthly files, so the current
   month's funding is "pending" until early next month.

Everything is rebuilt from decisions.csv and the cached data on each run, so
repeating a run changes nothing unless new data arrived.

The trial's settings are locked in trial_lock.json at the first decision. A run
whose config.json no longer matches the lock records nothing; start a new
trial in a new folder instead. A folder whose decisions were recorded by
version 1 (fill at the top of the decision's own hour, a price from before the
decision) keeps its ledger but records no new decisions.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = 2
FILL_RULE = "open_of_first_1h_bar_starting_at_or_after_decision_plus_latency"
DEFAULT_LATENCY_MS = 60_000
BASE = "https://data.binance.vision/data/futures/um"
DAY_MS = 86_400_000
HOUR_MS = 3_600_000
DEFAULT_CONFIG = {
    "trial_id": "tsmom20",
    "lookback_days": 20,
    "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT",
                "AVAXUSDT", "LINKUSDT", "LTCUSDT", "DOTUSDT", "TRXUSDT", "BCHUSDT", "SUIUSDT",
                "NEARUSDT", "AAVEUSDT", "UNIUSDT", "FILUSDT", "ATOMUSDT", "APTUSDT"],
    "fee_bps_per_side": 5.0,
    "slippage_bps_per_side": 2.0,
    "min_symbols_for_signal": 18,
    "reference_start": "2026-01-01",
    "note": "Do not edit a running trial. Start a new trial_id in a new folder instead.",
}


# --------------------------------------------------------------------------- utils
def utc_day(ms: int) -> dt.date:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date()


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)


def iso(ms: Optional[int]) -> str:
    return "" if ms is None else dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def http_fetch(url: str, retries: int = 3) -> Optional[bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "paper-momentum/1"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code < 500 or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(2 * (attempt + 1) + random.random())
    return None


def verified_rows(fetch, url: str) -> Optional[List[List[str]]]:
    payload = fetch(url)
    if payload is None:
        return None
    checksum = fetch(url + ".CHECKSUM")
    if checksum:
        expected = checksum.decode("ascii", "replace").split()[0].strip().lower()
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ValueError(f"checksum mismatch: {url}")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = [n for n in archive.namelist() if n.endswith(".csv")]
        text = archive.read(names[0]).decode("utf-8", "replace") if names else ""
    rows = [row for row in csv.reader(io.StringIO(text)) if row]
    if rows and rows[0][0].strip()[:1] and not rows[0][0].strip()[:1].isdigit():
        rows = rows[1:]
    return rows


def epoch_ms(value: str) -> int:
    number = int(float(value))
    return number // 1000 if number > 10 ** 14 else number


def _next_month(day: dt.date) -> dt.date:
    return dt.date(day.year + (day.month == 12), 1 if day.month == 12 else day.month + 1, 1)


def _days(start: dt.date, end: dt.date) -> List[str]:
    """ISO days from start up to the day before end."""
    out, day = [], start
    while day < end:
        out.append(day.isoformat())
        day += dt.timedelta(days=1)
    return out


# --------------------------------------------------------------------------- data cache
class Cache:
    """Per-symbol CSV caches plus a record of which archive files were read."""

    def __init__(self, root: Path, fetch=http_fetch, workers: int = 8):
        self.root = root
        self.data = root / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.fetch = fetch
        self.workers = workers
        self.index_path = self.data / "fetched.json"
        self.fetched = set(json.loads(self.index_path.read_text())) if self.index_path.exists() else set()

    def _path(self, symbol: str, kind: str) -> Path:
        return self.data / f"{symbol}_{kind}.csv"

    def load(self, symbol: str, kind: str) -> Dict[int, float]:
        path = self._path(symbol, kind)
        if not path.exists():
            return {}
        with path.open() as handle:
            return {int(row[0]): float(row[1]) for row in csv.reader(handle) if row}

    def _merge(self, symbol: str, kind: str, values: Dict[int, float]) -> None:
        merged = self.load(symbol, kind)
        merged.update(values)
        tmp = self._path(symbol, kind).with_suffix(".tmp")
        with tmp.open("w", newline="") as handle:
            writer = csv.writer(handle)
            for key in sorted(merged):
                writer.writerow([key, repr(merged[key])])
        os.replace(tmp, self._path(symbol, kind))

    def _download(self, jobs: List[Tuple[str, str, str, str]]) -> int:
        """jobs: (symbol, kind, url, key). Returns files read."""
        todo = [job for job in jobs if job[3] not in self.fetched]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            results = list(pool.map(lambda job: verified_rows(self.fetch, job[2]), todo))
        read = 0
        for (symbol, kind, _url, key), rows in zip(todo, results):
            if rows is None:
                continue  # not published yet; tried again next run
            values: Dict[int, float] = {}
            for row in rows:
                if kind == "funding" and len(row) >= 3:
                    values[int(round(epoch_ms(row[0]) / 60_000) * 60_000)] = float(row[2])
                elif kind == "1d" and len(row) >= 5:
                    values[epoch_ms(row[0])] = float(row[4])  # close
                elif kind == "1h" and len(row) >= 2:
                    values[epoch_ms(row[0])] = float(row[1])  # open
            self._merge(symbol, kind, values)
            self.fetched.add(key)
            read += 1
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(sorted(self.fetched)))
        os.replace(tmp, self.index_path)
        return read

    def update(self, symbols: Sequence[str], today: dt.date, signal_since: dt.date,
               hourly_since: Optional[dt.date], funding_since: dt.date) -> int:
        """Queue every archive file not read yet; missing (unpublished) files are retried next run."""
        jobs = []
        # Daily files for the last ~2 months (a monthly file appears only after its month ends),
        # monthly files before that.
        daily_from = max(signal_since, (today - dt.timedelta(days=62)).replace(day=1))
        for symbol in symbols:
            month = signal_since.replace(day=1)
            while month < daily_from:
                period = f"{month:%Y-%m}"
                jobs.append((symbol, "1d", f"{BASE}/monthly/klines/{symbol}/1d/{symbol}-1d-{period}.zip",
                             f"{symbol}|1d|{period}"))
                month = _next_month(month)
            for day in _days(daily_from, today):
                jobs.append((symbol, "1d", f"{BASE}/daily/klines/{symbol}/1d/{symbol}-1d-{day}.zip",
                             f"{symbol}|1d|{day}"))
            if hourly_since is not None:
                for day in _days(hourly_since, today):
                    jobs.append((symbol, "1h", f"{BASE}/daily/klines/{symbol}/1h/{symbol}-1h-{day}.zip",
                                 f"{symbol}|1h|{day}"))
            month = funding_since.replace(day=1)
            while month < today.replace(day=1):
                period = f"{month:%Y-%m}"
                jobs.append((symbol, "funding",
                             f"{BASE}/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{period}.zip",
                             f"{symbol}|funding|{period}"))
                month = _next_month(month)
        return self._download(jobs)

    def funding_covered_until(self, symbol: str) -> Optional[int]:
        months = sorted(key.split("|")[2] for key in self.fetched if key.startswith(f"{symbol}|funding|"))
        if not months:
            return None
        year, month = map(int, months[-1].split("-"))
        return day_ms(_next_month(dt.date(year, month, 1)))


# --------------------------------------------------------------------------- the rule
def target_weights(closes: Dict[str, Dict[int, float]], signal_day_ms: int, lookback: int) -> Dict[str, float]:
    signs = {}
    past_ms = signal_day_ms - lookback * DAY_MS
    for symbol, series in closes.items():
        now, past = series.get(signal_day_ms), series.get(past_ms)
        if now and past:
            signs[symbol] = 1.0 if now > past else (-1.0 if now < past else 0.0)
    count = len(signs)
    return {symbol: (sign / count if count else 0.0) for symbol, sign in signs.items()}


def latest_signal_day(closes: Dict[str, Dict[int, float]], minimum: int) -> Optional[int]:
    counts: Dict[int, int] = {}
    for series in closes.values():
        for key in series:
            counts[key] = counts.get(key, 0) + 1
    ready = [key for key, count in counts.items() if count >= minimum]
    return max(ready) if ready else None


# --------------------------------------------------------------------------- ledger
DECISION_FIELDS = ["signal_day", "symbol", "weight", "recorded_at_utc", "recorded_at_ms", "fill_hour_ms",
                   "fill_rule"]


def fill_hour_after(decision_ms: int, latency_ms: int) -> int:
    """Start of the first 1h candle at or after decision + latency."""
    due = int(decision_ms) + max(1, int(latency_ms))
    return -(-due // HOUR_MS) * HOUR_MS


def config_hash(config: dict, latency_ms: int) -> str:
    locked = {**{k: v for k, v in config.items() if k != "note"}, "latency_ms": int(latency_ms),
              "fill_rule": FILL_RULE, "version": VERSION}
    return hashlib.sha256(json.dumps(locked, sort_keys=True).encode()).hexdigest()


def decisions_version(path: Path) -> Optional[int]:
    """None for no decisions yet, 1 for a version-1 file, else the current version."""
    if not path.exists():
        return None
    with path.open() as handle:
        header = next(csv.reader(handle), [])
    if not header:
        return None
    return VERSION if "fill_rule" in header else 1


def read_decisions(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open() as handle:
        return list(csv.DictReader(handle))


def decision_groups(rows: List[dict]) -> List[Tuple[str, int, Dict[str, float]]]:
    groups: Dict[str, Tuple[int, Dict[str, float]]] = {}
    for row in rows:
        fill_ms, weights = groups.get(row["signal_day"], (int(row["fill_hour_ms"]), {}))
        weights[row["symbol"]] = float(row["weight"])
        groups[row["signal_day"]] = (fill_ms, weights)
    return [(day, fill_ms, weights) for day, (fill_ms, weights) in sorted(groups.items())]


def funding_paid(series: Dict[int, float], start_ms: int, end_ms: int) -> float:
    return sum(rate for when, rate in series.items() if start_ms < when <= end_ms)


def build_periods(cache: Cache, symbols: Sequence[str], groups, per_unit_cost: float) -> List[dict]:
    hourly = {s: cache.load(s, "1h") for s in symbols}
    funding = {s: cache.load(s, "funding") for s in symbols}
    covered = {s: cache.funding_covered_until(s) for s in symbols}
    periods = []
    previous = {s: 0.0 for s in symbols}
    for (day, fill_ms, weights), (next_day, next_fill_ms, _next) in zip(groups, groups[1:]):
        prices_known = all(hourly[s].get(fill_ms) and hourly[s].get(next_fill_ms)
                           for s, w in weights.items() if w)
        row = {"opened_signal_day": day, "closed_signal_day": next_day,
               "entry_fill_utc": iso(fill_ms), "exit_fill_utc": iso(next_fill_ms)}
        if not prices_known:
            periods.append({**row, "status": "price_pending"})
            break  # later periods depend on this one's drift
        returns = {s: hourly[s][next_fill_ms] / hourly[s][fill_ms] - 1.0 for s, w in weights.items() if w}
        gross = sum(weights[s] * r for s, r in returns.items())
        turnover = sum(abs(weights.get(s, 0.0) - previous.get(s, 0.0)) for s in symbols)
        cost = turnover * per_unit_cost
        funding_pnl, pending = 0.0, False
        for s, w in weights.items():
            if not w:
                continue
            if covered[s] is None or covered[s] < next_fill_ms:
                pending = True
            funding_pnl -= w * funding_paid(funding[s], fill_ms, next_fill_ms)
        net = gross + funding_pnl - cost
        periods.append({**row, "status": "funding_pending" if pending else "settled",
                        "gross_pct": gross * 100, "funding_pct": funding_pnl * 100, "cost_pct": cost * 100,
                        "net_pct": net * 100, "turnover": turnover})
        drifted = {s: weights.get(s, 0.0) * (1.0 + returns.get(s, 0.0)) for s in symbols}
        previous = {s: value / (1.0 + gross) for s, value in drifted.items()}
    return periods


def stats(net_pct: Sequence[float]) -> dict:
    values = [v / 100.0 for v in net_pct]
    if not values:
        return {"periods": 0}
    equity, peak, drawdown = 1.0, 1.0, 0.0
    for value in values:
        equity *= 1.0 + value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1.0)
    mean = sum(values) / len(values)
    result = {"periods": len(values), "total_return_pct": (equity - 1.0) * 100, "mean_pct": mean * 100,
              "max_drawdown_pct": drawdown * 100, "win_rate": sum(v > 0 for v in values) / len(values)}
    if len(values) >= 2:
        std = math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))
        result["sharpe_annualized"] = mean / std * math.sqrt(365) if std > 0 else 0.0
    return result


def daily_close_backtest(cache: Cache, symbols: Sequence[str], start_ms: int, end_ms: int,
                         lookback: int, per_unit_cost: float) -> List[float]:
    """Same rule on daily closes (the research convention), net % per day."""
    closes = {s: cache.load(s, "1d") for s in symbols}
    funding = {s: cache.load(s, "funding") for s in symbols}
    covered = min((cache.funding_covered_until(s) or 0) for s in symbols)
    out, previous = [], {s: 0.0 for s in symbols}
    day = start_ms
    while day + DAY_MS <= min(end_ms, covered - DAY_MS):
        weights = target_weights(closes, day, lookback)
        nxt = day + DAY_MS
        returns = {s: closes[s][nxt] / closes[s][day] - 1.0 for s in weights
                   if closes[s].get(day) and closes[s].get(nxt)}
        if not weights or not returns:
            day = nxt
            continue
        gross = sum(weights[s] * returns.get(s, 0.0) for s in weights)
        turnover = sum(abs(weights.get(s, 0.0) - previous.get(s, 0.0)) for s in symbols)
        fund = -sum(w * funding_paid(funding[s], nxt, nxt + DAY_MS) for s, w in weights.items())
        out.append((gross + fund - turnover * per_unit_cost) * 100)
        previous = {s: weights.get(s, 0.0) * (1 + returns.get(s, 0.0)) / (1 + gross) for s in symbols}
        day = nxt
    return out


# --------------------------------------------------------------------------- run
def run(root: Path, now_ms: Optional[int] = None, fetch=http_fetch) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.json"
    if not config_path.exists():
        config_path.write_text(json.dumps(DEFAULT_CONFIG, indent=2))
    config = json.loads(config_path.read_text())
    symbols, lookback = config["symbols"], int(config["lookback_days"])
    per_unit_cost = (config["fee_bps_per_side"] + config["slippage_bps_per_side"]) / 10_000
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    latency_ms = int(config.get("latency_ms", DEFAULT_LATENCY_MS))
    lock_path = root / "trial_lock.json"
    digest = config_hash(config, latency_ms)
    today = utc_day(now_ms)
    cache = Cache(root, fetch=fetch)
    decisions_path = root / "decisions.csv"
    decisions = read_decisions(decisions_path)
    groups = decision_groups(decisions)
    reference_start = dt.date.fromisoformat(config["reference_start"])
    first_decision = dt.date.fromisoformat(groups[0][0]) if groups else today - dt.timedelta(days=2)
    files_read = cache.update(symbols, today, signal_since=reference_start - dt.timedelta(days=lookback + 2),
                              hourly_since=first_decision, funding_since=reference_start)

    closes = {s: cache.load(s, "1d") for s in symbols}
    signal_ms = latest_signal_day(closes, int(config["min_symbols_for_signal"]))
    action = "no_signal_data"
    if signal_ms is not None:
        signal_day = utc_day(signal_ms).isoformat()
        last_day = groups[-1][0] if groups else None
        locked = json.loads(lock_path.read_text()) if lock_path.exists() else None
        if decisions_version(decisions_path) == 1:
            action = "legacy_v1_trial_start_new_folder"
        elif locked is not None and locked.get("config_hash") != digest:
            action = "config_changed_start_new_trial"
        elif last_day is not None and signal_day <= last_day:
            action = "already_recorded" if signal_day == last_day else "older_than_recorded"
        else:
            if locked is None:
                tmp = lock_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"version": VERSION, "config_hash": digest, "fill_rule": FILL_RULE,
                                           "latency_ms": latency_ms, "trial_id": config["trial_id"]}, indent=2))
                os.replace(tmp, lock_path)
            weights = target_weights(closes, signal_ms, lookback)
            fill_hour = fill_hour_after(now_ms, latency_ms)
            new_file = not decisions_path.exists()
            with decisions_path.open("a", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=DECISION_FIELDS)
                if new_file:
                    writer.writeheader()
                for symbol in symbols:
                    writer.writerow({"signal_day": signal_day, "symbol": symbol,
                                     "weight": repr(weights.get(symbol, 0.0)),
                                     "recorded_at_utc": iso(now_ms), "recorded_at_ms": now_ms,
                                     "fill_hour_ms": fill_hour, "fill_rule": FILL_RULE})
            action = "recorded"
            # The fill hour's 1h candle is published a day or so later and read by a later run.
            groups = decision_groups(read_decisions(decisions_path))

    periods = build_periods(cache, symbols, groups, per_unit_cost)
    with (root / "ledger.csv").open("w", newline="") as handle:
        fields = ["opened_signal_day", "closed_signal_day", "entry_fill_utc", "exit_fill_utc", "status",
                  "gross_pct", "funding_pct", "cost_pct", "net_pct", "turnover"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for period in periods:
            writer.writerow({k: (f"{v:.6f}" if isinstance(v, float) else v) for k, v in period.items()})
    priced = [p for p in periods if p["status"] != "price_pending"]
    settled = [p for p in priced if p["status"] == "settled"]
    forward_all = stats([p["net_pct"] for p in priced])
    forward_settled = stats([p["net_pct"] for p in settled])
    latest = groups[-1] if groups else None
    reference = stats(daily_close_backtest(cache, symbols, day_ms(reference_start),
                                           day_ms(first_decision), lookback, per_unit_cost))
    summary = {
        "version": VERSION, "fill_rule": FILL_RULE, "latency_ms": latency_ms,
        "trial_id": config["trial_id"], "run_at_utc": iso(now_ms), "action": action,
        "signal_day": utc_day(signal_ms).isoformat() if signal_ms else None, "files_read": files_read,
        "decisions": len(groups), "periods_priced": len(priced), "periods_settled": len(settled),
        "periods_price_pending": sum(p["status"] == "price_pending" for p in periods),
        "forward_priced": forward_all, "forward_settled": forward_settled,
        "backtest_reference": {"from": config["reference_start"], "to": first_decision.isoformat(), **reference},
        "current_target": ({"signal_day": latest[0], "fill_hour_utc": iso(latest[1]),
                            "weights": {s: round(w, 4) for s, w in latest[2].items() if w}} if latest else None),
        "paper_only": True,
    }
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    (root / "report.md").write_text(render(summary))
    with (root / "runs.jsonl").open("a") as handle:
        handle.write(json.dumps({"run_at_utc": summary["run_at_utc"], "action": action,
                                 "signal_day": summary["signal_day"], "files_read": files_read,
                                 "periods_priced": len(priced)}) + "\n")
    return summary


def render(summary: dict) -> str:
    def f(value, digits=2):
        return "n/a" if value is None else f"{value:.{digits}f}"

    fwd, ref = summary["forward_priced"], summary["backtest_reference"]
    target = summary.get("current_target") or {}
    longs = sorted(s.replace("USDT", "") for s, w in (target.get("weights") or {}).items() if w > 0)
    shorts = sorted(s.replace("USDT", "") for s, w in (target.get("weights") or {}).items() if w < 0)
    lines = [
        f"# Paper trial {summary['trial_id']} (20-day momentum), run {summary['run_at_utc']} UTC", "",
        f"This run: {summary['action']} (signal day {summary['signal_day']}). Decisions so far: "
        f"{summary['decisions']}. Closed periods with prices: {summary['periods_priced']} "
        f"({summary['periods_settled']} with funding settled, {summary['periods_price_pending']} waiting for prices).",
        "",
        "| | Forward paper (so far) | Backtest from " + ref["from"] + " |", "|---|---|---|",
        f"| Periods (days) | {fwd.get('periods', 0)} | {ref.get('periods', 0)} |",
        f"| Total return % | {f(fwd.get('total_return_pct'))} | {f(ref.get('total_return_pct'))} |",
        f"| Mean % per day | {f(fwd.get('mean_pct'), 3)} | {f(ref.get('mean_pct'), 3)} |",
        f"| Sharpe (annualized) | {f(fwd.get('sharpe_annualized'))} | {f(ref.get('sharpe_annualized'))} |",
        f"| Max drawdown % | {f(fwd.get('max_drawdown_pct'))} | {f(ref.get('max_drawdown_pct'))} |",
        "",
        f"Current paper target ({target.get('signal_day', 'n/a')}, filled at {target.get('fill_hour_utc', 'n/a')} UTC): "
        f"long {', '.join(longs) or 'none'}; short {', '.join(shorts) or 'none'}.",
        "",
        "Paper only: no order was sent. Current-month funding is added once Binance publishes the monthly "
        "file. A few weeks of results are noise; judge after at least 90 days.",
    ]
    return "\n".join(lines) + "\n"



def _lock_exclusive(handle) -> None:
    """Block until this process holds an exclusive lock on handle."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:  # LK_LOCK gives up after about 10 seconds
                continue
    fcntl.flock(handle, fcntl.LOCK_EX)

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=str(Path(__file__).resolve().parent),
                        help="trial folder holding config, decisions, ledger and data (default: this script's folder)")
    args = parser.parse_args(argv)
    root = Path(args.dir)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("w") as lock:
        _lock_exclusive(lock)  # two runs at once wait for each other
        summary = run(root)
    print((root / "report.md").read_text())
    return 0 if summary else 1


if __name__ == "__main__":
    sys.exit(main())
