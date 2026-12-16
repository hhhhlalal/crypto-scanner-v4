import numpy as np
import pandas as pd
import pytest

import scanner.scalp_engine as scalp_engine
import market.technical as ta_engine
from config import INDICATORS
from tests.test_lookahead_audit import _ohlcv


def _signal(**overrides):
    base = dict(
        timeframe="1h", close=101.0, ema20=101.0, ema50=100.0, ema200=99.0,
        rsi=55.0, stoch_rsi_k=60.0, stoch_rsi_d=40.0, macd=1.0, macd_signal=0.5,
        macd_hist=0.5, supertrend_dir=1, roc=1.0,
    )
    base.update(overrides)
    return ta_engine.TimeframeSignal(**base)


def test_stoch_rsi_tie_is_neutral_not_bearish():
    for level in (0.0, 50.0, 100.0):
        votes = ta_engine._compute_method_votes(_signal(stoch_rsi_k=level, stoch_rsi_d=level))
        assert votes["stoch_rsi"] == 0
    assert ta_engine._compute_method_votes(_signal(stoch_rsi_k=40, stoch_rsi_d=60))["stoch_rsi"] == -1
    assert ta_engine._compute_method_votes(_signal())["stoch_rsi"] == 1


def test_other_cross_ties_are_neutral():
    votes = ta_engine._compute_method_votes(_signal(
        macd=0.2, macd_signal=0.2, close=100.0, ema20=100.0, ema50=100.0, ema200=100.0,
    ))
    assert votes["macd_cross"] == 0
    assert votes["price_vs_ema200"] == 0
    assert votes["ema_ribbon"] == 0


def test_ichimoku_cloud_is_displaced_by_kijun():
    df = _ohlcv(300)
    frame = ta_engine.compute_indicator_frame(df)
    kijun_n = INDICATORS.ichimoku_kijun
    raw_a = (frame["ichimoku_tenkan"] + frame["ichimoku_kijun"]) / 2
    pd.testing.assert_series_equal(
        frame["ichimoku_senkou_a"], raw_a.shift(kijun_n), check_names=False
    )
    b_n = INDICATORS.ichimoku_senkou_b
    raw_b = (df["high"].rolling(b_n).max() + df["low"].rolling(b_n).min()) / 2
    pd.testing.assert_series_equal(
        frame["ichimoku_senkou_b"], raw_b.shift(kijun_n), check_names=False
    )
    top = np.maximum(frame["ichimoku_senkou_a"], frame["ichimoku_senkou_b"])
    bottom = np.minimum(frame["ichimoku_senkou_a"], frame["ichimoku_senkou_b"])
    expected = np.where(df["close"] > top, 1, np.where(df["close"] < bottom, -1, 0))
    assert (frame["ichimoku_cloud_pos"].to_numpy() == expected).all()
    # Before the displaced cloud exists the position stays neutral.
    assert (frame["ichimoku_cloud_pos"].iloc[: b_n + kijun_n - 1] == 0).all()


def _fvg(kind, bottom, top, bar):
    return {"type": kind, "bottom": bottom, "top": top, "gap_pct": 0.1, "bar_index": bar}


def test_fvg_pick_skips_invalid_old_gap_and_uses_newer_valid_one():
    atr = 1.0
    fvgs = [
        _fvg("BULLISH", 90.0, 91.0, 3),   # oldest: stop 10 ATR away, invalid
        _fvg("BULLISH", 98.5, 99.0, 15),  # valid: stop 1.6 ATR away
    ]
    assert scalp_engine._pick_fvg_stop("LONG", 100.0, atr, fvgs) == pytest.approx(98.4)


def test_fvg_pick_prefers_nearest_valid_gap_and_right_side():
    atr = 1.0
    long_fvgs = [
        _fvg("BULLISH", 98.0, 98.5, 4),   # stop 2.1 ATR
        _fvg("BULLISH", 99.2, 99.6, 9),   # stop 0.9 ATR -> nearest valid
        _fvg("BULLISH", 99.8, 100.5, 12), # stop 0.3 ATR -> too tight
        _fvg("BEARISH", 99.0, 99.5, 13),  # wrong direction
    ]
    assert scalp_engine._pick_fvg_stop("LONG", 100.0, atr, long_fvgs) == pytest.approx(99.1)
    short_fvgs = [_fvg("BEARISH", 101.0, 102.0, 2), _fvg("BEARISH", 100.4, 100.8, 8)]
    assert scalp_engine._pick_fvg_stop("SHORT", 100.0, atr, short_fvgs) == pytest.approx(100.9)
    assert scalp_engine._pick_fvg_stop("SHORT", 100.0, atr, [_fvg("BEARISH", 98.0, 99.0, 1)]) is None


def test_feature_schema_bumped_so_v2_models_are_refused():
    from learning.feature_schema import FEATURE_SCHEMA_VERSION, schema_metadata, validate_schema

    assert FEATURE_SCHEMA_VERSION.startswith("direction-native-missing-v")
    assert FEATURE_SCHEMA_VERSION != "direction-native-missing-v3"
    old = {**schema_metadata(), "feature_schema_version": "direction-native-missing-v2"}
    with pytest.raises(ValueError):
        validate_schema(old)
