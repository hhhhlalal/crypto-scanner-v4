"""Backfill OHLCV miễn phí và bootstrap feature point-in-time từ SQLite."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

import pandas as pd

from config import DATA_QUALITY, INDICATORS, TIMEFRAMES
from data_collector import DataCollector
from learning.data_quality import (
    has_contiguous_intervals,
    sanitize_closed_ohlcv,
    timeframe_to_milliseconds,
    timestamp_to_milliseconds,
)
from learning.store import LearningStore
from predictor_model import build_ml_features
from ta_engine import analyze_symbol
from utils.logger import get_logger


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
    errors: List[str] = None

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []


class HistoricalCollector:
    def __init__(self, store: LearningStore, collector: Optional[DataCollector] = None):
        self.store = store
        self.collector = collector or DataCollector()
        self._owns_collector = collector is None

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
    ) -> CollectionResult:
        symbols, timeframes = list(symbols), list(timeframes)
        result = CollectionResult(
            requested_series=len(symbols) * len(timeframes),
            requested_funding_series=len(symbols) if include_funding else 0,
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

    def build_symbol(
        self,
        symbol: str,
        *,
        timeframes: Optional[List[str]] = None,
        label_timeframe: str = "15m",
        stride: int = 4,
        max_samples: Optional[int] = None,
    ) -> int:
        timeframes = timeframes or list(TIMEFRAMES.timeframes)
        frames: Dict[str, pd.DataFrame] = {
            tf: self.store.load_bars(self.exchange, symbol, tf) for tf in timeframes
        }
        if label_timeframe not in frames or frames[label_timeframe].empty:
            return 0

        warmup = max(INDICATORS.ema_slow + 5, 210)
        base = frames[label_timeframe]
        label_interval_ms = timeframe_to_milliseconds(label_timeframe)
        stride = max(1, stride)
        event_index = [
            index for index in base.index[warmup - 1 :]
            if ((int(index.timestamp() * 1000) + label_interval_ms) // label_interval_ms) % stride == 0
        ]
        if max_samples:
            event_index = event_index[-max_samples:]

        written = 0
        for event_open in event_index:
            signal_time_ms = int(event_open.timestamp() * 1000) + label_interval_ms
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
            features = build_ml_features(ta_result)
            rule_score = 0.30 * ta_result.trend_score + 0.45 * ta_result.volume_score + 50.0 * 0.25
            written += self.store.upsert_signal_sample(
                exchange=self.exchange,
                symbol=symbol,
                timeframe=label_timeframe,
                event_time_ms=ta_result.as_of_ms,
                strategy_version=self.strategy_version,
                features=features,
                total_score=rule_score,
                verdict="HISTORICAL_BOOTSTRAP",
                current_price=ta_result.last_close,
                atr=ta_result.atr_primary,
            )
        return written
