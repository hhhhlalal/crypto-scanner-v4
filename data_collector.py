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
import time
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
from utils.http_backoff import (
    IP_BANNED,
    RATE_LIMITED,
    RateLimitPolicy,
    backoff_seconds,
    ban_seconds,
    classify_status,
    is_read_method,
    parse_retry_after,
    parse_used_weight,
    weight_pause_seconds,
)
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
    market_lifecycle,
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


def rate_limit_policy_from_config(scanner_cfg: Any) -> RateLimitPolicy:
    policy = RateLimitPolicy(
        max_retries=int(getattr(scanner_cfg, "rate_limit_max_retries", 3)),
        backoff_max_seconds=float(getattr(scanner_cfg, "rate_limit_backoff_max_seconds", 60.0)),
        ban_min_cooldown_seconds=float(
            getattr(scanner_cfg, "ip_ban_min_cooldown_seconds", 300.0)
        ),
        weight_soft_limit_pct=float(getattr(scanner_cfg, "weight_soft_limit_pct", 80.0)),
        weight_limit_1m=int(getattr(scanner_cfg, "binance_weight_limit_1m", 2400)),
    )
    policy.validate()
    return policy


DEFAULT_RATE_LIMIT_POLICY = rate_limit_policy_from_config(SCANNER)
# contract-identity-v1: exchange metadata counts for one day after it was loaded;
# refresh_stale_markets reloads it after half that, so a running scanner keeps a
# current rule and a stale cache cannot fund paper capital.
EXECUTION_RULE_MAX_AGE_MS = 24 * 60 * 60 * 1000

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
        exchange_class = getattr(ccxt_async, EXCHANGE.exchange_id)
        exchange_options = {
                "enableRateLimit": True,  # cơ chế throttle built-in của ccxt
                "timeout": EXCHANGE.request_timeout_ms,
                # defaultType='future' để lấy được funding rate / open interest
                "options": {"defaultType": "future"},
            }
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
        self._rate_limit_policy = rate_limit_policy_from_config(SCANNER)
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
        """Rule hợp đồng kèm nguồn và mốc biết (capital-eligibility-v3).

        Metadata sàn không cho mốc hiệu lực, nên rule được ghi là đã nhận và
        đang hiệu lực từ lần đầu thấy bộ ``markets`` này (đồng hồ máy, cùng đồng
        hồ với mốc quyết định khi đăng ký tín hiệu). Mốc này muộn hơn hoặc bằng
        lúc tải thật, nên không làm rule "biết sớm" hơn thực tế.
        """
        rules = market_execution_rules(self.exchange, symbol)
        markets = getattr(self.exchange, "markets", None)
        if markets is not None and id(markets) != getattr(self, "_markets_identity", None):
            self._markets_identity = id(markets)
            self._markets_seen_ms = int(time.time() * 1000)
        seen = getattr(self, "_markets_seen_ms", None)
        if seen is None:
            return rules
        # contract-identity-v1: the rule names its contract. The exchange is the
        # client that loaded these markets; the symbol is the market's own, else
        # the key this market was looked up by. Missing type or settle stay
        # missing. Metadata older than EXECUTION_RULE_MAX_AGE_MS stops counting
        # until markets are reloaded (``refresh_stale_markets``).
        exchange = getattr(self.exchange, "id", None)
        rules.update(event_ms=seen, received_ms=seen, effective_at_ms=seen,
                     valid_until_ms=seen + EXECUTION_RULE_MAX_AGE_MS,
                     requested_symbol=symbol)
        if isinstance(exchange, str) and exchange.strip():
            rules["exchange"] = exchange.strip()
        rules.setdefault("symbol", symbol)
        return rules

    async def refresh_stale_markets(self) -> bool:
        """Reload exchange metadata once half its rule lifetime has passed."""
        seen = getattr(self, "_markets_seen_ms", None)
        if seen is None or int(time.time() * 1000) - seen < EXECUTION_RULE_MAX_AGE_MS // 2:
            return False
        await self._exchange_call(self.exchange.load_markets, True)
        markets = getattr(self.exchange, "markets", None)
        if markets is not None and id(markets) == getattr(self, "_markets_identity", None):
            # Some clients refresh the same dict in place: the new load still counts.
            self._markets_seen_ms = int(time.time() * 1000)
        return True

    def _market_lifecycle(self, symbol: str) -> Dict[str, Any]:
        return market_lifecycle(self.exchange, symbol)

    def _record_http_status(self, status) -> None:
        monitor = getattr(self, "health_monitor", None)
        if monitor is not None:
            monitor.record_http_status(status)

    def _apply_rate_limit_signal(self, status, headers) -> Optional[float]:
        """Đặt lần dừng chung cho limiter từ một phản hồi 429/418 hoặc header weight.

        Trả về số giây đã dừng (None nếu không có gì phải làm). Dùng cho cả lệnh
        ccxt lẫn lệnh aiohttp trực tiếp, nên một lỗi 429 ở bất kỳ đâu cũng làm
        cả collector chậm lại.
        """
        limiter = getattr(self, "_limiter", None)
        if limiter is None or not hasattr(limiter, "pause"):
            return None
        policy = getattr(self, "_rate_limit_policy", None) or DEFAULT_RATE_LIMIT_POLICY
        code = classify_status(status)
        retry_after = parse_retry_after(headers)
        if code == IP_BANNED:
            seconds = ban_seconds(policy, retry_after)
            limiter.pause(seconds, "http_418")
            log.warning(
                f"Sàn trả 418 (IP bị chặn). Dừng mọi request {seconds:.0f}s, không thử lại."
            )
            return seconds
        if code == RATE_LIMITED:
            seconds = backoff_seconds(1, policy, retry_after)
            limiter.pause(seconds, "http_429")
            log.warning(f"Sàn trả 429. Tạm dừng mọi request {seconds:.1f}s.")
            return seconds
        seconds = weight_pause_seconds(parse_used_weight(headers), policy, time.time())
        if seconds > 0:
            limiter.pause(seconds, "weight_soft_limit")
            log.info(
                f"Weight đã dùng gần hạn mức phút; giãn nhịp {seconds:.0f}s tới phút kế tiếp."
            )
            return seconds
        return None

    @staticmethod
    def _rate_limit_status(exc: Exception) -> Optional[int]:
        """Lấy 418/429 từ lỗi ccxt. Binance đưa mã HTTP vào message."""
        status = classify_status(getattr(exc, "status", None))
        if status is not None:
            return status
        if not isinstance(exc, (ccxt_async.RateLimitExceeded, ccxt_async.DDoSProtection)):
            return None
        text = f" {exc} "
        if " 418 " in text:
            return IP_BANNED
        return RATE_LIMITED

    async def _exchange_call(self, method, *args, **kwargs):
        """Gọi một hàm ccxt; 429 thì chờ rồi thử lại lệnh đọc, 418 thì dừng hẳn."""
        policy = getattr(self, "_rate_limit_policy", None) or DEFAULT_RATE_LIMIT_POLICY
        attempt = 0
        while True:
            try:
                result = await method(*args, **kwargs)
            except Exception as exc:
                status = self._rate_limit_status(exc)
                if status is None:
                    self._record_http_status(getattr(exc, "status", None))
                    raise
                self._record_http_status(status)
                headers = getattr(getattr(self, "exchange", None), "last_response_headers", None)
                if status == IP_BANNED:
                    self._apply_rate_limit_signal(IP_BANNED, headers)
                    raise
                attempt += 1
                limiter = getattr(self, "_limiter", None)
                if (
                    attempt > int(policy.max_retries)
                    or not is_read_method(method)
                    or limiter is None
                    or not hasattr(limiter, "wait_turn")
                ):
                    self._apply_rate_limit_signal(RATE_LIMITED, headers)
                    raise
                seconds = backoff_seconds(attempt, policy, parse_retry_after(headers))
                limiter.pause(seconds, "http_429")
                log.warning(
                    f"429 khi gọi {getattr(method, '__name__', method)}; "
                    f"thử lại lần {attempt}/{policy.max_retries} sau {seconds:.1f}s."
                )
                await limiter.wait_turn()
                continue
            self._apply_rate_limit_signal(
                None, getattr(getattr(self, "exchange", None), "last_response_headers", None)
            )
            return result

    async def _observe_http_response(self, _session, _context, params):
        response = params.response
        self._record_http_status(response.status)
        self._apply_rate_limit_signal(response.status, getattr(response, "headers", None))

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            trace = aiohttp.TraceConfig()
            trace.on_request_end.append(self._observe_http_response)
            self._session = aiohttp.ClientSession(trace_configs=[trace])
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
