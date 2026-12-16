"""Economic setup learning chạy song song, không điều khiển tín hiệu alpha.6.

Model hướng hiện tại trả lời ``P(up)`` và vẫn giữ nguyên vai trò đó. Module
này giải một bài toán khác bằng hai đầu độc lập:

* ``P(fill before expiry)`` trên mọi setup đã có outcome terminal;
* ``P(net_r > 0 | filled)`` chỉ trên những setup đã thật sự fill.

Hai xác suất được ghép thành expected net-R. Trong alpha.6, kết quả chỉ được
ghi vào paper tracker/dashboard để forward-validate (``shadow``), tuyệt đối
không lọc, đổi thứ tự setup hay cấp vốn.
"""

from __future__ import annotations

import hashlib
import json
import threading
import math
import os
import shutil
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from config import ACTIVE_LEARNING, DRIFT, ECONOMIC_LEARNING, LEARNING, LEARNING_EFFICACY, TRADE_LIFECYCLE
from learning.training.model_bundles import active_paths, ModelRegistry, publish_training_pair
from learning.backtest import CostModel
from learning.feature_schema import MODEL_FEATURE_ORDER
from learning.data_quality import timeframe_to_milliseconds
from learning.economics.payoff import (
    PAYOFF_FEATURES, calibrate_interval, evaluate_payoff, fit_payoff,
    predictions as payoff_predictions, validate as validate_payoff,
)
from learning.evaluation.outcome_analyzer import FILLED_STATUSES, NO_FILL_STATUSES, enrich_plan_outcomes
from learning.store import LearningStore
from utils.logger import get_logger


log = get_logger("learning.economic")

