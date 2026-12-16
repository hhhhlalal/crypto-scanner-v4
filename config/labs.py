"""Labs configuration definitions; instances are assembled in config.__init__."""
import os
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ExitPolicyLabConfig:
    """Research-only gate cho các biến thể thoát lệnh.

    Lab chỉ replay policy trên dữ liệu point-in-time và ghi báo cáo candidate.
    Nó không sửa ``TRADE_LIFECYCLE`` và không được quyền tự áp dụng policy.
    """

    enabled: bool = os.getenv("EXIT_POLICY_LAB_ENABLED", "true").lower() == "true"
    lab_version: str = os.getenv("EXIT_POLICY_LAB_VERSION", "exit-lab-v1").strip()
    research_fraction: float = float(
        os.getenv("EXIT_POLICY_LAB_RESEARCH_FRACTION", "0.70")
    )
    min_total_filled: int = max(
        20, int(os.getenv("EXIT_POLICY_LAB_MIN_TOTAL_FILLED", "100"))
    )
    min_research_filled: int = max(
        10, int(os.getenv("EXIT_POLICY_LAB_MIN_RESEARCH_FILLED", "60"))
    )
    min_holdout_filled: int = max(
        10, int(os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_FILLED", "30"))
    )
    min_holdout_improvement_r: float = float(
        os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_IMPROVEMENT_R", "0.05")
    )
    min_holdout_profit_factor: float = float(
        os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR", "1.0")
    )
    max_drawdown_worsening_r: float = max(
        0.0, float(os.getenv("EXIT_POLICY_LAB_MAX_DRAWDOWN_WORSENING_R", "0.50"))
    )

    def validate(self) -> None:
        if not self.lab_version:
            raise ValueError("EXIT_POLICY_LAB_VERSION không được để trống")
        if not 0.5 <= self.research_fraction <= 0.9:
            raise ValueError(
                "EXIT_POLICY_LAB_RESEARCH_FRACTION phải nằm trong [0.5, 0.9]"
            )
        if self.min_holdout_profit_factor < 0:
            raise ValueError("EXIT_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR phải >= 0")



@dataclass(frozen=True)
class EntryPolicyLabConfig:
    """Research-only gate cho các biến thể xác nhận entry.

    Candidate chỉ được chọn trên research và kiểm tra đúng một lần trên
    holdout có purge gap. Lab không sửa ``TRADE_LIFECYCLE``, không đổi setup
    live và không được quyền cấp vốn/đặt lệnh.
    """

    enabled: bool = os.getenv("ENTRY_POLICY_LAB_ENABLED", "true").lower() == "true"
    lab_version: str = os.getenv(
        "ENTRY_POLICY_LAB_VERSION", "entry-lab-v1"
    ).strip()
    research_fraction: float = float(
        os.getenv("ENTRY_POLICY_LAB_RESEARCH_FRACTION", "0.70")
    )
    min_total_terminal: int = max(
        100, int(os.getenv("ENTRY_POLICY_LAB_MIN_TOTAL_TERMINAL", "300"))
    )
    min_observation_days: float = max(
        7.0, float(os.getenv("ENTRY_POLICY_LAB_MIN_OBSERVATION_DAYS", "30"))
    )
    # Tầng preview chỉ tạo giả thuyết trên RESEARCH và tuyệt đối không mở
    # holdout. Nhờ vậy bot bắt đầu so sánh policy sớm mà không hạ cổng OOS
    # 300 outcome / 30 ngày dùng cho kết luận cuối.
    preview_enabled: bool = os.getenv(
        "ENTRY_POLICY_LAB_PREVIEW_ENABLED", "true"
    ).lower() == "true"
    preview_min_total_terminal: int = max(
        60, int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_TOTAL_TERMINAL", "120"))
    )
    preview_min_observation_days: float = max(
        1.0,
        float(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_OBSERVATION_DAYS", "2")),
    )
    preview_min_research_terminal: int = max(
        30,
        int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_TERMINAL", "50")),
    )
    preview_min_research_filled: int = max(
        5,
        int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_FILLED", "10")),
    )
    min_research_terminal: int = max(
        50, int(os.getenv("ENTRY_POLICY_LAB_MIN_RESEARCH_TERMINAL", "120"))
    )
    min_holdout_terminal: int = max(
        25, int(os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_TERMINAL", "60"))
    )
    min_research_filled: int = max(
        20, int(os.getenv("ENTRY_POLICY_LAB_MIN_RESEARCH_FILLED", "40"))
    )
    min_holdout_filled: int = max(
        10, int(os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_FILLED", "20"))
    )
    min_holdout_fill_rate_lift: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_FILL_RATE_LIFT", "0.02")
    )
    min_holdout_utility_improvement_r: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_UTILITY_IMPROVEMENT_R", "0.01")
    )
    max_holdout_filled_expectancy_degradation_r: float = max(
        0.0,
        float(
            os.getenv(
                "ENTRY_POLICY_LAB_MAX_FILLED_EXPECTANCY_DEGRADATION_R", "0.05"
            )
        ),
    )
    min_holdout_profit_factor: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR", "1.0")
    )
    max_drawdown_worsening_r: float = max(
        0.0,
        float(os.getenv("ENTRY_POLICY_LAB_MAX_DRAWDOWN_WORSENING_R", "0.50")),
    )

    def validate(self) -> None:
        if not self.lab_version:
            raise ValueError("ENTRY_POLICY_LAB_VERSION không được để trống")
        if not 0.5 <= self.research_fraction <= 0.9:
            raise ValueError(
                "ENTRY_POLICY_LAB_RESEARCH_FRACTION phải nằm trong [0.5, 0.9]"
            )
        if self.min_holdout_profit_factor < 0:
            raise ValueError("ENTRY_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR phải >= 0")
        if self.preview_min_total_terminal > self.min_total_terminal:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_TOTAL_TERMINAL không được lớn hơn cổng chính"
            )
        if self.preview_min_observation_days > self.min_observation_days:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_OBSERVATION_DAYS không được lớn hơn cổng chính"
            )
        if self.preview_min_research_terminal > self.min_research_terminal:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_TERMINAL không được lớn hơn cổng chính"
            )
        if self.preview_min_research_filled > self.min_research_filled:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_FILLED không được lớn hơn cổng chính"
            )



