"""Backfill OHLCV miễn phí và bootstrap feature point-in-time từ SQLite."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional

import pandas as pd

from config import DATA_QUALITY, INDICATORS, KRONOS_FEATURES, TIMEFRAMES
from learning.storage.data_quality import (
    has_contiguous_intervals,
    sanitize_closed_ohlcv,
    timeframe_to_milliseconds,
    timestamp_to_milliseconds,
)
from learning.store import LearningStore
from utils.logger import get_logger

if TYPE_CHECKING:
    from data_collector import DataCollector


log = get_logger("learning.history")


def parse_datetime_ms(value: str) -> int:
    return timestamp_to_milliseconds(value)


@dataclass
class CollectionResult:
    requested_series: int = 0
    completed_series: int = 0
    inserted_bars: int = 0
    requested_funding_series: int = 0
    completed_funding_series: int = 0
    inserted_funding_rows: int = 0
    requested_mark_series: int = 0
    completed_mark_series: int = 0
    inserted_mark_bars: int = 0
    errors: List[str] = None

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []


@dataclass
class BootstrapBatchResult:
    """Kết quả một lát replay có cursor; counter đều là delta của lần chạy."""

    symbol: str
    examined_events: int = 0
    samples_upserted: int = 0
    plans_created: int = 0
    last_event_time_ms: Optional[int] = None
    complete: bool = False
    deadline_reached: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "examined_events": self.examined_events,
            "samples_upserted": self.samples_upserted,
            "plans_created": self.plans_created,
            "last_event_time_ms": self.last_event_time_ms,
            "complete": self.complete,
            "deadline_reached": self.deadline_reached,
        }


class _RuleOnlyPredictor:
    """Chặn model active khi dựng tín hiệu quá khứ để tránh leakage."""

    is_ready = False


class HistoricalCollector:
    def __init__(
        self,
        store: LearningStore,
        collector: Optional["DataCollector"] = None,
    ):
        owns_collector = collector is None
        if owns_collector:
            # Outcome Factory chỉ cần HistoricalFeatureBootstrapper. Lazy
            # import tránh kéo aiohttp/ccxt vào CLI status và test offline.
            from data_collector import DataCollector

            collector = DataCollector(public_only=True)
        self.store = store
        self.collector = collector
        self._owns_collector = owns_collector

    async def close(self) -> None:
        if self._owns_collector:
            await self.collector.close()

    async def _resolve_symbol(self, symbol: str) -> str:
        await self.collector.exchange.load_markets()
        if symbol in self.collector.exchange.markets:
            exact = self.collector.exchange.markets[symbol]
            if exact.get("swap") or exact.get("future"):
                return symbol
        base = symbol.split("/", 1)[0].upper()
        quote = symbol.split("/", 1)[1].split(":", 1)[0].upper() if "/" in symbol else "USDT"
        candidates = []
        for market_symbol, market in self.collector.exchange.markets.items():
            if (
                market.get("base") == base
                and market.get("quote") == quote
                and market.get("active", True)
            ):
                priority = 2 if market.get("swap") else (1 if market.get("future") else 0)
                candidates.append((priority, market_symbol))
        if not candidates:
            raise ValueError(f"Không tìm thấy market đang hoạt động cho {symbol}")
        return max(candidates)[1]

    async def collect_series(
        self,
        symbol: str,
        timeframe: str,
        since_ms: int,
        until_ms: Optional[int] = None,
        page_limit: int = 1000,
    ) -> int:
        resolved = await self._resolve_symbol(symbol)
        interval_ms = timeframe_to_milliseconds(timeframe)
        cutoff_ms = (
            int(until_ms)
            if until_ms is not None
            else await self.collector.get_server_time_ms()
        )
        cursor = int(since_ms)
        inserted = 0
        seen_last = None

        while cursor < cutoff_ms:
            async with self.collector._limiter:  # dùng chung budget/rate-limit của scanner
                raw = await self.collector.exchange.fetch_ohlcv(
                    resolved, timeframe=timeframe, since=cursor, limit=page_limit
                )
            if not raw:
                break
            frame = pd.DataFrame(
                raw, columns=["timestamp", "open", "high", "low", "close", "volume"]
            )
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
            frame.set_index("timestamp", inplace=True)
            clean, _ = sanitize_closed_ohlcv(
                frame,
                timeframe,
                now_ms=cutoff_ms,
                min_rows=1,
                check_staleness=False,
                alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
            )
            if clean is not None:
                inserted += self.store.append_bars(
                    self.collector.exchange.id, resolved, timeframe, clean
                )

            last_open_ms = int(raw[-1][0])
            if last_open_ms == seen_last:
                break
            seen_last = last_open_ms
            cursor = last_open_ms + interval_ms
            if len(raw) < page_limit or cursor >= cutoff_ms:
                break
            await asyncio.sleep(0)
        return inserted

    async def collect_mark_series(
        self,
        symbol: str,
        timeframe: str,
        since_ms: int,
        until_ms: Optional[int] = None,
        page_limit: int = 1000,
    ) -> int:
        """Backfill nến giá mark (endpoint công khai markPriceKlines).

        Chỉ dùng để kiểm tra thanh lý khi replay, không vào feature.
        """
        resolved = await self._resolve_symbol(symbol)
        interval_ms = timeframe_to_milliseconds(timeframe)
        cutoff_ms = (
            int(until_ms)
            if until_ms is not None
            else await self.collector.get_server_time_ms()
        )
        exchange = self.collector.exchange
        cursor = int(since_ms)
        inserted = 0
        seen_last = None
        while cursor < cutoff_ms:
            async with self.collector._limiter:
                if hasattr(exchange, "fetch_mark_ohlcv"):
                    raw = await exchange.fetch_mark_ohlcv(
                        resolved, timeframe=timeframe, since=cursor, limit=page_limit
                    )
                else:
                    raw = await exchange.fetch_ohlcv(
                        resolved, timeframe=timeframe, since=cursor, limit=page_limit,
                        params={"price": "mark"},
                    )
            if not raw:
                break
            frame = pd.DataFrame(
                [row[:5] for row in raw], columns=["timestamp", "open", "high", "low", "close"]
            )
            # Chỉ giữ nến đã đóng trước cutoff.
            frame = frame[frame["timestamp"] + interval_ms <= cutoff_ms]
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
            frame.set_index("timestamp", inplace=True)
            valid = (
                (frame["low"] > 0)
                & (frame["low"] <= frame[["open", "close"]].min(axis=1))
                & (frame[["open", "close"]].max(axis=1) <= frame["high"])
            )
            inserted += self.store.append_mark_price_bars(
                exchange.id, resolved, timeframe, frame[valid]
            )
            last_open_ms = int(raw[-1][0])
            if last_open_ms == seen_last:
                break
            seen_last = last_open_ms
            cursor = last_open_ms + interval_ms
            if len(raw) < page_limit or cursor >= cutoff_ms:
                break
            await asyncio.sleep(0)
        return inserted

    async def collect_funding_series(
        self,
        symbol: str,
        since_ms: int,
        until_ms: Optional[int] = None,
        page_limit: int = 1000,
    ) -> int:
        """Backfill settlement funding thật, tách khỏi feature đầu vào.

        Dữ liệu tương lai này chỉ được dùng để trừ/cộng PnL trong backtest,
        không được đưa ngược vào feature tại thời điểm ra tín hiệu.
        """
        resolved = await self._resolve_symbol(symbol)
        if not self.collector.exchange.has.get("fetchFundingRateHistory"):
            raise RuntimeError("Sàn không hỗ trợ fetchFundingRateHistory qua CCXT")
        cutoff_ms = (
            int(until_ms)
            if until_ms is not None
            else await self.collector.get_server_time_ms()
        )
        cursor = int(since_ms)
        inserted = 0
        seen_last = None
        while cursor <= cutoff_ms:
            async with self.collector._limiter:
                raw = await self.collector.exchange.fetch_funding_rate_history(
                    resolved, since=cursor, limit=page_limit
                )
            if not raw:
                break
            normalized = []
            for row in raw:
                timestamp = row.get("timestamp") or row.get("fundingTimestamp")
                rate = row.get("fundingRate")
                if timestamp is None or rate is None:
                    continue
                timestamp = int(timestamp)
                if cursor <= timestamp <= cutoff_ms:
                    normalized.append(
                        {
                            "funding_time_ms": timestamp,
                            "funding_rate": float(rate),
                            "mark_price": row.get("markPrice"),
                        }
                    )
            inserted += self.store.append_funding_rates(
                self.collector.exchange.id, resolved, normalized
            )
            timestamps = [
                int(row.get("timestamp") or row.get("fundingTimestamp"))
                for row in raw
                if row.get("timestamp") is not None
                or row.get("fundingTimestamp") is not None
            ]
            if not timestamps:
                break
            last_time = max(timestamps)
            if last_time == seen_last or last_time >= cutoff_ms:
                break
            seen_last = last_time
            cursor = last_time + 1
            await asyncio.sleep(0)
        return inserted

    async def collect_funding(
        self,
        symbols: Iterable[str],
        since_ms: int,
        until_ms: Optional[int] = None,
    ) -> CollectionResult:
        symbols = list(symbols)
        result = CollectionResult(requested_funding_series=len(symbols))
        for symbol in symbols:
            try:
                count = await self.collect_funding_series(symbol, since_ms, until_ms)
                result.inserted_funding_rows += count
                result.completed_funding_series += 1
                log.info(f"Backfill funding {symbol}: +{count} kỳ")
            except Exception as exc:
                message = f"funding {symbol}: {exc}"
                result.errors.append(message)
                log.warning(f"Backfill lỗi {message}")
        return result

    async def collect(
        self,
        symbols: Iterable[str],
        timeframes: Iterable[str],
        since_ms: int,
        until_ms: Optional[int] = None,
        include_funding: bool = True,
        include_mark_price: bool = False,
    ) -> CollectionResult:
        symbols, timeframes = list(symbols), list(timeframes)
        result = CollectionResult(
            requested_series=len(symbols) * len(timeframes),
            requested_funding_series=len(symbols) if include_funding else 0,
            requested_mark_series=len(symbols) * len(timeframes) if include_mark_price else 0,
        )
        for symbol in symbols:
            for timeframe in timeframes:
                try:
                    count = await self.collect_series(symbol, timeframe, since_ms, until_ms)
                    result.inserted_bars += count
                    result.completed_series += 1
                    log.info(f"Backfill {symbol} {timeframe}: +{count} nến")
                except Exception as exc:  # một series lỗi không làm mất phần đã tải
                    message = f"{symbol} {timeframe}: {exc}"
                    result.errors.append(message)
                    log.warning(f"Backfill lỗi {message}")
                if include_mark_price:
                    try:
                        count = await self.collect_mark_series(
                            symbol, timeframe, since_ms, until_ms
                        )
                        result.inserted_mark_bars += count
                        result.completed_mark_series += 1
                        log.info(f"Backfill giá mark {symbol} {timeframe}: +{count} nến")
                    except Exception as exc:
                        message = f"mark {symbol} {timeframe}: {exc}"
                        result.errors.append(message)
                        log.warning(f"Backfill lỗi {message}")
            if include_funding:
                try:
                    count = await self.collect_funding_series(symbol, since_ms, until_ms)
                    result.inserted_funding_rows += count
                    result.completed_funding_series += 1
                    log.info(f"Backfill funding {symbol}: +{count} kỳ")
                except Exception as exc:
                    message = f"funding {symbol}: {exc}"
                    result.errors.append(message)
                    log.warning(f"Backfill lỗi {message}")
        return result


class HistoricalFeatureBootstrapper:
    """Tái tạo đúng vector feature của scanner tại từng thời điểm quá khứ."""

    def __init__(self, store: LearningStore, exchange: str, strategy_version: str):
        self.store = store
        self.exchange = exchange
        self.strategy_version = strategy_version
        self._rule_scorer = None

    def build_symbol(
        self,
        symbol: str,
        *,
        timeframes: Optional[List[str]] = None,
        label_timeframe: str = "15m",
        stride: int = 4,
        max_samples: Optional[int] = None,
    ) -> int:
        """CLI bootstrap tương thích cũ: feature direction, không bịa plan live."""
        result = self._build_symbol_batch(
            symbol,
            timeframes=timeframes,
            label_timeframe=label_timeframe,
            stride=stride,
            max_samples=max_samples,
            select_latest=True,
            include_trade_plans=False,
            sample_source="historical_feature_bootstrap",
        )
        return result.samples_upserted

    def build_symbol_batch(
        self,
        symbol: str,
        *,
        timeframes: Optional[List[str]] = None,
        label_timeframe: str = "15m",
        stride: int = 4,
        max_samples: int = 64,
        after_event_time_ms: Optional[int] = None,
        before_event_time_ms: Optional[int] = None,
        deadline_monotonic: Optional[float] = None,
        sample_source: str = "historical_ohlcv_proxy",
    ) -> BootstrapBatchResult:
        """Tạo plan/outcome candidate causal theo lát cũ→mới cho factory.

        Chỉ OHLCV đã đóng được dùng tại thời điểm signal. Order book, taker,
        sentiment và derivatives lịch sử không có nên giữ neutral/None; nguồn
        được gắn ``research_only`` để không giả làm forward paper evidence.
        """
        return self._build_symbol_batch(
            symbol,
            timeframes=timeframes,
            label_timeframe=label_timeframe,
            stride=stride,
            max_samples=max_samples,
            after_event_time_ms=after_event_time_ms,
            before_event_time_ms=before_event_time_ms,
            deadline_monotonic=deadline_monotonic,
            select_latest=False,
            include_trade_plans=True,
            sample_source=sample_source,
        )

    def _build_symbol_batch(
        self,
        symbol: str,
        *,
        timeframes: Optional[List[str]],
        label_timeframe: str,
        stride: int,
        max_samples: Optional[int],
        select_latest: bool,
        include_trade_plans: bool,
        sample_source: str,
        after_event_time_ms: Optional[int] = None,
        before_event_time_ms: Optional[int] = None,
        deadline_monotonic: Optional[float] = None,
    ) -> BootstrapBatchResult:
        # predictor_model kéo theo các adapter market-data tùy chọn; chỉ import
        # khi thực sự replay, để `outcome-factory-status` vẫn chạy trong môi
        # trường chỉ cài dependency SQLite/pandas.
        from predictor_model import (
            DerivativesSignal,
            MultiFactorScorer,
            build_ml_features,
            finalize_setup_score,
        )
        from market.technical import analyze_symbol

        if include_trade_plans and self._rule_scorer is None:
            self._rule_scorer = MultiFactorScorer(_RuleOnlyPredictor())
        timeframes = timeframes or list(TIMEFRAMES.timeframes)
        result = BootstrapBatchResult(symbol=symbol)
        frames: Dict[str, pd.DataFrame] = {
            tf: self.store.load_bars(self.exchange, symbol, tf) for tf in timeframes
        }
        if (
            label_timeframe not in frames
            or frames[label_timeframe].empty
            or any(frames.get(tf) is None or frames[tf].empty for tf in timeframes)
        ):
            return result

        warmup = max(INDICATORS.ema_slow + 5, 210)
        base = frames[label_timeframe]
        label_interval_ms = timeframe_to_milliseconds(label_timeframe)
        stride = max(1, stride)
        # Bắt đầu ngay tại thời điểm MỌI timeframe đã có đủ warmup; nếu chỉ
        # dựa vào 210 nến 15m, cursor sẽ phí hàng nghìn event trước khi khung
        # 1D đủ EMA200.
        ready_signal_ms = max(
            timestamp_to_milliseconds(frames[tf].index[warmup - 1])
            + timeframe_to_milliseconds(tf)
            for tf in timeframes
            if len(frames[tf]) >= warmup
        ) if all(len(frames[tf]) >= warmup for tf in timeframes) else None
        if ready_signal_ms is None:
            return result

        event_index = []
        for index in base.index:
            signal_ms = timestamp_to_milliseconds(index) + label_interval_ms
            if signal_ms < ready_signal_ms:
                continue
            if after_event_time_ms is not None and signal_ms <= int(after_event_time_ms):
                continue
            if before_event_time_ms is not None and signal_ms > int(before_event_time_ms):
                continue
            if (signal_ms // label_interval_ms) % stride == 0:
                event_index.append(index)
        available_events = len(event_index)
        if max_samples:
            safe_limit = max(1, int(max_samples))
            event_index = (
                event_index[-safe_limit:] if select_latest else event_index[:safe_limit]
            )

        kronos_frame: Optional[pd.DataFrame] = None
        for event_open in event_index:
            if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                result.deadline_reached = True
                break
            signal_time_ms = timestamp_to_milliseconds(event_open) + label_interval_ms
            result.examined_events += 1
            result.last_event_time_ms = signal_time_ms
            point_in_time: Dict[str, pd.DataFrame] = {}
            all_ready = True
            for tf in timeframes:
                frame = frames[tf]
                tf_ms = timeframe_to_milliseconds(tf)
                latest_allowed_open = pd.to_datetime(signal_time_ms - tf_ms, unit="ms", utc=True)
                sliced = frame.loc[frame.index <= latest_allowed_open].tail(TIMEFRAMES.ohlcv_limit)
                if len(sliced) < warmup or not has_contiguous_intervals(
                    sliced.index,
                    tf,
                    tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
                ):
                    all_ready = False
                    break
                point_in_time[tf] = sliced
            if not all_ready:
                continue

            ta_result = analyze_symbol(symbol, point_in_time)
            if "1h" not in ta_result.per_tf or ta_result.last_close <= 0 or ta_result.atr_primary <= 0:
                continue
            trade_plan = None
            setup_score = 0.0
            actionable = False
            if include_trade_plans:
                score = self._rule_scorer.score_symbol(
                    symbol,
                    ta_result,
                    DerivativesSignal(),
                    50.0,
                    current_price=ta_result.last_close,
                )
                score = finalize_setup_score(score, None, None)
                features = score.ml_features
                total_score = score.total_score
                verdict = score.verdict
                setup_score = score.setup_score
                actionable = bool(score.actionable and score.trade_plan is not None)
                trade_plan = score.trade_plan if actionable else None
            else:
                features = build_ml_features(ta_result)
                total_score = (
                    0.30 * ta_result.trend_score
                    + 0.45 * ta_result.volume_score
                    + 50.0 * 0.25
                )
                verdict = "HISTORICAL_BOOTSTRAP"
            if KRONOS_FEATURES.enabled:
                from learning.features.kronos import kronos_features_for

                if kronos_frame is None:
                    kronos_frame = frames.get(KRONOS_FEATURES.timeframe)
                    if kronos_frame is None:
                        kronos_frame = self.store.load_bars(
                            self.exchange, symbol, KRONOS_FEATURES.timeframe
                        )
                # Full history, cut to candles closed by the signal time.
                features = {
                    **features,
                    **kronos_features_for(
                        {KRONOS_FEATURES.timeframe: kronos_frame},
                        signal_time_ms,
                        symbol=symbol,
                    ),
                }
            changed = self.store.upsert_signal_sample(
                exchange=self.exchange,
                symbol=symbol,
                timeframe=label_timeframe,
                event_time_ms=ta_result.as_of_ms,
                strategy_version=self.strategy_version,
                features=features,
                total_score=total_score,
                verdict=verdict,
                current_price=ta_result.last_close,
                atr=ta_result.atr_primary,
                trade_plan=trade_plan,
                setup_score=setup_score,
                actionable=actionable,
                sample_source=sample_source,
                research_only=True,
            )
            result.samples_upserted += int(bool(changed))
            if changed and actionable:
                result.plans_created += 1

        result.complete = (
            not result.deadline_reached
            and result.examined_events >= available_events
        )
        return result
