"""Deribit DVOL (BTC/ETH 30-day implied volatility index), watch-only.

Collected from Deribit's public market-data endpoint, which needs no account or
API key. Nothing in the scanner reads this module for scores, features, gates or
trade plans: ``status()`` always reports ``used_for_scoring: False``. DVOL bars are
stored with their open time and kept only once closed, so a later reader never
sees a value that was not final at the time.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

import aiohttp
import numpy as np
import pandas as pd

from config import DERIBIT_DVOL, EXCHANGE, DeribitDvolConfig
from market.macro_correlation import read_provider_body
from utils.logger import get_logger

log = get_logger("deribit_dvol")

VERSION = "deribit-dvol-watch-v1"
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
ENDPOINT = "/api/v2/public/get_volatility_index_data"
REALIZED_SYMBOLS = {
    "BTC": ("BTC/USDT:USDT", "BTC/USDT"),
    "ETH": ("ETH/USDT:USDT", "ETH/USDT"),
}


def parse_dvol_payload(payload: Dict[str, Any]) -> Tuple[List[Tuple[int, float, float, float, float]], Optional[int]]:
    """Return ([(ts, open, high, low, close)], continuation) from a Deribit reply."""
    if not isinstance(payload, dict):
        raise ValueError("DVOL reply is not a JSON object")
    if payload.get("error"):
        raise ValueError(f"Deribit error: {str(payload['error'])[:200]}")
    result = payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("DVOL reply has no result.data list")
    rows = []
    for item in result["data"]:
        if not isinstance(item, (list, tuple)) or len(item) < 5:
            raise ValueError("DVOL row must be [timestamp, open, high, low, close]")
        ts = int(item[0])
        values = [float(v) for v in item[1:5]]
        if not all(math.isfinite(v) and v > 0 for v in values):
            raise ValueError("DVOL row has a non-finite or non-positive value")
        o, h, l, c = values
        if h < max(o, c, l) or l > min(o, c, h):
            raise ValueError("DVOL row has inconsistent high/low")
        rows.append((ts, o, h, l, c))
    continuation = result.get("continuation")
    return rows, (int(continuation) if continuation not in (None, "", 0) else None)


def realized_vol_pct(closes: Iterable[float], bars_per_year: float) -> Optional[float]:
    """Annualised close-to-close volatility in percent, the unit DVOL uses."""
    values = np.asarray([float(c) for c in closes], dtype=float)
    values = values[np.isfinite(values) & (values > 0)]
    if len(values) < 24:
        return None
    returns = np.diff(np.log(values))
    if len(returns) < 2:
        return None
    return float(np.std(returns, ddof=1) * math.sqrt(bars_per_year) * 100.0)


class DeribitDvol:
    def __init__(self, store, exchange: Optional[str] = None, config: Optional[DeribitDvolConfig] = None):
        self.store = store
        self.exchange = exchange or EXCHANGE.exchange_id
        self.config = config or DERIBIT_DVOL
        self.config.validate()
        with store._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS deribit_dvol_bars (
                    currency TEXT NOT NULL,
                    resolution_s INTEGER NOT NULL,
                    event_time_ms INTEGER NOT NULL,
                    open REAL NOT NULL, high REAL NOT NULL,
                    low REAL NOT NULL, close REAL NOT NULL,
                    ingested_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (currency, resolution_s, event_time_ms)
                );
                """
            )

    # -- storage -----------------------------------------------------------
    def ingest(self, currency: str, rows, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
        currency = str(currency).upper()
        if currency not in self.config.currencies:
            raise ValueError(f"currency {currency} is not configured")
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        step = self.config.resolution_seconds * 1000
        closed = {}
        for ts, o, h, l, c in rows:
            if int(ts) + step <= now:  # an open bar can still change
                closed[int(ts)] = (o, h, l, c)
        with self.store._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR REPLACE INTO deribit_dvol_bars VALUES (?,?,?,?,?,?,?,?)",
                [
                    (currency, self.config.resolution_seconds, ts, o, h, l, c, now)
                    for ts, (o, h, l, c) in sorted(closed.items())
                ],
            )
            written = conn.total_changes - before
        return {"currency": currency, "rows": len(rows), "closed_rows": len(closed),
                "written": written, "skipped_open": len(rows) - len(closed)}

    def load(self, currency: str, *, start_ms: Optional[int] = None,
             end_ms: Optional[int] = None) -> List[Tuple[int, float]]:
        sql = ("SELECT event_time_ms, close FROM deribit_dvol_bars "
               "WHERE currency=? AND resolution_s=?")
        args: List[Any] = [currency.upper(), self.config.resolution_seconds]
        if start_ms is not None:
            sql += " AND event_time_ms>=?"
            args.append(int(start_ms))
        if end_ms is not None:
            sql += " AND event_time_ms<=?"
            args.append(int(end_ms))
        with self.store._connect() as conn:
            rows = conn.execute(sql + " ORDER BY event_time_ms", args).fetchall()
        return [(int(r["event_time_ms"]), float(r["close"])) for r in rows]

    # -- collection ----------------------------------------------------------
    async def fetch(self, session, currency: str, start_ms: int, end_ms: int):
        rows: Dict[int, Tuple[int, float, float, float, float]] = {}
        cursor_end = int(end_ms)
        for _ in range(self.config.max_pages):
            params = {
                "currency": currency,
                "start_timestamp": str(int(start_ms)),
                "end_timestamp": str(cursor_end),
                "resolution": str(self.config.resolution_seconds),
            }
            async with session.get(self.config.base_url.rstrip("/") + ENDPOINT, params=params) as response:
                response.raise_for_status()
                payload = json.loads(await read_provider_body(response))
            page, continuation = parse_dvol_payload(payload)
            for row in page:
                if start_ms <= row[0] <= end_ms:
                    rows[row[0]] = row
            if continuation is None or continuation <= start_ms or continuation >= cursor_end or not page:
                break
            cursor_end = continuation
        return [rows[k] for k in sorted(rows)]

    async def collect(self, *, now_ms: Optional[int] = None, session=None) -> Dict[str, Any]:
        """Best-effort public download; a failure is reported, never filled in."""
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        start = now - self.config.lookback_days * DAY_MS
        results = []

        async def run(active_session):
            for currency in self.config.currencies:
                try:
                    rows = await self.fetch(active_session, currency, start, now)
                    results.append({**self.ingest(currency, rows, now_ms=now),
                                    "status": "ok" if rows else "no_data"})
                except Exception as exc:  # provider errors stay visible
                    results.append({"currency": currency, "status": "unavailable",
                                    "error": type(exc).__name__, "detail": str(exc)[:220]})

        if not self.config.enabled:
            report = {"status": "disabled", "used_for_scoring": False}
            return report
        if session is not None:
            await run(session)
        else:
            timeout = aiohttp.ClientTimeout(total=self.config.timeout_seconds)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as own:
                await run(own)
        report = {"version": VERSION, "observed_at_ms": now, "results": results,
                  "watch_only": True, "used_for_scoring": False}
        self.store.set_metadata("deribit_dvol_collection_latest", json.dumps(report))
        return report

    # -- reporting -----------------------------------------------------------
    def _realized(self, currency: str, as_of_ms: int) -> Dict[str, Any]:
        window_ms = self.config.zscore_window_days * DAY_MS
        for symbol in REALIZED_SYMBOLS.get(currency, ()):
            frame = self.store.load_bars(self.exchange, symbol, "1h",
                                         start_ms=as_of_ms - window_ms, end_ms=as_of_ms)
            if frame is None or frame.empty:
                continue
            # bars are stamped with their open time; keep only bars closed by as_of
            open_ms = (frame.index - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1)
            closes = frame.loc[open_ms + HOUR_MS <= as_of_ms, "close"]
            value = realized_vol_pct(closes.tolist(), 24 * 365)
            if value is not None:
                return {"symbol": symbol, "realized_vol_pct": round(value, 2), "bars": int(len(closes))}
        return {"symbol": None, "realized_vol_pct": None, "bars": 0}

    def summarize(self, currency: str, *, as_of_ms: Optional[int] = None) -> Dict[str, Any]:
        now = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
        step = self.config.resolution_seconds * 1000
        window = self.config.zscore_window_days * DAY_MS
        rows = [r for r in self.load(currency, start_ms=now - window - DAY_MS, end_ms=now)
                if r[0] + step <= now]
        if not rows:
            return {"currency": currency, "status": "no_data"}
        last_ts, last = rows[-1]
        age_h = (now - (last_ts + step)) / HOUR_MS
        day_ago = [v for ts, v in rows if ts <= last_ts - DAY_MS]
        history = np.asarray([v for ts, v in rows if ts >= last_ts - window], dtype=float)
        z = None
        if len(history) >= 24 and float(np.std(history, ddof=1)) > 0:
            z = (last - float(np.mean(history))) / float(np.std(history, ddof=1))
        realized = self._realized(currency, now)
        rv = realized["realized_vol_pct"]
        return {
            "currency": currency,
            "status": "stale" if age_h > self.config.stale_after_hours else "ok",
            "dvol": round(last, 2),
            "bar_time_ms": last_ts,
            "age_hours": round(age_h, 2),
            "change_24h": round(last - day_ago[-1], 2) if day_ago else None,
            "zscore": round(z, 2) if z is not None else None,
            "zscore_window_days": self.config.zscore_window_days,
            "realized": realized,
            "implied_minus_realized": round(last - rv, 2) if rv is not None else None,
        }

    def status(self, *, as_of_ms: Optional[int] = None) -> Dict[str, Any]:
        latest = self.store.get_metadata("deribit_dvol_collection_latest")
        return {
            "version": VERSION,
            "watch_only": True,
            "used_for_scoring": False,
            "enabled": self.config.enabled,
            "currencies": [self.summarize(c, as_of_ms=as_of_ms) for c in self.config.currencies],
            "last_collection": json.loads(latest) if latest else None,
            "config": asdict(self.config),
        }
