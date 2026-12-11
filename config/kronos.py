"""Optional Kronos forecast features. Off by default.

Kronos (https://github.com/shiyu-coder/Kronos, MIT License, Copyright (c)
2025 ShiYu) is a pretrained K-line forecasting model. When enabled, its
short-horizon forecast is added as extra features for the direction model.
Nothing is imported or downloaded unless ``KRONOS_FEATURES_ENABLED=true``.
See docs/KRONOS_FEATURES.md.
"""
import os
from dataclasses import dataclass

# Kronos source is not on PyPI. The adapter imports it from a local checkout
# that must sit at this commit (checked at load time when git metadata exists).
KRONOS_SOURCE_COMMIT = "67b630e67f6a18c9e9be918d9b4337c960db1e9a"
# Kronos paper and weights were published 2025-08-02. Its pretraining data
# overlaps any backtest before that date, so features are masked before it.
KRONOS_DEFAULT_KNOWLEDGE_CUTOFF = "2025-08-02"


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


@dataclass(frozen=True)
class KronosFeatureConfig:
    enabled: bool = _flag("KRONOS_FEATURES_ENABLED", "false")
    source_dir: str = os.getenv("KRONOS_SOURCE_DIR", "").strip()
    source_commit: str = os.getenv("KRONOS_SOURCE_COMMIT", KRONOS_SOURCE_COMMIT).strip()
    model_id: str = os.getenv("KRONOS_MODEL_ID", "NeoQuasar/Kronos-small").strip()
    tokenizer_id: str = os.getenv("KRONOS_TOKENIZER_ID", "NeoQuasar/Kronos-Tokenizer-base").strip()
    # Hugging Face commit hashes. Required when enabled so weights cannot
    # change underneath a trained model; "main" or empty is refused.
    model_revision: str = os.getenv("KRONOS_MODEL_REVISION", "").strip()
    tokenizer_revision: str = os.getenv("KRONOS_TOKENIZER_REVISION", "").strip()
    timeframe: str = os.getenv("KRONOS_TIMEFRAME", "1h").strip()
    lookback_bars: int = int(os.getenv("KRONOS_LOOKBACK_BARS", "400"))
    min_context_bars: int = int(os.getenv("KRONOS_MIN_CONTEXT_BARS", "120"))
    horizon_bars: int = int(os.getenv("KRONOS_HORIZON_BARS", "4"))
    sample_count: int = int(os.getenv("KRONOS_SAMPLE_COUNT", "5"))
    max_context: int = int(os.getenv("KRONOS_MAX_CONTEXT", "512"))
    device: str = os.getenv("KRONOS_DEVICE", "cpu").strip()
    seed: int = int(os.getenv("KRONOS_SEED", "20261211"))
    # Live scans run Kronos on CPU; cap uncached forecasts per scan cycle.
    # Symbols over the cap get missing (NaN) Kronos features that cycle.
    live_max_new_per_cycle: int = int(os.getenv("KRONOS_LIVE_MAX_NEW_PER_CYCLE", "10"))
    knowledge_cutoff: str = os.getenv(
        "KRONOS_KNOWLEDGE_CUTOFF", KRONOS_DEFAULT_KNOWLEDGE_CUTOFF
    ).strip()

    def validate(self) -> None:
        if self.lookback_bars < self.min_context_bars or self.min_context_bars < 32:
            raise ValueError("KRONOS_LOOKBACK_BARS must be >= KRONOS_MIN_CONTEXT_BARS >= 32")
        if not 1 <= self.horizon_bars <= 64:
            raise ValueError("KRONOS_HORIZON_BARS must be in [1, 64]")
        if not 1 <= self.sample_count <= 50:
            raise ValueError("KRONOS_SAMPLE_COUNT must be in [1, 50]")
        if self.max_context < 32:
            raise ValueError("KRONOS_MAX_CONTEXT must be >= 32")
        if self.live_max_new_per_cycle < 0:
            raise ValueError("KRONOS_LIVE_MAX_NEW_PER_CYCLE must be >= 0")
        import datetime as _dt

        cutoff = _dt.date.fromisoformat(self.knowledge_cutoff)
        if cutoff < _dt.date.fromisoformat(KRONOS_DEFAULT_KNOWLEDGE_CUTOFF):
            raise ValueError(
                "KRONOS_KNOWLEDGE_CUTOFF cannot be earlier than the model release "
                f"({KRONOS_DEFAULT_KNOWLEDGE_CUTOFF}); earlier rows overlap its pretraining"
            )
