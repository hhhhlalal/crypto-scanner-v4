"""
collector package
=================
Structured market data collection for Crypto Scanner v4.
Submodules:
  - models: Dataclass & helper parse definitions
  - metadata: Max leverage & execution rules
  - universe: Server time sync & universe discovery
  - candles: OHLCV, caching, repair bars, display candles
  - derivatives: Funding, OI, Long/Short ratio, Taker volume, Order book
  - bundle: Symbol bundle & fine timeframe collection
"""

from __future__ import annotations

import sys

from .models import (
    BINANCE_FUTURES_FUNDING_HISTORY_URL,
    BINANCE_FUTURES_FUNDING_INFO_URL,
    BINANCE_FUTURES_LS_RATIO_URL,
    BINANCE_FUTURES_MARK_FUNDING_URL,
    BINANCE_FUTURES_TAKER_VOLUME_URL,
    _EXCLUDED_LIQUIDITY_BASES,
    SymbolMarketData,
    TakerVolumeFlow,
    _first_present,
    _optional_float,
    _optional_int,
    get_collector_attr,
)
from .metadata import (
    market_execution_rules,
    market_max_leverage,
)
from .universe import (
    fetch_universe,
    get_server_time_ms,
    get_top_n_usdt_pairs,
)
from .candles import (
    fetch_display_history,
    fetch_intrabar_candles,
    fetch_live_mark_prices,
    fetch_ohlcv_tf,
    fetch_paper_repair_bars,
    get_fresh_cached_ohlcv,
    parse_display_candle,
    stream_display_candles,
)
from .derivatives import (
    fetch_binance_funding_info,
    fetch_binance_funding_snapshot,
    fetch_derivatives,
    fetch_funding_history,
    fetch_generic_funding_snapshot,
    fetch_long_short_ratio,
    fetch_open_interest,
    fetch_order_book,
    fetch_order_books,
    fetch_taker_volume_flow,
    fetch_taker_volume_flows,
    fetch_ticker,
    fetch_tickers_snapshot,
    funding_context,
)
from .bundle import (
    fetch_fine_timeframes,
    fetch_symbol_bundle,
)

from . import models, metadata, universe, candles, derivatives, bundle

# Backwards compatibility shims in sys.modules
sys.modules['_collector_models'] = models
sys.modules['_collector_metadata'] = metadata
sys.modules['_collector_universe'] = universe
sys.modules['_collector_candles'] = candles
sys.modules['_collector_derivatives'] = derivatives
sys.modules['_collector_bundle'] = bundle

__all__ = [
    # Submodules
    "models",
    "metadata",
    "universe",
    "candles",
    "derivatives",
    "bundle",
    # Models & constants
    "BINANCE_FUTURES_FUNDING_HISTORY_URL",
    "BINANCE_FUTURES_FUNDING_INFO_URL",
    "BINANCE_FUTURES_LS_RATIO_URL",
    "BINANCE_FUTURES_MARK_FUNDING_URL",
    "BINANCE_FUTURES_TAKER_VOLUME_URL",
    "_EXCLUDED_LIQUIDITY_BASES",
    "SymbolMarketData",
    "TakerVolumeFlow",
    "_first_present",
    "_optional_float",
    "_optional_int",
    "get_collector_attr",
    # Metadata
    "market_execution_rules",
    "market_max_leverage",
    # Universe
    "fetch_universe",
    "get_server_time_ms",
    "get_top_n_usdt_pairs",
    # Candles
    "fetch_display_history",
    "fetch_intrabar_candles",
    "fetch_live_mark_prices",
    "fetch_ohlcv_tf",
    "fetch_paper_repair_bars",
    "get_fresh_cached_ohlcv",
    "parse_display_candle",
    "stream_display_candles",
    # Derivatives
    "fetch_binance_funding_info",
    "fetch_binance_funding_snapshot",
    "fetch_derivatives",
    "fetch_funding_history",
    "fetch_generic_funding_snapshot",
    "fetch_long_short_ratio",
    "fetch_open_interest",
    "fetch_order_book",
    "fetch_order_books",
    "fetch_taker_volume_flow",
    "fetch_taker_volume_flows",
    "fetch_ticker",
    "fetch_tickers_snapshot",
    "funding_context",
    # Bundle
    "fetch_fine_timeframes",
    "fetch_symbol_bundle",
]