# =============================================================================
# 11. OUTCOME FACTORY — REPLAY LỊCH SỬ CÓ NGÂN SÁCH, RESEARCH-ONLY
# =============================================================================
@dataclass(frozen=True)
class OutcomeFactoryConfig:
    """Tạo outcome lịch sử bổ sung mà không tranh tài nguyên với scanner.

    Factory chỉ đọc OHLCV đã lưu trong SQLite, chạy theo batch/cursor và mọi
    sample sinh ra đều ``research_only``. Không có đường code đặt lệnh, đổi
    policy live, rerank setup hoặc tác động tài khoản paper.
    """

    enabled: bool = os.getenv("OUTCOME_FACTORY_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv(
        "OUTCOME_FACTORY_AUTO_DAILY", "true"
    ).lower() == "true"
    factory_version: str = os.getenv(
        "OUTCOME_FACTORY_VERSION", "outcome-factory-v1"
    ).strip()
    sample_source: str = os.getenv(
        "OUTCOME_FACTORY_SAMPLE_SOURCE", "historical_ohlcv_proxy"
    ).strip()
    max_symbols_per_run: int = max(
        1, int(os.getenv("OUTCOME_FACTORY_MAX_SYMBOLS_PER_RUN", "2"))
    )
    samples_per_symbol: int = max(
        8, int(os.getenv("OUTCOME_FACTORY_SAMPLES_PER_SYMBOL", "64"))
    )
    max_runtime_seconds: int = max(
        10, int(os.getenv("OUTCOME_FACTORY_MAX_RUNTIME_SECONDS", "45"))
    )
    resolve_batch_size: int = max(
        16, int(os.getenv("OUTCOME_FACTORY_RESOLVE_BATCH_SIZE", "256"))
    )
    replay_batch_size: int = max(
        16, int(os.getenv("OUTCOME_FACTORY_REPLAY_BATCH_SIZE", "256"))
    )

    def validate(self) -> None:
        if not self.factory_version:
            raise ValueError("OUTCOME_FACTORY_VERSION không được để trống")
        if not self.sample_source or self.sample_source == "live_scanner":
            raise ValueError(
                "OUTCOME_FACTORY_SAMPLE_SOURCE phải là nguồn research riêng"
            )



