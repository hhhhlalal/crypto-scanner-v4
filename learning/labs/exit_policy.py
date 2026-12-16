"""Chronological holdout lab cho TP/SL; chỉ tạo khuyến nghị research.

Candidate được chọn trên đoạn research cũ hơn. Chỉ candidate đã chọn mới
được đọc kết quả holdout mới hơn, với purge gap bằng toàn bộ label horizon.
Không có code trong module này sửa policy live hoặc gửi lệnh tới sàn.
"""

from __future__ import annotations

from learning.labs.lifecycle import annotate_report

import json
import math
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from config import EXIT_POLICY_LAB, LEARNING, TRADE_LIFECYCLE
from learning.backtest import R_DRAWDOWN_VERSION, CostModel, event_drawdown_r
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.evaluation.outcome_analyzer import enrich_plan_outcomes
from learning.store import LearningStore


@dataclass(frozen=True)
class ExitPolicyCandidate:
    name: str
    policy_version: str
    require_retest_confirmation: bool
    entry_expiry_bars: int
    confirmation_max_bars: int
    partial_tp_r: float
    partial_tp_fraction: float
    break_even_trigger_r: float
    time_stop_bars: int
    time_stop_min_mfe_r: float
    take_profit_r_cap: float = 0.0


def min_rr_compliant(candidate: ExitPolicyCandidate) -> bool:
    """rr-guard-v1: candidate giữ nguyên TP đã qua cổng R:R ròng tối thiểu.

    Chốt một phần trước TP, hoặc giới hạn TP thấp hơn mục tiêu của plan, làm
    lệnh chạm mức lời nhận ít hơn R:R mà plan đã đạt lúc vào.
    """
    partial = float(candidate.partial_tp_r) > 0 and float(candidate.partial_tp_fraction) > 0
    return not partial and float(candidate.take_profit_r_cap) <= 0


def _finite(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value) if math.isfinite(float(value)) else None
    return value


def _metrics(frame: pd.DataFrame, cost: CostModel) -> Dict[str, Any]:
    if frame.empty:
        return {
            "plans": 0,
            "filled": 0,
            "average_net_r": None,
            "profit_factor_r": None,
            "max_drawdown_r": None,
        }
    enriched = enrich_plan_outcomes(frame, cost)
    filled = enriched.loc[enriched["filled"]].copy()
    statuses = {
        str(key): int(value)
        for key, value in enriched["plan_status"].value_counts().items()
    }
    if filled.empty:
        return {
            "plans": int(len(enriched)),
            "filled": 0,
            "fill_rate": 0.0,
            "average_net_r": None,
            "profit_factor_r": None,
            "max_drawdown_r": None,
            "status": statuses,
        }

    net = pd.to_numeric(filled["net_r"], errors="coerce").dropna()
    positive = float(net.loc[net > 0].sum())
    negative = float(-net.loc[net < 0].sum())
    if negative > 0:
        profit_factor: Any = positive / negative
    elif positive > 0:
        profit_factor = "inf"
    else:
        profit_factor = 0.0

    # Lệnh chồng thời gian cùng chịu lỗ: cộng R theo thứ tự thoát.
    max_drawdown_r = event_drawdown_r(filled, "net_r")
    return {
        "plans": int(len(enriched)),
        "filled": int(len(filled)),
        "fill_rate": float(len(filled) / len(enriched)),
        "tp1_rate_after_fill": float((filled["plan_status"] == "TP1").mean()),
        "stop_rate_after_fill": float(
            filled["plan_status"].isin(
                {"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"}
            ).mean()
        ),
        "partial_rate_after_fill": float(filled["partial_taken"].mean()),
        "positive_net_rate": float((filled["net_r"] > 0).mean()),
        "average_net_r": float(net.mean()) if len(net) else None,
        "median_net_r": float(net.median()) if len(net) else None,
        "profit_factor_r": profit_factor,
        "max_drawdown_r": max_drawdown_r,
        "max_drawdown_r_version": R_DRAWDOWN_VERSION,
        "average_holding_bars": _finite(filled["holding_bars"].mean()),
        "status": statuses,
    }


def _pf_pass(value: Any, minimum: float) -> bool:
    if value == "inf":
        return True
    number = _finite(value)
    return number is not None and number >= minimum


