"""
strategies/freqtrade_adapter.py
===============================
Native pandas/numpy adapter for the most popular open-source Freqtrade strategies:
1. CombinedBinHAndCluc (BinHV45 dip-buyer + ClucMay72018 mean-reversion)
2. Supertrend (Welles Wilder ATR trend tracker & directional regime filter)
3. SmoothScalp (Rapid EMA-5 high/close/low ribbon + fast stochastic scalp)

All functions run directly on standard Pandas OHLCV DataFrames with zero external
Freqtrade or TA-Lib dependency, ensuring 100% interoperability with crypto_scanner.
"""

from __future__ import annotations

from typing import Tuple

import numpy as np
import pandas as pd


def evaluate_bin_h_and_cluc(df: pd.DataFrame) -> pd.Series:
    """
    Evaluate CombinedBinHAndCluc (BinHV45 + ClucMay72018) entry signals.
    Returns a boolean pd.Series indicating True where buy conditions trigger.
    """
    if df is None or len(df) < 50:
        return pd.Series(False, index=df.index if df is not None else [0])

    close = df["close"]
    low = df["low"]
    high = df["high"]
    volume = df["volume"]

    # 1. Strategy BinHV45 indicators
    mid_40 = close.rolling(window=40).mean()
    std_40 = close.rolling(window=40).std()
    lower_40 = mid_40 - (std_40 * 2.0)
    bbdelta = (mid_40 - lower_40).abs()
    closedelta = (close - close.shift(1)).abs()
    tail = (close - low).abs()

    bin_cond = (
        (lower_40.shift(1) > 0)
        & (bbdelta > (close * 0.008))
        & (closedelta > (close * 0.0175))
        & (tail < (bbdelta * 0.25))
        & (close < lower_40.shift(1))
        & (close <= close.shift(1))
    )

    # 2. Strategy ClucMay72018 indicators
    typical_price = (high + low + close) / 3.0
    mid_20 = typical_price.rolling(window=20).mean()
    std_20 = typical_price.rolling(window=20).std()
    lower_20 = mid_20 - (std_20 * 2.0)
    ema_slow = close.ewm(span=50, adjust=False).mean()
    vol_mean_30 = volume.rolling(window=30).mean()

    cluc_cond = (
        (close < ema_slow)
        & (close < 0.985 * lower_20)
        & (volume < (vol_mean_30 * 20.0))
        & (volume > 0)
    )

    signals = (bin_cond | cluc_cond).fillna(False)
    return signals


def evaluate_supertrend(
    df: pd.DataFrame, period: int = 10, multiplier: float = 3.0
) -> Tuple[pd.Series, pd.Series]:
    """
    Calculate Supertrend indicator and directional trend (+1 Bullish, -1 Bearish).
    Returns (supertrend_line, trend_direction).
    """
    if df is None or len(df) < period + 1:
        empty = pd.Series(0.0, index=df.index if df is not None else [0])
        return empty, empty

    high = df["high"]
    low = df["low"]
    close = df["close"]

    # True Range & ATR
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, adjust=False).mean()

    hl2 = (high + low) / 2.0
    upper_basic = hl2 + (multiplier * atr)
    lower_basic = hl2 - (multiplier * atr)

    upper_band = upper_basic.copy()
    lower_band = lower_basic.copy()

    n = len(df)
    upper_vals = upper_band.values
    lower_vals = lower_band.values
    close_vals = close.values
    upper_basic_vals = upper_basic.values
    lower_basic_vals = lower_basic.values

    for i in range(1, n):
        # Upper band adjustment
        if upper_basic_vals[i] < upper_vals[i - 1] or close_vals[i - 1] > upper_vals[i - 1]:
            upper_vals[i] = upper_basic_vals[i]
        else:
            upper_vals[i] = upper_vals[i - 1]

        # Lower band adjustment
        if lower_basic_vals[i] > lower_vals[i - 1] or close_vals[i - 1] < lower_vals[i - 1]:
            lower_vals[i] = lower_basic_vals[i]
        else:
            lower_vals[i] = lower_vals[i - 1]

    # Calculate trend and final line
    trend = np.ones(n, dtype=np.int32)
    st = np.zeros(n, dtype=np.float64)

    for i in range(1, n):
        prev_trend = trend[i - 1]
        if prev_trend == 1 and close_vals[i] < lower_vals[i]:
            trend[i] = -1
        elif prev_trend == -1 and close_vals[i] > upper_vals[i]:
            trend[i] = 1
        else:
            trend[i] = prev_trend

        st[i] = lower_vals[i] if trend[i] == 1 else upper_vals[i]

    st[0] = lower_vals[0]
    return pd.Series(st, index=df.index), pd.Series(trend, index=df.index)


def evaluate_smooth_scalp(df: pd.DataFrame) -> pd.Series:
    """
    Evaluate SmoothScalp short-term momentum entry signals.
    Uses EMA-5 ribbon (high, close, low) and fast stochastic oversold turnaround.
    """
    if df is None or len(df) < 15:
        return pd.Series(False, index=df.index if df is not None else [0])

    close = df["close"]
    high = df["high"]
    low = df["low"]

    ema_high = high.ewm(span=5, adjust=False).mean()
    ema_close = close.ewm(span=5, adjust=False).mean()
    ema_low = low.ewm(span=5, adjust=False).mean()

    # Fast Stochastic (5, 3)
    lowest_low = low.rolling(5).min()
    highest_high = high.rolling(5).max()
    denom = highest_high - lowest_low
    denom = denom.replace(0, np.nan)
    fastk = 100.0 * (close - lowest_low) / denom
    fastd = fastk.rolling(3).mean().fillna(50.0)

    # Buy when close crosses above ema_high with stochastic bouncing from oversold (<35)
    cond = (
        (close > ema_high)
        & (close.shift(1) <= ema_high.shift(1))
        & (fastd > fastd.shift(1))
        & (fastd.shift(1) < 35.0)
    )

    return cond.fillna(False)
