"""Finer volume profile: 48 bins, fixed lookback, smoothed peaks."""
import numpy as np
import pandas as pd

from config import VOLUME_FLOW
from learning.feature_schema import FEATURE_SCHEMA_VERSION
from market.volume_profile import compute_volume_profile


def _frame(levels, bars_per_level=40, seed=0, width=0.002):
    rng = np.random.default_rng(seed)
    rows = []
    for level, volume in levels:
        for _ in range(bars_per_level):
            mid = level * (1 + rng.normal(0, width / 2))
            rows.append({"open": mid, "close": mid, "high": mid * (1 + width),
                         "low": mid * (1 - width), "volume": volume})
    return pd.DataFrame(rows)


def test_defaults():
    assert VOLUME_FLOW.profile_bins == 48
    assert VOLUME_FLOW.profile_lookback_bars == 250
    assert FEATURE_SCHEMA_VERSION == "direction-native-missing-v4"


def test_finer_bins_separate_nearby_volume_nodes():
    # Two busy zones 3% apart inside a 20% range, with a thin bridge between.
    df = _frame([(100.0, 50.0), (101.5, 1.0), (103.0, 40.0), (120.0, 1.0), (90.0, 1.0)])
    coarse = compute_volume_profile(df, num_bins=12, lookback_bars=None)
    fine = compute_volume_profile(df, num_bins=48, lookback_bars=None)
    near = lambda vp, price: any(abs(h - price) / price < 0.01 for h in vp.hvn_levels)
    assert near(fine, 100.0) and near(fine, 103.0)
    assert not (near(coarse, 100.0) and near(coarse, 103.0))
    assert abs(fine.poc_price - 100.0) < abs(coarse.poc_price - 100.0) + 1e-9


def test_lookback_keeps_profile_on_recent_bars():
    old = _frame([(60.0, 100.0)], bars_per_level=400, seed=1)
    recent = _frame([(100.0, 10.0), (104.0, 8.0)], bars_per_level=125, seed=2)
    df = pd.concat([old, recent], ignore_index=True)
    vp = compute_volume_profile(df, num_bins=48, lookback_bars=250)
    assert vp.price_min > 90.0
    full = compute_volume_profile(df, num_bins=48, lookback_bars=None)
    assert full.price_min < 70.0


def test_noise_does_not_create_many_fake_nodes():
    rng = np.random.default_rng(5)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, 250)))
    df = pd.DataFrame({"high": close * 1.003, "low": close * 0.997, "close": close,
                       "volume": rng.uniform(5, 15, 250)})
    vp = compute_volume_profile(df, num_bins=48)
    assert vp is not None
    assert vp.value_area_low <= vp.poc_price <= vp.value_area_high
    assert len(vp.hvn_levels) <= 8
