"""End-to-end honesty check of the label → train → evaluate pipeline.

On a pure random walk no causal feature can predict the next move, so the
out-of-sample economics after costs must not look profitable. A planted
future-leaking feature must look profitable, which proves the harness can see
an edge when one exists. If the first test ever fails, something in the
pipeline (labels, splits, purge, cost application) leaks future information.
"""
import tempfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from config import LEARNING
from learning.feature_schema import MODEL_FEATURE_ORDER
from learning.store import LearningStore
from learning.trainer import AdaptiveTrainer

pytest.importorskip("lightgbm")
pytest.importorskip("xgboost")

BAR_MS = 15 * 60_000
HORIZON = 12
SYMBOLS = ("AAA/USDT", "BBB/USDT", "CCC/USDT")
START = pd.Timestamp("2026-01-01", tz="UTC")


def _random_walk(seed, rows=2600):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, rows)))
    open_ = np.r_[close[0], close[:-1]]
    wick = np.abs(rng.normal(0, 0.0015, rows)) * close
    index = pd.date_range(START, periods=rows, freq="15min")
    return pd.DataFrame({
        "open": open_, "high": np.maximum(open_, close) + wick,
        "low": np.minimum(open_, close) - wick, "close": close,
        "volume": rng.uniform(100, 1000, rows),
    }, index=index)


def _causal_features(bars):
    """Only closed, past bars: returns, volatility, range position."""
    close = bars["close"]
    ret = np.log(close).diff()
    tr = (bars["high"] - bars["low"]) / close
    atr = (bars["high"] - bars["low"]).rolling(14).mean()
    feats = pd.DataFrame(index=bars.index)
    for i, window in enumerate((1, 4, 16, 64)):
        feats[MODEL_FEATURE_ORDER[i]] = ret.rolling(window).sum()
    feats[MODEL_FEATURE_ORDER[4]] = ret.rolling(32).std()
    feats[MODEL_FEATURE_ORDER[5]] = tr.rolling(16).mean()
    low, high = close.rolling(48).min(), close.rolling(48).max()
    feats[MODEL_FEATURE_ORDER[6]] = (close - low) / (high - low)
    return feats, atr


def _build(store, version, *, leak):
    for seed, symbol in enumerate(SYMBOLS):
        bars = _random_walk(seed + 1)
        store.append_bars("binance", symbol, "15m", bars)
        feats, atr = _causal_features(bars)
        future = np.log(bars["close"]).shift(-HORIZON) - np.log(bars["close"])
        for position in range(80, len(bars) - HORIZON - 1, 3):
            index = bars.index[position]
            row = feats.iloc[position]
            if row.isna().any() or not atr.iloc[position] > 0:
                continue
            features = {name: float(value) for name, value in row.items()}
            if leak:
                features[MODEL_FEATURE_ORDER[10]] = float(np.sign(future.iloc[position]))
            # A sample at a bar's open time is labelled from the bars after it.
            store.upsert_signal_sample(
                exchange="binance", symbol=symbol, timeframe="15m",
                event_time_ms=int(index.value // 1_000_000) + BAR_MS,
                strategy_version=version, features=features, total_score=0.0,
                verdict="NEUTRAL", current_price=float(bars["close"].iloc[position]),
                atr=float(atr.iloc[position]), sample_source="null_edge_test",
            )
    store.resolve_pending(HORIZON, 1.5)


def _run(leak):
    with tempfile.TemporaryDirectory() as tmp:
        store = LearningStore(str(Path(tmp) / "null.db"))
        version = "null-edge-leak" if leak else "null-edge"
        _build(store, version, leak=leak)
        config = replace(
            LEARNING, strategy_version=version, label_timeframe="15m",
            label_horizon_bars=HORIZON, label_barrier_atr=1.5,
            candidate_dir=str(Path(tmp) / "candidates"),
            active_model_path=str(Path(tmp) / "active.txt"),
        )
        report = AdaptiveTrainer(store, config).train(force=True, promote=False)
    assert report.get("status") != "skipped", report
    return report


def _economics(report):
    metrics = report["metrics"]
    return metrics["candidate"]["economic"], metrics["walk_forward"]["stability"]


def test_random_walk_shows_no_edge_after_costs():
    economic, stability = _economics(_run(leak=False))
    holdout = economic["metrics"]
    assert holdout["trades"] > 0, "the model never traded; thresholds may be unreachable"
    # Round-trip costs are about 0.12-0.14%: no causal feature should beat them,
    # in the holdout or pooled over the walk-forward folds.
    assert holdout["average_net_return_pct"] < 0.05, holdout
    assert stability["pooled_mean_pct"] < 0.05, stability
    # The bootstrap interval must not claim a positive edge either.
    assert economic["robustness"]["expectancy"]["interval_low_pct"] <= 0.0


def test_planted_future_leak_is_detected_as_edge():
    economic, stability = _economics(_run(leak=True))
    assert economic["metrics"]["trades"] > 20
    assert economic["metrics"]["average_net_return_pct"] > 0.2, economic["metrics"]
    assert stability["pooled_mean_pct"] > 0.2, stability
    assert economic["robustness"]["expectancy"]["interval_low_pct"] > 0.0
