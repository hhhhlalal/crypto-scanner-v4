"""Data models, URLs, and parsing utilities for data collection."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd
from learning.storage.data_quality import DataQualityReport


BINANCE_FUTURES_LS_RATIO_URL = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
BINANCE_FUTURES_TAKER_VOLUME_URL = "https://fapi.binance.com/futures/data/takerlongshortRatio"
BINANCE_FUTURES_MARK_FUNDING_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"
BINANCE_FUTURES_FUNDING_INFO_URL = "https://fapi.binance.com/fapi/v1/fundingInfo"
BINANCE_FUTURES_FUNDING_HISTORY_URL = "https://fapi.binance.com/fapi/v1/fundingRate"

# Không đưa tài sản neo giá hoặc token đòn bẩy vào dataset dự đoán xu hướng
_EXCLUDED_LIQUIDITY_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1",
}


@dataclass
class TakerVolumeFlow:
    symbol: str
    buy_volume: float
    sell_volume: float
    buy_sell_ratio: Optional[float]
    buy_pressure_pct: float
    large_trade_ratio: Optional[float] = None
    taker_imbalance_ratio: float = 0.0
    cumulative_volume_delta_1h: Optional[float] = None
    source: str = "binance_taker_volume"
    window_start_ms: Optional[int] = None
    window_end_ms: Optional[int] = None
    window_ms: Optional[int] = None
    quality: str = "unknown"


@dataclass
class SymbolMarketData:
    """Toàn bộ dữ liệu thô thu thập được cho MỘT symbol trong một chu kỳ quét."""

    symbol: str
    ohlcv: Dict[str, pd.DataFrame] = field(default_factory=dict)  # timeframe -> DataFrame
    quality_reports: Dict[str, DataQualityReport] = field(default_factory=dict)
    as_of_ms: Optional[int] = None
    clock_skew_ms: Optional[int] = None

    last_price_source_ms: Optional[int] = None
    mark_price_source_ms: Optional[int] = None
    last_price: Optional[float] = None
    quote_volume_24h: Optional[float] = None
    price_change_pct_24h: Optional[float] = None

    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    funding_history: List[Dict[str, Any]] = field(default_factory=list)
    open_interest: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None
    max_leverage: Optional[float] = None
    execution_rules: Dict[str, Any] = field(default_factory=dict)
    # funding-schedule-v1: listed_at_ms, delisted_at_ms, contract_status.
    contract_lifecycle: Dict[str, Any] = field(default_factory=dict)

    fetched_at: float = field(default_factory=time.time)
    errors: List[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        """Coin được coi là hợp lệ để phân tích nếu có ít nhất 1 khung thời gian OHLCV."""
        return len(self.ohlcv) > 0


def _optional_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None


def _optional_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _first_present(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def get_collector_attr(attr_name: str, fallback: Any) -> Any:
    """Đọc thuộc tính từ data_collector nếu được patch/override trong testing."""
    import sys
    mod = sys.modules.get("data_collector")
    if mod is not None and hasattr(mod, attr_name):
        return getattr(mod, attr_name)
    return fallback