class ExitPolicyLab:
    """So sánh một tập candidate cố định mà không tự áp dụng kết quả."""

    def __init__(
        self,
        store: LearningStore,
        learning_config: Any = LEARNING,
        lifecycle: Any = TRADE_LIFECYCLE,
        config: Any = EXIT_POLICY_LAB,
    ):
        self.store = store
        self.learning_config = learning_config
        self.lifecycle = lifecycle
        self.config = config
        self.cost = CostModel(
            float(getattr(learning_config, "fee_bps_per_side", 4.0)),
            float(getattr(learning_config, "slippage_bps_per_side", 2.0)),
            float(getattr(learning_config, "funding_bps_per_8h", 1.0)),
        )

    @property
    def metadata_key(self) -> str:
        strategy = str(
            getattr(self.learning_config, "strategy_version", "unknown-strategy")
        )
        return f"exit_policy_lab_latest:{strategy}"

    def _persist(self, report: Dict[str, Any]) -> Dict[str, Any]:
        safe = _json_safe(annotate_report(self.store, "exit_policy", self.learning_config.strategy_version, report))
        self.store.set_metadata(
            self.metadata_key,
            json.dumps(safe, ensure_ascii=False, sort_keys=True, allow_nan=False),
        )
        return safe

    def _candidate(
        self, name: str, *, take_profit_r_cap: float = 0.0, **updates: Any
    ) -> ExitPolicyCandidate:
        lab_version = str(getattr(self.config, "lab_version", "exit-lab-v1"))
        base_version = str(getattr(self.lifecycle, "policy_version", "policy"))
        values = {
            "name": name,
            "policy_version": f"{base_version}__{lab_version}__{name}",
            "require_retest_confirmation": bool(
                getattr(self.lifecycle, "require_retest_confirmation", True)
            ),
            "entry_expiry_bars": int(
                getattr(self.lifecycle, "entry_expiry_bars", 8)
            ),
            "confirmation_max_bars": int(
                getattr(self.lifecycle, "confirmation_max_bars", 2)
            ),
            "partial_tp_r": float(getattr(self.lifecycle, "partial_tp_r", 0.8)),
            "partial_tp_fraction": float(
                getattr(self.lifecycle, "partial_tp_fraction", 0.5)
            ),
            "break_even_trigger_r": float(
                getattr(self.lifecycle, "break_even_trigger_r", 1.0)
            ),
            "time_stop_bars": int(getattr(self.lifecycle, "time_stop_bars", 12)),
            "time_stop_min_mfe_r": float(
                getattr(self.lifecycle, "time_stop_min_mfe_r", 0.3)
            ),
            "take_profit_r_cap": float(take_profit_r_cap),
        }
        values.update(updates)
        return ExitPolicyCandidate(**values)

    def candidates(self) -> List[ExitPolicyCandidate]:
        """Danh sách nhỏ, cố định trước khi nhìn holdout để hạn chế overfit.

        Ba candidate đầu chốt toàn bộ tại TP và chỉ khác cách bảo vệ vốn, nên
        đạt R:R tối thiểu. Ba candidate sau chốt một phần dưới TP; chúng vẫn
        được đo để so sánh nhưng không được chọn khi MIN_NET_RR > 0.
        """
        late_be = max(1.2, float(getattr(self.lifecycle, "min_net_risk_reward", 0.0) or 0.0))
        full_target = dict(partial_tp_r=0.0, partial_tp_fraction=1.0, take_profit_r_cap=0.0)
        return [
            self._candidate(
                "rr_full_target_no_be",
                break_even_trigger_r=0.0,
                time_stop_bars=12,
                time_stop_min_mfe_r=0.30,
                **full_target,
            ),
            self._candidate(
                "rr_full_target_late_be",
                break_even_trigger_r=late_be,
                time_stop_bars=12,
                time_stop_min_mfe_r=0.30,
                **full_target,
            ),
            self._candidate(
                "rr_full_target_patient",
                break_even_trigger_r=1.0,
                time_stop_bars=24,
                time_stop_min_mfe_r=0.30,
                **full_target,
            ),
            self._candidate(
                "balanced_protect",
                take_profit_r_cap=1.50,
                partial_tp_r=0.65,
                partial_tp_fraction=0.50,
                break_even_trigger_r=0.90,
                time_stop_bars=10,
                time_stop_min_mfe_r=0.30,
            ),
            self._candidate(
                "early_protect",
                take_profit_r_cap=1.20,
                partial_tp_r=0.50,
                partial_tp_fraction=0.50,
                break_even_trigger_r=0.75,
                time_stop_bars=8,
                time_stop_min_mfe_r=0.35,
            ),
            self._candidate(
                "patient_runner",
                take_profit_r_cap=2.00,
                partial_tp_r=1.00,
                partial_tp_fraction=0.33,
                break_even_trigger_r=1.25,
                time_stop_bars=16,
                time_stop_min_mfe_r=0.40,
            ),
        ]

    def _split(self, frame: pd.DataFrame) -> Optional[Dict[str, int]]:
        times = sorted(
            int(value)
            for value in pd.to_numeric(
                frame.get("event_time_ms"), errors="coerce"
            ).dropna().unique()
        )
        if len(times) < 3:
            return None
        fraction = float(getattr(self.config, "research_fraction", 0.70))
        cut_index = min(len(times) - 1, max(1, int(len(times) * fraction)))
        holdout_start = int(times[cut_index])
        horizon_bars = int(
            getattr(self.learning_config, "label_horizon_bars", 48)
        )
        timeframes = (
            frame["timeframe"].dropna().astype(str).unique().tolist()
            if "timeframe" in frame.columns
            else [str(getattr(self.learning_config, "label_timeframe", "15m"))]
        )
        if not timeframes:
            timeframes = [
                str(getattr(self.learning_config, "label_timeframe", "15m"))
            ]
        purge_ms = max(
            timeframe_to_milliseconds(timeframe) for timeframe in timeframes
        ) * horizon_bars
        return {
            "research_end_ms": holdout_start - purge_ms,
            "holdout_start_ms": holdout_start,
            "purge_ms": purge_ms,
        }

    @staticmethod
    def _slice(
        frame: pd.DataFrame, split: Dict[str, int], segment: str
    ) -> pd.DataFrame:
        if frame.empty or "event_time_ms" not in frame.columns:
            return frame.copy()
        event_time = pd.to_numeric(frame["event_time_ms"], errors="coerce")
        if segment == "research":
            return frame.loc[event_time <= split["research_end_ms"]]
        return frame.loc[event_time >= split["holdout_start_ms"]]

    def run(self) -> Dict[str, Any]:
        generated_at_ms = int(time.time() * 1000)
        base_version = str(getattr(self.lifecycle, "policy_version", "unknown"))
        strategy_version = str(
            getattr(self.learning_config, "strategy_version", "unknown")
        )
        common = {
            "lab_version": str(getattr(self.config, "lab_version", "exit-lab-v1")),
            "generated_at_ms": generated_at_ms,
            "strategy_version": strategy_version,
            "active_policy_version": base_version,
            "advisory_only": True,
            "auto_applied": False,
        }
        if not bool(getattr(self.config, "enabled", True)):
            return self._persist(
                {**common, "status": "disabled", "decision_reason": "lab_disabled"}
            )

        baseline = self.store.load_plan_outcomes(plan_policy_version=base_version)
        if not baseline.empty and "strategy_version" in baseline.columns:
            baseline = baseline.loc[
                baseline["strategy_version"].astype(str) == strategy_version
            ].copy()
        baseline_all = _metrics(baseline, self.cost)
        minimum_total = int(getattr(self.config, "min_total_filled", 100))
        if int(baseline_all.get("filled") or 0) < minimum_total:
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "not_enough_filled_outcomes",
                    "minimum_total_filled": minimum_total,
                    "baseline": baseline_all,
                    "recommendation": (
                        "Tiếp tục paper tracking; chưa replay candidate để tránh kết luận từ mẫu nhỏ."
                    ),
                }
            )

        split = self._split(baseline)
        if split is None:
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "not_enough_distinct_timestamps",
                    "baseline": baseline_all,
                }
            )

        baseline_research = _metrics(
            self._slice(baseline, split, "research"), self.cost
        )
        baseline_holdout = _metrics(
            self._slice(baseline, split, "holdout"), self.cost
        )
        horizon_bars = int(
            getattr(self.learning_config, "label_horizon_bars", 48)
        )
        candidate_reports: List[Dict[str, Any]] = []
        candidate_frames: Dict[str, pd.DataFrame] = {}
        for policy in self.candidates():
            replay = self.store.replay_plan_policy(horizon_bars, policy=policy)
            frame = self.store.load_plan_outcomes(
                plan_policy_version=policy.policy_version
            )
            if not frame.empty and "strategy_version" in frame.columns:
                frame = frame.loc[
                    frame["strategy_version"].astype(str) == strategy_version
                ].copy()
            candidate_frames[policy.policy_version] = frame
            candidate_reports.append(
                {
                    "name": policy.name,
                    "policy_version": policy.policy_version,
                    "min_rr_compliant": min_rr_compliant(policy),
                    "parameters": asdict(policy),
                    "replay": replay,
                    "research": _metrics(
                        self._slice(frame, split, "research"), self.cost
                    ),
                }
            )

        min_research = int(getattr(self.config, "min_research_filled", 60))
        min_net_rr = float(getattr(self.lifecycle, "min_net_risk_reward", 0.0) or 0.0)
        eligible = [
            item
            for item in candidate_reports
            if int(item["research"].get("filled") or 0) >= min_research
            and _finite(item["research"].get("average_net_r")) is not None
            and (item["min_rr_compliant"] or min_net_rr <= 0)
        ]
        if not eligible:
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "not_enough_research_fills",
                    "split": split,
                    "baseline": {
                        "all": baseline_all,
                        "research": baseline_research,
                        "holdout": baseline_holdout,
                    },
                    "candidates": candidate_reports,
                }
            )

        selected = max(
            eligible,
            key=lambda item: (
                float(item["research"]["average_net_r"]),
                float(item["research"].get("positive_net_rate") or 0.0),
                float(
                    item["research"]["max_drawdown_r"]
                    if item["research"].get("max_drawdown_r") is not None
                    else -1e9
                ),
            ),
        )
        # Holdout chỉ được mở cho đúng candidate đã chọn trên research.
        selected["holdout"] = _metrics(
            self._slice(
                candidate_frames[selected["policy_version"]], split, "holdout"
            ),
            self.cost,
        )
        research_delta = float(selected["research"]["average_net_r"]) - float(
            baseline_research.get("average_net_r") or 0.0
        )
        holdout_average = _finite(selected["holdout"].get("average_net_r"))
        baseline_holdout_average = _finite(baseline_holdout.get("average_net_r"))
        holdout_delta = (
            holdout_average - baseline_holdout_average
            if holdout_average is not None and baseline_holdout_average is not None
            else None
        )
        min_holdout = int(getattr(self.config, "min_holdout_filled", 30))
        min_improvement = float(
            getattr(self.config, "min_holdout_improvement_r", 0.05)
        )
        min_pf = float(getattr(self.config, "min_holdout_profit_factor", 1.0))
        dd_tolerance = float(
            getattr(self.config, "max_drawdown_worsening_r", 0.50)
        )
        selected_dd = _finite(selected["holdout"].get("max_drawdown_r"))
        baseline_dd = _finite(baseline_holdout.get("max_drawdown_r"))
        gates = {
            "research_improved": research_delta > 0,
            "holdout_sample": int(selected["holdout"].get("filled") or 0)
            >= min_holdout,
            "holdout_expectancy": holdout_delta is not None
            and holdout_delta >= min_improvement,
            "holdout_profit_factor": _pf_pass(
                selected["holdout"].get("profit_factor_r"), min_pf
            ),
            "holdout_drawdown": selected_dd is not None
            and baseline_dd is not None
            and selected_dd >= baseline_dd - dd_tolerance,
        }
        ready = all(gates.values())
        failed = [name for name, passed in gates.items() if not passed]
        return self._persist(
            {
                **common,
                "status": "candidate_ready" if ready else "candidate_rejected",
                "decision_reason": "all_oos_gates_passed"
                if ready
                else "failed:" + ",".join(failed),
                "split": {
                    **split,
                    "research_fraction": float(
                        getattr(self.config, "research_fraction", 0.70)
                    ),
                },
                "baseline": {
                    "all": baseline_all,
                    "research": baseline_research,
                    "holdout": baseline_holdout,
                },
                "selected_candidate": selected,
                "research_average_net_r_delta": research_delta,
                "holdout_average_net_r_delta": holdout_delta,
                "gates": gates,
                "thresholds": {
                    "min_total_filled": minimum_total,
                    "min_research_filled": min_research,
                    "min_holdout_filled": min_holdout,
                    "min_holdout_improvement_r": min_improvement,
                    "min_holdout_profit_factor": min_pf,
                    "max_drawdown_worsening_r": dd_tolerance,
                },
                "candidates": candidate_reports,
                "recommendation": (
                    "Candidate vượt holdout; chỉ xem là đề xuất để paper-validate, không tự áp dụng."
                    if ready
                    else "Giữ nguyên policy hiện tại; candidate chưa chứng minh được cải thiện ngoài mẫu."
                ),
            }
        )


def load_latest_exit_policy_lab(
    store: LearningStore, strategy_version: str
) -> Optional[Dict[str, Any]]:
    raw = store.get_metadata(f"exit_policy_lab_latest:{strategy_version}")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return annotate_report(store, "exit_policy", strategy_version, value) if isinstance(value, dict) else None