# =============================================================================
# 12. REGIME-AWARE EVALUATION — PHÂN TÍCH CAUSAL, KHÔNG ĐỔI POLICY
# =============================================================================
@dataclass(frozen=True)
class RegimeEvaluationConfig:
    """Phân nhóm outcome bằng feature đã chụp tại signal-time.

    Regime chỉ là lát cắt đánh giá. Nó không được dùng để lọc setup, rerank,
    đổi entry/exit hoặc cấp vốn. ``effective version`` trong module regime sẽ
    hash cả các ngưỡng bên dưới để một thay đổi cấu hình không thể âm thầm
    diễn giải lại tag cũ như thể chúng cùng một classifier.
    """

    enabled: bool = os.getenv("REGIME_EVALUATION_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv(
        "REGIME_EVALUATION_AUTO_DAILY", "true"
    ).lower() == "true"
    classifier_version: str = os.getenv(
        "REGIME_CLASSIFIER_VERSION", "regime-snapshot-v1"
    ).strip()
    trend_adx_min: float = float(os.getenv("REGIME_TREND_ADX_MIN", "25"))
    range_adx_max: float = float(os.getenv("REGIME_RANGE_ADX_MAX", "20"))
    bullish_trend_score_min: float = float(
        os.getenv("REGIME_BULLISH_TREND_SCORE_MIN", "55")
    )
    bearish_trend_score_max: float = float(
        os.getenv("REGIME_BEARISH_TREND_SCORE_MAX", "45")
    )
    range_trend_score_band: float = float(
        os.getenv("REGIME_RANGE_TREND_SCORE_BAND", "7.5")
    )
    high_vol_percentile_min: float = float(
        os.getenv("REGIME_HIGH_VOL_PERCENTILE_MIN", "75")
    )
    low_vol_percentile_max: float = float(
        os.getenv("REGIME_LOW_VOL_PERCENTILE_MAX", "25")
    )
    min_segment_terminal: int = max(
        10, int(os.getenv("REGIME_MIN_SEGMENT_TERMINAL", "30"))
    )
    min_segment_filled: int = max(
        3, int(os.getenv("REGIME_MIN_SEGMENT_FILLED", "10"))
    )
    max_outcomes_per_source: int = max(
        100, int(os.getenv("REGIME_MAX_OUTCOMES_PER_SOURCE", "5000"))
    )
    backfill_batch_size: int = max(
        0, int(os.getenv("REGIME_BACKFILL_BATCH_SIZE", "500"))
    )

    def validate(self) -> None:
        if not self.classifier_version:
            raise ValueError("REGIME_CLASSIFIER_VERSION không được để trống")
        if not 0 <= self.range_adx_max < self.trend_adx_min <= 100:
            raise ValueError(
                "Regime ADX cần thỏa 0 <= RANGE_ADX_MAX < TREND_ADX_MIN <= 100"
            )
        if not (
            0 <= self.bearish_trend_score_max < 50
            < self.bullish_trend_score_min <= 100
        ):
            raise ValueError("Ngưỡng trend score regime không hợp lệ")
        if not 0 <= self.range_trend_score_band <= 25:
            raise ValueError("REGIME_RANGE_TREND_SCORE_BAND phải nằm trong [0, 25]")
        if not (
            0 <= self.low_vol_percentile_max
            < self.high_vol_percentile_min <= 100
        ):
            raise ValueError("Ngưỡng percentile volatility regime không hợp lệ")
        if self.min_segment_filled > self.min_segment_terminal:
            raise ValueError(
                "REGIME_MIN_SEGMENT_FILLED không được lớn hơn terminal gate"
            )



