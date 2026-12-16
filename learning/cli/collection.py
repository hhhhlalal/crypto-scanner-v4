"""Historical collection, symbol selection and feature bootstrap."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Set

from config import (
    EXCHANGE,
    LEARNING,
)
from learning.cli.output import print_json as _print
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.store import LearningStore


def _csv(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _timeframe_csv(value: str) -> List[str]:
    """Parse timeframe và tự chữa cú pháp PowerShell biến ``1d`` thành ``1``."""
    parsed = []
    for item in _csv(value):
        normalized = "1d" if item.strip() == "1" else item.strip().lower()
        timeframe_to_milliseconds(normalized)  # fail-fast trước khi gọi sàn
        parsed.append(normalized)
    return parsed


def _canonical_symbol(symbol: str) -> str:
    """Gộp BTC/USDT và BTC/USDT:USDT thành cùng một khóa để chống trùng."""
    return symbol.strip().upper().split(":", 1)[0]


def _select_collection_symbols(
    explicit: Sequence[str],
    discovered: Sequence[str],
    *,
    top_liquid: int = 0,
    excluded: Optional[Set[str]] = None,
    already_covered: Optional[Set[str]] = None,
) -> List[str]:
    excluded = {_canonical_symbol(item) for item in (excluded or set())}
    covered = {_canonical_symbol(item) for item in (already_covered or set())}
    selected: List[str] = []
    seen: Set[str] = set()

    # Symbol chỉ định thủ công luôn được tôn trọng; --new-only chỉ lọc phần
    # khám phá động. --exclude-symbols vẫn là lệnh loại bỏ tuyệt đối.
    for symbol in explicit:
        key = _canonical_symbol(symbol)
        if key and key not in excluded and key not in seen:
            selected.append(symbol)
            seen.add(key)

    added_dynamic = 0
    for symbol in discovered:
        if added_dynamic >= max(0, int(top_liquid)):
            break
        key = _canonical_symbol(symbol)
        if not key or key in excluded or key in covered or key in seen:
            continue
        selected.append(symbol)
        seen.add(key)
        added_dynamic += 1
    return selected


def _fully_covered_symbols(
    store: LearningStore,
    exchange: str,
    timeframes: Sequence[str],
    since_ms: int,
    until_ms: int,
) -> Set[str]:
    """Tìm coin đã phủ đủ mọi timeframe/range để khỏi tải lại hàng vạn nến."""
    coverage: Dict[str, Set[str]] = {}
    required = set(timeframes)
    for row in store.list_series(exchange):
        timeframe = str(row["timeframe"]).lower()
        if timeframe not in required:
            continue
        interval_ms = timeframe_to_milliseconds(timeframe)
        starts_early_enough = int(row["first_ms"]) <= int(since_ms) + interval_ms
        # Cho phép đuôi DB chậm tối đa 24h (hoặc 2 nến với khung ngày).
        # Mục tiêu --new-only là tránh tải lại cả năm chỉ vì scanner chưa
        # bổ sung vài nến mới nhất; vòng main.py sẽ nối phần đuôi này sau.
        end_tolerance_ms = max(2 * interval_ms, 86_400_000)
        ends_late_enough = int(row["last_ms"]) + end_tolerance_ms >= int(until_ms)
        if starts_early_enough and ends_late_enough:
            coverage.setdefault(_canonical_symbol(row["symbol"]), set()).add(timeframe)
    return {symbol for symbol, present in coverage.items() if required.issubset(present)}


async def _collect(args, store: LearningStore) -> None:
    from learning.sources.historical import HistoricalCollector, parse_datetime_ms

    since_ms = parse_datetime_ms(args.since)
    timeframes = _timeframe_csv(args.timeframes)
    explicit = _csv(args.symbols or "")
    excluded = {_canonical_symbol(item) for item in _csv(args.exclude_symbols or "")}
    collector = HistoricalCollector(store)
    try:
        until_ms = (
            parse_datetime_ms(args.until) if args.until else await collector.collector.get_server_time_ms()
        )
        discovered: List[str] = []
        if args.top_liquid:
            # Lấy toàn bộ danh sách đã xếp hạng một lần rồi mới áp dụng
            # --new-only/--exclude; nhờ vậy người dùng nhận đủ N coin MỚI.
            discovered = await collector.collector.get_top_n_usdt_pairs(
                n=None, min_quote_volume=args.min_quote_volume
            )
        covered = (
            _fully_covered_symbols(store, EXCHANGE.exchange_id, timeframes, since_ms, until_ms)
            if args.new_only
            else set()
        )
        symbols = _select_collection_symbols(
            explicit,
            discovered,
            top_liquid=args.top_liquid or 0,
            excluded=excluded,
            already_covered=covered,
        )
        if not symbols:
            raise ValueError(
                "Không còn symbol nào sau bộ lọc. Bỏ --new-only, giảm danh sách "
                "exclude hoặc tăng --top-liquid."
            )
        _print(
            {
                "selection_mode": "dynamic_top_liquidity" if args.top_liquid else "explicit",
                "selected_count": len(symbols),
                "selected_symbols": symbols,
                "skipped_fully_covered": len(covered),
            }
        )
        result = await collector.collect(
            symbols,
            timeframes,
            since_ms,
            until_ms,
            include_funding=not args.no_funding,
            include_mark_price=bool(getattr(args, "mark_price", False)),
        )
        _print(vars(result))
    finally:
        await collector.close()


async def _collect_funding(args, store: LearningStore) -> None:
    """Backfill funding riêng, hữu ích khi OHLCV đã có sẵn trong DB."""
    from learning.sources.historical import HistoricalCollector, parse_datetime_ms

    since_ms = parse_datetime_ms(args.since)
    explicit = _csv(args.symbols or "")
    excluded = {_canonical_symbol(item) for item in _csv(args.exclude_symbols or "")}
    collector = HistoricalCollector(store)
    try:
        until_ms = (
            parse_datetime_ms(args.until) if args.until else await collector.collector.get_server_time_ms()
        )
        discovered: List[str] = []
        if args.top_liquid:
            discovered = await collector.collector.get_top_n_usdt_pairs(
                n=None, min_quote_volume=args.min_quote_volume
            )
        symbols = _select_collection_symbols(
            explicit,
            discovered,
            top_liquid=args.top_liquid or 0,
            excluded=excluded,
        )
        if not symbols:
            raise ValueError("Không còn symbol nào sau bộ lọc funding.")
        _print({"selected_count": len(symbols), "selected_symbols": symbols})
        result = await collector.collect_funding(symbols, since_ms, until_ms)
        _print(vars(result))
    finally:
        await collector.close()


def _available_symbols(store: LearningStore, exchange: str, label_timeframe: str) -> List[str]:
    return sorted(
        {row["symbol"] for row in store.list_series(exchange) if row["timeframe"] == label_timeframe}
    )


def _bootstrap(args, store: LearningStore) -> None:
    from learning.sources.historical import HistoricalFeatureBootstrapper

    exchange = args.exchange or EXCHANGE.exchange_id
    symbols = (
        _csv(args.symbols) if args.symbols else _available_symbols(store, exchange, args.label_timeframe)
    )
    builder = HistoricalFeatureBootstrapper(store, exchange, LEARNING.strategy_version)
    per_symbol = {}
    for symbol in symbols:
        per_symbol[symbol] = builder.build_symbol(
            symbol,
            timeframes=_timeframe_csv(args.timeframes),
            label_timeframe=args.label_timeframe,
            stride=args.stride,
            max_samples=args.max_samples,
        )
    resolution = store.resolve_pending(LEARNING.label_horizon_bars, LEARNING.label_barrier_atr)
    _print({"samples_written": per_symbol, "labels": resolution})
