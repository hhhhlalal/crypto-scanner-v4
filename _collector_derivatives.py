"""Derivatives data collection: funding rates, open interest, long/short ratio, and taker flow."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from config import EXCHANGE, FUNDING, LIQUIDITY, SCANNER
from utils.logger import get_logger
from derivative_observer import normalize_oi_history
from _collector_models import (
    BINANCE_FUTURES_FUNDING_HISTORY_URL,
    BINANCE_FUTURES_FUNDING_INFO_URL,
    BINANCE_FUTURES_LS_RATIO_URL,
    BINANCE_FUTURES_MARK_FUNDING_URL,
    BINANCE_FUTURES_TAKER_VOLUME_URL,
    TakerVolumeFlow,
    _optional_float,
    _optional_int,
    _first_present,
    get_collector_attr,
)

log = get_logger("data_collector")


async def fetch_tickers_snapshot(collector: Any) -> Dict[str, Dict]:
    """Một bulk request/chu kỳ, có fallback về snapshot gần nhất nếu lỗi."""
    cached = getattr(collector, "_latest_tickers", {})
    cached_at = getattr(collector, "_latest_tickers_at", 0.0)
    if cached and (time.monotonic() - cached_at) < SCANNER.ticker_cache_seconds:
        return cached
    try:
        async with collector._limiter:
            tickers = await collector._exchange_call(collector.exchange.fetch_tickers)
        if tickers:
            collector._latest_tickers = tickers
            collector._latest_tickers_at = time.monotonic()
            return tickers
    except Exception as e:
        log.warning(f"Không fetch được bulk ticker, dùng snapshot gần nhất: {e}")
    return cached


async def fetch_ticker(collector: Any, symbol: str) -> Dict:
    async with collector._limiter:
        return await collector._exchange_call(collector.exchange.fetch_ticker, symbol)


async def fetch_binance_funding_snapshot(collector: Any) -> Dict[str, Dict[str, Any]]:
    """Một request bulk lấy funding hiện tại + mark/index cho toàn sàn."""
    cfg_exchange = get_collector_attr("EXCHANGE", EXCHANGE)
    if cfg_exchange.exchange_id != "binance":
        return {}
    cfg_funding = get_collector_attr("FUNDING", FUNDING)
    cached = getattr(collector, "_funding_snapshot_cache", {})
    cached_at = getattr(collector, "_funding_snapshot_cache_at", 0.0)
    if cached and time.monotonic() - cached_at < cfg_funding.refresh_seconds:
        return cached
    try:
        session = await collector._get_session()
        url = get_collector_attr(
            "BINANCE_FUTURES_MARK_FUNDING_URL", BINANCE_FUTURES_MARK_FUNDING_URL
        )
        async with collector._limiter:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status != 200:
                    return cached
                payload = await resp.json()
        rows = payload if isinstance(payload, list) else [payload]
        parsed = {
            str(row.get("symbol")): row
            for row in rows
            if isinstance(row, dict) and row.get("symbol")
        }
        if parsed:
            collector._funding_snapshot_cache = parsed
            collector._funding_snapshot_cache_at = time.monotonic()
            return parsed
    except Exception as e:
        log.debug(f"Lỗi bulk funding/mark price Binance: {e}")
    return cached


async def fetch_binance_funding_info(collector: Any) -> Dict[str, Dict[str, Any]]:
    """Cap/floor và interval điều chỉnh; symbol vắng mặt dùng mặc định 8h."""
    cfg_exchange = get_collector_attr("EXCHANGE", EXCHANGE)
    if cfg_exchange.exchange_id != "binance":
        return {}
    cfg_scanner = get_collector_attr("SCANNER", SCANNER)
    cached = getattr(collector, "_funding_info_cache", {})
    cached_at = getattr(collector, "_funding_info_cache_at", 0.0)
    if cached_at and time.monotonic() - cached_at < cfg_scanner.derivatives_cache_seconds:
        return cached
    try:
        session = await collector._get_session()
        url = get_collector_attr(
            "BINANCE_FUTURES_FUNDING_INFO_URL", BINANCE_FUTURES_FUNDING_INFO_URL
        )
        async with collector._limiter:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status != 200:
                    return cached
                payload = await resp.json()
        rows = payload if isinstance(payload, list) else [payload]
        parsed = {
            str(row.get("symbol")): row
            for row in rows
            if isinstance(row, dict) and row.get("symbol")
        }
        collector._funding_info_cache = parsed
        collector._funding_info_cache_at = time.monotonic()
        return parsed
    except Exception as e:
        log.debug(f"Lỗi funding info Binance: {e}")
        return cached


async def fetch_funding_history(collector: Any, symbol: str) -> List[Dict[str, Any]]:
    """Các kỳ funding đã thanh toán gần nhất, dùng đo độ bền và backtest."""
    try:
        cfg_exchange = get_collector_attr("EXCHANGE", EXCHANGE)
        cfg_funding = get_collector_attr("FUNDING", FUNDING)
        if cfg_exchange.exchange_id == "binance":
            market = collector.exchange.market(symbol)
            raw_symbol = market.get("id") or symbol.split(":", 1)[0].replace("/", "")
            session = await collector._get_session()
            url = get_collector_attr(
                "BINANCE_FUTURES_FUNDING_HISTORY_URL", BINANCE_FUTURES_FUNDING_HISTORY_URL
            )
            async with collector._limiter:
                async with session.get(
                    url,
                    params={"symbol": raw_symbol, "limit": cfg_funding.history_limit},
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as resp:
                    if resp.status != 200:
                        return []
                    rows = await resp.json()
            return [
                {
                    "funding_time_ms": _optional_int(row.get("fundingTime")),
                    "funding_rate": _optional_float(row.get("fundingRate")),
                    "mark_price": _optional_float(row.get("markPrice")),
                }
                for row in (rows or [])
                if _optional_int(row.get("fundingTime")) is not None
                and _optional_float(row.get("fundingRate")) is not None
            ]
        if collector.exchange.has.get("fetchFundingRateHistory"):
            async with collector._limiter:
                rows = await collector._exchange_call(
                    collector.exchange.fetch_funding_rate_history,
                    symbol,
                    limit=FUNDING.history_limit,
                )
            return [
                {
                    "funding_time_ms": _optional_int(
                        row.get("timestamp") or row.get("fundingTimestamp")
                    ),
                    "funding_rate": _optional_float(row.get("fundingRate")),
                    "mark_price": _optional_float(row.get("markPrice")),
                }
                for row in (rows or [])
                if _optional_float(row.get("fundingRate")) is not None
            ]
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch funding history: {e}")
    return []


async def fetch_generic_funding_snapshot(collector: Any, symbol: str) -> Dict[str, Any]:
    if not collector.exchange.has.get("fetchFundingRate"):
        return {}
    try:
        async with collector._limiter:
            return await collector._exchange_call(collector.exchange.fetch_funding_rate, symbol) or {}
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch funding rate: {e}")
        return {}


def funding_context(
    collector: Any,
    snapshot: Optional[Dict[str, Any]],
    info: Optional[Dict[str, Any]],
    history: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    snapshot, info, history = snapshot or {}, info or {}, history or []
    raw = snapshot.get("info") if isinstance(snapshot.get("info"), dict) else {}
    rate = _optional_float(_first_present(
        snapshot.get("lastFundingRate"),
        snapshot.get("fundingRate"),
        raw.get("lastFundingRate"),
    ))
    mark = _optional_float(_first_present(
        snapshot.get("markPrice"), raw.get("markPrice")
    ))
    index = _optional_float(_first_present(
        snapshot.get("indexPrice"), raw.get("indexPrice")
    ))
    next_time = _optional_int(
        _first_present(
            snapshot.get("nextFundingTime"),
            snapshot.get("fundingTimestamp"),
            raw.get("nextFundingTime"),
        )
    )
    rates = [
        float(item["funding_rate"])
        for item in history
        if item.get("funding_rate") is not None
    ]
    times = sorted(
        int(item["funding_time_ms"])
        for item in history
        if item.get("funding_time_ms") is not None
    )
    inferred_interval = None
    if len(times) >= 2:
        diffs = [b - a for a, b in zip(times, times[1:]) if b > a]
        if diffs:
            inferred_interval = diffs[-1] / 3_600_000.0
    interval = _optional_float(info.get("fundingIntervalHours"))
    if interval is None:
        interval = inferred_interval or FUNDING.default_interval_hours
    basis = ((mark - index) / index * 100.0) if mark is not None and index else None
    return {
        "funding_rate": rate,
        "funding_rate_source_ms": _optional_int(_first_present(
            snapshot.get("time"), raw.get("time"), snapshot.get("timestamp"))),
        "funding_interval_source": "exchange" if info.get("fundingIntervalHours") is not None else (
            "history" if inferred_interval else "default"),
        "funding_rate_previous": rates[-1] if rates else None,
        "funding_rate_mean": sum(rates) / len(rates) if rates else None,
        "funding_interval_hours": interval,
        "next_funding_time_ms": next_time,
        "funding_cap_rate": _optional_float(info.get("adjustedFundingRateCap")),
        "funding_floor_rate": _optional_float(info.get("adjustedFundingRateFloor")),
        "mark_price": mark,
        "index_price": index,
        "mark_index_basis_pct": basis,
        "funding_history": history,
    }


async def fetch_open_interest(collector: Any, symbol: str) -> Dict[str, Any]:
    """OI with source timestamps, consistent units and actual 5m-sample window."""
    result: Dict[str, Any] = {"oi": None, "oi_change_pct": None}
    try:
        if collector.exchange.has.get("fetchOpenInterestHistory"):
            async with collector._limiter:
                hist = await collector._exchange_call(
                    collector.exchange.fetch_open_interest_history,
                    symbol,
                    timeframe="5m",
                    limit=6,
                )
            result = normalize_oi_history(hist, now_ms=int(time.time()*1000))
        elif collector.exchange.has.get("fetchOpenInterest"):
            async with collector._limiter:
                oi = await collector._exchange_call(collector.exchange.fetch_open_interest, symbol)
            result = normalize_oi_history([oi], now_ms=int(time.time()*1000))
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch open interest: {e}")
    return result


async def fetch_long_short_ratio(collector: Any, symbol: str) -> Optional[float]:
    """Long/Short Account Ratio qua Binance Futures Data API."""
    cfg_exchange = get_collector_attr("EXCHANGE", EXCHANGE)
    if cfg_exchange.exchange_id != "binance":
        return None
    try:
        market = collector.exchange.market(symbol)
        raw_symbol = market.get("id") or symbol.split(":", 1)[0].replace("/", "")
        params = {"symbol": raw_symbol, "period": "1h", "limit": 1}
        session = await collector._get_session()
        url = get_collector_attr(
            "BINANCE_FUTURES_LS_RATIO_URL", BINANCE_FUTURES_LS_RATIO_URL
        )
        async with collector._limiter:
            async with session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json()
        if payload:
            return float(payload[0]["longShortRatio"])
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch long/short ratio: {e}")
    return None


async def fetch_derivatives(
    collector: Any, symbols: List[str]
) -> Dict[str, Dict[str, Any]]:
    """Enrich funding/OI/L-S cho shortlist, có cache phân tầng."""
    cache = getattr(collector, "_derivatives_cache", {})
    now = time.monotonic()
    output: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    for symbol in symbols:
        cached = cache.get(symbol)
        if cached and (now - cached[0]) < SCANNER.derivatives_cache_seconds:
            output[symbol] = dict(cached[1])
        else:
            missing.append(symbol)

    snapshots: Dict[str, Dict[str, Any]] = {}
    funding_info: Dict[str, Dict[str, Any]] = {}
    cfg_exchange = get_collector_attr("EXCHANGE", EXCHANGE)
    if cfg_exchange.exchange_id == "binance":
        snapshots, funding_info = await asyncio.gather(
            fetch_binance_funding_snapshot(collector),
            fetch_binance_funding_info(collector),
        )

    def _raw_id(symbol: str) -> str:
        try:
            market = collector.exchange.market(symbol)
            return str(market.get("id") or symbol.split(":", 1)[0].replace("/", ""))
        except Exception:
            return symbol.split(":", 1)[0].replace("/", "")

    if snapshots:
        for symbol, payload in output.items():
            raw_id = _raw_id(symbol)
            context = funding_context(
                collector,
                snapshots.get(raw_id),
                funding_info.get(raw_id),
                payload.get("funding_history") or [],
            )
            payload.update(context)

    async def _one(symbol: str):
        history_task = asyncio.create_task(fetch_funding_history(collector, symbol))
        oi_task = asyncio.create_task(fetch_open_interest(collector, symbol))
        ls_task = asyncio.create_task(fetch_long_short_ratio(collector, symbol))
        generic_task = (
            asyncio.create_task(fetch_generic_funding_snapshot(collector, symbol))
            if EXCHANGE.exchange_id != "binance" or not snapshots
            else None
        )
        gathered = await asyncio.gather(
            history_task,
            oi_task,
            ls_task,
            *([generic_task] if generic_task is not None else []),
        )
        history, oi_result, long_short = gathered[:3]
        raw_id = _raw_id(symbol)
        snapshot = (
            snapshots.get(raw_id)
            if snapshots
            else (gathered[3] if len(gathered) > 3 else {})
        )
        context = funding_context(
            collector,
            snapshot,
            funding_info.get(raw_id),
            history,
        )
        return symbol, {
            **context,
            "open_interest": oi_result.get("oi"),
            "open_interest_change_pct": oi_result.get("oi_change_pct"),
            "oi_observation": dict(oi_result),
            "long_short_ratio": long_short,
        }

    if missing:
        pairs = await asyncio.gather(*[_one(symbol) for symbol in missing])
        stored_at = time.monotonic()
        for symbol, payload in pairs:
            cache[symbol] = (stored_at, payload)
            output[symbol] = dict(payload)
        collector._derivatives_cache = cache
    elif snapshots:
        stored_at = time.monotonic()
        for symbol, payload in output.items():
            old = cache.get(symbol)
            cache[symbol] = (old[0] if old else stored_at, dict(payload))
        collector._derivatives_cache = cache
    return output


async def fetch_order_book(
    collector: Any, symbol: str, limit: int = 100
) -> Optional[Dict]:
    try:
        async with collector._limiter:
            return await collector._exchange_call(
                collector.exchange.fetch_order_book, symbol, limit=limit
            )
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch order book: {e}")
        return None


async def fetch_order_books(
    collector: Any, symbols: List[str], limit: int = 100
) -> Dict[str, Dict]:
    async def _one(sym: str):
        return sym, await fetch_order_book(collector, sym, limit=limit)

    pairs = await asyncio.gather(*[_one(symbol) for symbol in symbols])
    return {symbol: book for symbol, book in pairs if book}


async def fetch_taker_volume_flow(
    collector: Any, symbol: str
) -> Optional[TakerVolumeFlow]:
    try:
        cfg_liquidity = get_collector_attr("LIQUIDITY", LIQUIDITY)
        async with collector._limiter:
            trades = await collector._exchange_call(
                collector.exchange.fetch_trades, symbol, limit=cfg_liquidity.taker_flow_limit
            )
        if not trades:
            return None
            
        buy_volume = 0.0
        sell_volume = 0.0
        large_trade_volume = 0.0
        
        # Determine what's a "large" trade dynamically (e.g. > mean + 1 std)
        amounts = [float(t.get('amount', 0.0)) for t in trades]
        if not amounts:
            return None
        mean_amt = sum(amounts) / len(amounts)
        std_amt = (sum((a - mean_amt) ** 2 for a in amounts) / len(amounts)) ** 0.5
        large_threshold = mean_amt + std_amt
        
        for trade in trades:
            amt = float(trade.get('amount', 0.0))
            if trade.get('side') == 'buy':
                buy_volume += amt
            elif trade.get('side') == 'sell':
                sell_volume += amt
                
            if amt > large_threshold:
                large_trade_volume += amt
                
        total = buy_volume + sell_volume
        if total <= 0:
            return None
            
        large_trade_ratio = large_trade_volume / total
        taker_imbalance_ratio = (buy_volume - sell_volume) / total
        cumulative_volume_delta_1h = buy_volume - sell_volume
            
        return TakerVolumeFlow(
            symbol=symbol,
            buy_volume=buy_volume,
            sell_volume=sell_volume,
            buy_sell_ratio=(buy_volume / sell_volume) if sell_volume > 0 else float("inf"),
            buy_pressure_pct=buy_volume / total * 100.0,
            # For ML feature schema compat
            large_trade_ratio=large_trade_ratio,
            taker_imbalance_ratio=taker_imbalance_ratio,
            cumulative_volume_delta_1h=cumulative_volume_delta_1h
        )
    except Exception as e:
        log.debug(f"[{symbol}] Lỗi fetch taker raw trades: {e}")
        return None


async def fetch_taker_volume_flows(
    collector: Any, symbols: List[str]
) -> Dict[str, TakerVolumeFlow]:
    async def _one(sym: str):
        return sym, await fetch_taker_volume_flow(collector, sym)

    pairs = await asyncio.gather(*[_one(symbol) for symbol in symbols])
    return {symbol: flow for symbol, flow in pairs if flow is not None}
