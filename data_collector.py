"""
data_collector.py
==================
Module thu thập dữ liệu thị trường BẤT ĐỒNG BỘ cho toàn bộ vũ trụ coin
(vũ trụ động theo ngưỡng thanh khoản, có thể giới hạn bằng TOP_N_SYMBOLS).

Nguồn dữ liệu:
  - OHLCV đa khung thời gian (15m/1h/4h/1D) qua `ccxt.async_support`
    (REST async, tương thích rộng rãi mọi sàn ccxt hỗ trợ). Có thể nâng
    cấp lên `ccxt.pro` (WebSocket streaming) để giảm độ trễ hơn nữa -
    xem ghi chú ở cuối file.
  - Ticker 24h (giá, khối lượng, %change) qua ccxt.
  - Dữ liệu phái sinh cho shortlist: Funding Rate + Open Interest (qua
    ccxt) và Long/Short Ratio (Binance Futures Data API), có cache 5 phút.

Toàn bộ request được bọc qua AsyncRateLimiter để giới hạn số kết nối
đồng thời và khoảng cách tối thiểu giữa các lần gọi -> tránh bị sàn giới
hạn tốc độ (HTTP 418/429) hoặc khoá IP khi quét nhiều coin cùng lúc.

OHLCV cache theo thời điểm đóng nến, TA không repaint; ticker dùng bulk
snapshot để một universe 150 coin không tạo 150 request giống nhau.
"""
import asyncio
import json
import time
from dataclasses import dataclass, field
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
from learning.data_quality import (
    DataQualityReport,
    sanitize_closed_ohlcv,
    timeframe_to_milliseconds,
    timestamp_to_milliseconds,
)
from utils.logger import get_logger
from utils.rate_limiter import AsyncRateLimiter

log = get_logger("data_collector")

BINANCE_FUTURES_LS_RATIO_URL = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
BINANCE_FUTURES_TAKER_VOLUME_URL = "https://fapi.binance.com/futures/data/takerlongshortRatio"
BINANCE_FUTURES_MARK_FUNDING_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"
BINANCE_FUTURES_FUNDING_INFO_URL = "https://fapi.binance.com/fapi/v1/fundingInfo"
BINANCE_FUTURES_FUNDING_HISTORY_URL = "https://fapi.binance.com/fapi/v1/fundingRate"

# Không đưa tài sản neo giá hoặc token đòn bẩy vào dataset dự đoán xu hướng:
# chúng có phân phối return khác hẳn coin futures thông thường và dễ làm model
# học một baseline "không chuyển động" giả tạo.
_EXCLUDED_LIQUIDITY_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1",
}


@dataclass
class TakerVolumeFlow:
    symbol: str
    buy_volume: float
    sell_volume: float
    buy_sell_ratio: float
    buy_pressure_pct: float