ECONOMIC_CONTEXT_FEATURES = [
    "total_score",
    "setup_score",
    "setup_grade_a",
    "side_long",
    "entry_distance_atr",
    "stop_distance_atr",
    "target_distance_atr",
    "planned_rr1",
    "funding_rate_pct",
    "funding_rate_mean_pct",
    "funding_cost_pct",
    "funding_adjusted_rr1",
    "mark_index_basis_pct",
    "book_snapshot_available",
    "spread_bps_signal",
    "book_imbalance_signal",
    "log_bid_depth_signal",
    "log_ask_depth_signal",
    "depth_log_ratio_signal",
    "persistent_wall_confirmed",
    "persistent_wall_observations",
]
ECONOMIC_FEATURE_ORDER = list(MODEL_FEATURE_ORDER) + ECONOMIC_CONTEXT_FEATURES
# Giá trị thiếu (không có sổ lệnh, không có funding, không có ATR...) là NaN
# thay vì 0 để cây quyết định tách được "thiếu" khỏi "bằng 0"; trước đây
# replay lịch sử (không có sổ lệnh) và paper (có sổ lệnh) khác nhau đúng ở các
# số 0 giả này nên model có thể học ra nguồn dữ liệu. Model train theo chính
# sách cũ bị từ chối khi nạp.
ECONOMIC_MISSING_POLICY = "nan-decision-snapshot-v2"
_MISSING = float("nan")
ECONOMIC_TERMINAL_STATUSES = frozenset(FILLED_STATUSES | NO_FILL_STATUSES)


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _optional_number(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _feature_value(value: Any) -> float:
    number = _optional_number(value)
    return _MISSING if number is None else number


def _json_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(decoded) if isinstance(decoded, dict) else {}


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (np.floating, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    return value


def _persistence_features(value: Any) -> Tuple[float, float]:
    payload = _json_dict(value)
    states = [item for item in payload.values() if isinstance(item, dict)]
    confirmed = any(bool(item.get("confirmed")) for item in states)
    observations = max(
        [int(_number(item.get("matching_observations"), 0.0)) for item in states]
        or [0]
    )
    return float(confirmed), float(observations)


def _context_features(
    *,
    side: Any,
    current: Any,
    atr: Any,
    entry: Any,
    stop: Any,
    target: Any,
    total_score: Any,
    setup_score: Any,
    setup_grade: Any,
    funding_rate: Any,
    funding_rate_mean: Any,
    funding_cost_pct: Any,
    funding_adjusted_rr1: Any,
    mark_index_basis_pct: Any,
    spread_bps: Any,
    imbalance: Any,
    bid_depth: Any,
    ask_depth: Any,
    persistence: Any,
) -> Dict[str, float]:
    atr_value = _optional_number(atr)
    atr_value = atr_value if atr_value is not None and atr_value > 0 else None
    current_value = _optional_number(current)
    entry_value = _optional_number(entry)
    stop_value = _optional_number(stop)
    target_value = _optional_number(target)
    risk = (abs(entry_value - stop_value)
            if entry_value is not None and stop_value is not None else None)
    reward = (abs(target_value - entry_value)
              if target_value is not None and entry_value is not None else None)
    bid_value = _optional_number(bid_depth)
    ask_value = _optional_number(ask_depth)
    spread = _optional_number(spread_bps)
    imbalance_value = _optional_number(imbalance)
    book_available = (
        spread is not None
        and imbalance_value is not None
        and bid_value is not None and bid_value > 0
        and ask_value is not None and ask_value > 0
    )

    def ratio(numerator: Optional[float], denominator: Optional[float]) -> float:
        if numerator is None or denominator is None or denominator <= 0:
            return _MISSING
        return numerator / denominator

    def optional(value: Any, scale: float = 1.0) -> float:
        number = _optional_number(value)
        return _MISSING if number is None else number * scale

    if book_available:
        persistent, observations = _persistence_features(persistence)
        book = {
            "spread_bps_signal": spread,
            "book_imbalance_signal": imbalance_value,
            "log_bid_depth_signal": float(np.log1p(bid_value)),
            "log_ask_depth_signal": float(np.log1p(ask_value)),
            "depth_log_ratio_signal": float(np.log((bid_value + 1.0) / (ask_value + 1.0))),
            "persistent_wall_confirmed": persistent,
            "persistent_wall_observations": observations,
        }
    else:
        book = {name: _MISSING for name in (
            "spread_bps_signal", "book_imbalance_signal", "log_bid_depth_signal",
            "log_ask_depth_signal", "depth_log_ratio_signal",
            "persistent_wall_confirmed", "persistent_wall_observations")}
    return {
        "total_score": optional(total_score),
        "setup_score": optional(setup_score),
        "setup_grade_a": float(str(setup_grade or "").upper() == "A"),
        "side_long": float(str(side or "").upper() == "LONG"),
        "entry_distance_atr": ratio(
            abs(entry_value - current_value)
            if entry_value is not None and current_value is not None else None,
            atr_value,
        ),
        "stop_distance_atr": ratio(risk, atr_value),
        "target_distance_atr": ratio(reward, atr_value),
        "planned_rr1": ratio(reward, risk),
        "funding_rate_pct": optional(funding_rate, 100.0),
        "funding_rate_mean_pct": optional(funding_rate_mean, 100.0),
        "funding_cost_pct": optional(funding_cost_pct),
        "funding_adjusted_rr1": optional(funding_adjusted_rr1),
        "mark_index_basis_pct": optional(mark_index_basis_pct),
        "book_snapshot_available": float(book_available),
        **book,
    }


def _combine_terminal_outcomes(
    store: LearningStore,
    *,
    strategy_version: str,
    policy_version: str,
) -> pd.DataFrame:
    historical = store.load_plan_outcomes(
        plan_policy_version=policy_version, strategy_version=strategy_version
    )
    if not historical.empty:
        historical = historical.copy()
        if "sample_source" in historical.columns:
            historical["outcome_source"] = historical["sample_source"].fillna(
                "historical_replay"
            )
        else:
            historical["outcome_source"] = "historical_replay"
    paper = store.load_paper_trade_outcomes(
        strategy_version=strategy_version,
        policy_version=policy_version,
        include_no_fill=True,
    )
    if not paper.empty:
        # Trade accounting needs the actual costs and fill book. The predictor
        # must see only the registration snapshot, including its missing values.
        paper = paper.copy()
        for feature, frozen in (
            ("funding_cost_pct", "decision_funding_cost_pct"),
            ("spread_bps_at_signal", "decision_spread_bps"),
            ("bid_depth_notional_at_signal", "decision_bid_depth"),
            ("ask_depth_notional_at_signal", "decision_ask_depth"),
        ):
            paper[feature] = paper.get(frozen, np.nan)
        paper = paper.loc[paper["outcome_time_ms"].notna()]
    # pandas 2.2+ cảnh báo khi concat frame có cột toàn NA vì quy tắc suy luận
    # dtype sẽ đổi ở phiên bản tương lai. Mỗi nguồn có schema hơi khác nhau;
    # bỏ riêng các cột không mang một giá trị nào trước khi lấy union vừa giữ
    # nguyên dữ liệu thật, vừa làm dtype deterministic trên pandas 2.x/3.x.
    parts = [
        frame.dropna(axis="columns", how="all")
        for frame in (historical, paper)
        if not frame.empty
    ]
    if not parts:
        return pd.DataFrame()
    raw = pd.concat(parts, ignore_index=True, sort=False)
    if "strategy_version" in raw.columns:
        raw = raw.loc[raw["strategy_version"] == strategy_version].copy()
    raw = raw.loc[raw["plan_status"].isin(ECONOMIC_TERMINAL_STATUSES)].copy()
    if raw.empty:
        return raw

    identity = [
        name
        for name in (
            "exchange",
            "symbol",
            "timeframe",
            "event_time_ms",
            "strategy_version",
            "plan_policy_version",
            "side",
        )
        if name in raw.columns
    ]
    raw["_source_priority"] = (
        raw["outcome_source"].eq("paper_tracker").astype(int)
    )
    return (
        raw.sort_values(["_source_priority", "event_time_ms"])
        .drop_duplicates(identity, keep="last")
        .drop(columns=["_source_priority"])
    )


def build_economic_learning_frame(
    store: LearningStore,
    cost_model: CostModel,
    *,
    strategy_version: str = LEARNING.strategy_version,
    policy_version: str = TRADE_LIFECYCLE.policy_version,
    shadow_context: bool = False,
) -> pd.DataFrame:
    """Dataset point-in-time gồm cả no-fill; không dùng outcome làm feature."""
    raw = _combine_terminal_outcomes(
        store,
        strategy_version=strategy_version,
        policy_version=policy_version,
    )
    columns = [
        "event_time_ms",
        "outcome_time_ms",
        "label_available_at_ms",
        "exchange",
        "timeframe",
        "symbol",
        "side",
        "plan_status",
        "outcome_source",
        "utility_provenance",
        "fill_label",
        "profit_label",
        "realized_utility_r",
        "fill_weight",
        "profit_weight",
        "shadow_fill_probability",
        "shadow_profit_probability",
        "shadow_expected_net_r",
        "shadow_model_run_id",
        "shadow_prediction_mode",
        *ECONOMIC_FEATURE_ORDER,
    ]
    if shadow_context:
        from learning.features.candle_context import CANDLE_FEATURES
        columns.extend(["paper_trade_id", "decision_snapshot_version", "signal_decided_at_ms", *CANDLE_FEATURES])
    if raw.empty or "outcome_time_ms" not in raw:
        return pd.DataFrame(columns=columns)

    enriched = enrich_plan_outcomes(raw, cost_model)
    enriched = enriched.loc[enriched["outcome_time_ms"].notna()].copy()
    records: List[Dict[str, Any]] = []
    for _, row in enriched.iterrows():
        base_features = _json_dict(row.get("feature_json"))
        context = _context_features(
            side=row.get("side"),
            current=row.get("current_price"),
            atr=row.get("atr"),
            entry=row.get("entry_price"),
            stop=row.get("stop_loss"),
            target=row.get("take_profit_1"),
            total_score=row.get("total_score"),
            setup_score=row.get("setup_score"),
            setup_grade=row.get("setup_grade"),
            funding_rate=row.get("funding_rate"),
            funding_rate_mean=row.get("funding_rate_mean"),
            funding_cost_pct=row.get("funding_cost_pct"),
            funding_adjusted_rr1=row.get("funding_adjusted_rr1"),
            mark_index_basis_pct=row.get("mark_index_basis_pct"),
            spread_bps=row.get("spread_bps_at_signal"),
            imbalance=row.get("order_book_imbalance_at_signal"),
            bid_depth=row.get("bid_depth_notional_at_signal"),
            ask_depth=row.get("ask_depth_notional_at_signal"),
            persistence=row.get("liquidity_persistence_json"),
        )
        base_features.update(context)
        filled = bool(row.get("filled"))
        net_r = _number(row.get("net_r")) if filled else 0.0
        observed = _optional_number(row.get("observed_net_r"))
        paper_observed = row.get("outcome_source") == "paper_tracker" and (not filled or observed is not None)
        if paper_observed and filled:
            net_r = observed
        # Exchange ticks already mark a terminal event. Candle rows use the
        # opening timestamp and only become usable when that candle closes.
        known = _optional_number(row.get("terminal_known_at_ms"))
        extra = {}
        if shadow_context:
            extra = {"paper_trade_id": row.get("paper_trade_id"),
                     "decision_snapshot_version": row.get("decision_snapshot_version"),
                     "signal_decided_at_ms": row.get("signal_decided_at_ms"),
                     **{k: _feature_value(base_features.get(k)) for k in CANDLE_FEATURES}}
        available = (int(known) if known is not None else int(row["outcome_time_ms"])
                     + timeframe_to_milliseconds(str(row.get("timeframe") or LEARNING.label_timeframe)))
        records.append(
            {
                "event_time_ms": int(row["event_time_ms"]),
                "outcome_time_ms": int(row["outcome_time_ms"]),
                "label_available_at_ms": available,
                **extra,
                "exchange": str(row.get("exchange") or ""),
                "timeframe": str(row.get("timeframe") or ""),
                "symbol": str(row.get("symbol") or ""),
                "side": str(row.get("side") or ""),
                "plan_status": str(row.get("plan_status") or ""),
                "outcome_source": str(
                    row.get("outcome_source") or "historical_replay"
                ),
                "fill_label": int(filled),
                "profit_label": float(net_r > 0.0) if filled else np.nan,
                # No-fill có utility bằng 0: không giả định có phí khớp lệnh.
                "realized_utility_r": net_r,
                "utility_provenance": "paper_tracker_observation" if paper_observed else "recomputed_cost_proxy",
                "fill_weight": 1.0,
                "profit_weight": float(np.clip(abs(net_r), 0.5, 2.0)),
                "shadow_fill_probability": _optional_number(
                    row.get("economic_fill_probability")
                ),
                "shadow_profit_probability": _optional_number(
                    row.get("economic_profit_probability")
                ),
                "shadow_expected_net_r": _optional_number(
                    row.get("economic_expected_net_r")
                ),
                "shadow_model_run_id": str(
                    row.get("economic_model_run_id") or ""
                ) or None,
                "shadow_prediction_mode": str(
                    row.get("economic_prediction_mode") or ""
                ) or None,
                **{
                    name: _feature_value(base_features.get(name))
                    for name in ECONOMIC_FEATURE_ORDER
                },
            }
        )
    return pd.DataFrame.from_records(records, columns=columns)


def score_features(score: Any) -> Dict[str, float]:
    """Tạo đúng vector signal-time cho một ``ScoreResult`` đã finalize."""
    plan = getattr(score, "trade_plan", None)
    if plan is None:
        return {name: _MISSING for name in ECONOMIC_FEATURE_ORDER}
    liquidity = getattr(score, "liquidity", None)
    persistence = getattr(liquidity, "persistence", {}) if liquidity else {}
    context = _context_features(
        side=getattr(plan, "side", None),
        current=getattr(plan, "current_price", None),
        atr=getattr(plan, "atr", None),
        entry=getattr(plan, "entry", None),
        stop=getattr(plan, "stop_loss", None),
        target=getattr(plan, "take_profit_1", None),
        total_score=getattr(score, "total_score", None),
        setup_score=getattr(score, "setup_score", None),
        setup_grade=getattr(score, "setup_grade", None),
        funding_rate=getattr(score, "funding_rate", None),
        funding_rate_mean=getattr(score, "funding_rate_mean", None),
        funding_cost_pct=getattr(plan, "funding_cost_pct", None),
        funding_adjusted_rr1=getattr(plan, "funding_adjusted_rr1", None),
        mark_index_basis_pct=getattr(score, "mark_index_basis_pct", None),
        spread_bps=getattr(liquidity, "spread_bps", None),
        imbalance=getattr(liquidity, "imbalance", None),
        bid_depth=getattr(liquidity, "bid_notional", None),
        ask_depth=getattr(liquidity, "ask_notional", None),
        persistence=persistence,
    )
    raw = dict(getattr(score, "setup_features", {}) or getattr(score, "ml_features", {}) or {})
    raw.update(context)
    return {name: _feature_value(raw.get(name)) for name in ECONOMIC_FEATURE_ORDER}


def _r_metrics(values: Sequence[float]) -> Dict[str, Any]:
    clean = np.asarray(list(values), dtype=float)
    clean = clean[np.isfinite(clean)]
    positive = float(clean[clean > 0].sum()) if len(clean) else 0.0
    negative = float(-clean[clean < 0].sum()) if len(clean) else 0.0
    return {
        "setups": int(len(clean)),
        "average_utility_r": float(clean.mean()) if len(clean) else 0.0,
        "sum_utility_r": float(clean.sum()) if len(clean) else 0.0,
        "positive_rate": float((clean > 0).mean()) if len(clean) else 0.0,
        "profit_factor_r": (
            positive / negative
            if negative > 0
            else (float("inf") if positive > 0 else 0.0)
        ),
    }


def economic_selection_metrics(
    frame: pd.DataFrame,
    fill_probability: np.ndarray,
    profit_probability: np.ndarray,
    expected_net_r: np.ndarray,
    *,
    min_fill_probability: float,
    min_profit_probability: float,
    min_expected_net_r: float,
) -> Dict[str, Any]:
    selected = (
        (np.asarray(fill_probability, dtype=float) >= min_fill_probability)
        & (np.asarray(profit_probability, dtype=float) >= min_profit_probability)
        & (np.asarray(expected_net_r, dtype=float) >= min_expected_net_r)
    )
    filled = frame["fill_label"].to_numpy(dtype=int) == 1
    utility = frame["realized_utility_r"].to_numpy(dtype=float)
    selected_filled = selected & filled
    selected_values = utility[selected]
    baseline = _r_metrics(utility)
    chosen = _r_metrics(selected_values)
    chosen.update(
        {
            "selected": int(selected.sum()),
            "filled": int(selected_filled.sum()),
            "coverage": float(selected.mean()) if len(selected) else 0.0,
            "fill_rate": (
                float(selected_filled.sum() / selected.sum())
                if selected.sum()
                else 0.0
            ),
            "positive_rate_after_fill": (
                float((utility[selected_filled] > 0).mean())
                if selected_filled.sum()
                else 0.0
            ),
        }
    )
    return {
        "thresholds": {
            "min_fill_probability": min_fill_probability,
            "min_profit_probability": min_profit_probability,
            "min_expected_net_r": min_expected_net_r,
        },
        "baseline": baseline,
        "selected": chosen,
    }


class EconomicSetupTrainer:
    """Train/promote hai model vào shadow registry với OOS gate chặt."""

    def __init__(
        self,
        store: LearningStore,
        learning_config: Any = LEARNING,
        economic_config: Any = ECONOMIC_LEARNING,
        lifecycle: Any = TRADE_LIFECYCLE,
        drift_config: Any = DRIFT,
        active_config: Any = ACTIVE_LEARNING,
        efficacy_config: Any = LEARNING_EFFICACY,
    ):
        self.store = store
        self.learning = learning_config
        self.config = economic_config
        self.lifecycle = lifecycle
        self.drift_config = drift_config
        self.active_config = active_config
        efficacy_config.validate()
        self.efficacy_config = efficacy_config
        self.feature_order = list(ECONOMIC_FEATURE_ORDER)
        self.cost_model = CostModel(
            learning_config.fee_bps_per_side,
            learning_config.slippage_bps_per_side,
            learning_config.funding_bps_per_8h,
        )

    @property
    def registry_version(self) -> str:
        return (
            f"economic:{self.config.target_version}:"
            f"{self.learning.strategy_version}:{self.lifecycle.policy_version}"
        )

    @property
    def metadata_suffix(self) -> str:
        return self.registry_version.replace(":", "|")

    def dataset(self) -> pd.DataFrame:
        return build_economic_learning_frame(
            self.store,
            self.cost_model,
            strategy_version=self.learning.strategy_version,
            policy_version=self.lifecycle.policy_version,
        )

    @staticmethod
    def chronological_split(
        frame: pd.DataFrame,
    ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        timestamps = np.sort(frame["event_time_ms"].unique())
        if len(timestamps) < 20:
            raise ValueError("Cần ít nhất 20 mốc thời gian khác nhau")
        calibration_start = timestamps[max(1, int(len(timestamps) * 0.70))]
        test_start = timestamps[max(2, int(len(timestamps) * 0.85))]
        available = frame["label_available_at_ms"] if "label_available_at_ms" in frame else frame["outcome_time_ms"]
        train = frame[
            (frame["event_time_ms"] < calibration_start)
            & (available < calibration_start)
        ]
        calibration = frame[
            (frame["event_time_ms"] >= calibration_start)
            & (frame["event_time_ms"] < test_start)
            & (available < test_start)
        ]
        test = frame[frame["event_time_ms"] >= test_start]
        if min(len(train), len(calibration), len(test)) < 20:
            raise ValueError(
                "Split economic quá nhỏ sau purge outcome-time: "
                f"train={len(train)}, calibration={len(calibration)}, test={len(test)}"
            )
        return train, calibration, test

    @staticmethod
    def split_payoff_calibration(calibration):
        """Reserve later calibration timestamps, purging label availability.

        Probability calibration cannot see the residual-band calibration labels.
        The final test window never participates in either operation.
        """
        times = np.sort(calibration["event_time_ms"].unique())
        if len(times) < 4:
            return calibration.iloc[:0], calibration.iloc[:0]
        boundary = times[int(len(times)*0.6)]
        available = calibration["label_available_at_ms"] if "label_available_at_ms" in calibration else calibration["outcome_time_ms"]
        return (calibration.loc[(calibration["event_time_ms"] < boundary) & (available < boundary)],
                calibration.loc[calibration["event_time_ms"] >= boundary])

    def status(self) -> Dict[str, Any]:
        from learning.economics.drift import load_latest_drift
        from learning.evaluation.feedback import load_latest_feedback
        from learning.learning_efficacy import load_efficacy_report

        frame = self.dataset()
        filled = int(frame["fill_label"].sum()) if len(frame) else 0
        span_days = 0.0
        if len(frame) > 1:
            span_days = (
                int(frame["event_time_ms"].max()) - int(frame["event_time_ms"].min())
            ) / 86_400_000.0
        remaining = dict(terminal=max(0, self.config.min_terminal_samples - len(frame)),
                         fills=max(0, self.config.min_filled_samples - filled),
                         days=max(0., self.config.min_training_days - span_days))
        blockers = [key for key, count in remaining.items() if count > 0]
        if not len(frame) or frame["fill_label"].nunique() < 2:
            blockers.append("single_class_fill")
        if not filled or frame.loc[frame["fill_label"] == 1, "profit_label"].nunique() < 2:
            blockers.append("single_class_profit")
        active_meta = EconomicSetupPredictor.load_pair_metadata(
            *active_paths(self.config),
        )
        return {
            "mode": self.config.mode,
            "safety": "shadow_only_no_filter_no_rerank_no_capital_effect",
            "target_version": self.config.target_version,
            "strategy_version": self.learning.strategy_version,
            "policy_version": self.lifecycle.policy_version,
            "terminal_outcomes": int(len(frame)),
            "filled_outcomes": filled,
            "no_fill_outcomes": int(len(frame) - filled),
            "profitable_filled": int(
                (frame["profit_label"] == 1.0).sum()
            ) if len(frame) else 0,
            "losing_filled": int(
                (frame["profit_label"] == 0.0).sum()
            ) if len(frame) else 0,
            "span_days": round(span_days, 2),
            "minimum_terminal_samples": int(self.config.min_terminal_samples),
            "minimum_filled_samples": int(self.config.min_filled_samples),
            "minimum_training_days": self.config.min_training_days,
            "remaining": remaining,
            "training_blockers": blockers,
            "ready": not blockers,
            "feature_count": len(self.feature_order),
            "feature_schema_hash": self._feature_schema_hash(),
            "missing_policy": ECONOMIC_MISSING_POLICY,
            "outcome_sources": (
                {
                    str(key): int(value)
                    for key, value in frame["outcome_source"].value_counts().items()
                }
                if len(frame) else {}
            ),
            "forward_validation": {**self._forward_validation(frame),
                "evidence_kind": "legacy_pooled_snapshots_without_capture_provenance",
                "promotion_evidence": False},
            "prospective_feedback": load_latest_feedback(
                self.store, self.learning.strategy_version, self.lifecycle.policy_version),
            "drift": load_latest_drift(self.store, self.learning.strategy_version, self.lifecycle.policy_version),
            "active_learning": {"enabled": self.active_config.enabled,
                "training_enabled": self.active_config.training_enabled,
                "last_training_usage": _json_dict(self.store.get_metadata(f"active_learning_training:{self.metadata_suffix}"))},
            "learning_efficacy": load_efficacy_report(self.store, self.learning.strategy_version,
                self.lifecycle.policy_version, self.config.target_version),
            "payoff": {
                "enabled_for_next_training": self.config.payoff_enabled,
                "active_mode": (active_meta.get("payoff") or {}).get("mode", "legacy_global") if active_meta else "unavailable",
                "version": (active_meta.get("payoff") or {}).get("version") if active_meta else None,
                "reason": (active_meta.get("payoff") or {}).get("reason") if active_meta else None,
                "interval": (active_meta.get("payoff") or {}).get("interval") if active_meta else None,
                "minimum_per_head": self.config.payoff_min_per_head,
                "minimum_interval_samples": self.config.payoff_min_interval_samples,
            },
            "active_shadow": (
                {
                    "run_id": active_meta.get("run_id"),
                    "trained_at_ms": active_meta.get("trained_at_ms"),
                    "decision_reason": active_meta.get("decision_reason"),
                }
                if active_meta else None
            ),
        }

    @staticmethod
    def _forward_validation(frame: pd.DataFrame) -> Dict[str, Any]:
        """So sánh dự đoán shadow đã chụp với outcome paper sau đó."""
        if frame.empty or "outcome_source" not in frame.columns:
            return {
                "terminal_paper_outcomes": 0,
                "predicted_terminal_outcomes": 0,
                "prediction_coverage": 0.0,
            }
        paper = frame.loc[frame["outcome_source"] == "paper_tracker"].copy()
        predicted = paper.loc[
            (paper["shadow_prediction_mode"] == "shadow")
            & paper["shadow_fill_probability"].notna()
            & paper["shadow_profit_probability"].notna()
            & paper["shadow_expected_net_r"].notna()
        ].copy()
        total = len(paper)
        report: Dict[str, Any] = {
            "terminal_paper_outcomes": int(total),
            "predicted_terminal_outcomes": int(len(predicted)),
            "prediction_coverage": float(len(predicted) / total) if total else 0.0,
        }
        if predicted.empty:
            return report
        observed_fill = float(predicted["fill_label"].mean())
        mean_fill = float(predicted["shadow_fill_probability"].mean())
        filled = predicted.loc[predicted["fill_label"] == 1]
        observed_profit = (
            float(filled["profit_label"].mean()) if len(filled) else None
        )
        mean_profit = (
            float(filled["shadow_profit_probability"].mean()) if len(filled) else None
        )
        realized = float(predicted["realized_utility_r"].mean())
        expected = float(predicted["shadow_expected_net_r"].mean())
        report.update(
            {
                "observed_fill_rate": observed_fill,
                "mean_predicted_fill_probability": mean_fill,
                "fill_calibration_gap": mean_fill - observed_fill,
                "observed_profit_rate_given_fill": observed_profit,
                "mean_predicted_profit_probability_given_fill": mean_profit,
                "profit_calibration_gap": (
                    mean_profit - observed_profit
                    if mean_profit is not None and observed_profit is not None
                    else None
                ),
                "mean_realized_utility_r": realized,
                "mean_expected_net_r": expected,
                "expected_r_gap": expected - realized,
            }
        )
        return report

    def _feature_schema_hash(self) -> str:
        raw = "|".join(self.feature_order).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    @staticmethod
    def _fit_head(
        train: pd.DataFrame,
        calibration: pd.DataFrame,
        *,
        feature_order: Sequence[str],
        label: str,
        weight: str,
    ) -> Tuple[Any, Dict[str, float]]:
        from learning.trainer import AdaptiveTrainer

        lgb, xgb, LogisticRegression, *_ = AdaptiveTrainer._imports()
        booster = AdaptiveTrainer._fit_ensemble(
            lgb, xgb,
            train[list(feature_order)].to_numpy(dtype=float),
            train[label].to_numpy(dtype=int),
            train[weight].to_numpy(dtype=float),
        )
        raw = booster.predict(calibration[list(feature_order)].to_numpy(dtype=float), as_2d=True)
        coef, intercept = AdaptiveTrainer._fit_calibration(
            LogisticRegression,
            raw,
            calibration[label].to_numpy(dtype=int),
            calibration[weight].to_numpy(dtype=float),
        )
        return booster, {"method": "platt", "coef": coef, "intercept": intercept}

    @staticmethod
    def _predict_head(
        booster: Any,
        frame: pd.DataFrame,
        feature_order: Sequence[str],
        calibration: Dict[str, Any],
    ) -> np.ndarray:
        from learning.trainer import AdaptiveTrainer

        coef_val = calibration.get("coef", 1.0)
        if not isinstance(coef_val, list):
            coef_val = float(coef_val)
            
        is_2d = hasattr(booster, "xgb_model")
        return AdaptiveTrainer._apply_calibration(
            booster.predict(frame[list(feature_order)].to_numpy(dtype=float), as_2d=is_2d) if is_2d else booster.predict(frame[list(feature_order)].to_numpy(dtype=float)),
            coef_val,
            float(calibration.get("intercept", 0.0)),
        )

    def _evaluate_pair(
        self,
        fill_booster: Any,
        profit_booster: Any,
        metadata: Dict[str, Any],
        test: pd.DataFrame,
    ) -> Dict[str, Any]:
        from learning.trainer import AdaptiveTrainer

        calibrations = metadata.get("calibration") or {}
        p_fill = self._predict_head(
            fill_booster, test, self.feature_order, calibrations.get("fill") or {}
        )
        p_profit = self._predict_head(
            profit_booster, test, self.feature_order, calibrations.get("profit") or {}
        )
        filled_test = test.loc[test["fill_label"] == 1]
        p_profit_filled = p_profit[test["fill_label"].to_numpy(dtype=int) == 1]
        probability = {
            "fill": AdaptiveTrainer._probability_metrics(
                test["fill_label"].to_numpy(dtype=int),
                p_fill,
                test["fill_weight"].to_numpy(dtype=float),
            ),
            "profit_given_fill": AdaptiveTrainer._probability_metrics(
                filled_test["profit_label"].to_numpy(dtype=int),
                p_profit_filled,
                filled_test["profit_weight"].to_numpy(dtype=float),
            ),
        }
        payoff = payoff_predictions(metadata, test[PAYOFF_FEATURES].to_numpy(dtype=float), p_fill, p_profit)
        expected_r = payoff["expected_r"]
        selection = economic_selection_metrics(
            test,
            p_fill,
            p_profit,
            expected_r,
            min_fill_probability=self.config.min_fill_probability,
            min_profit_probability=self.config.min_profit_probability,
            min_expected_net_r=self.config.min_expected_net_r,
        )
        return {
            "probability": probability,
            "economic": selection,
            "payoff": evaluate_payoff(test, payoff),
            "global_payoff_baseline": economic_selection_metrics(test, p_fill, p_profit, payoff["baseline_r"],
                min_fill_probability=self.config.min_fill_probability,
                min_profit_probability=self.config.min_profit_probability,
                min_expected_net_r=self.config.min_expected_net_r),
            "prediction_summary": {
                "mean_fill_probability": float(np.mean(p_fill)),
                "mean_profit_probability": float(np.mean(p_profit)),
                "mean_expected_net_r": float(np.mean(expected_r)),
            },
        }

    def _evaluate_sources(self, fill_booster, profit_booster, metadata, test):
        reports = {}
        for source in sorted({"paper_tracker", "historical_replay"} | set(test["outcome_source"].unique())):
            cohort = test.loc[test["outcome_source"] == source]
            raw_count = len(cohort)
            if source == "paper_tracker":
                cohort = cohort.loc[cohort["utility_provenance"] == "paper_tracker_observation"] if "utility_provenance" in cohort else cohort.iloc[:0]
            filled = cohort.loc[cohort["fill_label"] == 1]
            span = (cohort["event_time_ms"].max()-cohort["event_time_ms"].min())/86_400_000 if len(cohort) else 0.0
            classes = (cohort["fill_label"].nunique() >= 2 and filled["profit_label"].nunique() >= 2)
            eligible = (source == "paper_tracker" and classes
                and len(cohort) >= self.config.min_paper_holdout_samples
                and len(filled) >= self.config.min_paper_holdout_filled
                and span >= self.config.min_paper_holdout_days)
            reports[source] = {"source": source, "evaluation_kind": "chronological_holdout_replay",
                "samples": len(cohort), "filled_samples": len(filled), "span_days": float(span),
                "excluded_missing_observed_utility": raw_count-len(cohort),
                "eligible_for_shadow_gate": bool(eligible),
                "status": "ok" if classes else "insufficient_classes",
                "metrics": self._evaluate_pair(fill_booster, profit_booster, metadata, cohort) if classes else None}
        return reports

    def _evaluate_incumbent(self, test: pd.DataFrame) -> Optional[Dict[str, Any]]:
        fill_path, profit_path = active_paths(self.config)
        metadata = EconomicSetupPredictor.load_pair_metadata(fill_path, profit_path)
        if not os.path.exists(fill_path) and not os.path.exists(profit_path):
            return None
        if (not metadata or list(metadata.get("feature_order") or []) != self.feature_order
                or metadata.get("missing_policy") != ECONOMIC_MISSING_POLICY
                or metadata.get("target_version") != self.config.target_version
                or metadata.get("strategy_version") != self.learning.strategy_version
                or metadata.get("plan_policy_version") != self.lifecycle.policy_version
                or (metadata.get("evaluation_window") or {}).get("test_start_ms") is None
                or metadata["evaluation_window"]["test_start_ms"] > int(test["event_time_ms"].min())):
            return {"status": "unavailable_comparable_incumbent"}
        try:
            from learning.trainer import AdaptiveTrainer
            import xgboost as xgb

            lgb, *_ = AdaptiveTrainer._imports()
            fill_model = lgb.Booster(model_file=fill_path)
            profit_model = lgb.Booster(model_file=profit_path)
            
            fill_xgb_path = fill_path + ".xgb"
            profit_xgb_path = profit_path + ".xgb"
            if os.path.exists(fill_xgb_path) and os.path.exists(profit_xgb_path):
                fill_xgb = xgb.Booster()
                fill_xgb.load_model(bytearray(Path(fill_xgb_path).read_bytes()))
                profit_xgb = xgb.Booster()
                profit_xgb.load_model(bytearray(Path(profit_xgb_path).read_bytes()))
                fill_model = AdaptiveTrainer.EnsembleBooster(fill_model, fill_xgb)
                profit_model = AdaptiveTrainer.EnsembleBooster(profit_model, profit_xgb)
                
            return {"by_source": self._evaluate_sources(fill_model, profit_model, metadata, test),
                    "model_run_id":metadata['run_id'],
                    "model_hashes":{h:hashlib.sha256(Path(p).read_bytes()).hexdigest()
                                    for h,p in (('fill',fill_path),('profit',profit_path))}}
        except Exception as exc:
            log.warning(f"Không đánh giá được economic shadow incumbent: {exc}")
            return {"status": "unavailable_comparable_incumbent"}

    def _promotion_decision(
        self,
        candidate: Dict[str, Any],
        incumbent: Optional[Dict[str, Any]],
        promote_requested: bool,
    ) -> Tuple[bool, str]:
        from learning.learning_efficacy import passes_efficacy_gate

        augmentation = candidate.get("active_learning") or {}
        requires_efficacy = augmentation.get("added_samples", 0) > 0
        efficacy = candidate.get("learning_efficacy")
        efficacy_bound = (isinstance(efficacy, dict) and bool(candidate.get("run_id"))
            and efficacy.get("run_id") == candidate.get("run_id")
            and efficacy.get("strategy_version") == self.learning.strategy_version
            and efficacy.get("policy_version") == self.lifecycle.policy_version
            and efficacy.get("target_version") == self.config.target_version
            and bool(augmentation.get("evidence_fingerprint"))
            and all((efficacy.get("augmentation") or {}).get(key) == augmentation.get(key)
                    for key in ("added_samples", "base_train_samples", "sample_weight", "evidence_fingerprint", "cutoff_ms")))
        if not promote_requested:
            return False, "candidate_only"
        if not self.config.enabled or self.config.mode != "shadow":
            return False, "economic_shadow_disabled"
        if self.learning.mode == "live":
            return False, "blocked_in_live_mode"
        paper = (candidate.get("by_source") or {}).get("paper_tracker") or {}
        if not paper.get("eligible_for_shadow_gate") or not paper.get("metrics"):
            return False, "insufficient_paper_holdout_evidence"
        candidate = paper["metrics"]
        payoff = candidate.get("payoff") or {}
        if payoff.get("mode") == "conditional_ridge":
            interval = payoff.get("interval") or {}
            if interval.get("status") != "calibrated":
                return False, "insufficient_paper_payoff_calibration"
            if interval["coverage"] < interval["level"] - self.config.payoff_coverage_tolerance:
                return False, "payoff_interval_undercoverage"
            if payoff["mae_r"] > payoff["baseline_mae_r"] + 1e-12:
                return False, "payoff_mae_worse_than_global_baseline"
            baseline = candidate["global_payoff_baseline"]["selected"]
            if (baseline["selected"] > 0 and candidate["economic"]["selected"]["average_utility_r"]
                    < baseline["average_utility_r"]):
                return False, "payoff_utility_worse_than_global_baseline"
        if incumbent is not None:
            incumbent_paper = (incumbent.get("by_source") or {}).get("paper_tracker") or {}
            if not incumbent_paper.get("eligible_for_shadow_gate") or not incumbent_paper.get("metrics"):
                return False, "unavailable_comparable_paper_incumbent"
            incumbent = incumbent_paper["metrics"]
        fill = candidate["probability"]["fill"]
        profit = candidate["probability"]["profit_given_fill"]
        selected = candidate["economic"]["selected"]
        checks = [
            (fill["auc"] >= self.config.min_fill_auc, "fill_auc_below_minimum"),
            (profit["auc"] >= self.config.min_profit_auc, "profit_auc_below_minimum"),
            (fill["brier"] <= self.config.max_fill_brier, "fill_brier_above_maximum"),
            (
                profit["brier"] <= self.config.max_profit_brier,
                "profit_brier_above_maximum",
            ),
            (
                selected["selected"] >= self.config.min_oos_selected,
                "too_few_oos_selected",
            ),
            (
                selected["average_utility_r"]
                >= self.config.min_oos_average_utility_r,
                "negative_oos_utility",
            ),
            (
                selected["profit_factor_r"] >= self.config.min_oos_profit_factor,
                "oos_profit_factor_below_minimum",
            ),
            (
                self.config.min_oos_coverage
                <= selected["coverage"]
                <= self.config.max_oos_coverage,
                "oos_coverage_outside_bounds",
            ),
        ]
        for passed, reason in checks:
            if not passed:
                return False, reason
        if incumbent:
            incumbent_selected = incumbent["economic"]["selected"]
            if (
                selected["average_utility_r"]
                < incumbent_selected["average_utility_r"]
            ):
                return False, "utility_worse_than_shadow_incumbent"
            if selected["profit_factor_r"] < incumbent_selected["profit_factor_r"]:
                return False, "profit_factor_worse_than_shadow_incumbent"
        if requires_efficacy and not (efficacy_bound and passes_efficacy_gate(efficacy)):
            return False, "active_learning_benefit_not_established"
        return True, "all_shadow_promotion_gates_passed"

    def train(
        self,
        *,
        force: bool = False,
        promote: Optional[bool] = None,
        adaptation_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        frame = self.dataset()
        min_terminal = 80 if force else int(self.config.min_terminal_samples)
        min_filled = 40 if force else int(self.config.min_filled_samples)
        filled = frame.loc[frame["fill_label"] == 1] if len(frame) else frame
        if len(frame) < min_terminal:
            return {
                "status": "skipped",
                "reason": f"need_{min_terminal}_terminal_outcomes",
                **self.status(),
            }
        if len(filled) < min_filled:
            return {
                "status": "skipped",
                "reason": f"need_{min_filled}_filled_outcomes",
                **self.status(),
            }
        if frame["fill_label"].nunique() < 2:
            return {"status": "skipped", "reason": "single_class_fill", **self.status()}
        if filled["profit_label"].nunique() < 2:
            return {"status": "skipped", "reason": "single_class_profit", **self.status()}
        span_days = (
            int(frame["event_time_ms"].max()) - int(frame["event_time_ms"].min())
        ) / 86_400_000.0
        if not force and span_days < self.config.min_training_days:
            return {
                "status": "skipped",
                "reason": f"need_{self.config.min_training_days}_days",
                **self.status(),
            }
        try:
            train, calibration, test = self.chronological_split(frame)
        except ValueError as exc:
            return {
                "status": "skipped",
                "reason": "insufficient_chronological_split",
                "detail": str(exc),
                **self.status(),
            }
        train_filled = train.loc[train["fill_label"] == 1].copy()
        interval_calibration = calibration.iloc[:0]
        if self.config.payoff_enabled:
            calibration, interval_calibration = self.split_payoff_calibration(calibration)
        calibration_filled = calibration.loc[calibration["fill_label"] == 1].copy()
        test_filled = test.loc[test["fill_label"] == 1].copy()
        split_checks = (
            train["fill_label"].nunique() >= 2,
            train_filled["profit_label"].nunique() >= 2,
            calibration["fill_label"].nunique() >= 2,
            calibration_filled["profit_label"].nunique() >= 2,
            len(calibration_filled) >= 10,
            len(test_filled) >= 10,
            test["fill_label"].nunique() >= 2,
            test_filled["profit_label"].nunique() >= 2,
        )
        if not all(split_checks):
            return {
                "status": "skipped",
                "reason": "insufficient_class_coverage_by_split",
                "split": {
                    "train": len(train),
                    "calibration": len(calibration),
                    "test": len(test),
                    "train_filled": len(train_filled),
                    "calibration_filled": len(calibration_filled),
                    "test_filled": len(test_filled),
                },
                **self.status(),
            }

        from learning.training.active_learning import augment_probability_training

        probability_train, active_learning = augment_probability_training(
            self.store, train, frame, cutoff_ms=int(calibration["event_time_ms"].min()),
            now_ms=int(time.time()*1000), strategy=self.learning.strategy_version,
            policy=self.lifecycle.policy_version, target=self.config.target_version,
            feature_order=self.feature_order, config=(self.active_config if self.efficacy_config.enabled
                else replace(self.active_config, training_enabled=False)))
        active_learning["disabled_by_efficacy_config"] = not self.efficacy_config.enabled
        fit_started = time.perf_counter()
        fill_booster, fill_calibration = self._fit_head(
            probability_train,
            calibration,
            feature_order=self.feature_order,
            label="fill_label",
            weight="fill_weight",
        )
        profit_booster, profit_calibration = self._fit_head(
            probability_train.loc[probability_train["fill_label"] == 1],
            calibration_filled,
            feature_order=self.feature_order,
            label="profit_label",
            weight="profit_weight",
        )
        candidate_fit_seconds = time.perf_counter()-fit_started
        wins = train_filled.loc[train_filled["profit_label"] == 1, "realized_utility_r"]
        losses = train_filled.loc[train_filled["profit_label"] == 0, "realized_utility_r"]
        training_economics = {
            "average_win_r": float(wins.mean()),
            "average_loss_r": float(losses.mean()),
            "fill_rate": float(train["fill_label"].mean()),
            "profit_rate_given_fill": float(train_filled["profit_label"].mean()),
        }
        run_id = uuid.uuid4().hex
        metadata: Dict[str, Any] = {
            "run_id": run_id,
            "adaptation": adaptation_context,
            "active_learning": active_learning,
            "model_role": "economic_setup_shadow_two_stage",
            "safety": "shadow_only_no_filter_no_rerank_no_capital_effect",
            "target_version": self.config.target_version,
            "feature_order": self.feature_order,
            "feature_schema_hash": self._feature_schema_hash(),
            "missing_policy": ECONOMIC_MISSING_POLICY,
            "strategy_version": self.learning.strategy_version,
            "plan_policy_version": self.lifecycle.policy_version,
            "calibration": {
                "fill": fill_calibration,
                "profit": profit_calibration,
            },
            "training_economics": training_economics,
            "payoff": fit_payoff(train, self.config),
            "thresholds": {
                "min_fill_probability": self.config.min_fill_probability,
                "min_profit_probability": self.config.min_profit_probability,
                "min_expected_net_r": self.config.min_expected_net_r,
            },
            "trained_at_ms": int(time.time() * 1000),
            "evaluation_window": {
                "train_end_ms": int(train["event_time_ms"].max()),
                "calibration_start_ms": int(calibration["event_time_ms"].min()),
                "probability_calibration_end_ms": int(calibration["event_time_ms"].max()),
                "interval_calibration_start_ms": int(interval_calibration["event_time_ms"].min()) if len(interval_calibration) else None,
                "test_start_ms": int(test["event_time_ms"].min()),
                "test_end_ms": int(test["event_time_ms"].max()),
            },
        }
        if len(interval_calibration):
            pf = self._predict_head(fill_booster, interval_calibration, self.feature_order, fill_calibration)
            pp = self._predict_head(profit_booster, interval_calibration, self.feature_order, profit_calibration)
            expected = payoff_predictions(metadata, interval_calibration[PAYOFF_FEATURES].to_numpy(dtype=float), pf, pp)["expected_r"]
            metadata["payoff"] = calibrate_interval(metadata["payoff"], interval_calibration, expected, self.config)
        from learning.learning_efficacy import EfficacyLedger, run_comparison, seal_report

        efficacy, control = run_comparison(self, fill_booster, profit_booster, metadata,
            train, calibration, interval_calibration, test, candidate_fit_seconds=candidate_fit_seconds)
        candidate_dir = Path(self.learning.candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)
        fill_path = candidate_dir / f"economic_fill_{run_id}.txt"
        profit_path = candidate_dir / f"economic_profit_{run_id}.txt"
        artifacts = {"candidate": {"fill": fill_path, "profit": profit_path}}
        fill_booster.save_model(str(fill_path))
        profit_booster.save_model(str(profit_path))
        if os.path.exists(str(fill_path) + ".xgb"):
            artifacts["candidate"]["fill_xgb"] = Path(str(fill_path) + ".xgb")
            artifacts["candidate"]["profit_xgb"] = Path(str(profit_path) + ".xgb")
        if control:
            try:
                artifacts["control"] = {key: candidate_dir / f"economic_control_{key}_{run_id}.txt" for key in ("fill", "profit")}
                for key, path in list(artifacts["control"].items()):
                    control[key].save_model(str(path))
                    if os.path.exists(str(path) + ".xgb"):
                        artifacts["control"][f"{key}_xgb"] = Path(str(path) + ".xgb")
            except Exception as exc:
                efficacy.update(status="comparison_error", gate_passed=False,
                    reason="control_artifact_write_failed", error_type=type(exc).__name__)
                artifacts.pop("control", None)
                control = None
        efficacy["artifacts"] = {arm: {key: {"path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for key, path in paths.items()}
            for arm, paths in artifacts.items()}
        efficacy["generated_at_ms"] = int(time.time()*1000)
        efficacy = seal_report(efficacy)
        if control:
            try:
                control["metadata"]["learning_efficacy"] = efficacy
                control["metadata"]["decision_reason"] = "ablation_control_never_auto_promoted"
                for path in artifacts["control"].values():
                    Path(f"{path}.meta.json").write_text(json.dumps(control["metadata"],
                        ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            except Exception as exc:
                efficacy.update(status="comparison_error", gate_passed=False,
                    reason="control_metadata_write_failed", error_type=type(exc).__name__)
                efficacy["artifacts"].pop("control", None)
                efficacy = seal_report(efficacy)
                control = None
        metadata["learning_efficacy"] = efficacy
        candidate_metrics = self._evaluate_pair(
            fill_booster, profit_booster, metadata, test
        )
        candidate_metrics["evaluation_kind"] = "mixed_source_replay_diagnostics_only"
        candidate_metrics["by_source"] = self._evaluate_sources(fill_booster, profit_booster, metadata, test)
        candidate_metrics["active_learning"] = active_learning
        candidate_metrics["run_id"] = run_id
        candidate_metrics["learning_efficacy"] = efficacy
        incumbent_metrics = self._evaluate_incumbent(test)
        promote_requested = (
            self.config.auto_promote_shadow if promote is None else bool(promote)
        )
        promoted, decision_reason = self._promotion_decision(
            candidate_metrics, incumbent_metrics, promote_requested
        )
        registry_state = ModelRegistry(self.config).read()
        if promoted and registry_state and registry_state.get("managed"):
            promoted, decision_reason = False, "managed_incumbent_requires_forward_trial"
        metadata["decision_reason"] = decision_reason
        metadata["metrics"] = _json_safe(candidate_metrics)

        for path in (fill_path, profit_path):
            with Path(f"{path}.meta.json").open("w", encoding="utf-8") as handle:
                json.dump(metadata, handle, ensure_ascii=False, indent=2, allow_nan=False)

        # The immutable comparison is durable before any active artifact copy.
        EfficacyLedger(self.store).record(efficacy)

        if promoted:
            promoted = publish_training_pair(self.config, fill_path, profit_path)
            if not promoted:
                decision_reason = "managed_incumbent_requires_forward_trial"
                metadata["decision_reason"] = decision_reason
                for path in (fill_path, profit_path):
                    Path(f"{path}.meta.json").write_text(json.dumps(metadata, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            log.info(f"Economic atomic shadow publication: {run_id} promoted={promoted}")
        else:
            log.info(f"Economic model {run_id} giữ ở candidate: {decision_reason}")

        metrics = {
            "adaptation": adaptation_context,
            "active_learning": active_learning,
            "learning_efficacy": efficacy,
            "candidate": candidate_metrics,
            "incumbent": incumbent_metrics,
            "split": {
                "train": len(train),
                "calibration": len(calibration),
                "interval_calibration": len(interval_calibration),
                "test": len(test),
                "train_filled": len(train_filled),
                "calibration_filled": len(calibration_filled),
                "test_filled": len(test_filled),
            },
        }
        self.store.save_model_run(
            run_id=run_id,
            strategy_version=self.registry_version,
            sample_count=len(frame),
            feature_order=self.feature_order,
            metrics=_json_safe(metrics),
            model_path=str(fill_path),
            promoted=promoted,
            decision_reason=decision_reason,
            train_end_ms=int(train["event_time_ms"].max()),
            test_start_ms=int(test["event_time_ms"].min()),
            test_end_ms=int(test["event_time_ms"].max()),
        )
        now_ms = int(time.time() * 1000)
        self.store.set_metadata(f"active_learning_training:{self.metadata_suffix}",
            json.dumps({**active_learning, "run_id": run_id, "promoted": promoted, "trained_at_ms": now_ms}, allow_nan=False))
        self.store.set_metadata(
            f"last_economic_training_at_ms:{self.metadata_suffix}", str(now_ms)
        )
        self.store.set_metadata(
            f"last_economic_trained_outcome_count:{self.metadata_suffix}",
            str(len(frame)),
        )
        return {
            "status": "trained_shadow",
            "run_id": run_id,
            "samples": len(frame),
            "filled_samples": len(filled),
            "promoted": promoted,
            "decision_reason": decision_reason,
            "safety": metadata["safety"],
            "learning_efficacy": efficacy,
            "metrics": _json_safe(metrics),
            "candidate_fill_path": str(fill_path),
            "candidate_profit_path": str(profit_path),
        }

    def maybe_train(self) -> Dict[str, Any]:
        from learning.economics.drift import EconomicDriftMonitor

        try:
            monitor = EconomicDriftMonitor(self.store, self.learning, self.config, self.lifecycle, self.drift_config)
            drift = monitor.run()
        except Exception as exc:
            log.exception("Economic drift monitor lỗi: %s", exc)
            drift = {"status": "error", "reason": type(exc).__name__, "adaptation": {"eligible": False}}
        if not self.config.enabled or self.config.mode == "disabled":
            return {"status": "skipped", "reason": "economic_shadow_disabled"}
        if not self.config.auto_train:
            return {"status": "skipped", "reason": "economic_auto_train_disabled"}
        stats = self.status()
        if not stats["ready"]:
            return {
                "status": "skipped",
                "reason": "economic_dataset_not_ready",
                **stats,
            }
        count = int(stats["terminal_outcomes"])
        last_count = int(
            self.store.get_metadata(
                f"last_economic_trained_outcome_count:{self.metadata_suffix}"
            )
            or 0
        )
        if count - last_count < self.config.min_new_outcomes:
            skipped = {
                "status": "skipped",
                "reason": "not_enough_new_economic_outcomes",
                "new_outcomes": count - last_count,
                "drift_status": drift["status"], "adaptation": drift.get("adaptation"),
            }
            if not drift.get("adaptation", {}).get("eligible"):
                return skipped
            attempt = monitor.claim_refresh(drift)
            if not attempt:
                return {**skipped, "reason": "drift_refresh_not_claimed"}
            context = {"kind": "drift_refresh", "attempt_id": attempt,
                       "source_model_run_id": drift["model_run_id"], "scope": drift["scope"],
                       "evidence_id": drift["evidence_id"], "degraded_metrics": drift["degraded_metrics"]}
            try:
                # Same train minima, purged splits, calibration, paper holdout,
                # incumbent and promotion gates. Never pass force=True here.
                result = self.train(adaptation_context=context)
            except Exception as exc:
                log.exception("Economic drift refresh lỗi: %s", exc)
                result = {"status": "error", "reason": type(exc).__name__}
            monitor.finish_refresh(attempt, result)
            try:
                monitor.run()
            except Exception as exc:
                log.warning("Không cập nhật được drift sau refresh: %s", exc)
            return {**result, "adaptation": context}
        last_at = int(
            self.store.get_metadata(
                f"last_economic_training_at_ms:{self.metadata_suffix}"
            )
            or 0
        )
        refresh_at = int(self.store.get_metadata(f"last_economic_refresh_attempt_at_ms:{self.registry_version}") or 0)
        now = int(time.time() * 1000)
        if refresh_at and now-refresh_at < max(24, self.drift_config.refresh_cooldown_hours,
                                               self.config.retrain_interval_hours)*3_600_000:
            return {"status": "skipped", "reason": "economic_refresh_cooldown"}
        if (
            now - last_at
            < self.config.retrain_interval_hours * 3_600_000
        ):
            return {"status": "skipped", "reason": "economic_retrain_cooldown"}
        return self.train()

    def backtest_active(self) -> Dict[str, Any]:
        """Replay active shadow on the holdout; captured forecasts have a separate report."""
        fill_path, profit_path = active_paths(self.config)
        metadata = EconomicSetupPredictor.load_pair_metadata(fill_path, profit_path)
        frame = self.dataset()
        if (
            frame.empty
            or not metadata
            or not os.path.exists(fill_path)
            or not os.path.exists(profit_path)
        ):
            return {"status": "unavailable", "samples": len(frame), "shadow_only": True}
        if list(metadata.get("feature_order") or []) != self.feature_order:
            return {"status": "incompatible_feature_schema", "shadow_only": True}
        if metadata.get("missing_policy") != ECONOMIC_MISSING_POLICY:
            return {"status": "incompatible_missing_policy", "shadow_only": True}
        if metadata.get("target_version") != self.config.target_version:
            return {"status": "incompatible_target_version", "shadow_only": True}
        if metadata.get("strategy_version") != self.learning.strategy_version:
            return {"status": "incompatible_strategy_version", "shadow_only": True}
        if metadata.get("plan_policy_version") != self.lifecycle.policy_version:
            return {"status": "incompatible_policy_version", "shadow_only": True}
        test_start_ms = (metadata.get("evaluation_window") or {}).get("test_start_ms")
        if test_start_ms is None:
            return {"status": "unavailable_missing_oos_boundary", "shadow_only": True}
        frame = frame.loc[frame["event_time_ms"] >= int(test_start_ms)].copy()
        filled = frame.loc[frame["fill_label"] == 1]
        if (
            frame.empty
            or frame["fill_label"].nunique() < 2
            or len(filled) < 2
            or filled["profit_label"].nunique() < 2
        ):
            return {
                "status": "unavailable_insufficient_oos_classes",
                "samples": len(frame),
                "filled_samples": len(filled),
                "shadow_only": True,
            }
        try:
            from learning.trainer import AdaptiveTrainer

            lgb, *_ = AdaptiveTrainer._imports()
            fill_model, profit_model = lgb.Booster(model_file=fill_path), lgb.Booster(model_file=profit_path)
            report = self._evaluate_pair(fill_model, profit_model, metadata, frame)
            report["evaluation_kind"] = "mixed_source_replay_diagnostics_only"
            report["by_source"] = self._evaluate_sources(fill_model, profit_model, metadata, frame)
        except Exception as exc:
            return {
                "status": "error",
                "reason": type(exc).__name__,
                "detail": str(exc),
                "shadow_only": True,
            }
        return {
            "status": "ok",
            "samples": len(frame),
            "filled_samples": len(filled),
            "shadow_only": True,
            "report": _json_safe(report),
        }


class EconomicSetupPredictor:
    """Load hai active shadow head và chỉ chú thích ``ScoreResult``."""

    def __init__(
        self,
        config: Any = ECONOMIC_LEARNING,
        *,
        expected_strategy_version: str = LEARNING.strategy_version,
        expected_policy_version: str = TRADE_LIFECYCLE.policy_version,
    ):
        self.config = config
        self._bundle_lock = threading.RLock()
        self.expected_strategy_version = expected_strategy_version
        self.expected_policy_version = expected_policy_version
        self.feature_order = list(ECONOMIC_FEATURE_ORDER)
        self.fill_model = None
        self.profit_model = None
        self.metadata: Dict[str, Any] = {}
        self.reload()

    @staticmethod
    def load_metadata(model_path: str) -> Dict[str, Any]:
        path = Path(f"{model_path}.meta.json")
        if not path.exists():
            return {}
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            return dict(payload) if isinstance(payload, dict) else {}
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {}

    @classmethod
    def load_pair_metadata(
        cls, fill_model_path: str, profit_model_path: str
    ) -> Dict[str, Any]:
        """Chỉ nhận metadata khi hai head thật sự thuộc cùng một model run.

        Alpha.19 resolve con trỏ bundle trước khi gọi hàm này. Metadata legacy
        vẫn được kiểm tra đủ hai head để từ chối các cặp file không cùng run.
        """
        fill = cls.load_metadata(fill_model_path)
        profit = cls.load_metadata(profit_model_path)
        if not fill or not profit:
            return {}
        identity_fields = (
            "run_id",
            "model_role",
            "target_version",
            "feature_schema_hash",
            "feature_order",
            "strategy_version",
            "plan_policy_version",
            "calibration",
            "training_economics",
            "trained_at_ms",
            "evaluation_window",
            "payoff",
            "adaptation",
            "active_learning",
            "learning_efficacy",
            "control_for_run_id",
        )
        if any(fill.get(name) != profit.get(name) for name in identity_fields):
            return {}
        try:
            validate_payoff(fill.get("payoff"))
        except (KeyError, TypeError, ValueError, OverflowError):
            return {}
        return fill

    @property
    def is_ready(self) -> bool:
        return self.fill_model is not None and self.profit_model is not None

    def reload(self) -> bool:
        with self._bundle_lock:
            return self._reload()

    def _reload(self) -> bool:
        self.fill_model = None
        self.profit_model = None
        self.metadata = {}
        self.mode = "shadow"
        if not self.config.enabled or self.config.mode != "shadow":
            return False
        fill_path, profit_path = active_paths(self.config)
        if not os.path.exists(fill_path) or not os.path.exists(profit_path):
            return False
        metadata = self.load_pair_metadata(fill_path, profit_path)
        try:
            if not metadata:
                raise ValueError("metadata hai economic head thiếu hoặc không cùng run")
            if metadata.get("model_role") != "economic_setup_shadow_two_stage":
                raise ValueError("model_role không phải economic shadow hai tầng")
            if metadata.get("target_version") != self.config.target_version:
                raise ValueError("target_version economic không khớp")
            if metadata.get("strategy_version") != self.expected_strategy_version:
                raise ValueError("strategy_version economic không khớp")
            if metadata.get("plan_policy_version") != self.expected_policy_version:
                raise ValueError("plan_policy_version economic không khớp")
            feature_order = list(metadata.get("feature_order") or [])
            if feature_order != list(ECONOMIC_FEATURE_ORDER):
                raise ValueError("feature schema economic không khớp")
            if metadata.get("missing_policy") != ECONOMIC_MISSING_POLICY:
                raise ValueError("model economic train theo chính sách giá trị thiếu cũ")
            from learning.trainer import AdaptiveTrainer
            import xgboost as xgb

            class EnsemblePredictor:
                def __init__(self, lgb_model, xgb_model):
                    self.lgb = lgb_model
                    self.xgb = xgb_model
                def predict(self, x, **kwargs):
                    p1 = self.lgb.predict(x, **kwargs)
                    p2 = self.xgb.predict(xgb.DMatrix(x))
                    return np.column_stack((p1, p2))
                def num_feature(self):
                    return self.lgb.num_feature()

            lgb, *_ = AdaptiveTrainer._imports()
            
            def load_ensemble(path):
                l_model = lgb.Booster(model_file=path)
                x_path = path + ".xgb"
                if os.path.exists(x_path):
                    x_model = xgb.Booster()
                    x_model.load_model(bytearray(Path(x_path).read_bytes()))
                    return EnsemblePredictor(l_model, x_model)
                return l_model
                
            fill_model = load_ensemble(fill_path)
            profit_model = load_ensemble(profit_path)
            if fill_model.num_feature() != len(feature_order):
                raise ValueError("fill head sai số lượng feature")
            if profit_model.num_feature() != len(feature_order):
                raise ValueError("profit head sai số lượng feature")
            # Check for graduation to advisory
            metrics = metadata.get("metrics") or {}
            paper = (metrics.get("by_source") or {}).get("paper_tracker") or {}
            if paper:
                span_days = float(paper.get("span_days", 0.0))
                paper_metrics = paper.get("metrics") or {}
                sharpe = float((((paper_metrics.get("economic") or {}).get("selected") or {}).get("sharpe_ratio") or 0.0))
                if span_days >= 60.0 and sharpe > 0.5:
                    self.mode = "advisory"
                    
            self.feature_order = feature_order
            self.fill_model = fill_model
            self.profit_model = profit_model
            self.metadata = metadata
            log.info(
                f"Đã tải economic shadow hai tầng (mode: {self.mode}); model chỉ ghi dự đoán, không lọc setup"
            )
            return True
        except Exception as exc:
            log.warning(f"Không thể tải economic shadow model: {exc}")
            self.fill_model = None
            self.profit_model = None
            self.metadata = {}
            return False

    def _probability(self, model: Any, vector: np.ndarray, head: str) -> float:
        from learning.trainer import AdaptiveTrainer

        calibration = (self.metadata.get("calibration") or {}).get(head) or {}
        coef_val = calibration.get("coef", 1.0)
        if not isinstance(coef_val, list):
            coef_val = float(coef_val)
            
        is_2d = hasattr(model, "xgb")
        value = AdaptiveTrainer._apply_calibration(
            model.predict(vector, num_threads=1) if not is_2d else model.predict(vector),
            coef_val,
            float(calibration.get("intercept", 0.0)),
        )
        return float(value[0])

    def annotate(self, score: Any) -> Any:
        with self._bundle_lock:
            return self._annotate(score)

    def _annotate(self, score: Any) -> Any:
        """Gắn dự đoán shadow và bảo toàn mọi trường quyết định hiện hữu."""
        for field in ("economic_fill_probability", "economic_profit_probability",
                      "economic_expected_net_r", "economic_model_run_id", "economic_target_version",
                      "economic_prediction_mode", "economic_prediction_time_ms",
                      "economic_model_trained_at_ms", "economic_feature_schema_hash", "economic_payoff"):
            setattr(score, field, None)
        if not self.is_ready or getattr(score, "trade_plan", None) is None:
            return score
        actionable_before = getattr(score, "actionable", None)
        grade_before = getattr(score, "setup_grade", None)
        try:
            features = score_features(score)
            vector = np.asarray(
                [[features[name] for name in self.feature_order]], dtype=float
            )
            p_fill = self._probability(self.fill_model, vector, "fill")
            p_profit = self._probability(self.profit_model, vector, "profit")
            payoff = payoff_predictions(self.metadata, [[features[name] for name in PAYOFF_FEATURES]], [p_fill], [p_profit])
            expected_r = payoff["expected_r"][0]
            score.economic_fill_probability = p_fill
            score.economic_profit_probability = p_profit
            score.economic_expected_net_r = float(expected_r)
            score.economic_model_run_id = str(self.metadata.get("run_id") or "") or None
            score.economic_target_version = str(
                self.metadata.get("target_version") or self.config.target_version
            )
            score.economic_prediction_mode = getattr(self, "mode", "shadow")
            score.economic_prediction_time_ms = int(time.time() * 1000)
            score.economic_model_trained_at_ms = self.metadata.get("trained_at_ms")
            score.economic_feature_schema_hash = self.metadata.get("feature_schema_hash")
            score.economic_payoff = {key: float(value[0]) if isinstance(value, np.ndarray) else value
                                    for key, value in payoff.items()}
        except Exception as exc:
            log.warning(f"Economic shadow inference thất bại: {exc}")
        finally:
            # Invariant alpha.6: shadow không được đổi quyết định setup.
            score.actionable = actionable_before
            score.setup_grade = grade_before
        return score
