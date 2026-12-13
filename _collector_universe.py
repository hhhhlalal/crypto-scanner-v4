"""Universe discovery, server time synchronization, and bulk universe collection."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from config import DATA_QUALITY, SCANNER, DEFAULT_FALLBACK_USDT_PAIRS
from utils.logger import get_logger
from _collector_models import SymbolMarketData, _EXCLUDED_LIQUIDITY_BASES

log = get_logger("data_collector")


async def get_server_time_ms(collector: Any, *, force: bool = False) -> int:
    """Thời gian sàn đã hiệu chỉnh độ trễ; fallback an toàn về local UTC."""
    synced_at = getattr(collector, "_server_time_synced_at", 0.0)
    if (
        not force
        and getattr(collector, "_server_time_available", False)
        and time.monotonic() - synced_at < DATA_QUALITY.server_time_refresh_seconds
    ):
        return int(time.time() * 1000) + int(collector._server_clock_offset_ms)

    local_before_ms = int(time.time() * 1000)
    try:
        async with collector._limiter:
            server_ms = int(await collector._exchange_call(collector.exchange.fetch_time))
        local_after_ms = int(time.time() * 1000)
        local_midpoint_ms = (local_before_ms + local_after_ms) // 2
        collector._server_clock_offset_ms = server_ms - local_midpoint_ms
        collector._server_time_synced_at = time.monotonic()
        collector._server_time_available = True
        if abs(collector._server_clock_offset_ms) >= DATA_QUALITY.clock_skew_warn_ms:
            log.warning(
                "Đồng hồ local lệch server "
                f"{collector._server_clock_offset_ms:+d}ms; đã dùng server cutoff"
            )
        return int(time.time() * 1000) + collector._server_clock_offset_ms
    except Exception as exc:
        collector._server_time_available = False
        log.debug(f"Không đồng bộ được server time, dùng local UTC: {exc}")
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
