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
    "confluence_ratio",  # Legacy raw-vote feature; family confluence is used by setup gates.
    "short_medium_spread",
]
