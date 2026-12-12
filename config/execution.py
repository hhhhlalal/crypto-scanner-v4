"""Settings shared by single-entry paper execution and replay."""
from dataclasses import dataclass
import math
import os


@dataclass(frozen=True)
class ExecutionConfig:
    trading_mode: str = os.getenv("TRADING_MODE", "HYBRID").upper()
    # hybrid-scalp-registration-v1: ở HYBRID, tín hiệu scalp của scanner được
    # đăng ký vào paper_trades sau setup swing của cùng chu kỳ. Đặt "false" để
    # quay về hành vi cũ (chỉ ghi nhật ký quyết định ``not_registered``).
    hybrid_registers_scalp: bool = os.getenv("HYBRID_REGISTER_SCALP", "true").lower() == "true"
    quote_max_age_ms: int = int(os.getenv("EXECUTION_QUOTE_MAX_AGE_MS", "2000"))
    exit_quote_max_age_ms: int = int(os.getenv("EXECUTION_EXIT_QUOTE_MAX_AGE_MS", "2000"))
    quote_future_tolerance_ms: int = 250
    max_entry_spread_bps: float = float(os.getenv("SCALP_MAX_SPREAD_BPS", "10"))
    max_scalp_symbols: int = int(os.getenv("SCALP_MAX_SYMBOLS", "10"))
    queue_capacity: int = int(os.getenv("EXECUTION_QUEUE_CAPACITY", "2048"))
    batch_size: int = int(os.getenv("EXECUTION_BATCH_SIZE", "64"))
    metrics_interval_seconds: float = float(os.getenv("EXECUTION_METRICS_INTERVAL_SECONDS", "5"))
    # PAPER: khi vị thế lớn hơn khối lượng ở giá tốt nhất, phần còn lại đi qua
    # các mức sâu hơn của sổ lệnh đã lưu lúc tín hiệu (ước lượng).
    book_walk_enabled: bool = os.getenv("PAPER_BOOK_WALK_ENABLED", "true").lower() == "true"
    book_walk_max_slippage_bps: float = float(os.getenv("PAPER_BOOK_WALK_MAX_SLIPPAGE_BPS", "50"))
    book_walk_max_ladder_age_ms: int = int(os.getenv("PAPER_BOOK_WALK_MAX_LADDER_AGE_MS", "900000"))
    # P1.1 (fill-quality-v1): sổ nhiều mức cũ hơn ngưỡng này vẫn được dùng để
    # ước lượng, nhưng lần khớp bị gắn nhãn book_walk_stale (dữ liệu xấp xỉ).
    # Mặc định bằng tuổi tối đa của báo giá dùng để khớp.
    book_walk_fresh_ladder_age_ms: int = int(os.getenv("PAPER_BOOK_WALK_FRESH_LADDER_AGE_MS", "2000"))

    def allows_entry(self, strategy_type):
        is_scalp = strategy_type == "SCALP"
        return (self.trading_mode == "HYBRID" or
                (self.trading_mode == "SCALP_ONLY" and is_scalp) or
                (self.trading_mode == "SWING_ONLY" and not is_scalp))

    def __post_init__(self):
        for name, maximum in (("queue_capacity", 65536), ("batch_size", 1024)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(name + ' is outside its integer capacity range')
        if (isinstance(self.metrics_interval_seconds, bool) or
                not math.isfinite(self.metrics_interval_seconds) or
                not 1 <= self.metrics_interval_seconds <= 300):
            raise ValueError('EXECUTION_METRICS_INTERVAL_SECONDS must be between 1 and 300')
        if self.trading_mode not in {"SCALP_ONLY", "SWING_ONLY", "HYBRID"}:
            raise ValueError("TRADING_MODE must be SCALP_ONLY, SWING_ONLY or HYBRID")
        if not 100 <= self.quote_max_age_ms <= 15000:
            raise ValueError("EXECUTION_QUOTE_MAX_AGE_MS must be between 100 and 15000")
        if not 100 <= self.exit_quote_max_age_ms <= 15000:
            raise ValueError("EXECUTION_EXIT_QUOTE_MAX_AGE_MS must be between 100 and 15000")
        if not 0 < self.max_entry_spread_bps <= 100:
            raise ValueError("SCALP_MAX_SPREAD_BPS must be between 0 and 100")
        if (isinstance(self.book_walk_max_slippage_bps, bool) or
                not math.isfinite(self.book_walk_max_slippage_bps) or
                not 0 < self.book_walk_max_slippage_bps <= 1000):
            raise ValueError("PAPER_BOOK_WALK_MAX_SLIPPAGE_BPS must be between 0 and 1000")
        if not 1000 <= self.book_walk_max_ladder_age_ms <= 86_400_000:
            raise ValueError("PAPER_BOOK_WALK_MAX_LADDER_AGE_MS must be between 1000 and 86400000")
        if not 100 <= self.book_walk_fresh_ladder_age_ms <= self.book_walk_max_ladder_age_ms:
            raise ValueError("PAPER_BOOK_WALK_FRESH_LADDER_AGE_MS must be between 100 and the max ladder age")
        if not 1 <= self.max_scalp_symbols <= 50:
            raise ValueError("SCALP_MAX_SYMBOLS must be between 1 and 50")


EXECUTION = ExecutionConfig()
