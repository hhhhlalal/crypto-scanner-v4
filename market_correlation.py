"""Compatibility imports for callers using the original correlation API."""
from market.correlation import (
    CorrelationResult,
    _clean_close,
    compute_correlation,
    exposure_correlation,
    rank_by_btc_correlation,
)

__all__ = [
    "CorrelationResult",
    "_clean_close",
    "compute_correlation",
    "exposure_correlation",
    "rank_by_btc_correlation",
]