@dataclass
class SymbolMarketData:
    """Toàn bộ dữ liệu thô thu thập được cho MỘT symbol trong một chu kỳ quét."""

    symbol: str
    ohlcv: Dict[str, pd.DataFrame] = field(default_factory=dict)  # timeframe -> DataFrame
    quality_reports: Dict[str, DataQualityReport] = field(default_factory=dict)
    as_of_ms: Optional[int] = None
    clock_skew_ms: Optional[int] = None

    last_price: Optional[float] = None
    quote_volume_24h: Optional[float] = None
    price_change_pct_24h: Optional[float] = None

    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    funding_history: List[Dict[str, Any]] = field(default_factory=list)
    open_interest: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None
    # Max leverage lấy từ market metadata công khai nếu sàn/ccxt có cung cấp.
    # Paper Portfolio còn áp hard cap và fallback riêng, không tin mù field này.
    max_leverage: Optional[float] = None
    # Snapshot rule công khai của contract tại chu kỳ phát tín hiệu. Paper
    # account dùng chúng để làm tròn quantity và kiểm tra minQty/minNotional;
    # tuyệt đối không phải thông tin tài khoản hay API giao dịch riêng tư.
    execution_rules: Dict[str, Any] = field(default_factory=dict)

    fetched_at: float = field(default_factory=time.time)
    errors: List[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        """Coin được coi là hợp lệ để phân tích nếu có ít nhất 1 khung thời gian OHLCV."""
        return len(self.ohlcv) > 0


class DataCollector:
    """
    Bọc một instance sàn ccxt (async) + một aiohttp session dùng chung,
    cung cấp các coroutine cấp cao để thu thập dữ liệu hàng loạt.
    """

    def __init__(self):
        exchange_class = getattr(ccxt_async, EXCHANGE.exchange_id)
        self.exchange = exchange_class(
            {
                "apiKey": EXCHANGE.api_key or None,
                "secret": EXCHANGE.api_secret or None,
                "enableRateLimit": True,  # cơ chế throttle built-in của ccxt
                "timeout": EXCHANGE.request_timeout_ms,
                # defaultType='future' để lấy được funding rate / open interest;
                # dữ liệu OHLCV/ticker vẫn hoạt động bình thường cho spot lẫn future.
                "options": {"defaultType": "future"},
            }
        )
        if EXCHANGE.testnet and hasattr(self.exchange, "set_sandbox_mode"):
            self.exchange.set_sandbox_mode(True)

        self._limiter = AsyncRateLimiter(
            max_concurrent=SCANNER.request_semaphore_limit,
            min_interval_ms=SCANNER.per_request_delay_ms,
        )
        self._session: Optional[aiohttp.ClientSession] = None

        # Cache có nhận thức thời điểm đóng nến. 1h/4h/1d không bị tải lại
        # mỗi 60 giây khi chắc chắn chưa thể xuất hiện một nến đã đóng mới.
        self._ohlcv_cache: Dict[Tuple[str, str], pd.DataFrame] = {}
        self._ohlcv_quality_cache: Dict[Tuple[str, str], DataQualityReport] = {}
        self._ohlcv_locks: Dict[Tuple[str, str], asyncio.Lock] = {}
        self._ohlcv_cache_hits: int = 0

        # Universe đổi chậm; ticker live được refresh riêng, dạng bulk một
        # request thay vì một request cho từng symbol.
        self._universe_cache: Dict[Tuple[Optional[int], float], List[str]] = {}
        self._universe_cache_ts: Dict[Tuple[Optional[int], float], float] = {}
        self._latest_tickers: Dict[str, Dict] = {}
        self._latest_tickers_at: float = 0.0

        # Funding/OI/L-S không cần gọi cho toàn bộ universe mỗi vòng. Scanner
        # chỉ enrich shortlist và tái dùng trong vài phút.
        self._derivatives_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._funding_info_cache: Dict[str, Dict[str, Any]] = {}
        self._funding_info_cache_at: float = 0.0
        self._funding_snapshot_cache: Dict[str, Dict[str, Any]] = {}
        self._funding_snapshot_cache_at: float = 0.0

        # Offset server-local được đồng bộ định kỳ. Mỗi scan cycle chụp đúng
        # một as_of_ms rồi truyền cho toàn bộ coin/timeframe, tránh việc vòng
        # quét dài vô tình trộn các candle cutoff khác nhau.
        self._server_clock_offset_ms: int = 0
        self._server_time_synced_at: float = 0.0
        self._server_time_available: bool = False

    def _market_max_leverage(self, symbol: str) -> Optional[float]:
        """Đọc max leverage từ metadata đã load, không phát sinh request mới."""
        try:
            market = self.exchange.market(symbol) or {}
        except Exception:
            market = (getattr(self.exchange, "markets", {}) or {}).get(symbol, {})
        info = market.get("info") or {}
        leverage_limits = (market.get("limits") or {}).get("leverage") or {}
        candidates = (
            leverage_limits.get("max"),
            market.get("maxLeverage"),
            info.get("maxLeverage"),
            info.get("max_leverage"),
            info.get("leverage"),
        )
        for value in candidates:
            parsed = self._optional_float(value)
            if parsed is not None and parsed >= 1:
                return parsed

        # Một số futures exchange chỉ trả initial margin %. Suy ra leverage
        # tối đa của bracket nhỏ nhất = 100 / initial-margin-percent.
        margin_pct = self._optional_float(
            info.get("requiredMarginPercent") or info.get("initialMarginPercent")
        )
        if margin_pct is not None and margin_pct > 0:
            return 100.0 / margin_pct
        return None

    def _market_execution_rules(self, symbol: str) -> Dict[str, Any]:
        """Chuẩn hóa PRICE/LOT/NOTIONAL filters từ metadata đã load.

        Ưu tiên raw Binance filters vì ``precision`` của CCXT có thể mang
        semantics khác nhau theo precisionMode. Unified limits chỉ làm
        fallback cho sàn khác hoặc metadata thiếu filter.
        """
        try:
            market = self.exchange.market(symbol) or {}
        except Exception:
            market = (getattr(self.exchange, "markets", {}) or {}).get(symbol, {})
        info = market.get("info") or {}
        filters = {
            str(item.get("filterType") or "").upper(): item
            for item in (info.get("filters") or [])
            if isinstance(item, dict)
        }
        lot = filters.get("MARKET_LOT_SIZE") or filters.get("LOT_SIZE") or {}
        price_filter = filters.get("PRICE_FILTER") or {}
        notional_filter = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
        limits = market.get("limits") or {}
        amount_limits = limits.get("amount") or {}
        cost_limits = limits.get("cost") or {}

        def first_positive(*values: Any) -> Optional[float]:
            for value in values:
                parsed = self._optional_float(value)
                if parsed is not None and parsed > 0:
                    return parsed
            return None

        contract_size = first_positive(market.get("contractSize"), 1.0) or 1.0
        return {
            "price_tick": first_positive(price_filter.get("tickSize")),
            "quantity_step": first_positive(lot.get("stepSize")),
            "min_quantity": first_positive(
                lot.get("minQty"), amount_limits.get("min")
            ),
            "max_quantity": first_positive(
                lot.get("maxQty"), amount_limits.get("max")
            ),
            "min_notional": first_positive(
                notional_filter.get("minNotional"),
                notional_filter.get("notional"),
                cost_limits.get("min"),
            ),
            "max_notional": first_positive(
                notional_filter.get("maxNotional"), cost_limits.get("max")
            ),
            "contract_size": contract_size,
            "source": "exchange_metadata",
        }

    async def _exchange_call(self, method, *args, **kwargs):
        # Record throttling before existing callers swallow errors or reuse cache.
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
        """Thời gian sàn đã hiệu chỉnh độ trễ; fallback an toàn về local UTC."""
        synced_at = getattr(self, "_server_time_synced_at", 0.0)
        if (
            not force
            and getattr(self, "_server_time_available", False)
            and time.monotonic() - synced_at < DATA_QUALITY.server_time_refresh_seconds
        ):
            return int(time.time() * 1000) + int(self._server_clock_offset_ms)

        local_before_ms = int(time.time() * 1000)
        try:
            async with self._limiter:
                server_ms = int(await self._exchange_call(self.exchange.fetch_time))
            local_after_ms = int(time.time() * 1000)
            local_midpoint_ms = (local_before_ms + local_after_ms) // 2
            self._server_clock_offset_ms = server_ms - local_midpoint_ms
            self._server_time_synced_at = time.monotonic()
            self._server_time_available = True
            if abs(self._server_clock_offset_ms) >= DATA_QUALITY.clock_skew_warn_ms:
                log.warning(
                    "Đồng hồ local lệch server "
                    f"{self._server_clock_offset_ms:+d}ms; đã dùng server cutoff"
                )
            return int(time.time() * 1000) + self._server_clock_offset_ms
        except Exception as exc:
            # Nếu sàn không hỗ trợ fetch_time hoặc endpoint tạm lỗi, vẫn chạy
            # với local time nhưng không giả vờ rằng clock skew đã được biết.
            self._server_time_available = False
            log.debug(f"Không đồng bộ được server time, dùng local UTC: {exc}")
            return int(time.time() * 1000)

    # ------------------------------------------------------------------
    # 1. Khám phá vũ trụ coin (Top-N theo khối lượng 24h)
    # ------------------------------------------------------------------
    async def get_top_n_usdt_pairs(
        self, n: Optional[int] = None, min_quote_volume: Optional[float] = None
    ) -> List[str]:
        """
        Lấy động TẤT CẢ cặp USDT có khối lượng giao dịch 24h (quoteVolume)
        MỚI NHẤT >= min_quote_volume, sắp xếp giảm dần theo khối lượng.

        n=None (mặc định) -> KHÔNG giới hạn số lượng theo thứ hạng, trả về
        MỌI coin đạt ngưỡng thanh khoản -> "càng nhiều coin càng nhiều cơ
        hội" nhưng vẫn lọc bỏ các pair thanh khoản quá thấp (dễ trượt giá,
        không thực sự là cơ hội giao dịch tốt dù điểm kỹ thuật đẹp).

        Nếu fetch lỗi (mất mạng, sàn bảo trì...) -> fallback về danh sách
        tĩnh trong config để scanner không bao giờ bị chặn hoàn toàn.
        """
        min_vol = min_quote_volume if min_quote_volume is not None else SCANNER.min_quote_volume_usdt
        cache_key = (n, float(min_vol))
        universe_cache = getattr(self, "_universe_cache", {})
        universe_cache_ts = getattr(self, "_universe_cache_ts", {})
        cached_symbols = universe_cache.get(cache_key)
        cached_at = universe_cache_ts.get(cache_key, 0.0)
        if cached_symbols and (time.monotonic() - cached_at) < SCANNER.universe_refresh_seconds:
            log.debug(f"Tái sử dụng universe {len(cached_symbols)} coin từ cache")
            return list(cached_symbols)
        try:
            # Binance Futures/Swap dùng symbol unified dạng BTC/USDT:USDT,
            # nên không thể lọc đơn giản bằng sym.endswith("/USDT").
            # Dùng metadata của market để chọn đúng contract USDT đang hoạt động.
            await self._exchange_call(self.exchange.load_markets)
            markets = self.exchange.markets
            allowed_symbols = set()
            for symbol, market in markets.items():
                base = str(market.get("base") or "").upper()
                if (
                    market.get("active", True)
                    and market.get("quote") == "USDT"
                    and (market.get("swap") or market.get("future"))
                    and base not in _EXCLUDED_LIQUIDITY_BASES
                ):
                    allowed_symbols.add(symbol)

            tickers = await self._exchange_call(self.exchange.fetch_tickers)
            # fetch_universe chạy ngay sau bước này có thể dùng cùng snapshot,
            # không cần gọi lại endpoint bulk ticker.
            self._latest_tickers = tickers
            self._latest_tickers_at = time.monotonic()
            best_by_base: Dict[str, tuple] = {}
            for sym, ticker in tickers.items():
                if sym not in allowed_symbols:
                    continue
                market = markets.get(sym) or {}
                base = str(market.get("base") or sym.split("/", 1)[0]).upper()

                # Ưu tiên quoteVolume. Một số market/ticker có thể thiếu field này,
                # khi đó ước lượng quote volume = baseVolume * last.
                quote_volume = ticker.get("quoteVolume") or (ticker.get("info") or {}).get("quoteVolume")
                if quote_volume is None:
                    base_volume = ticker.get("baseVolume")
                    last_price = ticker.get("last")
                    if base_volume is not None and last_price is not None:
                        quote_volume = float(base_volume) * float(last_price)

                try:
                    quote_volume = float(quote_volume) if quote_volume is not None else 0.0
                except (TypeError, ValueError):
                    quote_volume = 0.0

                if quote_volume > 0:
                    # Một base có thể vừa có perpetual vừa có dated future.
                    # Giữ một series/base và ưu tiên perpetual để tránh mẫu
                    # trùng/cấu trúc expiry làm nhiễu model.
                    priority = 2 if market.get("swap") else 1
                    current = best_by_base.get(base)
                    if current is None or (priority, quote_volume) > (current[0], current[1]):
                        best_by_base[base] = (priority, quote_volume, sym)

            ranked = [(item[2], item[1]) for item in best_by_base.values()]
            ranked.sort(key=lambda x: x[1], reverse=True)
            # Lọc theo ngưỡng thanh khoản TRƯỚC, rồi mới cắt theo n (nếu có
            # đặt n) — thứ tự này đảm bảo n (nếu dùng) luôn là "top N trong
            # số các coin đủ thanh khoản", không lẫn coin rác thanh khoản thấp.
            liquid = [(sym, vol) for sym, vol in ranked if vol >= min_vol]
            top = [sym for sym, _ in liquid[:n]]
            if not top:
                raise ValueError(
                    f"Danh sách top pairs rỗng sau khi lọc (markets={len(allowed_symbols)}, "
                    f"tickers={len(tickers)}, min_quote_volume={min_vol})"
                )

            log.info(
                f"Đã xác định {len(top)} cặp USDT đạt thanh khoản >= {min_vol:,.0f} USDT "
                f"(markets hợp lệ={len(allowed_symbols)}, tickers={len(tickers)}, "
                f"tổng coin đủ thanh khoản={len(liquid)})"
            )
            universe_cache[cache_key] = list(top)
            universe_cache_ts[cache_key] = time.monotonic()
            self._universe_cache = universe_cache
            self._universe_cache_ts = universe_cache_ts
            return top
        except Exception as e:
            log.warning(f"Không thể fetch Top-N động ({e}); dùng danh sách tĩnh dự phòng")
            from config import DEFAULT_FALLBACK_USDT_PAIRS

            # Lọc fallback theo market hiện tại nếu load_markets đã thành công,
            # tránh gửi các symbol cũ/đã delist sang các request OHLCV phía sau.
            try:
                if self.exchange.markets:
                    # Futures unified symbols thường có hậu tố :USDT, nên
                    # match theo base/quote thay vì so chuỗi BTC/USDT cứng.
                    fallback_bases = [sym.split("/", 1)[0] for sym in DEFAULT_FALLBACK_USDT_PAIRS]
                    market_by_base: Dict[str, str] = {}
                    for market_symbol, market in self.exchange.markets.items():
                        base = market.get("base")
                        if (
                            base not in fallback_bases
                            or market.get("quote") != "USDT"
                            or not market.get("active", True)
                        ):
                            continue
                        current = market_by_base.get(base)
                        # Ưu tiên linear swap/future vì collector đang chạy
                        # defaultType=future; spot chỉ là phương án cuối.
                        if current is None or market.get("swap") or market.get("future"):
                            market_by_base[base] = market_symbol
                    valid_fallback = [market_by_base[base] for base in fallback_bases if base in market_by_base]
                    if valid_fallback:
                        return valid_fallback[:n]
            except Exception:
                pass

            return DEFAULT_FALLBACK_USDT_PAIRS[:n]

    # ------------------------------------------------------------------
    # 2. Các hàm fetch cấp thấp (mỗi hàm tự bọc rate limiter + try/except)
    # ------------------------------------------------------------------
    def _get_fresh_cached_ohlcv(
        self, symbol: str, timeframe: str, now_ms: Optional[int] = None
    ) -> Optional[pd.DataFrame]:
        """Trả cache khi nến kế tiếp chắc chắn chưa đóng; không dùng TTL mù."""
        cache = getattr(self, "_ohlcv_cache", {})
        cached = cache.get((symbol, timeframe))
        if cached is None or cached.empty:
            return None
        try:
            interval_ms = timeframe_to_milliseconds(timeframe)
            last_open_ms = timestamp_to_milliseconds(cached.index[-1])
            current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
            # cached[-1] đã đóng ở last_open+interval. Cây kế tiếp chỉ trở
            # thành dữ liệu hợp lệ ở last_open+2*interval, cộng grace 2s.
            if current_ms < last_open_ms + 2 * interval_ms + 2_000:
                self._ohlcv_cache_hits = getattr(self, "_ohlcv_cache_hits", 0) + 1
                return cached
        except (ValueError, TypeError, IndexError):
            return None
        return None

    async def _fetch_ohlcv_tf(
        self, symbol: str, timeframe: str, *, as_of_ms: Optional[int] = None
    ) -> Optional[pd.DataFrame]:
        cutoff_ms = (
            int(as_of_ms) if as_of_ms is not None else await self.get_server_time_ms()
        )
        cached = self._get_fresh_cached_ohlcv(symbol, timeframe, now_ms=cutoff_ms)
        if cached is not None:
            return cached

        key = (symbol, timeframe)
        locks = getattr(self, "_ohlcv_locks", {})
        lock = locks.setdefault(key, asyncio.Lock())
        self._ohlcv_locks = locks
        async with lock:
            # News monitor và scanner có thể cùng hỏi một series đúng lúc;
            # kiểm tra lại sau khi lấy lock để chỉ một request thật sự bay đi.
            cached = self._get_fresh_cached_ohlcv(
                symbol, timeframe, now_ms=cutoff_ms
            )
            if cached is not None:
                return cached
            try:
                async with self._limiter:
                    raw = await self._exchange_call(self.exchange.fetch_ohlcv,
                        symbol, timeframe=timeframe, limit=TIMEFRAMES.ohlcv_limit
                    )
                if not raw or len(raw) < 60:
                    return None  # không đủ nến để tính EMA200 / ATR đáng tin cậy
                df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
                df.set_index("timestamp", inplace=True)
                # CCXT thường trả cả nến đang chạy. Không đưa nến đó vào feature
                # chính vì volume/indicator sẽ repaint theo từng lần scanner poll.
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
                        self._server_clock_offset_ms
                        if getattr(self, "_server_time_available", False)
                        else None
                    ),
                )
                self._ohlcv_quality_cache[key] = quality
                if clean is None or not quality.valid:
                    log.debug(
                        f"[{symbol}][{timeframe}] Dữ liệu không đạt quality gate: "
                        f"{quality.issues}"
                    )
                    return None
                if quality.missing_intervals:
                    log.debug(f"[{symbol}][{timeframe}] Có {quality.missing_intervals} khoảng nến bị thiếu")
                cache = getattr(self, "_ohlcv_cache", {})
                cache[key] = clean
                self._ohlcv_cache = cache
                return clean
            except Exception as e:
                log.debug(f"[{symbol}][{timeframe}] Lỗi fetch OHLCV: {e}")
                return None

    async def fetch_paper_repair_bars(self, requests, *, as_of_ms):
        """One historical page per leased paper gap; no indicator cache gate.

        Closed bars can be old or fewer than EMA200 needs. Resolve canonical
        futures aliases before fetching, but persist under the trade's DB key.
        """
        if len(requests) > 20:
            raise ValueError("Paper repair request budget exceeded")

        async def one(item):
            try:
                if item['exchange'] != self.exchange.id:
                    raise ValueError('Exchange mismatch')
                async with self._limiter:
                    await self._exchange_call(self.exchange.load_markets)
                    symbol = item['symbol']
                    canonical = symbol.upper().split(':', 1)[0]
                    markets = self.exchange.markets
                    futures = [s for s, m in markets.items()
                        if s.upper().split(':', 1)[0] == canonical and m.get('swap')
                        and m.get('linear', True)]
                    if ':' not in symbol and futures:
                        symbol = sorted(futures)[0]
                    if symbol not in markets or not (markets[symbol].get('swap') or markets[symbol].get('future')):
                        raise ValueError('Paper market unavailable')
                    raw = await asyncio.wait_for(self._exchange_call(self.exchange.fetch_ohlcv, symbol,
                        timeframe=item['timeframe'], since=item['since_ms'],
                        limit=min(1000, max(1, item['limit']))), timeout=15)
                if not raw:
                    return {'status': 'no_data', 'frame': None}
                frame = pd.DataFrame(raw, columns=['timestamp','open','high','low','close','volume'])
                frame['timestamp'] = pd.to_datetime(frame['timestamp'], unit='ms', utc=True)
                frame.set_index('timestamp', inplace=True)
                clean, quality = sanitize_closed_ohlcv(frame, item['timeframe'],
                    now_ms=as_of_ms, grace_ms=DATA_QUALITY.candle_close_grace_ms,
                    min_rows=1, check_staleness=False,
                    alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms)
                if clean is None or not quality.valid:
                    return {'status': 'invalid_bars', 'frame': None}
                return {'status': 'received', 'frame': clean}
            except Exception as exc:
                log.debug(f"Paper repair {item['symbol']}: {type(exc).__name__}")
                return {'status': 'fetch_error:' + type(exc).__name__, 'frame': None}

        return await asyncio.gather(*(one(item) for item in requests))

    async def fetch_live_mark_prices(self):
        """Uncached bulk USD-M marks with their original exchange timestamps."""
        if EXCHANGE.exchange_id not in ('binance', 'binanceusdm') or EXCHANGE.testnet:
            return []
        session = await self._get_session()
        async with self._limiter:
            async with session.get(BINANCE_FUTURES_MARK_FUNDING_URL,
                                   timeout=aiohttp.ClientTimeout(total=6)) as response:
                response.raise_for_status()
                payload = await response.json()
        return payload if isinstance(payload, list) else []

    async def fetch_display_history(self, symbol: str, timeframe: str):
        """Same exchange/limiter as the scanner; unclosed bars stay display-only."""
        from learning.market_observatory import TIMEFRAMES, valid_candle
        if timeframe not in TIMEFRAMES:
            return []
        # Request-start time prevents a slow REST response from overwriting newer WS candles.
        now = await self.get_server_time_ms()
        async with self._limiter:
            raw = await self._exchange_call(self.exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=120)
        interval = timeframe_to_milliseconds(timeframe)
        result = []
        for values in raw or []:
            if len(values) < 6:
                continue
            row = dict(zip(('event_time_ms','open','high','low','close','volume'), values[:6]))
            if not valid_candle(row) or int(row['event_time_ms']) > now:
                continue
            result.append({**row,'symbol':symbol,'timeframe':timeframe,
                'observed_at_ms':now,'closed':int(row['event_time_ms'])+interval<=now,
                'source':'collector_rest'})
        return result

    @staticmethod
    def parse_display_candle(payload, watched, now_ms):
        from learning.market_observatory import valid_candle
        from live_prices import contract_id
        if not isinstance(payload, dict):
            return None
        data = payload.get('data',payload)
        if not isinstance(data,dict) or data.get('e') != 'kline' or data.get('st',1) != 1:
            return None
        k = data.get('k')
        if not isinstance(k,dict):
            return None
        pair = next(((s,tf) for s,tf in watched
                     if contract_id('binance',s)==data.get('s') and tf==k.get('i')),None)
        if pair is None:
            return None
        try:
            event, opened = int(data['E']), int(k['t'])
            interval = timeframe_to_milliseconds(pair[1])
            if (event>now_ms+2000 or now_ms-event>15000 or opened>event
                    or opened % interval or opened+interval<event-15000
                    or (k.get('x') is True and opened+interval>event+1000)):
                return None
            row = {name:float(k[key]) for name,key in
                   [('open','o'),('high','h'),('low','l'),('close','c'),('volume','v')]}
            row.update(symbol=pair[0],timeframe=pair[1],event_time_ms=opened,
                       observed_at_ms=event,closed=k.get('x') is True,source='collector_ws')
            return row if valid_candle(row) else None
        except (KeyError,TypeError,ValueError,OverflowError):
            return None

    async def stream_display_candles(self, watchlist, accept, stop):
        """One public OHLCV stream for open setups; no marks-to-candle synthesis."""
        from live_prices import WS_URL, contract_id
        delay = 1
        while not stop.is_set():
            try:
                if not watchlist():
                    await asyncio.wait_for(stop.wait(),timeout=1)
                    continue
                session = await self._get_session()
                async with session.ws_connect(WS_URL,heartbeat=20,max_msg_size=1024*1024) as ws:
                    subscribed = set()
                    while not stop.is_set():
                        wanted = {contract_id('binance',s).lower()+'@kline_'+tf for s,tf in watchlist()}
                        for method, changed in (('UNSUBSCRIBE',subscribed-wanted),('SUBSCRIBE',wanted-subscribed)):
                            if changed:
                                await ws.send_json({'method':method,'params':sorted(changed),'id':int(time.time()*1000)})
                        subscribed = wanted
                        msg = await ws.receive(timeout=12)
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            payload = json.loads(msg.data)
                            if isinstance(payload,dict) and ('code' in payload or 'error' in payload):
                                raise ValueError('Candle subscription rejected')
                            row = self.parse_display_candle(payload,watchlist(),int(time.time()*1000))
                            if row:
                                accept(row)
                                delay = 1
                        elif msg.type in (aiohttp.WSMsgType.CLOSED,aiohttp.WSMsgType.CLOSE,aiohttp.WSMsgType.ERROR):
                            raise ConnectionError('Candle stream closed')
            except (aiohttp.ClientError,asyncio.TimeoutError,ConnectionError,ValueError,OSError) as exc:
                log.debug('Display candle reconnect: {}',type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(),timeout=delay)
            except asyncio.TimeoutError:
                pass
            delay = min(30,delay*2)

    async def fetch_intrabar_candles(
        self,
        watchlist: List[Dict[str, Any]],
        *,
        as_of_ms: Optional[int] = None,
    ) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Lấy duy nhất nến đang chạy cho các paper position đã OPEN.

        Luồng này cố ý tách khỏi OHLCV cache/quality gate vì nến chưa đóng chỉ
        được dùng để cảnh báo chạm TP/SL sớm. Nó không bao giờ được đưa vào TA,
        xác nhận entry, backtest hay nhãn training.
        """
        if not watchlist:
            return {}
        cutoff_ms = int(as_of_ms) if as_of_ms is not None else await self.get_server_time_ms()

        async def _one(item: Dict[str, Any]):
            symbol = str(item.get("symbol") or "").strip()
            timeframe = str(item.get("timeframe") or "").strip().lower()
            if not symbol or not timeframe:
                return None
            try:
                interval_ms = timeframe_to_milliseconds(timeframe)
                async with self._limiter:
                    raw = await self._exchange_call(self.exchange.fetch_ohlcv,
                        symbol, timeframe=timeframe, limit=2
                    )
                if not raw:
                    return None
                candle = raw[-1]
                if len(candle) < 6:
                    return None
                open_ms = int(candle[0])
                # Endpoint có thể trả cây vừa đóng nếu cây mới chưa được tạo.
                # Chỉ chấp nhận đúng một current candle đang hình thành.
                if open_ms > cutoff_ms + DATA_QUALITY.alignment_tolerance_ms:
                    return None
                if open_ms + interval_ms <= cutoff_ms - DATA_QUALITY.candle_close_grace_ms:
                    return None
                open_price, high, low, close, volume = (
                    self._optional_float(value) for value in candle[1:6]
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
        return {key: payload for result in results if result for key, payload in [result]}

    async def _fetch_tickers_snapshot(self) -> Dict[str, Dict]:
        """Một bulk request/chu kỳ, có fallback về snapshot gần nhất nếu lỗi."""
        cached = getattr(self, "_latest_tickers", {})
        cached_at = getattr(self, "_latest_tickers_at", 0.0)
        if cached and (time.monotonic() - cached_at) < SCANNER.ticker_cache_seconds:
            return cached
        try:
            async with self._limiter:
                tickers = await self._exchange_call(self.exchange.fetch_tickers)
            if tickers:
                self._latest_tickers = tickers
                self._latest_tickers_at = time.monotonic()
                return tickers
        except Exception as e:
            log.warning(f"Không fetch được bulk ticker, dùng snapshot gần nhất: {e}")
        return cached

    async def _fetch_ticker(self, symbol: str) -> Dict:
        async with self._limiter:
            return await self._exchange_call(self.exchange.fetch_ticker, symbol)

    @staticmethod
    def _optional_float(value: Any) -> Optional[float]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if pd.notna(number) else None

    @staticmethod
    def _optional_int(value: Any) -> Optional[int]:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _first_present(*values: Any) -> Any:
        return next((value for value in values if value is not None), None)

    async def _fetch_binance_funding_snapshot(self) -> Dict[str, Dict[str, Any]]:
        """Một request bulk lấy funding hiện tại + mark/index cho toàn sàn.

        Endpoint không truyền symbol có weight 10 nhưng thay thế tối đa 50
        request riêng lẻ, nên vừa nhanh hơn vừa nhẹ hơn rate-limit khi quét.
        Cache ngắn để countdown/rate không bị giữ cứng suốt 5 phút.
        """
        if EXCHANGE.exchange_id != "binance":
            return {}
        cached = getattr(self, "_funding_snapshot_cache", {})
        cached_at = getattr(self, "_funding_snapshot_cache_at", 0.0)
        if cached and time.monotonic() - cached_at < FUNDING.refresh_seconds:
            return cached
        try:
            session = await self._get_session()
            async with self._limiter:
                async with session.get(
                    BINANCE_FUTURES_MARK_FUNDING_URL,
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
                self._funding_snapshot_cache = parsed
                self._funding_snapshot_cache_at = time.monotonic()
                return parsed
        except Exception as e:
            log.debug(f"Lỗi bulk funding/mark price Binance: {e}")
        return cached

    async def _fetch_binance_funding_info(self) -> Dict[str, Dict[str, Any]]:
        """Cap/floor và interval điều chỉnh; symbol vắng mặt dùng mặc định 8h."""
        if EXCHANGE.exchange_id != "binance":
            return {}
        cached = getattr(self, "_funding_info_cache", {})
        cached_at = getattr(self, "_funding_info_cache_at", 0.0)
        if cached_at and time.monotonic() - cached_at < SCANNER.derivatives_cache_seconds:
            return cached
        try:
            session = await self._get_session()
            async with self._limiter:
                async with session.get(
                    BINANCE_FUTURES_FUNDING_INFO_URL,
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
            self._funding_info_cache = parsed
            self._funding_info_cache_at = time.monotonic()
            return parsed
        except Exception as e:
            log.debug(f"Lỗi funding info Binance: {e}")
            return cached

    async def _fetch_funding_history(self, symbol: str) -> List[Dict[str, Any]]:
        """Các kỳ funding đã thanh toán gần nhất, dùng đo độ bền và backtest."""
        try:
            if EXCHANGE.exchange_id == "binance":
                market = self.exchange.market(symbol)
                raw_symbol = market.get("id") or symbol.split(":", 1)[0].replace("/", "")
                session = await self._get_session()
                async with self._limiter:
                    async with session.get(
                        BINANCE_FUTURES_FUNDING_HISTORY_URL,
                        params={"symbol": raw_symbol, "limit": FUNDING.history_limit},
                        timeout=aiohttp.ClientTimeout(total=8),
                    ) as resp:
                        if resp.status != 200:
                            return []
                        rows = await resp.json()
                return [
                    {
                        "funding_time_ms": self._optional_int(row.get("fundingTime")),
                        "funding_rate": self._optional_float(row.get("fundingRate")),
                        "mark_price": self._optional_float(row.get("markPrice")),
                    }
                    for row in (rows or [])
                    if self._optional_int(row.get("fundingTime")) is not None
                    and self._optional_float(row.get("fundingRate")) is not None
                ]
            if self.exchange.has.get("fetchFundingRateHistory"):
                async with self._limiter:
                    rows = await self._exchange_call(self.exchange.fetch_funding_rate_history,
                        symbol, limit=FUNDING.history_limit
                    )
                return [
                    {
                        "funding_time_ms": self._optional_int(
                            row.get("timestamp") or row.get("fundingTimestamp")
                        ),
                        "funding_rate": self._optional_float(row.get("fundingRate")),
                        "mark_price": self._optional_float(row.get("markPrice")),
                    }
                    for row in (rows or [])
                    if self._optional_float(row.get("fundingRate")) is not None
                ]
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi fetch funding history: {e}")
        return []

    async def _fetch_generic_funding_snapshot(self, symbol: str) -> Dict[str, Any]:
        if not self.exchange.has.get("fetchFundingRate"):
            return {}
        try:
            async with self._limiter:
                return await self._exchange_call(self.exchange.fetch_funding_rate, symbol) or {}
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi fetch funding rate: {e}")
            return {}

    def _funding_context(
        self,
        snapshot: Optional[Dict[str, Any]],
        info: Optional[Dict[str, Any]],
        history: Optional[List[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        snapshot, info, history = snapshot or {}, info or {}, history or []
        raw = snapshot.get("info") if isinstance(snapshot.get("info"), dict) else {}
        rate = self._optional_float(self._first_present(
            snapshot.get("lastFundingRate"),
            snapshot.get("fundingRate"),
            raw.get("lastFundingRate"),
        ))
        mark = self._optional_float(self._first_present(
            snapshot.get("markPrice"), raw.get("markPrice")
        ))
        index = self._optional_float(self._first_present(
            snapshot.get("indexPrice"), raw.get("indexPrice")
        ))
        next_time = self._optional_int(
            self._first_present(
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
        interval = self._optional_float(info.get("fundingIntervalHours"))
        if interval is None:
            interval = inferred_interval or FUNDING.default_interval_hours
        basis = ((mark - index) / index * 100.0) if mark is not None and index else None
        return {
            "funding_rate": rate,
            "funding_rate_previous": rates[-1] if rates else None,
            "funding_rate_mean": sum(rates) / len(rates) if rates else None,
            "funding_interval_hours": interval,
            "next_funding_time_ms": next_time,
            "funding_cap_rate": self._optional_float(info.get("adjustedFundingRateCap")),
            "funding_floor_rate": self._optional_float(info.get("adjustedFundingRateFloor")),
            "mark_price": mark,
            "index_price": index,
            "mark_index_basis_pct": basis,
            "funding_history": history,
        }

    async def _fetch_open_interest(self, symbol: str) -> Dict[str, Optional[float]]:
        """
        Trả về {"oi": <giá trị OI mới nhất>, "oi_change_pct": <% thay đổi>}.
        Ưu tiên fetchOpenInterestHistory (nếu sàn hỗ trợ) để tính % thay đổi
        trong ~30 phút gần nhất (6 điểm dữ liệu x 5 phút); nếu không có thì
        chỉ lấy giá trị OI hiện tại (không có % thay đổi).
        """
        result: Dict[str, Optional[float]] = {"oi": None, "oi_change_pct": None}
        try:
            if self.exchange.has.get("fetchOpenInterestHistory"):
                async with self._limiter:
                    hist = await self._exchange_call(self.exchange.fetch_open_interest_history,
                        symbol, timeframe="5m", limit=6
                    )
                vals = [
                    h.get("openInterestAmount") or h.get("openInterestValue")
                    for h in (hist or [])
                    if h.get("openInterestAmount") or h.get("openInterestValue")
                ]
                if len(vals) >= 2 and vals[0]:
                    result["oi"] = vals[-1]
                    result["oi_change_pct"] = ((vals[-1] - vals[0]) / vals[0]) * 100.0
            elif self.exchange.has.get("fetchOpenInterest"):
                async with self._limiter:
                    oi = await self._exchange_call(self.exchange.fetch_open_interest, symbol)
                result["oi"] = oi.get("openInterestAmount") or oi.get("openInterestValue")
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi fetch open interest: {e}")
        return result

    async def _fetch_long_short_ratio(self, symbol: str) -> Optional[float]:
        """
        Long/Short Account Ratio: ccxt CHƯA chuẩn hoá endpoint này trên
        nhiều sàn, nên ta gọi trực tiếp Binance Futures Data API (public,
        không cần API key). Với các sàn khác trả về None (không chặn pipeline).
        """
        if EXCHANGE.exchange_id != "binance":
            return None
        try:
            # Với Binance Futures, unified symbol của ccxt có thể là
            # BTC/USDT:USDT. market['id'] mới là BTCUSDT đúng cho endpoint.
            market = self.exchange.market(symbol)
            raw_symbol = market.get("id") or symbol.split(":", 1)[0].replace("/", "")
            params = {"symbol": raw_symbol, "period": "1h", "limit": 1}
            session = await self._get_session()
            async with self._limiter:
                async with session.get(
                    BINANCE_FUTURES_LS_RATIO_URL,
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
        self, symbols: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """Enrich funding/OI/L-S cho shortlist, có cache phân tầng.

        Trước đây ba endpoint này được gọi cho mọi coin ở mọi chu kỳ. Với
        150 coin đó là 450 request trước cả vòng order book. Dữ liệu phái
        sinh giờ chỉ được lấy cho nhóm có volume/trend tiềm năng. Riêng
        funding hiện tại/mark/index dùng một bulk request và refresh nhanh;
        history/OI/L-S tái dùng cache dài hơn.
        """
        cache = getattr(self, "_derivatives_cache", {})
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
        if EXCHANGE.exchange_id == "binance":
            snapshots, funding_info = await asyncio.gather(
                self._fetch_binance_funding_snapshot(),
                self._fetch_binance_funding_info(),
            )

        def _raw_id(symbol: str) -> str:
            try:
                market = self.exchange.market(symbol)
                return str(market.get("id") or symbol.split(":", 1)[0].replace("/", ""))
            except Exception:
                return symbol.split(":", 1)[0].replace("/", "")

        # Funding live được ghi đè lên payload cache mỗi vòng refresh bulk;
        # OI/L-S/history không bị gọi lại theo nhịp 60 giây.
        if snapshots:
            for symbol, payload in output.items():
                raw_id = _raw_id(symbol)
                context = self._funding_context(
                    snapshots.get(raw_id),
                    funding_info.get(raw_id),
                    payload.get("funding_history") or [],
                )
                payload.update(context)

        async def _one(symbol: str):
            history_task = asyncio.create_task(self._fetch_funding_history(symbol))
            oi_task = asyncio.create_task(self._fetch_open_interest(symbol))
            ls_task = asyncio.create_task(self._fetch_long_short_ratio(symbol))
            generic_task = (
                asyncio.create_task(self._fetch_generic_funding_snapshot(symbol))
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
            snapshot = snapshots.get(raw_id) if snapshots else (gathered[3] if len(gathered) > 3 else {})
            context = self._funding_context(
                snapshot,
                funding_info.get(raw_id),
                history,
            )
            return symbol, {
                **context,
                "open_interest": oi_result.get("oi"),
                "open_interest_change_pct": oi_result.get("oi_change_pct"),
                "long_short_ratio": long_short,
            }

        if missing:
            pairs = await asyncio.gather(*[_one(symbol) for symbol in missing])
            stored_at = time.monotonic()
            for symbol, payload in pairs:
                cache[symbol] = (stored_at, payload)
                output[symbol] = dict(payload)
            self._derivatives_cache = cache
        elif snapshots:
            # Giữ funding live mới trong cache để caller đơn lẻ trong cùng
            # chu kỳ cũng nhìn thấy cùng một snapshot nhất quán.
            stored_at = time.monotonic()
            for symbol, payload in output.items():
                old = cache.get(symbol)
                cache[symbol] = (old[0] if old else stored_at, dict(payload))
            self._derivatives_cache = cache
        return output

    async def fetch_order_book(self, symbol: str, limit: int = 100) -> Optional[Dict]:
        """Fetch order book live cho một ứng viên đã qua vòng lọc sơ bộ."""
        try:
            async with self._limiter:
                return await self._exchange_call(self.exchange.fetch_order_book, symbol, limit=limit)
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi fetch order book: {e}")
            return None

    async def fetch_order_books(self, symbols: List[str], limit: int = 100) -> Dict[str, Dict]:
        """Fetch song song nhưng chỉ cho shortlist, tránh quét depth của toàn thị trường."""
        async def _one(sym: str):
            return sym, await self.fetch_order_book(sym, limit=limit)

        pairs = await asyncio.gather(*[_one(symbol) for symbol in symbols])
        return {symbol: book for symbol, book in pairs if book}

    async def fetch_taker_volume_flow(self, symbol: str) -> Optional[TakerVolumeFlow]:
        """Taker buy/sell volume thật của Binance USD-M cho shortlist."""
        if EXCHANGE.exchange_id != "binance":
            return None
        try:
            market = self.exchange.market(symbol)
            raw_symbol = market.get("id") or symbol.split(":", 1)[0].replace("/", "")
            params = {
                "symbol": raw_symbol,
                "period": LIQUIDITY.taker_flow_period,
                "limit": LIQUIDITY.taker_flow_limit,
            }
            session = await self._get_session()
            async with self._limiter:
                async with session.get(
                    BINANCE_FUTURES_TAKER_VOLUME_URL,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as resp:
                    if resp.status != 200:
                        return None
                    payload = await resp.json()
            buy_volume = sum(float(row.get("buyVol") or 0.0) for row in (payload or []))
            sell_volume = sum(float(row.get("sellVol") or 0.0) for row in (payload or []))
            total = buy_volume + sell_volume
            if total <= 0:
                return None
            return TakerVolumeFlow(
                symbol=symbol,
                buy_volume=buy_volume,
                sell_volume=sell_volume,
                buy_sell_ratio=(buy_volume / sell_volume) if sell_volume > 0 else float("inf"),
                buy_pressure_pct=buy_volume / total * 100.0,
            )
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi fetch taker buy/sell volume: {e}")
            return None

    async def fetch_taker_volume_flows(self, symbols: List[str]) -> Dict[str, TakerVolumeFlow]:
        async def _one(sym: str):
            return sym, await self.fetch_taker_volume_flow(sym)

        pairs = await asyncio.gather(*[_one(symbol) for symbol in symbols])
        return {symbol: flow for symbol, flow in pairs if flow is not None}

    # ------------------------------------------------------------------
    # 3. Thu thập toàn bộ dữ liệu cho MỘT symbol (song song hoá nội bộ)
    # ------------------------------------------------------------------
    async def fetch_symbol_bundle(
        self,
        symbol: str,
        ticker_snapshot: Optional[Dict] = None,
        include_derivatives: bool = True,
        as_of_ms: Optional[int] = None,
    ) -> SymbolMarketData:
        cutoff_ms = (
            int(as_of_ms) if as_of_ms is not None else await self.get_server_time_ms()
        )
        data = SymbolMarketData(
            symbol=symbol,
            as_of_ms=cutoff_ms,
            clock_skew_ms=(
                self._server_clock_offset_ms
                if getattr(self, "_server_time_available", False)
                else None
            ),
        )
        data.max_leverage = self._market_max_leverage(symbol)
        data.execution_rules = self._market_execution_rules(symbol)

        # OHLCV chạy song song. Ticker ưu tiên snapshot bulk; phái sinh có
        # thể trì hoãn tới sau vòng shortlist để giảm hàng trăm request.
        tf_tasks = {
            tf: asyncio.create_task(
                self._fetch_ohlcv_tf(symbol, tf, as_of_ms=cutoff_ms)
            )
            for tf in TIMEFRAMES.timeframes
        }
        ticker_task = (
            None if ticker_snapshot is not None else asyncio.create_task(self._fetch_ticker(symbol))
        )
        derivatives_task = (
            asyncio.create_task(self.fetch_derivatives([symbol]))
            if include_derivatives
            else None
        )

        for tf, task in tf_tasks.items():
            df = await task
            quality = getattr(self, "_ohlcv_quality_cache", {}).get((symbol, tf))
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
            data.quote_volume_24h = ticker.get("quoteVolume") or info.get("quoteVolume")
            data.price_change_pct_24h = ticker.get("percentage") or info.get("priceChangePercent")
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
            data.index_price = payload.get("index_price")
            data.mark_index_basis_pct = payload.get("mark_index_basis_pct")
            data.funding_history = list(payload.get("funding_history") or [])
            data.open_interest = payload.get("open_interest")
            data.open_interest_change_pct = payload.get("open_interest_change_pct")
            data.long_short_ratio = payload.get("long_short_ratio")

        return data

    # ------------------------------------------------------------------
    # 3b. Fetch RIÊNG các khung nhỏ (1m/5m) cho scalp — CHỈ gọi cho những
    # coin đã qua vòng lọc "con nước" (xem scanner_core._run_scalp_pass),
    # KHÔNG fetch cho toàn bộ vũ trụ coin để tránh tốn rate-limit vô ích.
    # ------------------------------------------------------------------
    async def fetch_fine_timeframes(
        self,
        symbol: str,
        timeframes: List[str],
        *,
        as_of_ms: Optional[int] = None,
    ) -> Dict[str, pd.DataFrame]:
        cutoff_ms = (
            int(as_of_ms) if as_of_ms is not None else await self.get_server_time_ms()
        )
        tasks = {
            tf: asyncio.create_task(
                self._fetch_ohlcv_tf(symbol, tf, as_of_ms=cutoff_ms)
            )
            for tf in timeframes
        }
        out: Dict[str, pd.DataFrame] = {}
        for tf, task in tasks.items():
            df = await task
            if df is not None:
                out[tf] = df
        return out

    # ------------------------------------------------------------------
    # 4. Thu thập hàng loạt cho TOÀN BỘ vũ trụ coin động
    # ------------------------------------------------------------------
    async def fetch_universe(
        self,
        symbols: List[str],
        include_derivatives: bool = True,
        *,
        as_of_ms: Optional[int] = None,
    ) -> Dict[str, SymbolMarketData]:
        """
        Quét đồng thời toàn bộ danh sách symbol bằng asyncio.gather + task pool.
        Mỗi symbol được "guard" riêng: nếu 1 coin lỗi bất ngờ (exception
        không lường trước), nó chỉ ghi lỗi vào SymbolMarketData.errors chứ
        KHÔNG làm crash cả batch (fail-isolated).
        """
        start = time.perf_counter()
        results: Dict[str, SymbolMarketData] = {}
        cache_hits_before = getattr(self, "_ohlcv_cache_hits", 0)
        cutoff_ms = (
            int(as_of_ms) if as_of_ms is not None else await self.get_server_time_ms()
        )
        tickers = await self._fetch_tickers_snapshot()

        async def _guarded(sym: str):
            try:
                return sym, await self.fetch_symbol_bundle(
                    sym,
                    ticker_snapshot=tickers.get(sym),
                    include_derivatives=include_derivatives,
                    as_of_ms=cutoff_ms,
                )
            except Exception as e:  # noqa: BLE001 - cố ý bắt mọi lỗi không lường trước
                log.error(f"[{sym}] Lỗi thu thập dữ liệu không xác định: {e}")
                bad = SymbolMarketData(symbol=sym)
                bad.errors.append(str(e))
                return sym, bad

        tasks = [asyncio.create_task(_guarded(s)) for s in symbols]
        for coro in asyncio.as_completed(tasks):
            sym, bundle = await coro
            results[sym] = bundle

        elapsed = time.perf_counter() - start
        ok_count = sum(1 for b in results.values() if b.is_valid)
        cache_hits = getattr(self, "_ohlcv_cache_hits", 0) - cache_hits_before
        log.info(
            f"Thu thập dữ liệu xong: {ok_count}/{len(symbols)} symbol hợp lệ "
            f"trong {elapsed:.2f}s (OHLCV cache hit={cache_hits})"
        )
        return results


# =============================================================================
# GHI CHÚ NÂNG CẤP: ccxt.pro (WebSocket streaming)
# =============================================================================
# Để giảm độ trễ hơn nữa (đặc biệt với khung 15m realtime), có thể thay thế
# fetch_ohlcv REST bằng `watch_ohlcv` của ccxt.pro:
#
#   import ccxt.pro as ccxtpro
#   exchange = ccxtpro.binance({...})
#   while True:
#       candles = await exchange.watch_ohlcv(symbol, timeframe)  # push-based
#
# ccxt.pro duy trì kết nối WebSocket bền vững thay vì poll REST liên tục,
# phù hợp khi cần quét với chu kỳ < 60s. Module này dùng REST async (miễn
# phí, không cần license ccxt.pro) để đảm bảo chạy được ngay ở mọi sàn.
