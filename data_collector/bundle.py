"""Symbol bundle and fine timeframe data collection."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
import pandas as pd

from config import TIMEFRAMES
from data_collector.models import SymbolMarketData, _optional_int, _first_present


async def fetch_symbol_bundle(
    collector: Any,
    symbol: str,
    ticker_snapshot: Optional[Dict] = None,
    include_derivatives: bool = True,
    as_of_ms: Optional[int] = None,
) -> SymbolMarketData:
    """Thu thập toàn bộ dữ liệu cho MỘT symbol (song song hoá nội bộ)."""
    cutoff_ms = (
        int(as_of_ms) if as_of_ms is not None else await collector.get_server_time_ms()
    )
    data = SymbolMarketData(
        symbol=symbol,
        as_of_ms=cutoff_ms,
        clock_skew_ms=(
            collector._server_clock_offset_ms
            if getattr(collector, "_server_time_available", False)
            else None
        ),
    )
    markets = getattr(getattr(collector, "exchange", None), "markets", None)
    if isinstance(markets, dict):
        market = markets.get(symbol)
        info = market.get("info") if isinstance(market, dict) else None
        if isinstance(info, dict) and isinstance(info.get("underlyingType"), str):
            data.paper_asset = info["underlyingType"].strip().upper() or None
    data.max_leverage = collector._market_max_leverage(symbol)
    data.execution_rules = collector._market_execution_rules(symbol)
    lifecycle = getattr(collector, "_market_lifecycle", None)
    if lifecycle is not None:
        value = lifecycle(symbol)
        data.contract_lifecycle = value if isinstance(value, dict) else {}

    # OHLCV chạy song song. Ticker ưu tiên snapshot bulk; phái sinh có
    # thể trì hoãn tới sau vòng shortlist để giảm hàng trăm request.
    tf_tasks = {
        tf: asyncio.create_task(
            collector._fetch_ohlcv_tf(symbol, tf, as_of_ms=cutoff_ms)
        )
        for tf in TIMEFRAMES.timeframes
    }
    ticker_task = (
        None if ticker_snapshot is not None else asyncio.create_task(collector._fetch_ticker(symbol))
    )
    derivatives_task = (
        asyncio.create_task(collector.fetch_derivatives([symbol]))
        if include_derivatives
        else None
    )

    for tf, task in tf_tasks.items():
        df = await task
        quality = getattr(collector, "_ohlcv_quality_cache", {}).get((symbol, tf))
        if quality is not None:
            data.quality_reports[tf] = quality
        if df is not None:
            data.ohlcv[tf] = df
        else:
            data.errors.append(f"no_ohlcv_{tf}")

    try:
        ticker = ticker_snapshot if ticker_snapshot is not None else await ticker_task
        data.last_price = ticker.get("last")
        info = ticker.get("info") or {}
        data.last_price_source_ms = _optional_int(_first_present(ticker.get("timestamp"), info.get("closeTime")))
        data.quote_volume_24h = ticker.get("quoteVolume") or info.get("quoteVolume")
        data.price_change_pct_24h = _first_present(ticker.get("percentage"), info.get("priceChangePercent"))
        if data.quote_volume_24h is None:
            base_volume = ticker.get("baseVolume")
            if base_volume is not None and data.last_price is not None:
                data.quote_volume_24h = float(base_volume) * float(data.last_price)
    except Exception as e:
        data.errors.append(f"ticker_error:{e}")

    if derivatives_task is not None:
        derivative_map = await derivatives_task
        payload = derivative_map.get(symbol, {})
        data.funding_rate = payload.get("funding_rate")
        data.funding_rate_previous = payload.get("funding_rate_previous")
        data.funding_rate_mean = payload.get("funding_rate_mean")
        data.funding_interval_hours = payload.get("funding_interval_hours")
        data.next_funding_time_ms = payload.get("next_funding_time_ms")
        data.funding_cap_rate = payload.get("funding_cap_rate")
        data.funding_floor_rate = payload.get("funding_floor_rate")
        data.mark_price = payload.get("mark_price")
        data.mark_price_source_ms = payload.get("funding_rate_source_ms")
        data.index_price = payload.get("index_price")
        data.mark_index_basis_pct = payload.get("mark_index_basis_pct")
        data.funding_history = list(payload.get("funding_history") or [])
        data.open_interest = payload.get("open_interest")
        data.open_interest_change_pct = payload.get("open_interest_change_pct")
        data.long_short_ratio = payload.get("long_short_ratio")

    return data


async def fetch_fine_timeframes(
    collector: Any,
    symbol: str,
    timeframes: List[str],
    *,
    as_of_ms: Optional[int] = None,
) -> Dict[str, pd.DataFrame]:
    """Fetch RIÊNG các khung nhỏ (1m/5m) cho scalp."""
    cutoff_ms = (
        int(as_of_ms) if as_of_ms is not None else await collector.get_server_time_ms()
    )
    tasks = {
        tf: asyncio.create_task(
            collector._fetch_ohlcv_tf(symbol, tf, as_of_ms=cutoff_ms)
        )
        for tf in timeframes
    }
    out: Dict[str, pd.DataFrame] = {}
    for tf, task in tasks.items():
        df = await task
        if df is not None:
            out[tf] = df
    return out