# =============================================================================
# ALPHA.11 — BOUNDED EXECUTION RESEARCH
# =============================================================================
@dataclass(frozen=True)
class ExecutionLabConfig:
    enabled: bool = os.getenv("EXECUTION_LAB_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv("EXECUTION_LAB_AUTO_DAILY", "true").lower() == "true"
    max_plans: int = int(os.getenv("EXECUTION_LAB_MAX_PLANS", "300"))
    requested_notional_usdt: float = float(os.getenv("EXECUTION_LAB_NOTIONAL_USDT", "100"))
    max_snapshot_age_ms: int = int(os.getenv("EXECUTION_LAB_MAX_SNAPSHOT_AGE_MS", "300000"))
    # Thêm kịch bản thứ ba lấy trượt giá từ sổ lệnh lúc tín hiệu. Hai kịch
    # bản conservative/stress giữ nguyên.
    book_walk_scenario: bool = os.getenv("EXECUTION_LAB_BOOK_WALK_SCENARIO", "true").lower() == "true"
    # >0 thêm kịch bản "mark_liquidation": như conservative nhưng ký quỹ
    # isolated với đòn bẩy này, và mất trọn ký quỹ nếu nến giá mark (backfill
    # bằng `collect --mark-price`) chạm giá thanh lý trước khi thoát. 0 = tắt.
    liquidation_leverage: float = float(os.getenv("EXECUTION_LAB_LIQUIDATION_LEVERAGE", "0"))
    maintenance_margin_rate_pct: float = float(
        os.getenv("EXECUTION_LAB_MAINTENANCE_MARGIN_PCT", "1.0")
    )

    def validate(self) -> None:
        import math
        if not 1 <= self.max_plans <= 2000:
            raise ValueError("EXECUTION_LAB_MAX_PLANS phải nằm trong [1, 2000]")
        if not math.isfinite(self.requested_notional_usdt) or not 0 < self.requested_notional_usdt <= 1_000_000:
            raise ValueError("EXECUTION_LAB_NOTIONAL_USDT phải nằm trong (0, 1000000]")
        if not 0 < self.max_snapshot_age_ms <= 3_600_000:
            raise ValueError("EXECUTION_LAB_MAX_SNAPSHOT_AGE_MS phải nằm trong (0, 3600000]")
        if not math.isfinite(self.liquidation_leverage) or not 0 <= self.liquidation_leverage <= 125:
            raise ValueError("EXECUTION_LAB_LIQUIDATION_LEVERAGE phải nằm trong [0, 125]")
        if not math.isfinite(self.maintenance_margin_rate_pct) or not 0 <= self.maintenance_margin_rate_pct < 100:
            raise ValueError("EXECUTION_LAB_MAINTENANCE_MARGIN_PCT phải nằm trong [0, 100)")



# =============================================================================
# ALPHA.13 — CAUSAL FEEDBACK, BOUNDED SHADOW OBSERVATIONS
# =============================================================================
@dataclass(frozen=True)
class FeedbackConfig:
    enabled: bool = os.getenv("FEEDBACK_ENABLED", "true").lower() == "true"
    max_capture_per_cycle: int = int(os.getenv("FEEDBACK_MAX_CAPTURE", "50"))
    max_rejected_per_cycle: int = int(os.getenv("FEEDBACK_MAX_REJECTED", "3"))
    max_active_rejected: int = int(os.getenv("FEEDBACK_MAX_ACTIVE_REJECTED", "100"))
    resolve_batch_size: int = int(os.getenv("FEEDBACK_RESOLVE_BATCH", "100"))
    rejected_resolve_batch: int = int(os.getenv("FEEDBACK_REJECTED_RESOLVE_BATCH", "20"))
    max_runtime_seconds: float = float(os.getenv("FEEDBACK_MAX_RUNTIME_SECONDS", "1.5"))
    min_poll_seconds: int = int(os.getenv("FEEDBACK_MIN_POLL_SECONDS", "60"))
    gap_grace_hours: int = int(os.getenv("FEEDBACK_GAP_GRACE_HOURS", "24"))
    stats_batch_size: int = int(os.getenv("FEEDBACK_STATS_BATCH", "500"))
    report_max_predictions: int = int(os.getenv("FEEDBACK_REPORT_MAX_PREDICTIONS", "2000"))
    min_report_labels: int = int(os.getenv("FEEDBACK_MIN_REPORT_LABELS", "30"))

    def validate(self) -> None:
        for name in ("max_capture_per_cycle", "max_active_rejected", "resolve_batch_size",
                     "rejected_resolve_batch", "stats_batch_size", "report_max_predictions",
                     "min_report_labels"):
            if not 1 <= getattr(self, name) <= 5000:
                raise ValueError(f"Invalid feedback budget {name}")
        if (not 0 <= self.max_rejected_per_cycle <= min(20, self.max_capture_per_cycle)
                or self.resolve_batch_size < 2
                or not math.isfinite(self.max_runtime_seconds)
                or not 0 < self.max_runtime_seconds <= 30
                or not 1 <= self.min_poll_seconds <= 3600
                or not 1 <= self.gap_grace_hours <= 168):
            raise ValueError("Invalid feedback runtime/gap budget")



# =============================================================================
# ALPHA.17 — MATCHED LEARNING EFFICACY CHECK
# =============================================================================
@dataclass(frozen=True)
class LearningEfficacyConfig:
    enabled: bool = os.getenv("LEARNING_EFFICACY_ENABLED", "true").lower() == "true"
    max_training_rows: int = int(os.getenv("LEARNING_EFFICACY_MAX_TRAINING_ROWS", "50000"))
    max_holdout_rows: int = int(os.getenv("LEARNING_EFFICACY_MAX_HOLDOUT_ROWS", "5000"))
    # Fixed, versioned research gates; never tuned from the current holdout.
    min_signal_times: int = 20
    min_joint_brier_gain: float = 0.002
    dispersion_multiplier: float = 1.64
    max_head_brier_increase: float = 0.005
    max_utility_mae_increase_r: float = 0.02
    max_opportunity_utility_decline_r: float = 0.02

    def validate(self) -> None:
        if (not 300 <= self.max_training_rows <= 100000
                or not 60 <= self.max_holdout_rows <= 10000
                or not 20 <= self.min_signal_times <= self.max_holdout_rows
                or not 0.002 <= self.min_joint_brier_gain <= 0.1
                or not 1.64 <= self.dispersion_multiplier <= 3
                or not 0 <= self.max_head_brier_increase <= 0.005
                or not 0 <= self.max_utility_mae_increase_r <= 0.02
                or not 0 <= self.max_opportunity_utility_decline_r <= 0.02):
            raise ValueError("Invalid learning efficacy budget or evidence gates")



# =============================================================================
# ALPHA.16 — BOUNDED ACTIVE PAPER LEARNING
# =============================================================================
@dataclass(frozen=True)
class ActiveLearningConfig:
    enabled: bool = os.getenv("ACTIVE_LEARNING_ENABLED", "true").lower() == "true"
    max_candidates: int = int(os.getenv("ACTIVE_LEARNING_MAX_CANDIDATES", "200"))
    coverage_window: int = int(os.getenv("ACTIVE_LEARNING_COVERAGE_WINDOW", "500"))
    exploration_slots: int = int(os.getenv("ACTIVE_LEARNING_EXPLORATION_SLOTS", "1"))
    training_enabled: bool = os.getenv("ACTIVE_LEARNING_TRAINING_ENABLED", "true").lower() == "true"
    training_max_samples: int = int(os.getenv("ACTIVE_LEARNING_TRAINING_MAX_SAMPLES", "1000"))
    training_max_fraction: float = float(os.getenv("ACTIVE_LEARNING_TRAINING_MAX_FRACTION", "0.25"))
    sample_weight: float = float(os.getenv("ACTIVE_LEARNING_SAMPLE_WEIGHT", "0.25"))

    def validate(self) -> None:
        if (not 20 <= self.max_candidates <= 1000 or not 50 <= self.coverage_window <= 2000
                or not 1 <= self.exploration_slots <= 20
                or not 1 <= self.training_max_samples <= 5000
                or not 0 < self.training_max_fraction <= 0.25
                or not 0 < self.sample_weight <= 0.25):
            raise ValueError("Invalid active learning budget or proxy weight")



# =============================================================================
# ALPHA.15 — DRIFT AND CONTROLLED SHADOW REFRESH
# =============================================================================
@dataclass(frozen=True)
class DriftConfig:
    enabled: bool = os.getenv("DRIFT_ENABLED", "true").lower() == "true"
    auto_refresh: bool = os.getenv("DRIFT_AUTO_REFRESH", "true").lower() == "true"
    window_predictions: int = int(os.getenv("DRIFT_WINDOW_PREDICTIONS", "120"))
    min_samples: int = int(os.getenv("DRIFT_MIN_SAMPLES", "60"))
    min_filled: int = int(os.getenv("DRIFT_MIN_FILLED", "20"))
    min_signal_times: int = int(os.getenv("DRIFT_MIN_SIGNAL_TIMES", "20"))
    min_signal_days: int = int(os.getenv("DRIFT_MIN_SIGNAL_DAYS", "3"))
    max_age_hours: int = int(os.getenv("DRIFT_MAX_AGE_HOURS", "72"))
    feature_ks_threshold: float = float(os.getenv("DRIFT_FEATURE_KS_THRESHOLD", "0.25"))
    mae_increase_r: float = float(os.getenv("DRIFT_MAE_INCREASE_R", "0.25"))
    mae_relative_increase: float = float(os.getenv("DRIFT_MAE_RELATIVE_INCREASE", "0.25"))
    brier_increase: float = float(os.getenv("DRIFT_BRIER_INCREASE", "0.05"))
    confirmations: int = int(os.getenv("DRIFT_CONFIRMATIONS", "2"))
    min_new_labels: int = int(os.getenv("DRIFT_MIN_NEW_LABELS", "30"))
    refresh_cooldown_hours: int = int(os.getenv("DRIFT_REFRESH_COOLDOWN_HOURS", "24"))

    def validate(self) -> None:
        if (not 30 <= self.min_samples <= self.window_predictions <= 2000
                or not 10 <= self.min_filled <= self.min_samples
                or not 5 <= self.min_signal_times <= self.min_samples
                or not 2 <= self.min_signal_days <= 30
                or not 1 <= self.max_age_hours <= 168
                or not 2 <= self.confirmations <= 5
                or not 30 <= self.min_new_labels <= self.window_predictions
                or not 24 <= self.refresh_cooldown_hours <= 720):
            raise ValueError("Invalid drift sample, freshness or refresh budget")
        if (not 0.1 <= self.feature_ks_threshold <= 1
                or not 0.01 <= self.brier_increase <= 1
                or not all(math.isfinite(v) and 0 < v <= 10 for v in
                           (self.mae_increase_r, self.mae_relative_increase))):
            raise ValueError("Invalid drift diagnostic thresholds")



# =============================================================================
# 9b. MACRO CORRELATION (do tuong quan BTC/coin voi dau/vang/DXY - shadow-only)
# =============================================================================
# Truoc ban nay, market/macro_correlation.py hardcode COINS/nguong mau toi thieu/
# lookback ngay trong module - khac voi convention moi lab khac (deu co
# dataclass config + validate() de doi duoc qua .env). Gop y nay CHI dua cac
# nguong da co san (khong doi cong thuc/gia tri mac dinh) vao config; SOURCES
# (dinh nghia provider Stooq/Yahoo) CO CHU Y giu lai o market/macro_correlation.py
# vi la du lieu cau truc long nhau (URL, ma ticker...), khong phai nguong so -
# ep vao bien .env phang se roi hon la ro rang hon.
@dataclass(frozen=True)
class MacroCorrelationConfig:
    coins: Tuple[str, ...] = tuple(
        symbol.strip()
        for symbol in os.getenv(
            "MACRO_CORRELATION_COINS", "BTC/USDT,ETH/USDT,BNB/USDT,SOL/USDT,XRP/USDT"
        ).split(",")
        if symbol.strip()
    )
    assets: Tuple[str, ...] = tuple(a.strip() for a in os.getenv(
        "MACRO_CORRELATION_ASSETS", "XAUUSD,WTI,DXY").split(",") if a.strip())
    short_window_days: int = int(os.getenv("MACRO_CORRELATION_SHORT_WINDOW_DAYS", "30"))
    long_window_days: int = int(os.getenv("MACRO_CORRELATION_LONG_WINDOW_DAYS", "90"))
    # Gia tri mac dinh 20/60 tuong duong ty le bao phu ~66% cho ca 2 cua so -
    # giu dung 2 con so hardcode cu (20 cho window=30, 60 cho window=90),
    # KHONG doi cong thuc, chi dua ra config.
    short_window_min_pairs: int = int(os.getenv("MACRO_CORRELATION_SHORT_WINDOW_MIN_PAIRS", "20"))
    long_window_min_pairs: int = int(os.getenv("MACRO_CORRELATION_LONG_WINDOW_MIN_PAIRS", "60"))
    lookback_days: int = int(os.getenv("MACRO_CORRELATION_LOOKBACK_DAYS", "740"))
    stale_after_days: int = int(os.getenv("MACRO_CORRELATION_STALE_AFTER_DAYS", "7"))
    min_periods_for_stability: int = int(
        os.getenv("MACRO_CORRELATION_MIN_PERIODS_FOR_STABILITY", "3")
    )
    provider_timeout_seconds: int = int(os.getenv("MACRO_CORRELATION_PROVIDER_TIMEOUT_SECONDS", "15"))

    def validate(self) -> None:
        integer_fields = (self.short_window_days, self.long_window_days, self.short_window_min_pairs,
                          self.long_window_min_pairs, self.lookback_days, self.stale_after_days,
                          self.min_periods_for_stability, self.provider_timeout_seconds)
        if any(type(v) is not int for v in integer_fields):
            raise ValueError("Macro windows and limits must be integers")
        if (not self.assets or len(set(self.assets)) != len(self.assets)
                or any(a not in ('XAUUSD', 'WTI', 'DXY') for a in self.assets)):
            raise ValueError("MACRO_CORRELATION_ASSETS must be a unique subset of XAUUSD,WTI,DXY")
        if (self.short_window_min_pairs > self.short_window_days
                or self.long_window_min_pairs > self.long_window_days):
            raise ValueError("Macro minimum pairs cannot exceed calendar window days")
        if not self.coins:
            raise ValueError("MACRO_CORRELATION_COINS không được rỗng")
        if len(self.coins) > 5:
            raise ValueError(
                "MACRO_CORRELATION_COINS tối đa 5 coin (giới hạn hiện có của MacroCorrelation.run())"
            )
        if len(set(self.coins)) != len(self.coins):
            raise ValueError("MACRO_CORRELATION_COINS có coin trùng lặp")
        if self.short_window_days <= 0 or self.long_window_days <= 0:
            raise ValueError("MACRO_CORRELATION_*_WINDOW_DAYS phải > 0")
        if self.short_window_days >= self.long_window_days:
            raise ValueError(
                "MACRO_CORRELATION_SHORT_WINDOW_DAYS phải nhỏ hơn LONG_WINDOW_DAYS"
            )
        if self.short_window_min_pairs < 2 or self.long_window_min_pairs < 2:
            raise ValueError("MACRO_CORRELATION_*_MIN_PAIRS phải >= 2 để tính được correlation")
        if self.lookback_days < self.long_window_days:
            raise ValueError("MACRO_CORRELATION_LOOKBACK_DAYS phải >= LONG_WINDOW_DAYS")
        if self.stale_after_days <= 0:
            raise ValueError("MACRO_CORRELATION_STALE_AFTER_DAYS phải > 0")
        if self.min_periods_for_stability < 1:
            raise ValueError("MACRO_CORRELATION_MIN_PERIODS_FOR_STABILITY phải >= 1")
        if self.provider_timeout_seconds <= 0:
            raise ValueError("MACRO_CORRELATION_PROVIDER_TIMEOUT_SECONDS phải > 0")



# =============================================================================
# 9c. SESSION BREAKOUT LAB (gia thuyet ORB 15 phut + Fibonacci retracement)
# =============================================================================
# Cung ly do/pattern voi MacroCorrelationConfig o tren. CO CHU Y KHONG dua
# vao day (day la DINH NGHIA cua phuong phap dang kiem chung, doi so la doi
# hang muc thu nghiem chu khong phai "tune" no):
#   - Fibonacci midpoint .5; band bounds are configurable and frozen at selection.
#   - Random seed co dinh cua bootstrap trong paired_evidence() - CO CHU Y
#     khong cho doi qua .env, de khong ai "quay lai" toi khi ra ket qua
#     "significant" (p-hacking qua seed)
#   - Muc alpha .025 (da gan voi cach giai thich Bonferroni in thang trong
#     report - doi so se lam sai chu thich do)
#   - Danh sach khung thoi gian ORB thu (15m/5m/1m) va tap gia tri
#     bar_interval_ms cho phep trong orb_filter() - gan chat hai cho voi
#     nhau trong code, tach ra config de rong hon rui ro hon la ro rang hon
#   - Cong thuc lay mau "<=8 snapshot/ngay" nhung trong SQL (_load_plans) -
#     thay doi con so nay dai hoi sinh lai cong thuc ceiling-division trong
#     chuoi SQL, rui ro cao hon loi ich cho 1 lan don gian hoa
#
# Moi nguong MAU TOI THIEU deu dung max(NGUONG_HIEN_TAI, os.getenv(...)):
# floor = CHINH gia tri hardcode cu (khong phai so moi tu suy doan), de
# operator CHI co the siet chat hon qua .env, khong bao gio vo tinh lam yeu
# bang chung thong ke can thiet so voi thiet ke ban dau.
@dataclass(frozen=True)
class SessionBreakoutLabConfig:
    fib_low: float = float(os.getenv("SESSION_BREAKOUT_LAB_FIB_LOW", "0.382"))
    fib_high: float = float(os.getenv("SESSION_BREAKOUT_LAB_FIB_HIGH", "0.618"))
    bootstrap_draws: int = max(500, int(os.getenv("SESSION_BREAKOUT_LAB_BOOTSTRAP_DRAWS", "2000")))
    min_block_days: int = max(7, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_BLOCK_DAYS", "7")))
    min_time_blocks: int = max(8, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_TIME_BLOCKS", "8")))
    min_paired_setups: int = max(60, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_PAIRED_SETUPS", "60")))
    min_research_terminal: int = max(120, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_RESEARCH_TERMINAL", "120")))
    min_research_filled: int = max(40, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_RESEARCH_FILLED", "40")))
    min_holdout_terminal: int = max(60, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_TERMINAL", "60")))
    min_holdout_filled: int = max(20, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_FILLED", "20")))
    min_paired_coverage: float = max(0.95, float(os.getenv("SESSION_BREAKOUT_LAB_MIN_PAIRED_COVERAGE", "0.95")))
    min_known_regimes: int = max(2, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_KNOWN_REGIMES", "2")))
    min_mature_plans_for_research: int = max(
        180, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_MATURE_PLANS", "180"))
    )
    max_mature_plans: int = int(os.getenv("SESSION_BREAKOUT_LAB_MAX_MATURE_PLANS", "2000"))
    history_lookback_days: int = int(os.getenv("SESSION_BREAKOUT_LAB_HISTORY_LOOKBACK_DAYS", "366"))
    historical_snapshot_query_limit: int = int(
        os.getenv("SESSION_BREAKOUT_LAB_HISTORICAL_SNAPSHOT_QUERY_LIMIT", "10000")
    )

    def validate(self) -> None:
        integer_fields = (self.bootstrap_draws, self.min_block_days, self.min_time_blocks,
                          self.min_paired_setups, self.min_research_terminal, self.min_research_filled,
                          self.min_holdout_terminal, self.min_holdout_filled, self.min_known_regimes,
                          self.min_mature_plans_for_research, self.max_mature_plans,
                          self.history_lookback_days, self.historical_snapshot_query_limit)
        if any(type(v) is not int for v in integer_fields):
            raise ValueError("Session lab sample and bootstrap limits must be integers")
        if not 0 < self.fib_low < .5 < self.fib_high < 1:
            raise ValueError("Fibonacci band must satisfy 0 < low < .5 < high < 1")
        if (self.min_research_filled > self.min_research_terminal
                or self.min_holdout_filled > self.min_holdout_terminal
                or self.min_mature_plans_for_research < self.min_research_terminal + self.min_holdout_terminal):
            raise ValueError("Session lab filled/split gates cannot exceed available sample gates")
        # Actual block is max(min_block_days, ceil(label horizon / DAY) + 1).
        # Mixed timeframe plans therefore always get blocks longer than their horizon.
        if self.bootstrap_draws < 500:
            raise ValueError("SESSION_BREAKOUT_LAB_BOOTSTRAP_DRAWS phải >= 500")
        if self.min_block_days < 7:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_BLOCK_DAYS phải >= 7")
        if self.min_time_blocks < 8:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_TIME_BLOCKS phải >= 8")
        if self.min_paired_setups < 60:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_PAIRED_SETUPS phải >= 60")
        if self.min_research_terminal < 120:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_RESEARCH_TERMINAL phải >= 120")
        if self.min_research_filled < 40:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_RESEARCH_FILLED phải >= 40")
        if self.min_holdout_terminal < 60:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_TERMINAL phải >= 60")
        if self.min_holdout_filled < 20:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_FILLED phải >= 20")
        if not (0.95 <= self.min_paired_coverage <= 1.0):
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_PAIRED_COVERAGE phải trong [0.95, 1.0]")
        if self.min_known_regimes < 2:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_KNOWN_REGIMES phải >= 2")
        if self.min_mature_plans_for_research < 180:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_MATURE_PLANS phải >= 180")
        if self.max_mature_plans < self.min_mature_plans_for_research:
            raise ValueError(
                "SESSION_BREAKOUT_LAB_MAX_MATURE_PLANS phải >= MIN_MATURE_PLANS"
            )
        if self.history_lookback_days < 30:
            raise ValueError("SESSION_BREAKOUT_LAB_HISTORY_LOOKBACK_DAYS phải >= 30")
        if self.historical_snapshot_query_limit < self.max_mature_plans:
            raise ValueError(
                "SESSION_BREAKOUT_LAB_HISTORICAL_SNAPSHOT_QUERY_LIMIT phải >= MAX_MATURE_PLANS "
                "(nếu không, mẫu bị cắt trước khi kịp lấy đủ MAX_MATURE_PLANS)"
            )

