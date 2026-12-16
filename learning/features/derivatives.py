"""Optional open-interest, long/short and funding features for the direction model.

Source: Binance's public 5-minute futures metrics from data.binance.vision
(``learning_cli.py collect-vision --metrics``) and the settled funding rates
already in ``funding_rates``. Everything is off unless
``DERIVATIVES_FEATURES_ENABLED=true``; with the flag off the feature order,
stored samples and the live scanner are unchanged.

The features are attached when the training frame is loaded, from the stored
history, so existing samples need no rebuild.

Leakage guards:

* A metrics row stamped T covers the 5 minutes ending at T. It is used only
  once ``T + publish_lag_ms <= signal time``.
* A funding settlement is used only when ``funding_time_ms <= signal time``.
* A value older than ``max_staleness_ms`` before the moment it stands for is
  missing (NaN), never carried forward across a data gap.

Research-only for now: the live scanner does not keep this history, so the
trainer never promotes a model that uses these features.
"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd

DERIVATIVES_FEATURE_VERSION = 1
DERIVATIVES_FEATURE_NAMES: Tuple[str, ...] = (
    "deriv_oi_change_1h",
    "deriv_oi_change_4h",
    "deriv_oi_change_24h",
    "deriv_global_ls_log",
    "deriv_global_ls_change_24h",
    "deriv_top_position_ls_log",
    "deriv_top_minus_global_log",
    "deriv_taker_ratio_log_1h",
    "deriv_funding_last",
    "deriv_funding_mean_3",
)
_HOUR_MS = 3_600_000


def _config(config=None):
    if config is not None:
        return config
    from config import DERIVATIVES_FEATURES

    return DERIVATIVES_FEATURES


def derivatives_feature_order(base: Sequence[str], config=None) -> List[str]:
    """``base`` plus the derivatives features when enabled, otherwise ``base`` unchanged."""
    order = list(base)
    if _config(config).enabled:
        order.extend(name for name in DERIVATIVES_FEATURE_NAMES if name not in order)
    return order


def uses_derivatives_features(feature_order: Sequence[str]) -> bool:
    return any(name in DERIVATIVES_FEATURE_NAMES for name in feature_order)


def _log(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.log(values)
    out[~np.isfinite(out)] = np.nan
    return out


def _asof(available: np.ndarray, values: np.ndarray, targets: np.ndarray, max_staleness_ms: int) -> np.ndarray:
    """Latest value whose availability time is <= target, NaN if none or too old."""
    if available.size == 0:
        return np.full(targets.shape, np.nan)
    index = np.searchsorted(available, targets, side="right") - 1
    valid = index >= 0
    safe = np.where(valid, index, 0)
    result = np.where(valid, values[safe], np.nan)
    stale = valid & (targets - available[safe] > max_staleness_ms)
    result[stale] = np.nan
    return result


def _metric_features(rows: List[Dict[str, Any]], times: np.ndarray, config) -> Dict[str, np.ndarray]:
    nan = np.full(times.shape, np.nan)
    if not rows:
        return {name: nan.copy() for name in DERIVATIVES_FEATURE_NAMES[:8]}
    metrics = pd.DataFrame(rows).sort_values("event_time_ms").drop_duplicates("event_time_ms")
    available = metrics["event_time_ms"].to_numpy(dtype=np.int64) + int(config.publish_lag_ms)
    stale = int(config.max_staleness_ms)

    def at(column: str, offset_ms: int = 0) -> np.ndarray:
        return _asof(available, metrics[column].to_numpy(dtype=float), times - offset_ms, stale)

    oi_now = _log(at("open_interest"))
    global_now = _log(at("global_account_ratio"))
    top_now = _log(at("top_trader_position_ratio"))
    # Mean log taker buy/sell ratio over the snapshots published in the last hour.
    taker = pd.Series(
        _log(metrics["taker_buy_sell_ratio"].to_numpy(dtype=float)),
        index=pd.to_datetime(available, unit="ms"),
    ).rolling("1h", min_periods=6).mean().to_numpy()
    return {
        "deriv_oi_change_1h": oi_now - _log(at("open_interest", _HOUR_MS)),
        "deriv_oi_change_4h": oi_now - _log(at("open_interest", 4 * _HOUR_MS)),
        "deriv_oi_change_24h": oi_now - _log(at("open_interest", 24 * _HOUR_MS)),
        "deriv_global_ls_log": global_now,
        "deriv_global_ls_change_24h": global_now - _log(at("global_account_ratio", 24 * _HOUR_MS)),
        "deriv_top_position_ls_log": top_now,
        "deriv_top_minus_global_log": top_now - global_now,
        "deriv_taker_ratio_log_1h": _asof(available, taker, times, stale),
    }


def _funding_features(store: Any, exchange: str, symbol: str, times: np.ndarray) -> Dict[str, np.ndarray]:
    from learning.storage.helpers import _canonical_contract_symbol

    with store._connect() as conn:
        rows = conn.execute(
            "SELECT funding_time_ms, funding_rate FROM funding_rates "
            "WHERE exchange=? AND symbol=? AND funding_time_ms<=? ORDER BY funding_time_ms",
            (exchange, _canonical_contract_symbol(symbol), int(times.max())),
        ).fetchall()
    last = np.full(times.shape, np.nan)
    mean3 = np.full(times.shape, np.nan)
    if not rows:
        return {"deriv_funding_last": last, "deriv_funding_mean_3": mean3}
    settled = np.array([int(row[0]) for row in rows], dtype=np.int64)
    rates = np.array([float(row[1]) for row in rows], dtype=float)
    rolling = pd.Series(rates).rolling(3, min_periods=3).mean().to_numpy()
    # Settlements are 8h apart (some contracts 4h or 1h); more than 9h without one is a gap.
    stale = 9 * _HOUR_MS
    return {
        "deriv_funding_last": _asof(settled, rates, times, stale),
        "deriv_funding_mean_3": _asof(settled, rolling, times, stale),
    }


def attach_derivatives_features(store: Any, frame: pd.DataFrame, feature_order: Sequence[str],
                                config=None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Fill the derivatives columns of ``frame`` point-in-time from stored history.

    Returns the frame and a coverage report (share of rows with each feature).
    """
    names = [name for name in DERIVATIVES_FEATURE_NAMES if name in feature_order]
    if not names or frame.empty:
        return frame, {"enabled": bool(names), "rows": int(len(frame))}
    config = _config(config)
    frame = frame.copy()
    for name in names:
        frame[name] = np.nan
    loader = getattr(store, "load_derivatives_metrics", None)
    for (exchange, symbol), group in frame.groupby(["exchange", "symbol"], sort=False):
        times = group["event_time_ms"].to_numpy(dtype=np.int64)
        rows = []
        if loader is not None:
            rows = loader(exchange, symbol, int(times.min()) - 26 * _HOUR_MS, int(times.max()))
        values = _metric_features(rows, times, config)
        values.update(_funding_features(store, exchange, symbol, times))
        for name in names:
            frame.loc[group.index, name] = values[name]
    coverage = {name: round(float(frame[name].notna().mean()), 4) for name in names}
    return frame, {"enabled": True, "version": DERIVATIVES_FEATURE_VERSION,
                   "rows": int(len(frame)), "coverage": coverage,
                   "publish_lag_ms": int(config.publish_lag_ms)}
