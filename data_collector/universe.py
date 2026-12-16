"""Universe discovery, server time synchronization, and bulk universe collection."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from config import DATA_QUALITY, SCANNER, DEFAULT_FALLBACK_USDT_PAIRS
from utils.logger import get_logger
from data_collector.models import SymbolMarketData, _EXCLUDED_LIQUIDITY_BASES

log = get_logger("data_collector")


async def get_server_time_ms(collector: Any, *, force: bool = False) -> int:
    """Share a bounded /time sample. Queueing for a permit is not network RTT."""
    lock = getattr(collector, "_clock_sync_lock", None)
    if lock is None:
        lock = collector._clock_sync_lock = asyncio.Lock()
    async with lock:
        now = time.monotonic()
        if not force:
            if (getattr(collector, "_server_time_available", False)
                    and now - collector._server_time_synced_at < DATA_QUALITY.server_time_refresh_seconds):
                local = int(time.time() * 1000)
                synced_wall = getattr(collector, "_clock_synced_wall_ms", None)
                elapsed = round((now - collector._server_time_synced_at) * 1000)
                # A wall clock correction invalidates the cached server-local offset.
                if synced_wall is None or abs(local - synced_wall - elapsed) <= 100:
                    return local + int(collector._server_clock_offset_ms)
            if now < getattr(collector, "_clock_retry_after", 0.0):
                return int(time.time() * 1000)
        try:
            async with collector._limiter:
                start = time.monotonic()
                before_ms = int(time.time() * 1000)
                server_ms = int(await collector._exchange_call(collector.exchange.fetch_time))
                after_ms = int(time.time() * 1000)
                end = time.monotonic()
            # The call may still include a ccxt throttle, retries or an event
            # loop stall. Do not advance the candle cutoff using a noisy sample.
            rtt = round((end - start) * 1000)
            offset = server_ms - (before_ms + after_ms) // 2
            threshold = DATA_QUALITY.clock_skew_warn_ms
            sample = {"queue_ms": round((start-now)*1000), "rtt_ms": rtt,
                      "offset_ms": offset, "accepted": False}
            collector._server_time_sample = sample
            sample["sampled_at_ms"] = after_ms
            if server_ms <= 0:
                sample["reason"] = "invalid_server_time"
            elif abs(after_ms - before_ms - rtt) > 100:
                sample["reason"] = "wall_step"
            elif rtt >= threshold:
                sample["reason"] = "high_rtt"
            else:
                sample["reason"] = "accepted"
            if sample["reason"] != "accepted":
                log.debug("Bỏ mẫu server time nhiễu: {}", sample)
            else:
                sample["accepted"] = True
                collector._server_clock_offset_ms = offset
                collector._server_time_synced_at = end
                collector._clock_synced_wall_ms = after_ms
                collector._server_time_available = True
                collector._clock_retry_after = 0.0
                # Even an asymmetric request cannot explain an offset whose
                # whole [server-after, server-before] interval is outside ±limit.
                if ((server_ms - after_ms >= threshold or server_ms - before_ms <= -threshold)
                        and end >= getattr(collector, "_clock_warning_after", 0.0)):
                    collector._clock_warning_after = end + 300
                    log.warning("Ước tính server-local {:+d}ms; RTT={}ms, chờ limiter={}ms",
                                offset, rtt, sample["queue_ms"])
                return int(time.time() * 1000) + offset
        except Exception as exc:
            collector._server_time_sample = {"accepted": False, "reason": "request_failed",
                                             "error": type(exc).__name__}
            log.debug("Không đồng bộ được server time, dùng local UTC: {}", type(exc).__name__)
        collector._server_time_available = False
        collector._clock_retry_after = time.monotonic() + 5
        return int(time.time() * 1000)


async def get_top_n_usdt_pairs(
    collector: Any,
    n: Optional[int] = None,
    min_quote_volume: Optional[float] = None,
) -> List[str]:
    """Lấy động TẤT CẢ cặp USDT có khối lượng giao dịch 24h >= min_quote_volume."""
    min_vol = (
        min_quote_volume
        if min_quote_volume is not None
        else SCANNER.min_quote_volume_usdt
    )
    cache_key = (n, float(min_vol))
    universe_cache = getattr(collector, "_universe_cache", {})
    universe_cache_ts = getattr(collector, "_universe_cache_ts", {})
    cached_symbols = universe_cache.get(cache_key)
    cached_at = universe_cache_ts.get(cache_key, 0.0)
    if (
        cached_symbols
        and (time.monotonic() - cached_at) < SCANNER.universe_refresh_seconds
    ):
        log.debug(f"Tái sử dụng universe {len(cached_symbols)} coin từ cache")
        return list(cached_symbols)
    try:
        await collector._exchange_call(collector.exchange.load_markets)
        markets = collector.exchange.markets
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

        tickers = await collector._exchange_call(collector.exchange.fetch_tickers)
        collector._latest_tickers = tickers
        collector._latest_tickers_at = time.monotonic()
        best_by_base: Dict[str, tuple] = {}
        for sym, ticker in tickers.items():
            if sym not in allowed_symbols:
                continue
            market = markets.get(sym) or {}
            base = str(market.get("base") or sym.split("/", 1)[0]).upper()

            quote_volume = ticker.get("quoteVolume") or (
                ticker.get("info") or {}
            ).get("quoteVolume")
            if quote_volume is None:
                base_volume = ticker.get("baseVolume")
                last_price = ticker.get("last")
                if base_volume is not None and last_price is not None:
                    quote_volume = float(base_volume) * float(last_price)

            try:
                quote_volume = (
                    float(quote_volume) if quote_volume is not None else 0.0
                )
            except (TypeError, ValueError):
                quote_volume = 0.0

            if quote_volume > 0:
                priority = 2 if market.get("swap") else 1
                current = best_by_base.get(base)
                if (
                    current is None
                    or (priority, quote_volume) > (current[0], current[1])
                ):
                    best_by_base[base] = (priority, quote_volume, sym)

        ranked = [(item[2], item[1]) for item in best_by_base.values()]
        ranked.sort(key=lambda x: x[1], reverse=True)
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
        collector._universe_cache = universe_cache
        collector._universe_cache_ts = universe_cache_ts
        return top
    except Exception as e:
        log.warning(
            f"Không thể fetch Top-N động ({e}); dùng danh sách tĩnh dự phòng"
        )
        try:
            if collector.exchange.markets:
                fallback_bases = [
                    sym.split("/", 1)[0] for sym in DEFAULT_FALLBACK_USDT_PAIRS
                ]
                market_by_base: Dict[str, str] = {}
                for market_symbol, market in collector.exchange.markets.items():
                    base = market.get("base")
                    if (
                        base not in fallback_bases
                        or market.get("quote") != "USDT"
                        or not market.get("active", True)
                    ):
                        continue
                    current = market_by_base.get(base)
                    if (
                        current is None
                        or market.get("swap")
                        or market.get("future")
                    ):
                        market_by_base[base] = market_symbol
                valid_fallback = [
                    market_by_base[base]
                    for base in fallback_bases
                    if base in market_by_base
                ]
                if valid_fallback:
                    return valid_fallback[:n]
        except Exception:
            pass

        return DEFAULT_FALLBACK_USDT_PAIRS[:n]


async def fetch_universe(
    collector: Any,
    symbols: List[str],
    include_derivatives: bool = True,
    *,
    as_of_ms: Optional[int] = None,
) -> Dict[str, SymbolMarketData]:
    """Quét đồng thời toàn bộ danh sách symbol bằng asyncio.gather + task pool."""
    start = time.perf_counter()
    results: Dict[str, SymbolMarketData] = {}
    cache_hits_before = getattr(collector, "_ohlcv_cache_hits", 0)
    cutoff_ms = (
        int(as_of_ms)
        if as_of_ms is not None
        else await collector.get_server_time_ms()
    )
    refresh = getattr(collector, "refresh_stale_markets", None)
    if callable(refresh):
        try:
            await refresh()
        except Exception as e:  # noqa: BLE001
            # Rules from the old metadata expire on their own and stop funding.
            log.warning(f"Không tải lại được metadata sàn: {e}")
    tickers = await collector._fetch_tickers_snapshot()

    async def _guarded(sym: str):
        try:
            return sym, await collector.fetch_symbol_bundle(
                sym,
                ticker_snapshot=tickers.get(sym),
                include_derivatives=include_derivatives,
                as_of_ms=cutoff_ms,
            )
        except Exception as e:  # noqa: BLE001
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
    cache_hits = getattr(collector, "_ohlcv_cache_hits", 0) - cache_hits_before
    log.info(
        f"Thu thập dữ liệu xong: {ok_count}/{len(symbols)} symbol hợp lệ "
        f"trong {elapsed:.2f}s (OHLCV cache hit={cache_hits})"
    )
    return results
