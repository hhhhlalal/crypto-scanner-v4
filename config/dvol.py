"""Deribit DVOL (30-day implied volatility index), watch-only.

DVOL comes from Deribit's public market-data API; no account or key. It is
collected and reported for observation only: no score, feature, gate or
trade plan reads it.
"""
import os
from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class DeribitDvolConfig:
    enabled: bool = os.getenv("DERIBIT_DVOL_ENABLED", "true").strip().lower() == "true"
    currencies: Tuple[str, ...] = tuple(
        item.strip().upper()
        for item in os.getenv("DERIBIT_DVOL_CURRENCIES", "BTC,ETH").split(",")
        if item.strip()
    )
    base_url: str = os.getenv("DERIBIT_DVOL_BASE_URL", "https://www.deribit.com").strip()
    resolution_seconds: int = int(os.getenv("DERIBIT_DVOL_RESOLUTION_SECONDS", "3600"))
    lookback_days: int = int(os.getenv("DERIBIT_DVOL_LOOKBACK_DAYS", "60"))
    stale_after_hours: float = float(os.getenv("DERIBIT_DVOL_STALE_AFTER_HOURS", "3"))
    zscore_window_days: int = int(os.getenv("DERIBIT_DVOL_ZSCORE_WINDOW_DAYS", "30"))
    timeout_seconds: float = float(os.getenv("DERIBIT_DVOL_TIMEOUT_SECONDS", "20"))
    max_pages: int = int(os.getenv("DERIBIT_DVOL_MAX_PAGES", "20"))

    def validate(self) -> None:
        if not self.currencies or any(c not in {"BTC", "ETH"} for c in self.currencies):
            raise ValueError("DERIBIT_DVOL_CURRENCIES chỉ nhận BTC và/hoặc ETH")
        if not self.base_url.startswith("https://"):
            raise ValueError("DERIBIT_DVOL_BASE_URL phải là https")
        if self.resolution_seconds not in {60, 3600, 43200, 86400}:
            raise ValueError("DERIBIT_DVOL_RESOLUTION_SECONDS phải là 60, 3600, 43200 hoặc 86400")
        if not 2 <= self.lookback_days <= 730:
            raise ValueError("DERIBIT_DVOL_LOOKBACK_DAYS phải nằm trong [2, 730]")
        if not 2 <= self.zscore_window_days <= self.lookback_days:
            raise ValueError("DERIBIT_DVOL_ZSCORE_WINDOW_DAYS phải nằm trong [2, LOOKBACK_DAYS]")
        if not 0 < self.stale_after_hours <= 168 or not 1 <= self.timeout_seconds <= 120:
            raise ValueError("DERIBIT_DVOL_STALE_AFTER_HOURS/TIMEOUT_SECONDS ngoài khoảng cho phép")
        if not 1 <= self.max_pages <= 200:
            raise ValueError("DERIBIT_DVOL_MAX_PAGES phải nằm trong [1, 200]")
