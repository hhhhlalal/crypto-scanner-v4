"""Small process identity for optional cycle telemetry. No storage or research imports."""

import hashlib
import json
import os
import uuid
from dataclasses import asdict, fields

# Per scanner process. Keep this out of the stable cross-process G0 identity.
RUN_ID = uuid.uuid4().hex


def _digest(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


# Only groups of public settings may be included wholesale. Mixed groups
# (e.g. EXCHANGE credentials, model and database paths) use named fields.
_GROUPS = (
    "SCANNER", "SCALP", "LIQUIDITY", "FUNDING", "DATA_QUALITY", "ROUTER",
    "TRADE_LIFECYCLE", "PAPER_TRACKER", "PAPER_PORTFOLIO", "POLICY_GOVERNANCE",
    "TIMEFRAMES", "INDICATORS", "WEIGHTS", "CONSENSUS", "VOLUME_FLOW", "MOVERS",
    "RISK", "SAFETY", "MACRO", "NEWS_MONITOR", "MACRO_CORRELATION",
    "LIVE_PRICES", "DERIVATIVES_FEATURES",
)
_FIELDS = {
    "EXCHANGE": "exchange_id testnet max_concurrent_requests request_timeout_ms",
    "LEARNING": (
        "enabled mode strategy_version sqlite_reuse_connections live_bar_tail "
        "label_timeframe label_horizon_bars label_barrier_atr sample_stride_bars "
        "live_resolve_batch_size fee_bps_per_side slippage_bps_per_side funding_bps_per_8h "
        "probability_long_threshold probability_short_threshold auto_train auto_promote "
        "min_training_samples min_training_days min_new_labels retrain_interval_hours "
        "daily_maintenance_enabled daily_maintenance_hour_utc daily_maintenance_minute_utc "
        "maintenance_stale_hours min_candidate_auc max_candidate_brier min_auc_improvement brier_tolerance"
    ),
    "SENTIMENT_API": "rss_cache_ttl_seconds rss_fetch_timeout_seconds rss_max_items_per_feed",
    "MARKET_DATA": (
        "cache_ttl_seconds fetch_timeout_seconds pages_to_fetch per_page "
        "dilution_risk_threshold turnover_pump_threshold"
    ),
    "DERIBIT_DVOL": (
        "enabled currencies resolution_seconds lookback_days stale_after_hours "
        "zscore_window_days timeout_seconds max_pages"
    ),
    "KRONOS_FEATURES": (
        "enabled source_commit model_id tokenizer_id model_revision tokenizer_revision "
        "timeframe lookback_bars min_context_bars horizon_bars sample_count max_context "
        "device seed live_max_new_per_cycle knowledge_cutoff"
    ),
}


def setting_hashes():
    """Fingerprint typed, effective settings. Never enumerate the environment."""
    import config
    from config.execution import EXECUTION
    from config.performance import PERFORMANCE

    groups = {name: getattr(config, name) for name in _GROUPS}
    groups.update(EXECUTION=EXECUTION, PERFORMANCE=PERFORMANCE)
    values = {
        f"{name}.{f.name}": getattr(obj, f.name)
        for name, obj in groups.items() for f in fields(obj)
    }
    for name, keys in _FIELDS.items():
        obj = getattr(config, name)
        for key in keys.split():
            values[f"{name}.{key}"] = getattr(obj, key)
    # Match the flags consumed directly by scanner/core.py.
    values["AI_BRAIN_ENABLED"] = os.getenv("AI_BRAIN_ENABLED", "true").lower() == "true"
    values["AI_REVIEW_MODE"] = os.getenv("AI_REVIEW_MODE", "shadow").lower()
    values["SCALP_RESEARCH_TAKER_FLOW"] = os.getenv("SCALP_RESEARCH_TAKER_FLOW", "false").lower() == "true"
    values["SCANNER_COMMIT_SHA"] = os.getenv("SCANNER_COMMIT_SHA", "").lower()
    return {key: _digest(value) for key, value in values.items()}


def identity():
    from config import DATA_QUALITY

    return {
        "commit": os.environ.get("SCANNER_COMMIT_SHA", "").lower(),
        "candle_close_grace_ms": DATA_QUALITY.candle_close_grace_ms,
        "configuration": _digest(setting_hashes()),
    }


def legacy_identity():
    """Reproduce the frozen v2 serialization for explicitly archived evidence."""
    from config import (
        DATA_QUALITY,
        EXCHANGE,
        LEARNING,
        PAPER_PORTFOLIO,
        PAPER_TRACKER,
        POLICY_GOVERNANCE,
        TRADE_LIFECYCLE,
    )

    values = [
        EXCHANGE.exchange_id,
        DATA_QUALITY.candle_close_grace_ms,
        LEARNING.strategy_version,
        LEARNING.fee_bps_per_side,
        LEARNING.slippage_bps_per_side,
        LEARNING.funding_bps_per_8h,
        LEARNING.auto_promote,
        POLICY_GOVERNANCE.auto_run_daily,
        asdict(TRADE_LIFECYCLE),
        asdict(PAPER_PORTFOLIO),
        asdict(PAPER_TRACKER),
    ]
    return {
        "commit": os.environ.get("SCANNER_COMMIT_SHA", "").lower(),
        "candle_close_grace_ms": DATA_QUALITY.candle_close_grace_ms,
        "configuration": _digest(values),
    }
