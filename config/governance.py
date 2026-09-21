"""Governance configuration definitions; instances are assembled in config.__init__."""
import os
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# =============================================================================
# 13. ECONOMIC LEARNING — HỌC KHẢ NĂNG FILL VÀ NET-R, SHADOW-ONLY
# =============================================================================
@dataclass(frozen=True)
class EconomicLearningConfig:
    """Model hai tầng đánh giá chất lượng setup sau khi hướng đã được chọn.

    Alpha.6 chỉ cho phép ``disabled`` hoặc ``shadow``. Model được phép học,
    promote vào đường dẫn shadow và ghi dự đoán để forward-test, nhưng không
    được quyền loại/rerank setup hay tác động tới tài khoản paper.
    """

    enabled: bool = os.getenv("ECONOMIC_LEARNING_ENABLED", "true").lower() == "true"
    mode: str = os.getenv("ECONOMIC_LEARNING_MODE", "shadow").strip().lower()
    target_version: str = os.getenv(
        "ECONOMIC_TARGET_VERSION", "two-stage-fill-net-r-v1"
    ).strip()
    auto_train: bool = os.getenv("ECONOMIC_AUTO_TRAIN", "true").lower() == "true"
    auto_promote_shadow: bool = (
        os.getenv("ECONOMIC_AUTO_PROMOTE_SHADOW", "true").lower() == "true"
    )
    min_terminal_samples: int = max(
        100, int(os.getenv("ECONOMIC_MIN_TERMINAL_SAMPLES", "300"))
    )
    min_filled_samples: int = max(
        80, int(os.getenv("ECONOMIC_MIN_FILLED_SAMPLES", "200"))
    )
    min_training_days: int = max(
        1, int(os.getenv("ECONOMIC_MIN_TRAINING_DAYS", "30"))
    )
    min_new_outcomes: int = max(
        1, int(os.getenv("ECONOMIC_MIN_NEW_OUTCOMES", "100"))
    )
    retrain_interval_hours: int = max(
        1, int(os.getenv("ECONOMIC_RETRAIN_HOURS", "24"))
    )

    min_fill_probability: float = float(
        os.getenv("ECONOMIC_MIN_FILL_PROBABILITY", "0.35")
    )
    min_profit_probability: float = float(
        os.getenv("ECONOMIC_MIN_PROFIT_PROBABILITY", "0.55")
    )
    min_expected_net_r: float = float(
        os.getenv("ECONOMIC_MIN_EXPECTED_NET_R", "0.05")
    )
    min_fill_auc: float = float(os.getenv("ECONOMIC_MIN_FILL_AUC", "0.52"))
    min_profit_auc: float = float(os.getenv("ECONOMIC_MIN_PROFIT_AUC", "0.52"))
    max_fill_brier: float = float(os.getenv("ECONOMIC_MAX_FILL_BRIER", "0.26"))
    max_profit_brier: float = float(os.getenv("ECONOMIC_MAX_PROFIT_BRIER", "0.26"))
    min_oos_selected: int = max(
        10, int(os.getenv("ECONOMIC_MIN_OOS_SELECTED", "20"))
    )
    min_paper_holdout_samples: int = int(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_SAMPLES", "60"))
    min_paper_holdout_filled: int = int(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_FILLED", "20"))
    min_paper_holdout_days: float = float(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_DAYS", "7"))
    payoff_enabled: bool = os.getenv("ECONOMIC_PAYOFF_ENABLED", "true").lower() == "true"
    payoff_min_per_head: int = int(os.getenv("ECONOMIC_PAYOFF_MIN_PER_HEAD", "40"))
    payoff_ridge_alpha: float = float(os.getenv("ECONOMIC_PAYOFF_RIDGE_ALPHA", "20"))
    payoff_prior_strength: float = float(os.getenv("ECONOMIC_PAYOFF_PRIOR_STRENGTH", "40"))
    payoff_min_interval_samples: int = int(os.getenv("ECONOMIC_PAYOFF_MIN_INTERVAL_SAMPLES", "30"))
    payoff_interval_level: float = float(os.getenv("ECONOMIC_PAYOFF_INTERVAL_LEVEL", "0.80"))
    payoff_coverage_tolerance: float = float(os.getenv("ECONOMIC_PAYOFF_COVERAGE_TOLERANCE", "0.15"))
    min_oos_profit_factor: float = float(
        os.getenv("ECONOMIC_MIN_OOS_PROFIT_FACTOR", "1.05")
    )
    min_oos_average_utility_r: float = float(
        os.getenv("ECONOMIC_MIN_OOS_AVERAGE_UTILITY_R", "0.02")
    )
    min_oos_coverage: float = float(
        os.getenv("ECONOMIC_MIN_OOS_COVERAGE", "0.05")
    )
    max_oos_coverage: float = float(
        os.getenv("ECONOMIC_MAX_OOS_COVERAGE", "0.60")
    )

    active_fill_model_path: str = os.getenv(
        "ECONOMIC_ACTIVE_FILL_MODEL_PATH", "models/economic_fill_shadow.txt"
    )
    active_profit_model_path: str = os.getenv(
        "ECONOMIC_ACTIVE_PROFIT_MODEL_PATH", "models/economic_profit_shadow.txt"
    )

    def validate(self) -> None:
        if self.mode not in {"disabled", "shadow"}:
            raise ValueError(
                "ECONOMIC_LEARNING_MODE alpha.6 chỉ hỗ trợ disabled hoặc shadow"
            )
        if not self.target_version:
            raise ValueError("ECONOMIC_TARGET_VERSION không được để trống")
        probabilities = (
            self.min_fill_probability,
            self.min_profit_probability,
            self.min_oos_coverage,
            self.max_oos_coverage,
        )
        if any(value < 0.0 or value > 1.0 for value in probabilities):
            raise ValueError("Các ngưỡng xác suất/coverage economic phải nằm trong [0, 1]")
        if self.min_oos_coverage > self.max_oos_coverage:
            raise ValueError("ECONOMIC_MIN_OOS_COVERAGE không được lớn hơn MAX")
        if (not 10 <= self.min_paper_holdout_filled <= self.min_paper_holdout_samples
                or self.min_paper_holdout_samples < 30
                or not math.isfinite(self.min_paper_holdout_days) or self.min_paper_holdout_days < 1):
            raise ValueError("Invalid paper holdout evidence thresholds")
        if (self.payoff_min_per_head < 20 or self.payoff_min_interval_samples < 20
                or not 0.5 <= self.payoff_interval_level <= 0.95
                or not 0 <= self.payoff_coverage_tolerance <= 0.2
                or not all(math.isfinite(v) and v > 0 for v in
                           (self.payoff_ridge_alpha, self.payoff_prior_strength))):
            raise ValueError("Invalid conditional payoff thresholds")



# =============================================================================
# ALPHA.12 — PROSPECTIVE SHADOW POLICY GOVERNANCE
# =============================================================================
@dataclass(frozen=True)
class PolicyGovernanceConfig:
    enabled: bool = os.getenv("POLICY_GOVERNANCE_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv("POLICY_GOVERNANCE_AUTO_DAILY", "true").lower() == "true"
    max_plans_per_run: int = int(os.getenv("POLICY_GOVERNANCE_MAX_PLANS", "200"))
    # Gates are frozen in the registry at initialization. No force bypass.
    min_shadow_pairs: int = 60
    min_canary_pairs: int = 30
    min_filled: int = 20
    min_signal_times: int = 20
    min_days: float = 7.0
    min_coverage: float = 0.95
    min_utility_lift_r: float = 0.02
    max_drawdown_r: float = 5.0
    max_regime_degradation_r: float = 0.10
    min_regime_pairs: int = 10
    min_regime_coverage: float = 0.80
    canary_percent: int = 10
    rollback_min_pairs: int = 20
    rollback_window: int = 60
    rollback_degradation_r: float = 0.15
    max_stale_days: float = 3.0

    def validate(self) -> None:
        import math
        from dataclasses import asdict
        if not 1 <= self.max_plans_per_run <= 1000:
            raise ValueError("POLICY_GOVERNANCE_MAX_PLANS phải nằm trong [1, 1000]")
        for key, value in asdict(self).items():
            if not math.isfinite(float(value)) or value < 0:
                raise ValueError(f"Invalid governance gate {key}")
        if (not 1 <= self.canary_percent <= 50 or not 0 < self.min_coverage <= 1
                or not 0 < self.min_regime_coverage <= 1
                or min(self.min_shadow_pairs, self.min_canary_pairs, self.min_filled,
                       self.min_signal_times, self.min_days, self.max_stale_days,
                       self.rollback_min_pairs, self.min_regime_pairs, self.max_drawdown_r) <= 0
                or self.rollback_window < self.rollback_min_pairs):
            raise ValueError("Invalid governance gates")



@dataclass(frozen=True)
class ForwardTrialConfig:
    enabled: bool = os.getenv("FORWARD_TRIAL_ENABLED", "true").lower() == "true"
    enrollment_days: int = 14
    max_samples: int = 5000
    max_capture_per_cycle: int = 50

    def validate(self) -> None:
        if (not 8 <= self.enrollment_days <= 30 or not 60 <= self.max_samples <= 5000
                or not 1 <= self.max_capture_per_cycle <= 50):
            raise ValueError("Invalid forward trial window or work budget")

