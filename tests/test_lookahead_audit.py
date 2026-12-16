import json

import numpy as np
import pandas as pd
import pytest

import market.technical as ta_engine
from learning.evaluation.lookahead_audit import audit_lookahead, default_cut_points


def _ohlcv(rows=360, seed=11):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, rows)))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, 0.004, rows)) * close
    index = pd.date_range("2026-01-01", periods=rows, freq="1h", tz="UTC")
    return pd.DataFrame({
        "open": open_,
        "high": np.maximum(open_, close) + spread,
        "low": np.minimum(open_, close) - spread,
        "close": close,
        "volume": rng.uniform(100, 1000, rows),
    }, index=index)


def test_detects_a_negative_shift():
    df = _ohlcv(80)

    def leaky(frame):
        out = frame.copy()
        out["next_close"] = out["close"].shift(-1)
        out["prev_close"] = out["close"].shift(1)
        return out

    result = audit_lookahead(leaky, df, warmup=5)
    assert result["status"] == "lookahead"
    assert list(result["biased_columns"]) == ["next_close"]
    example = result["biased_columns"]["next_close"][0]
    assert example["prefix_value"] is None and example["full_value"] is not None
    json.dumps(result, allow_nan=False)


def test_detects_whole_frame_normalisation():
    df = _ohlcv(80)

    def leaky(frame):
        out = frame.copy()
        out["close_pct_rank"] = out["close"].rank(pct=True)
        out["close_expanding_rank"] = out["close"].expanding().rank(pct=True)
        return out

    result = audit_lookahead(leaky, df, warmup=5)
    assert set(result["biased_columns"]) == {"close_pct_rank"}


def test_scanner_indicator_frame_has_no_lookahead():
    df = _ohlcv()
    result = audit_lookahead(ta_engine.compute_indicator_frame, df, warmup=220)
    assert result["status"] == "clean", result["biased_columns"]
    assert result["columns_checked"] > 30


def test_bandwidth_percentile_last_row_unchanged():
    df = _ohlcv()
    frame = ta_engine.compute_indicator_frame(df)
    whole_frame_rank = frame["bb_bandwidth"].rank(pct=True).iloc[-1] * 100.0
    assert frame["bb_bw_pctile"].iloc[-1] == pytest.approx(whole_frame_rank)


def test_timeframe_signal_matches_indicator_frame_last_row():
    df = _ohlcv()
    signal = ta_engine.compute_timeframe_signal("1h", df)
    frame = ta_engine.compute_indicator_frame(df)
    last = frame.iloc[-1]
    assert signal.ema200 == pytest.approx(last["ema200"])
    assert signal.adx == pytest.approx(last["adx"])
    assert signal.bb_bandwidth_pctile == pytest.approx(last["bb_bw_pctile"])
    cols = ta_engine._indicator_columns()
    assert signal.stoch_rsi_k == pytest.approx(last[cols["stoch_k"]])


def test_default_cut_points_and_validation():
    assert default_cut_points(10, warmup=2, count=3) == [2, 5, 8]
    assert default_cut_points(3, warmup=5) == []
    with pytest.raises(ValueError):
        audit_lookahead(lambda f: f.iloc[:-1], _ohlcv(20))
    with pytest.raises(ValueError):
        audit_lookahead(lambda f: f, _ohlcv(20), cut_points=[50])
    with pytest.raises(ValueError):
        audit_lookahead(lambda f: f, _ohlcv(20), columns=["missing"])
