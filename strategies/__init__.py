"""
strategies package
==================
Contains algorithmic trading strategies and adapters for crypto_scanner.
- strategies.freqtrade_adapter: Native pandas-compatible adapters for popular Freqtrade strategies.
- strategies.external: Raw strategy scripts imported from open-source repositories.
"""

from strategies.freqtrade_adapter import (
    evaluate_bin_h_and_cluc,
    evaluate_smooth_scalp,
    evaluate_supertrend,
)

__all__ = [
    "evaluate_bin_h_and_cluc",
    "evaluate_smooth_scalp",
    "evaluate_supertrend",
]
