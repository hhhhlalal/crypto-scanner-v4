"""Schema feature dùng chung, không kéo theo dependency của live scanner."""

MODEL_FEATURE_ORDER = [
    "trend_score",
    "volume_score",
    "rsi_1h",
    "macd_hist_pct_1h",
    "bb_bandwidth_1h",
    "bb_bandwidth_pctile_1h",
    "atr_pct_1h",
    "adx_1h",
    "relative_volume",
    "volume_delta_ratio",
    "buy_pressure_pct",
    "large_trade_ratio",
    "taker_imbalance_ratio",
    "cumulative_volume_delta_1h",
    "confluence_ratio",  # Legacy raw-vote feature; family confluence is used by setup gates.
    "short_medium_spread",
    "tf_divergence_score",
    "tf_trend_alignment",
    "distance_to_poc_atr",
    "position_in_value_area",
    "hvn_density",
    "session_id",
    "session_hour_sin",
    "session_hour_cos",
    "trend_regime_encoded",
    "volatility_regime_encoded",
    "interaction_rsi_adx",
    "interaction_vol_trend",
]


import hashlib
import json
import math

# v3: Ichimoku cloud displaced by kijun and neutral tie votes change trend_score
# and confluence_ratio, so v2 models and samples are not mixed with v3 values.
# v4: EMA200 from a longer candle window and a finer volume profile change
# trend votes and the volume-profile features; v3 samples must be rebuilt.
FEATURE_SCHEMA_VERSION = "direction-native-missing-v4"
LEGACY_SCHEMA_VERSION = "legacy-zero-v1"


def finite_feature(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def schema_metadata(order=MODEL_FEATURE_ORDER):
    spec = {"feature_schema_version": FEATURE_SCHEMA_VERSION,
            "missing_policy": "native_nan", "feature_order": list(order)}
    return {**spec, "feature_schema_hash": hashlib.sha256(
        json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def validate_schema(metadata):
    version = metadata.get("feature_schema_version")
    if version is None or version == LEGACY_SCHEMA_VERSION:
        if metadata.get("missing_policy") not in (None, "legacy_zero") or metadata.get("feature_schema_hash"):
            raise ValueError("Incomplete legacy feature contract")
        return LEGACY_SCHEMA_VERSION
    expected = schema_metadata(metadata.get("feature_order") or [])
    if version != FEATURE_SCHEMA_VERSION or any(metadata.get(k) != v for k, v in expected.items()):
        raise ValueError("Incompatible feature schema/missingness contract")
    return version


def model_matrix(values, metadata):
    import numpy as np
    array = np.asarray(values, dtype=float).copy()
    array[~np.isfinite(array)] = np.nan
    if validate_schema(metadata) == LEGACY_SCHEMA_VERSION:
        array = np.nan_to_num(array, nan=0.0)
    return array
