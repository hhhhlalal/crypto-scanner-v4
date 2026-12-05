"""
data_collector.py
==================
Module thu thập dữ liệu thị trường BẤT ĐỒNG BỘ cho toàn bộ vũ trụ coin.
Facade gọn nhẹ điều phối các submodules:
  - _collector_models: Dataclass & helper parse dữ liệu
  - _collector_metadata: Thông tin max leverage & execution rules
  - _collector_universe: Đồng bộ thời gian server & phát hiện universe
  - _collector_candles: OHLCV, caching, repair bars, display candles
  - _collector_derivatives: Funding, OI, Long/Short ratio, Taker volume, Order book
  - _collector_bundle: Symbol bundle & fine timeframe collection
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import ccxt.async_support as ccxt_async
import pandas as pd

from config import (
    DATA_QUALITY,
    EXCHANGE,
    FUNDING,
    INDICATORS,
    LIQUIDITY,
    SCANNER,
    TIMEFRAMES,
)
from learning.data_quality import DataQualityReport
from utils.logger import get_logger
from utils.rate_limiter import AsyncRateLimiter

from _collector_models import (
    BINANCE_FUTURES_FUNDING_HISTORY_URL,
    BINANCE_FUTURES_FUNDING_INFO_URL,
    BINANCE_FUTURES_LS_RATIO_URL,
    BINANCE_FUTURES_MARK_FUNDING_URL,
    BINANCE_FUTURES_TAKER_VOLUME_URL,
    _EXCLUDED_LIQUIDITY_BASES,
    SymbolMarketData,
    TakerVolumeFlow,
    _first_present,
    _optional_float,
    _optional_int,
)
from _collector_metadata import (
    market_execution_rules,
    market_max_leverage,
)
from _collector_universe import (
    fetch_universe,
    get_server_time_ms,
    get_top_n_usdt_pairs,
)
from _collector_candles import (
    fetch_display_history,
    fetch_intrabar_candles,
    fetch_live_mark_prices,
    fetch_ohlcv_tf,
    fetch_paper_repair_bars,
    get_fresh_cached_ohlcv,
    parse_display_candle,
    stream_display_candles,
)
from _collector_derivatives import (
    fetch_binance_funding_info,
    fetch_binance_funding_snapshot,
    fetch_derivatives,
    fetch_funding_history,
    fetch_generic_funding_snapshot,
    fetch_long_short_ratio,
    fetch_open_interest,
    fetch_order_book,
    fetch_order_books,
    fetch_taker_volume_flow,
    fetch_taker_volume_flows,
    fetch_ticker,
    fetch_tickers_snapshot,
    funding_context,
)
from _collector_bundle import (
    fetch_fine_timeframes,
    fetch_symbol_bundle,
)

log = get_logger("data_collector")

__all__ = [
    "BINANCE_FUTURES_FUNDING_HISTORY_URL",
    "BINANCE_FUTURES_FUNDING_INFO_URL",
    "BINANCE_FUTURES_LS_RATIO_URL",
    "BINANCE_FUTURES_MARK_FUNDING_URL",
    "BINANCE_FUTURES_TAKER_VOLUME_URL",
    "_EXCLUDED_LIQUIDITY_BASES",
    "SymbolMarketData",
    "TakerVolumeFlow",
    "DataCollector",
]


class DataCollector:
    """
    Bọc một instance sàn ccxt (async) + một aiohttp session dùng chung,
    cung cấp các coroutine cấp cao để thu thập dữ liệu hàng loạt.
    """

    _optional_float = staticmethod(_optional_float)
    _optional_int = staticmethod(_optional_int)
    _first_present = staticmethod(_first_present)
    parse_display_candle = staticmethod(parse_display_candle)

    def __init__(self, *, public_only: bool = False):
        self.public_only = bool(public_only)
        exchange_class = getattr(ccxt_async, EXCHANGE.exchange_id)
        exchange_options = {
                "enableRateLimit": True,  # cơ chế throttle built-in của ccxt
                "timeout": EXCHANGE.request_timeout_ms,
                # defaultType='future' để lấy được funding rate / open interest
                "options": {"defaultType": "future"},
            }
        if public_only:
            exchange_options["aiohttp_trust_env"] = True
        if not public_only:
            exchange_options.update(apiKey=EXCHANGE.api_key or None,
                                    secret=EXCHANGE.api_secret or None)
        self.exchange = exchange_class(exchange_options)
        if EXCHANGE.testnet and hasattr(self.exchange, "set_sandbox_mode"):
            self.exchange.set_sandbox_mode(True)

        self._limiter = AsyncRateLimiter(
            max_concurrent=SCANNER.request_semaphore_limit,
            min_interval_ms=SCANNER.per_request_delay_ms,
        )
        self._session: Optional[aiohttp.ClientSession] = None

        # Cache có nhận thức thời điểm đóng nến
        self._ohlcv_cache: Dict[Tuple[str, str], pd.DataFrame] = {}
        self._ohlcv_quality_cache: Dict[Tuple[str, str], DataQualityReport] = {}
        self._ohlcv_locks: Dict[Tuple[str, str], asyncio.Lock] = {}
        self._ohlcv_cache_hits: int = 0

        # Universe cache
        self._universe_cache: Dict[Tuple[Optional[int], float], List[str]] = {}
        self._universe_cache_ts: Dict[Tuple[Optional[int], float], float] = {}
        self._latest_tickers: Dict[str, Dict] = {}
        self._latest_tickers_at: float = 0.0

        # Derivatives cache
        self._derivatives_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._funding_info_cache: Dict[str, Dict[str, Any]] = {}
        self._funding_info_cache_at: float = 0.0
        self._funding_snapshot_cache: Dict[str, Dict[str, Any]] = {}
        self._funding_snapshot_cache_at: float = 0.0

        # Server clock offset
        self._server_clock_offset_ms: int = 0
        self._server_time_synced_at: float = 0.0
        self._server_time_available: bool = False

    def _market_max_leverage(self, symbol: str) -> Optional[float]:
        return market_max_leverage(self.exchange, symbol)

    def _market_execution_rules(self, symbol: str) -> Dict[str, Any]:
        return market_execution_rules(self.exchange, symbol)

    async def _exchange_call(self, method, *args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except Exception as exc:
            monitor = getattr(self, "health_monitor", None)
            if monitor is not None:
                if isinstance(exc, (ccxt_async.RateLimitExceeded, ccxt_async.DDoSProtection)):
                    monitor.record_http_status(429)
                else:
                    monitor.record_http_status(getattr(exc, "status", None))
            raise

    async def _observe_http_response(self, _session, _context, params):
        monitor = getattr(self, "health_monitor", None)
        if monitor is not None:
            monitor.record_http_status(params.response.status)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            trace = aiohttp.TraceConfig()
            trace.on_request_end.append(self._observe_http_response)
            self._session = aiohttp.ClientSession(trace_configs=[trace],
                trust_env=getattr(self, "public_only", False))
        return self._session

    async def close(self) -> None:
        await self.exchange.close()
        if self._session and not self._session.closed:
            await self._session.close()

    @property
    def clock_skew_ms(self) -> Optional[int]:
        if not getattr(self, "_server_time_available", False):
            return None
        return int(self._server_clock_offset_ms)

    async def get_server_time_ms(self, *, force: bool = False) -> int:
        return await get_server_time_ms(self, force=force)

    async def get_top_n_usdt_pairs(
        self,
        n: Optional[int] = None,
        min_quote_volume: Optional[float] = None,
    ) -> List[str]:
        return await get_top_n_usdt_pairs(self, n=n, min_quote_volume=min_quote_volume)

    def _get_fresh_cached_ohlcv(
        self, symbol: str, timeframe: str, now_ms: Optional[int] = None
    ) -> Optional[pd.DataFrame]:
        return get_fresh_cached_ohlcv(self, symbol, timeframe, now_ms=now_ms)

    async def _fetch_ohlcv_tf(
        self, symbol: str, timeframe: str, *, as_of_ms: Optional[int] = None
    ) -> Optional[pd.DataFrame]:
        return await fetch_ohlcv_tf(self, symbol, timeframe, as_of_ms=as_of_ms)

    async def fetch_paper_repair_bars(
        self, requests: List[Dict[str, Any]], *, as_of_ms: Optional[int] = None
    ) -> Dict[str, pd.DataFrame]:
        return await fetch_paper_repair_bars(self, requests, as_of_ms=as_of_ms)

    async def fetch_live_mark_prices(self) -> Dict[str, float]:
        return await fetch_live_mark_prices(self)

    async def fetch_display_history(
        self, symbol: str, timeframe: str
    ) -> List[Dict[str, Any]]:
        return await fetch_display_history(self, symbol, timeframe)

    async def stream_display_candles(
        self, watchlist: List[str], accept: Any, stop: asyncio.Event
    ) -> None:
        await stream_display_candles(self, watchlist, accept, stop)

    async def fetch_intrabar_candles(
        self, items: List[Dict[str, Any]], as_of_ms: Optional[int] = None
    ) -> Dict[str, pd.DataFrame]:
        return await fetch_intrabar_candles(self, items, as_of_ms=as_of_ms)

    async def _fetch_tickers_snapshot(self) -> Dict[str, Dict]:
        return await fetch_tickers_snapshot(self)

    async def _fetch_ticker(self, symbol: str) -> Dict:
        return await fetch_ticker(self, symbol)

    async def _fetch_binance_funding_snapshot(self) -> Dict[str, Dict[str, Any]]:
        return await fetch_binance_funding_snapshot(self)

    async def _fetch_binance_funding_info(self) -> Dict[str, Dict[str, Any]]:
        return await fetch_binance_funding_info(self)

    async def _fetch_funding_history(self, symbol: str) -> List[Dict[str, Any]]:
        return await fetch_funding_history(self, symbol)

    async def _fetch_generic_funding_snapshot(self, symbol: str) -> Dict[str, Any]:
        return await fetch_generic_funding_snapshot(self, symbol)

    def _funding_context(
        self,
        snapshot: Optional[Dict[str, Any]],
        info: Optional[Dict[str, Any]],
        history: Optional[List[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        return funding_context(self, snapshot, info, history)

    async def _fetch_open_interest(self, symbol: str) -> Dict[str, Optional[float]]:
        return await fetch_open_interest(self, symbol)

    async def _fetch_long_short_ratio(self, symbol: str) -> Optional[float]:
        return await fetch_long_short_ratio(self, symbol)

    async def fetch_derivatives(
        self, symbols: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        return await fetch_derivatives(self, symbols)

    async def fetch_order_book(
        self, symbol: str, limit: int = 100
    ) -> Optional[Dict]:
        return await fetch_order_book(self, symbol, limit=limit)

    async def fetch_order_books(
        self, symbols: List[str], limit: int = 100
    ) -> Dict[str, Dict]:
        return await fetch_order_books(self, symbols, limit=limit)

    async def fetch_taker_volume_flow(
        self, symbol: str
    ) -> Optional[TakerVolumeFlow]:
        return await fetch_taker_volume_flow(self, symbol)

    async def fetch_taker_volume_flows(
        self, symbols: List[str]
    ) -> Dict[str, TakerVolumeFlow]:
        return await fetch_taker_volume_flows(self, symbols)

    async def fetch_symbol_bundle(
        self,
        symbol: str,
        ticker_snapshot: Optional[Dict] = None,
        include_derivatives: bool = True,
        as_of_ms: Optional[int] = None,
    ) -> SymbolMarketData:
        return await fetch_symbol_bundle(
            self,
            symbol,
            ticker_snapshot=ticker_snapshot,
            include_derivatives=include_derivatives,
            as_of_ms=as_of_ms,
        )

    async def fetch_fine_timeframes(
        self,
        symbol: str,
        timeframes: List[str],
        *,
        as_of_ms: Optional[int] = None,
    ) -> Dict[str, pd.DataFrame]:
        return await fetch_fine_timeframes(
            self,
            symbol,
            timeframes,
            as_of_ms=as_of_ms,
        )

    async def fetch_universe(
        self,
        symbols: List[str],
        include_derivatives: bool = True,
        *,
        as_of_ms: Optional[int] = None,
    ) -> Dict[str, SymbolMarketData]:
        return await fetch_universe(
            self,
            symbols,
            include_derivatives=include_derivatives,
            as_of_ms=as_of_ms,
        )
