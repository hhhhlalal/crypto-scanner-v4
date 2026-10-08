"""Settings shared by single-entry paper execution and replay."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class ExecutionConfig:
    trading_mode: str = os.getenv("TRADING_MODE", "HYBRID").upper()
    quote_max_age_ms: int = int(os.getenv("EXECUTION_QUOTE_MAX_AGE_MS", "2000"))
    exit_quote_max_age_ms: int = int(os.getenv("EXECUTION_EXIT_QUOTE_MAX_AGE_MS", "2000"))
    quote_future_tolerance_ms: int = 250
    max_entry_spread_bps: float = float(os.getenv("SCALP_MAX_SPREAD_BPS", "10"))
    max_scalp_symbols: int = int(os.getenv("SCALP_MAX_SYMBOLS", "10"))
    queue_capacity: int = 2048
    batch_size: int = 64

    def allows_entry(self, strategy_type):
        is_scalp = strategy_type == "SCALP"
        return (self.trading_mode == "HYBRID" or
                (self.trading_mode == "SCALP_ONLY" and is_scalp) or
                (self.trading_mode == "SWING_ONLY" and not is_scalp))

    def __post_init__(self):
        if self.trading_mode not in {"SCALP_ONLY", "SWING_ONLY", "HYBRID"}:
            raise ValueError("TRADING_MODE must be SCALP_ONLY, SWING_ONLY or HYBRID")
        if not 100 <= self.quote_max_age_ms <= 15000:
            raise ValueError("EXECUTION_QUOTE_MAX_AGE_MS must be between 100 and 15000")
        if not 100 <= self.exit_quote_max_age_ms <= 15000:
            raise ValueError("EXECUTION_EXIT_QUOTE_MAX_AGE_MS must be between 100 and 15000")
        if not 0 < self.max_entry_spread_bps <= 100:
            raise ValueError("SCALP_MAX_SPREAD_BPS must be between 0 and 100")
        if not 1 <= self.max_scalp_symbols <= 50:
            raise ValueError("SCALP_MAX_SYMBOLS must be between 1 and 50")


EXECUTION = ExecutionConfig()
