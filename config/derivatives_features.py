"""Optional open-interest and long/short features. Off by default.

The features come from Binance's public 5-minute futures metrics
(data.binance.vision, ``collect-vision --metrics``). They are research-only for
now: the live scanner does not yet keep the history they need, so a model
trained with them is never promoted to the live path (see AdaptiveTrainer).
"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class DerivativesFeatureConfig:
    enabled: bool = os.getenv("DERIVATIVES_FEATURES_ENABLED", "false").strip().lower() == "true"
    # A metrics row stamped T describes the 5-minute window ending at T. It is
    # used only once T + publish_lag_ms <= signal time, so nothing unpublished leaks in.
    publish_lag_ms: int = int(os.getenv("DERIVATIVES_PUBLISH_LAG_MS", "300000"))
    # A snapshot older than this before the signal counts as missing.
    max_staleness_ms: int = int(os.getenv("DERIVATIVES_MAX_STALENESS_MS", "1800000"))

    def validate(self) -> None:
        if self.publish_lag_ms < 0:
            raise ValueError("DERIVATIVES_PUBLISH_LAG_MS must be >= 0")
        if self.max_staleness_ms <= 0:
            raise ValueError("DERIVATIVES_MAX_STALENESS_MS must be > 0")
