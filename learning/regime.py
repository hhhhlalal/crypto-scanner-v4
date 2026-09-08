"""Causal market-regime snapshot derived only from signal-time features.

The classifier deliberately uses fields already stored in ``feature_json``.
It never loads future bars, current market data, or outcome columns.  The two
axes stay separate because trend and volatility overlap; collapsing both into
one label would hide, for example, a high-volatility uptrend.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, Mapping, Optional


TREND_REGIMES = frozenset(
    {"TREND_UP", "TREND_DOWN", "RANGE", "TRANSITION", "UNKNOWN"}
)
VOLATILITY_REGIMES = frozenset(
    {"LOW_VOL", "NORMAL_VOL", "HIGH_VOL", "UNKNOWN_VOL"}
)
MARKET_REGIMES = frozenset(
    {"TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL", "TRANSITION", "UNKNOWN"}
)


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _bounded(value: Any, lower: float = 0.0, upper: float = 100.0) -> Optional[float]:
    number = _finite(value)
    if number is None or number < lower or number > upper:
        return None
    return number


def feature_mapping(value: Any) -> Dict[str, Any]:
    """Return a defensive feature mapping from a dict or stored JSON text."""
    if isinstance(value, Mapping):
        return dict(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(decoded) if isinstance(decoded, dict) else {}


def _config_payload(config: Any) -> Dict[str, Any]:
    return {
        "classifier_version": str(
            getattr(config, "classifier_version", "regime-snapshot-v1")
        ),
        "trend_adx_min": float(getattr(config, "trend_adx_min", 25.0)),
        "range_adx_max": float(getattr(config, "range_adx_max", 20.0)),
        "bullish_trend_score_min": float(
            getattr(config, "bullish_trend_score_min", 55.0)
        ),
        "bearish_trend_score_max": float(
            getattr(config, "bearish_trend_score_max", 45.0)
        ),
        "range_trend_score_band": float(
            getattr(config, "range_trend_score_band", 7.5)
        ),
        "high_vol_percentile_min": float(
            getattr(config, "high_vol_percentile_min", 75.0)
        ),
        "low_vol_percentile_max": float(
            getattr(config, "low_vol_percentile_max", 25.0)
        ),
    }


def effective_regime_version(config: Any = None) -> str:
    """Version tag that changes whenever classification thresholds change."""
    if config is None:
        from config import REGIME_EVALUATION

        config = REGIME_EVALUATION
    payload = _config_payload(config)
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:10]
    return f"{payload['classifier_version']}:{digest}"


def regime_thresholds(config: Any = None) -> Dict[str, Any]:
    if config is None:
        from config import REGIME_EVALUATION

        config = REGIME_EVALUATION
    return _config_payload(config)


def alignment_for_side(trend_regime: str, side: Any) -> str:
    normalized_side = str(side or "").upper()
    if normalized_side not in {"LONG", "SHORT"}:
        return "UNKNOWN_SIDE"
    if trend_regime == "TREND_UP":
        return "WITH_TREND" if normalized_side == "LONG" else "COUNTER_TREND"
    if trend_regime == "TREND_DOWN":
        return "WITH_TREND" if normalized_side == "SHORT" else "COUNTER_TREND"
    if trend_regime in {"RANGE", "TRANSITION"}:
        return "NON_TREND"
    return "UNKNOWN"


@dataclass(frozen=True)
class RegimeSnapshot:
    regime_version: str
    market_regime: str
    trend_regime: str
    volatility_regime: str
    regime_quality: str
    regime_alignment: str
    combined_regime: str

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)

    def storage_values(self) -> Dict[str, str]:
        values = self.to_dict()
        return {
            key: values[key]
            for key in (
                "regime_version",
                "market_regime",
                "trend_regime",
                "volatility_regime",
                "regime_quality",
            )
        }


def classify_regime(
    features: Any,
    *,
    side: Any = None,
    config: Any = None,
) -> RegimeSnapshot:
    """Classify a point-in-time feature snapshot with fail-closed fallbacks."""
    if config is None:
        from config import REGIME_EVALUATION

        config = REGIME_EVALUATION
    values = feature_mapping(features)
    trend_score = _bounded(values.get("trend_score"))
    adx = _bounded(values.get("adx_1h"))
    bandwidth_percentile = _bounded(
        values.get("bb_bandwidth_pctile_1h")
    )

    trend_regime = "UNKNOWN"
    if trend_score is not None and adx is not None:
        if (
            adx >= float(getattr(config, "trend_adx_min", 25.0))
            and trend_score
            >= float(getattr(config, "bullish_trend_score_min", 55.0))
        ):
            trend_regime = "TREND_UP"
        elif (
            adx >= float(getattr(config, "trend_adx_min", 25.0))
            and trend_score
            <= float(getattr(config, "bearish_trend_score_max", 45.0))
        ):
            trend_regime = "TREND_DOWN"
        elif (
            adx <= float(getattr(config, "range_adx_max", 20.0))
            and abs(trend_score - 50.0)
            <= float(getattr(config, "range_trend_score_band", 7.5))
        ):
            trend_regime = "RANGE"
        else:
            trend_regime = "TRANSITION"

    volatility_regime = "UNKNOWN_VOL"
    if bandwidth_percentile is not None:
        if bandwidth_percentile >= float(
            getattr(config, "high_vol_percentile_min", 75.0)
        ):
            volatility_regime = "HIGH_VOL"
        elif bandwidth_percentile <= float(
            getattr(config, "low_vol_percentile_max", 25.0)
        ):
            volatility_regime = "LOW_VOL"
        else:
            volatility_regime = "NORMAL_VOL"

    if trend_regime in {"TREND_UP", "TREND_DOWN"}:
        market_regime = trend_regime
    elif volatility_regime == "HIGH_VOL":
        market_regime = "HIGH_VOL"
    elif trend_regime in {"RANGE", "TRANSITION"}:
        market_regime = trend_regime
    else:
        market_regime = "UNKNOWN"

    axes_known = int(trend_regime != "UNKNOWN") + int(
        volatility_regime != "UNKNOWN_VOL"
    )
    quality = "COMPLETE" if axes_known == 2 else "PARTIAL" if axes_known else "UNKNOWN"
    return RegimeSnapshot(
        regime_version=effective_regime_version(config),
        market_regime=market_regime,
        trend_regime=trend_regime,
        volatility_regime=volatility_regime,
        regime_quality=quality,
        regime_alignment=alignment_for_side(trend_regime, side),
        combined_regime=f"{trend_regime}__{volatility_regime}",
    )
