"""OHLCV candle fetching, caching, paper repair bars, and display streaming."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import pandas as pd

from config import DATA_QUALITY, EXCHANGE, INDICATORS, TIMEFRAMES
from learning.storage.data_quality import (
    sanitize_closed_ohlcv,
    timeframe_to_milliseconds,
    timestamp_to_milliseconds,
)
from utils.logger import get_logger
from data_collector.models import BINANCE_FUTURES_MARK_FUNDING_URL, _optional_float

log = get_logger("data_collector")


def get_fresh_cached_ohlcv(
    collector: Any, symbol: str, timeframe: str, now_ms: Optional[int] = None
) -> Optional[pd.DataFrame]:
    """Trả cache khi nến kế tiếp chắc chắn chưa đóng; không dùng TTL mù."""
    cache = getattr(collector, "_ohlcv_cache", {})
    cached = cache.get((symbol, timeframe))
    if cached is None or cached.empty:
        return None
    try:
        interval_ms = timeframe_to_milliseconds(timeframe)
        last_open_ms = timestamp_to_milliseconds(cached.index[-1])
        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        grace = DATA_QUALITY.candle_close_grace_ms
        if last_open_ms + interval_ms + grace <= current_ms < last_open_ms + 2 * interval_ms + grace:
            collector._ohlcv_cache_hits = (
                getattr(collector, "_ohlcv_cache_hits", 0) + 1
            )
            return cached
    except (ValueError, TypeError, IndexError):
        return None
    return None


# Binance tính weight 1 cho klines limit < 100, nên chỉ lấy phần nến mới khi
# cache cũ còn đủ gần; khoảng hở lớn hơn thì tải lại cả cửa sổ.
_INCREMENTAL_MAX_LIMIT = 99


def _ohlcv_frame(raw: List[List[Any]]) -> pd.DataFrame:
    df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df.set_index("timestamp")


async def _fetch_incremental(
    collector: Any,
    symbol: str,
    timeframe: str,
    previous: Optional[pd.DataFrame],
    cutoff_ms: int,
) -> Optional[pd.DataFrame]:
    """Nối nến mới vào cache đã sạch; None nghĩa là phải tải lại cả cửa sổ."""
    if previous is None or len(previous) < TIMEFRAMES.ohlcv_limit - 2:
        return None
    interval_ms = timeframe_to_milliseconds(timeframe)
    last_open_ms = timestamp_to_milliseconds(previous.index[-1])
    # +1 nến đang hình thành, +2 nến chồng lên cache để kiểm tra liền mạch.
    needed = (int(cutoff_ms) - last_open_ms) // interval_ms + 3
    if needed < 3 or needed > _INCREMENTAL_MAX_LIMIT:
        return None
    async with collector._limiter:
        raw = await collector._exchange_call(
            collector.exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=int(needed)
        )
    if not raw:
        return None
    fresh = _ohlcv_frame(raw)
    first_new_ms = timestamp_to_milliseconds(fresh.index[0])
    if first_new_ms > last_open_ms:
        return None  # không chồng lên cache: có thể thiếu nến ở giữa
    merged = pd.concat([previous[fresh.columns], fresh])
    merged = merged[~merged.index.duplicated(keep="last")].sort_index()
    collector._ohlcv_incremental_hits = getattr(collector, "_ohlcv_incremental_hits", 0) + 1
    # Giữ đúng số nến như một lần tải đầy đủ (gồm nến đang hình thành).
    return merged.tail(TIMEFRAMES.ohlcv_limit)


async def fetch_ohlcv_tf(
    collector: Any, symbol: str, timeframe: str, *, as_of_ms: Optional[int] = None
) -> Optional[pd.DataFrame]:
    cutoff_ms = (
        int(as_of_ms)
        if as_of_ms is not None
        else await collector.get_server_time_ms()
    )
    cached = get_fresh_cached_ohlcv(collector, symbol, timeframe, now_ms=cutoff_ms)
    if cached is not None:
        return cached

    key = (symbol, timeframe)
    locks = getattr(collector, "_ohlcv_locks", {})
    lock = locks.setdefault(key, asyncio.Lock())
    collector._ohlcv_locks = locks
    async with lock:
        cached = get_fresh_cached_ohlcv(
            collector, symbol, timeframe, now_ms=cutoff_ms
        )
        if cached is not None:
            return cached
        try:
            previous = getattr(collector, "_ohlcv_cache", {}).get(key)
            df = await _fetch_incremental(collector, symbol, timeframe, previous, cutoff_ms)
            if df is None:
                async with collector._limiter:
                    raw = await collector._exchange_call(
                        collector.exchange.fetch_ohlcv,
                        symbol,
                        timeframe=timeframe,
                        limit=TIMEFRAMES.ohlcv_limit,
                    )
                if not raw or len(raw) < 60:
                    return None
                df = _ohlcv_frame(raw)
            min_rows = max(60, INDICATORS.ema_slow + 5)
            clean, quality = sanitize_closed_ohlcv(
                df,
                timeframe,
                now_ms=cutoff_ms,
                grace_ms=DATA_QUALITY.candle_close_grace_ms,
                min_rows=min_rows,
                stale_after_intervals=DATA_QUALITY.stale_after_intervals,
                max_missing_ratio=DATA_QUALITY.max_missing_ratio,
                max_gap_intervals=DATA_QUALITY.max_gap_intervals,
                alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
                clock_skew_ms=(
                    collector._server_clock_offset_ms
                    if getattr(collector, "_server_time_available", False)
                    else None
                ),
            )
            collector._ohlcv_quality_cache[key] = quality
            if clean is None or not quality.valid:
                log.debug(
                    f"[{symbol}][{timeframe}] Dữ liệu không đạt quality gate: "
                    f"{quality.issues}"
                )
                return None
            if quality.missing_intervals:
                log.debug(
                    f"[{symbol}][{timeframe}] Có {quality.missing_intervals} khoảng nến bị thiếu"
                )
            cache = getattr(collector, "_ohlcv_cache", {})
            clean.attrs["paper_received_ms"] = time.time_ns() // 1_000_000
            cache[key] = clean
            collector._ohlcv_cache = cache
            return clean
        except Exception as e:
            log.debug(f"[{symbol}][{timeframe}] Lỗi fetch OHLCV: {e}")
            return None


async def fetch_paper_repair_bars(
    collector: Any, requests: List[Dict[str, Any]], *, as_of_ms: int
) -> List[Dict[str, Any]]:
    """One historical page per leased paper gap; no indicator cache gate."""
    if len(requests) > 20:
        raise ValueError("Paper repair request budget exceeded")

    async def one(item):
        try:
            if item["exchange"] != collector.exchange.id:
                raise ValueError("Exchange mismatch")
            async with collector._limiter:
                await collector._exchange_call(collector.exchange.load_markets)
                symbol = item["symbol"]
                canonical = symbol.upper().split(":", 1)[0]
                markets = collector.exchange.markets
                futures = [
                    s
                    for s, m in markets.items()
                    if s.upper().split(":", 1)[0] == canonical
                    and m.get("swap")
                    and m.get("linear", True)
                ]
                if ":" not in symbol and futures:
                    symbol = sorted(futures)[0]
                if symbol not in markets or not (
                    markets[symbol].get("swap") or markets[symbol].get("future")
                ):
                    raise ValueError("Paper market unavailable")
                raw = await asyncio.wait_for(
                    collector._exchange_call(
                        collector.exchange.fetch_ohlcv,
                        symbol,
                        timeframe=item["timeframe"],
                        since=item["since_ms"],
                        limit=min(1000, max(1, item["limit"])),
                    ),
                    timeout=15,
                )
            if not raw:
                return {"status": "no_data", "frame": None}
            frame = pd.DataFrame(
                raw,
                columns=["timestamp", "open", "high", "low", "close", "volume"],
            )
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
            frame.set_index("timestamp", inplace=True)
            clean, quality = sanitize_closed_ohlcv(
                frame,
                item["timeframe"],
                now_ms=as_of_ms,
                grace_ms=DATA_QUALITY.candle_close_grace_ms,
                min_rows=1,
                check_staleness=False,
                alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
            )
            if clean is None or not quality.valid:
                return {"status": "invalid_bars", "frame": None}
            return {"status": "received", "frame": clean}
        except Exception as exc:
            log.debug(f"Paper repair {item['symbol']}: {type(exc).__name__}")
            return {
                "status": "fetch_error:" + type(exc).__name__,
                "frame": None,
            }

    return await asyncio.gather(*(one(item) for item in requests))


async def fetch_live_mark_prices(collector: Any) -> List[Dict[str, Any]]:
    """Uncached bulk USD-M marks with their original exchange timestamps."""
    if EXCHANGE.exchange_id not in ("binance", "binanceusdm") or EXCHANGE.testnet:
        return []
    session = await collector._get_session()
    async with collector._limiter:
        async with session.get(
            BINANCE_FUTURES_MARK_FUNDING_URL,
            timeout=aiohttp.ClientTimeout(total=6),
        ) as response:
            response.raise_for_status()
            payload = await response.json()
    return payload if isinstance(payload, list) else []


async def fetch_display_history(
    collector: Any, symbol: str, timeframe: str
) -> List[Dict[str, Any]]:
    """Same exchange/limiter as the scanner; unclosed bars stay display-only."""
    from learning.capture.market_observatory import TIMEFRAMES as OBS_TIMEFRAMES, valid_candle

    if timeframe not in OBS_TIMEFRAMES:
        return []
    now = await collector.get_server_time_ms()
    async with collector._limiter:
        raw = await collector._exchange_call(
            collector.exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=120
        )
    interval = timeframe_to_milliseconds(timeframe)
    result = []
    for values in raw or []:
        if len(values) < 6:
            continue
        row = dict(
            zip(
                ("event_time_ms", "open", "high", "low", "close", "volume"),
                values[:6],
            )
        )
        if not valid_candle(row) or int(row["event_time_ms"]) > now:
            continue
        result.append(
            {
                **row,
                "symbol": symbol,
                "timeframe": timeframe,
                "observed_at_ms": now,
                "closed": int(row["event_time_ms"]) + interval <= now,
                "source": "collector_rest",
            }
        )
    return result


def parse_display_candle(
    payload: Any, watched: Any, now_ms: int
) -> Optional[Dict[str, Any]]:
    from learning.capture.market_observatory import valid_candle
    from market.live_prices import contract_id

    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if not isinstance(data, dict) or data.get("e") != "kline" or data.get("st", 1) != 1:
        return None
    k = data.get("k")
    if not isinstance(k, dict):
        return None
    pair = next(
        (
            (s, tf)
            for s, tf in watched
            if contract_id("binance", s) == data.get("s") and tf == k.get("i")
        ),
        None,
    )
    if pair is None:
        return None
    try:
        event, opened = int(data["E"]), int(k["t"])
        interval = timeframe_to_milliseconds(pair[1])
        if (
            event > now_ms + 2000
            or now_ms - event > 15000
            or opened > event
            or opened % interval
            or opened + interval < event - 15000
            or (k.get("x") is True and opened + interval > event + 1000)
        ):
            return None
        row = {
            name: float(k[key])
            for name, key in [
                ("open", "o"),
                ("high", "h"),
                ("low", "l"),
                ("close", "c"),
                ("volume", "v"),
            ]
        }
        row.update(
            symbol=pair[0],
            timeframe=pair[1],
            event_time_ms=opened,
            observed_at_ms=event,
            closed=k.get("x") is True,
            source="collector_ws",
        )
        return row if valid_candle(row) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


async def stream_display_candles(
    collector: Any, watchlist: Any, accept: Any, stop: Any
) -> None:
    """One public OHLCV stream for open setups; no marks-to-candle synthesis."""
    from market.live_prices import WS_URL, contract_id

    delay = 1
    while not stop.is_set():
        try:
            if not watchlist():
                await asyncio.wait_for(stop.wait(), timeout=1)
                continue
            session = await collector._get_session()
            async with session.ws_connect(
                WS_URL, heartbeat=20, max_msg_size=1024 * 1024
            ) as ws:
                subscribed = set()
                while not stop.is_set():
                    wanted = {
                        contract_id("binance", s).lower() + "@kline_" + tf
                        for s, tf in watchlist()
                    }
                    for method, changed in (
                        ("UNSUBSCRIBE", subscribed - wanted),
                        ("SUBSCRIBE", wanted - subscribed),
                    ):
                        if changed:
                            await ws.send_json(
                                {
                                    "method": method,
                                    "params": sorted(changed),
                                    "id": int(time.time() * 1000),
                                }
                            )
                    subscribed = wanted
                    msg = await ws.receive(timeout=12)
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        payload = json.loads(msg.data)
                        if isinstance(payload, dict) and (
                            "code" in payload or "error" in payload
                        ):
                            raise ValueError("Candle subscription rejected")
                        row = parse_display_candle(
                            payload, watchlist(), int(time.time() * 1000)
                        )
                        if row:
                            accept(row)
                            delay = 1
                    elif msg.type in (
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSE,
                        aiohttp.WSMsgType.ERROR,
                    ):
                        raise ConnectionError("Candle stream closed")
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            ConnectionError,
            ValueError,
            OSError,
        ) as exc:
            log.debug("Display candle reconnect: {}", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        delay = min(30, delay * 2)


async def fetch_intrabar_candles(
    collector: Any,
    watchlist: List[Dict[str, Any]],
    *,
    as_of_ms: Optional[int] = None,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Lấy duy nhất nến đang chạy cho các paper position đã OPEN."""
    if not watchlist:
        return {}
    cutoff_ms = (
        int(as_of_ms)
        if as_of_ms is not None
        else await collector.get_server_time_ms()
    )

    async def _one(item: Dict[str, Any]):
        symbol = str(item.get("symbol") or "").strip()
        timeframe = str(item.get("timeframe") or "").strip().lower()
        if not symbol or not timeframe:
            return None
        try:
            interval_ms = timeframe_to_milliseconds(timeframe)
            async with collector._limiter:
                raw = await collector._exchange_call(
                    collector.exchange.fetch_ohlcv,
                    symbol,
                    timeframe=timeframe,
                    limit=2,
                )
            if not raw:
                return None
            candle = raw[-1]
            if len(candle) < 6:
                return None
            open_ms = int(candle[0])
            if open_ms > cutoff_ms + DATA_QUALITY.alignment_tolerance_ms:
                return None
            if (
                open_ms + interval_ms
                <= cutoff_ms - DATA_QUALITY.candle_close_grace_ms
            ):
                return None
            open_price, high, low, close, volume = (
                _optional_float(value) for value in candle[1:6]
            )
            if (
                open_price is None
                or high is None
                or low is None
                or close is None
                or volume is None
                or min(open_price, high, low, close) <= 0
                or volume < 0
                or high < max(open_price, close, low)
                or low > min(open_price, close, high)
            ):
                return None
            return (
                (symbol.upper(), timeframe),
                {
                    "symbol": symbol.upper(),
                    "timeframe": timeframe,
                    "open_time_ms": open_ms,
                    "observed_at_ms": cutoff_ms,
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                    "closed": False,
                    "purpose": "provisional_tp_sl_alert_only",
                },
            )
        except Exception as exc:
            log.debug(f"[{symbol}][{timeframe}] Intrabar paper poll lỗi: {exc}")
            return None

    results = await asyncio.gather(*(_one(item) for item in watchlist))
    return {
        key: payload for result in results if result for key, payload in [result]
    }
