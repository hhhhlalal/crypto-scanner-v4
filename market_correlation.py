"""Compatibility re-export shim for market correlation.

All implementations have been unified into macro_correlation.py.
This module is maintained for 100% backward-compatibility.
"""
from __future__ import annotations

from macro_correlation import (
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
