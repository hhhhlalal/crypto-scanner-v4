"""Backfill Binance USD-M history from data.binance.vision public archives.

The REST endpoint fapi.binance.com refuses some regions (HTTP 451, for example
US-hosted servers and CI runners). Binance publishes the same closed klines and
funding settlements as monthly and daily zip files on data.binance.vision, with
a SHA-256 checksum next to each file. This collector reads them into the same
``bars`` and ``funding_rates`` tables the REST collector fills, so bootstrap,
labels and training run unchanged. With ``metrics=True`` it also reads the
daily 5-minute futures metrics (open interest and long/short ratios) into
``derivatives_metrics`` for the optional research features.

Public data only: no API key, no account, no order endpoints.
"""
from __future__ import annotations

import csv
import hashlib
import io
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import pandas as pd

from config import DATA_QUALITY
from learning.storage.data_quality import sanitize_closed_ohlcv

BASE_URL = "https://data.binance.vision/data/futures/um"
USER_AGENT = "crypto-scanner-research/1.0"

Fetcher = Callable[[str], Optional[bytes]]


def http_fetch(url: str, *, timeout: float = 60.0, retries: int = 3) -> Optional[bytes]:
    """GET ``url``; None on 404 (no file for that period), raise on other errors."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if attempt == retries - 1 or exc.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(1.5 * (attempt + 1))
    return None


def market_id(symbol: str) -> str:
    """BTC/USDT or BTC/USDT:USDT -> BTCUSDT."""
    return symbol.split(":", 1)[0].replace("/", "").upper()


def contract_symbol(symbol: str) -> str:
    """Store bars under the ccxt USD-M swap symbol the REST collector resolves to."""
    base_quote = symbol.split(":", 1)[0].upper()
    quote = base_quote.split("/", 1)[1] if "/" in base_quote else "USDT"
    return f"{base_quote}:{quote}"


def _months(start: date, end: date) -> Iterator[Tuple[int, int]]:
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def archive_periods(since: date, until: date, today: date) -> List[Tuple[str, str]]:
    """(granularity, period) pairs: whole months via monthly files, the rest daily.

    Monthly files exist only for finished months; days of the current month
    come from daily files up to yesterday (today's file is not published yet).
    """
    periods: List[Tuple[str, str]] = []
    first_of_this_month = today.replace(day=1)
    last_day = min(until, today - timedelta(days=1))
    for year, month in _months(since, last_day):
        month_start = date(year, month, 1)
        if month_start < first_of_this_month:
            periods.append(("monthly", f"{year:04d}-{month:02d}"))
        else:
            day = max(month_start, since)
            while day <= last_day:
                periods.append(("daily", day.isoformat()))
                day += timedelta(days=1)
    return periods


def _verified_csv(fetch: Fetcher, url: str) -> Optional[List[List[str]]]:
    payload = fetch(url)
    if payload is None:
        return None
    checksum = fetch(url + ".CHECKSUM")
    if checksum:
        expected = checksum.decode("ascii", "replace").split()[0].strip().lower()
        actual = hashlib.sha256(payload).hexdigest()
        if expected != actual:
            raise ValueError(f"checksum mismatch for {url}")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = [name for name in archive.namelist() if name.endswith(".csv")]
        if not names:
            return []
        text = archive.read(names[0]).decode("utf-8", "replace")
    rows = [row for row in csv.reader(io.StringIO(text)) if row]
    first = rows[0][0].strip() if rows else ""
    if first and not first[0].isdigit():
        rows = rows[1:]  # newer files carry a header row
    return rows


def _epoch_ms(value: str) -> int:
    number = int(float(value))
    # A few archive files store microseconds; normalise to milliseconds.
    return number // 1000 if number > 10**14 else number


def parse_klines(rows: Iterable[Sequence[str]]) -> pd.DataFrame:
    records = [
        (_epoch_ms(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5]))
        for row in rows
        if len(row) >= 6
    ]
    frame = pd.DataFrame(records, columns=["timestamp", "open", "high", "low", "close", "volume"])
    if frame.empty:
        return frame
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    return frame.drop_duplicates("timestamp").set_index("timestamp").sort_index()


def parse_funding(rows: Iterable[Sequence[str]]) -> List[Dict[str, float]]:
    """calc_time is a few ms after the settlement; snap it to the minute.

    The middle column is the funding interval of the period that ended at this
    settlement (funding-schedule-v1 keeps it per settlement).
    """
    parsed = []
    for row in rows:
        if len(row) < 3:
            continue
        calc_ms = _epoch_ms(row[0])
        item = {
            "funding_time_ms": int(round(calc_ms / 60_000) * 60_000),
            "funding_rate": float(row[2]),
        }
        hours = _float_or_none(row[1])
        if hours is not None and hours > 0:
            item["funding_interval_hours"] = hours
        parsed.append(item)
    return parsed


# Daily metrics columns after create_time and symbol, in file order.
_METRIC_FIELDS = (
    "open_interest",              # sum_open_interest (contracts)
    "open_interest_value",        # sum_open_interest_value (USDT)
    "top_trader_account_ratio",   # count_toptrader_long_short_ratio
    "top_trader_position_ratio",  # sum_toptrader_long_short_ratio
    "global_account_ratio",       # count_long_short_ratio
    "taker_buy_sell_ratio",       # sum_taker_long_short_vol_ratio
)


def _float_or_none(value: str) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def parse_metrics(rows: Iterable[Sequence[str]]) -> List[Dict[str, Optional[float]]]:
    """create_time (UTC, end of the 5-minute window) plus six metrics per row."""
    parsed = []
    for row in rows:
        if len(row) < 2 + len(_METRIC_FIELDS):
            continue
        stamp = row[0].strip()
        try:
            if stamp[:1].isdigit() and "-" in stamp:
                moment = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                event_ms = int(moment.timestamp() * 1000)
            else:
                event_ms = _epoch_ms(stamp)
        except ValueError:
            continue
        record: Dict[str, Optional[float]] = {"event_time_ms": event_ms}
        for offset, name in enumerate(_METRIC_FIELDS):
            record[name] = _float_or_none(row[2 + offset])
        parsed.append(record)
    parsed.sort(key=lambda item: item["event_time_ms"])
    return parsed


def metric_days(since: date, until: date, today: date) -> List[str]:
    """Metrics are published as daily files only, up to yesterday."""
    last_day = min(until, today - timedelta(days=1))
    days, day = [], since
    while day <= last_day:
        days.append(day.isoformat())
        day += timedelta(days=1)
    return days


@dataclass
class VisionResult:
    symbols: List[str]
    bars_inserted: Dict[str, int] = field(default_factory=dict)
    funding_inserted: Dict[str, int] = field(default_factory=dict)
    metrics_inserted: Dict[str, int] = field(default_factory=dict)
    files_read: int = 0
    files_missing: int = 0

    def as_dict(self) -> Dict[str, object]:
        return {
            "source": "data.binance.vision",
            "symbols": self.symbols,
            "bars_inserted": self.bars_inserted,
            "funding_inserted": self.funding_inserted,
            "metrics_inserted": self.metrics_inserted,
            "files_read": self.files_read,
            "files_missing": self.files_missing,
        }


class BinanceVisionCollector:
    def __init__(self, store, *, exchange: str = "binance", fetch: Fetcher = http_fetch,
                 base_url: str = BASE_URL, workers: int = 8):
        self.workers = max(1, int(workers))
        self.store = store
        self.exchange = exchange
        self.fetch = fetch
        self.base_url = base_url.rstrip("/")

    def _url(self, kind: str, granularity: str, market: str, period: str, interval: str = "") -> str:
        if kind == "klines":
            return (f"{self.base_url}/{granularity}/klines/{market}/{interval}/"
                    f"{market}-{interval}-{period}.zip")
        if kind == "metrics":
            return f"{self.base_url}/daily/metrics/{market}/{market}-metrics-{period}.zip"
        return f"{self.base_url}/{granularity}/fundingRate/{market}/{market}-fundingRate-{period}.zip"

    def collect(
        self,
        symbols: Sequence[str],
        timeframes: Sequence[str],
        since: date,
        until: Optional[date] = None,
        *,
        funding: bool = True,
        metrics: bool = False,
        today: Optional[date] = None,
        progress: Optional[Callable[[str], None]] = None,
    ) -> VisionResult:
        today = today or datetime.now(timezone.utc).date()
        until = until or today
        periods = archive_periods(since, until, today)
        since_ms = int(datetime(since.year, since.month, since.day, tzinfo=timezone.utc).timestamp() * 1000)
        result = VisionResult(symbols=[contract_symbol(symbol) for symbol in symbols])
        for symbol in symbols:
            market, stored = market_id(symbol), contract_symbol(symbol)
            for timeframe in timeframes:
                inserted = 0
                urls = [self._url("klines", granularity, market, period, timeframe)
                        for granularity, period in periods]
                # Downloads run in parallel; inserts stay in order on this thread.
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    downloads = list(pool.map(lambda url: _verified_csv(self.fetch, url), urls))
                for rows in downloads:
                    if rows is None:
                        result.files_missing += 1
                        continue
                    result.files_read += 1
                    frame = parse_klines(rows)
                    frame = frame.loc[frame.index >= pd.Timestamp(since_ms, unit="ms", tz="UTC")]
                    clean, _ = sanitize_closed_ohlcv(
                        frame, timeframe, min_rows=1, check_staleness=False,
                        alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
                    ) if not frame.empty else (None, None)
                    if clean is not None:
                        inserted += self.store.append_bars(self.exchange, stored, timeframe, clean)
                result.bars_inserted[f"{stored}|{timeframe}"] = inserted
                if progress:
                    progress(f"{stored} {timeframe}: {inserted} bars")
            if funding:
                inserted = 0
                # Funding files are monthly only; the current month's rows are not archived yet.
                urls = [self._url("funding", "monthly", market, period)
                        for granularity, period in periods if granularity == "monthly"]
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    downloads = list(pool.map(lambda url: _verified_csv(self.fetch, url), urls))
                for rows in downloads:
                    if rows is None:
                        result.files_missing += 1
                        continue
                    result.files_read += 1
                    settled = [row for row in parse_funding(rows) if row["funding_time_ms"] >= since_ms]
                    inserted += self.store.append_funding_rates(self.exchange, stored, settled,
                                                                source="binance_vision")
                result.funding_inserted[stored] = inserted
            if metrics:
                inserted = 0
                urls = [self._url("metrics", "daily", market, day)
                        for day in metric_days(since, until, today)]
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    downloads = list(pool.map(lambda url: _verified_csv(self.fetch, url), urls))
                for rows in downloads:
                    if rows is None:
                        result.files_missing += 1
                        continue
                    result.files_read += 1
                    snapshots = [row for row in parse_metrics(rows) if row["event_time_ms"] >= since_ms]
                    inserted += self.store.append_derivatives_metrics(self.exchange, stored, snapshots)
                result.metrics_inserted[stored] = inserted
                if progress:
                    progress(f"{stored} metrics: {inserted} snapshots")
        return result
