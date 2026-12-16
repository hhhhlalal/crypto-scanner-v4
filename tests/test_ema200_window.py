"""EMA200 needs a longer window; candles are topped up incrementally."""

import asyncio
import dataclasses
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import data_collector.candles as candles
from config import TIMEFRAMES
from config.base import TimeframeConfig
from learning.feature_schema import FEATURE_SCHEMA_VERSION
from market.technical import ta

MIN15 = 15 * 60_000


def _raw(start_open_ms, count, interval_ms=MIN15, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, count)))
    return [
        [start_open_ms + i * interval_ms, c, c * 1.001, c * 0.999, c, 10.0]
        for i, c in enumerate(close)
    ]


class FakeCollector:
    def __init__(self, raw_all, now_ms):
        self.raw_all = raw_all
        self.now_ms = now_ms
        self.limits = []
        self._limiter = asyncio.Semaphore(4)
        self._ohlcv_cache = {}
        self._ohlcv_quality_cache = {}
        self._ohlcv_locks = {}
        self._server_clock_offset_ms = 0
        self._server_time_available = False
        self.exchange = SimpleNamespace(fetch_ohlcv=self._fetch)

    def _fetch(self, symbol, timeframe="15m", limit=500):
        visible = [row for row in self.raw_all if row[0] <= self.now_ms]
        self.limits.append(limit)
        return visible[-limit:]

    async def _exchange_call(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)

    async def get_server_time_ms(self):
        return self.now_ms


def test_default_window_lets_ema200_converge():
    assert TIMEFRAMES.ohlcv_limit >= 600
    rng = np.random.default_rng(1)
    close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 3000))))
    converged = ta.ema(close, length=200).iloc[-1]
    short = ta.ema(close.iloc[-250:].reset_index(drop=True), length=200).iloc[-1]
    default = ta.ema(close.iloc[-TIMEFRAMES.ohlcv_limit:].reset_index(drop=True), length=200).iloc[-1]
    assert abs(default - converged) / converged < 0.002
    assert abs(short - converged) > 4 * abs(default - converged)


def test_window_bounds_are_validated():
    for bad in (200, 2000):
        with pytest.raises(ValueError, match="OHLCV_LIMIT"):
            dataclasses.replace(TimeframeConfig(), ohlcv_limit=bad).validate()


def test_feature_schema_moved_past_v3():
    assert FEATURE_SCHEMA_VERSION == "direction-native-missing-v4"


def test_top_up_uses_small_request_and_matches_full_fetch(monkeypatch):
    monkeypatch.setattr(candles, "TIMEFRAMES", dataclasses.replace(TIMEFRAMES, ohlcv_limit=300))
    start = 1_800_000_000_000
    raw_all = _raw(start, 400)
    now = start + 320 * MIN15 + 5_000  # bar 320 is forming
    collector = FakeCollector(raw_all, now)
    first = asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=now))
    assert collector.limits == [300]
    assert len(first) == 299  # forming bar dropped

    later = now + 3 * MIN15
    collector.now_ms = later
    topped = asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=later))
    assert collector.limits[-1] < 100  # Binance weight 1
    assert collector._ohlcv_incremental_hits == 1

    fresh = FakeCollector(raw_all, later)
    full = asyncio.run(candles.fetch_ohlcv_tf(fresh, "BTC/USDT", "15m", as_of_ms=later))
    pd.testing.assert_frame_equal(topped, full, check_freq=False)


def test_large_gap_falls_back_to_full_window(monkeypatch):
    monkeypatch.setattr(candles, "TIMEFRAMES", dataclasses.replace(TIMEFRAMES, ohlcv_limit=300))
    start = 1_800_000_000_000
    raw_all = _raw(start, 700)
    now = start + 320 * MIN15 + 5_000
    collector = FakeCollector(raw_all, now)
    asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=now))
    later = now + 200 * MIN15
    collector.now_ms = later
    frame = asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=later))
    assert collector.limits == [300, 300]
    assert len(frame) == 299


def test_no_overlap_falls_back_to_full_window(monkeypatch):
    monkeypatch.setattr(candles, "TIMEFRAMES", dataclasses.replace(TIMEFRAMES, ohlcv_limit=300))
    start = 1_800_000_000_000
    collector = FakeCollector(_raw(start, 400), start + 320 * MIN15 + 5_000)
    asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=collector.now_ms))
    # Exchange returns fewer bars than asked: no overlap with the cache.
    collector.exchange.fetch_ohlcv = lambda *a, limit=1, **k: (
        collector.limits.append(limit) or _raw(start + 323 * MIN15, 1 if limit < 100 else 0)
    )
    later = start + 323 * MIN15 + 5_000
    collector.now_ms = later
    result = asyncio.run(candles.fetch_ohlcv_tf(collector, "BTC/USDT", "15m", as_of_ms=later))
    assert collector.limits[-1] == 300  # fell back to a full fetch
    assert result is None  # the stub's full fetch returns nothing
