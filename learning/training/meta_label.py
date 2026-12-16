"""Meta-label candidate: học cách từ chối setup có expectancy âm.

Model này chỉ được train và lưu làm candidate nghiên cứu. Nó chưa được nối
vào scanner/khớp lệnh, vì một bộ lọc mới phải chứng minh edge ngoài mẫu trước.
"""

from __future__ import annotations

import json
import math
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from config import LEARNING, TRADE_LIFECYCLE
from learning.backtest import CostModel
from learning.feature_schema import MODEL_FEATURE_ORDER
from learning.evaluation.outcome_analyzer import enrich_plan_outcomes
from learning.store import LearningStore


META_CONTEXT_FEATURES = [
    "total_score",
    "setup_score",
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
]
META_FEATURE_ORDER = list(MODEL_FEATURE_ORDER) + META_CONTEXT_FEATURES


def _number(value: object, default: float = 0.0) -> float:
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
        result = float(value)
        return result if math.isfinite(result) else None
    return value


def _features_from_json(value: object) -> Dict[str, float]:
    if isinstance(value, dict):
        payload = value
    else:
        try:
            payload = json.loads(str(value or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
    return {str(key): _number(item) for key, item in payload.items()}


def build_meta_label_frame(
    store: LearningStore,
    cost_model: CostModel,
    *,
    strategy_version: str = LEARNING.strategy_version,
    policy_version: str = TRADE_LIFECYCLE.policy_version,
) -> pd.DataFrame:
    """Tạo dataset point-in-time; tuyệt đối không dùng MFE/MAE làm feature."""
    raw = store.load_plan_outcomes(plan_policy_version=policy_version)
    if not raw.empty:
        raw = raw.copy()
        if "sample_source" in raw.columns:
            raw["outcome_source"] = raw["sample_source"].fillna(
                "historical_replay"
            )
        else:
            raw["outcome_source"] = "historical_replay"
    # Forward paper outcomes có độ trung thực vận hành cao hơn replay. Khi
    # cùng một setup tồn tại ở cả hai nguồn, ưu tiên bản paper và chống trùng.
    paper_loader = getattr(store, "load_paper_trade_outcomes", None)
    if callable(paper_loader):
        paper = paper_loader(
            strategy_version=strategy_version,
            policy_version=policy_version,
        )
        if not paper.empty:
            raw = pd.concat([raw, paper], ignore_index=True, sort=False)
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
            raw = (
                raw.sort_values(["_source_priority", "event_time_ms"])
                .drop_duplicates(identity, keep="last")
                .drop(columns=["_source_priority"])
            )
    if raw.empty:
        return pd.DataFrame(
            columns=[
                "event_time_ms",
                "outcome_time_ms",
                "meta_label",
                "sample_weight",
                "net_r",
                *META_FEATURE_ORDER,
            ]
        )
    if "strategy_version" in raw.columns:
        raw = raw.loc[raw["strategy_version"] == strategy_version].copy()
    enriched = enrich_plan_outcomes(raw, cost_model)
    enriched = enriched.loc[enriched["filled"]].copy()

    records: List[Dict[str, Any]] = []
    for _, row in enriched.iterrows():
        atr = _number(row.get("atr"))
        current = _number(row.get("current_price"))
        entry = _number(row.get("entry_price"))
        stop = _number(row.get("stop_loss"))
        target = _number(row.get("take_profit_1"))
        risk = abs(entry - stop)
        features = _features_from_json(row.get("feature_json"))
        context = {
            "total_score": _number(row.get("total_score")),
            "setup_score": _number(row.get("setup_score")),
            "side_long": 1.0 if str(row.get("side")).upper() == "LONG" else 0.0,
            "entry_distance_atr": abs(entry - current) / atr if atr > 0 else 0.0,
            "stop_distance_atr": risk / atr if atr > 0 else 0.0,
            "target_distance_atr": abs(target - entry) / atr if atr > 0 else 0.0,
            "planned_rr1": abs(target - entry) / risk if risk > 0 else 0.0,
            "funding_rate_pct": _number(row.get("funding_rate")) * 100.0,
            "funding_rate_mean_pct": _number(row.get("funding_rate_mean")) * 100.0,
            "funding_cost_pct": _number(row.get("funding_cost_pct")),
            "funding_adjusted_rr1": _number(row.get("funding_adjusted_rr1")),
            "mark_index_basis_pct": _number(row.get("mark_index_basis_pct")),
        }
        features.update(context)
        net_r = _number(row.get("net_r"))
        records.append(
            {
                "event_time_ms": int(row["event_time_ms"]),
                "outcome_time_ms": int(row["outcome_time_ms"]),
                "symbol": str(row.get("symbol") or ""),
                "side": str(row.get("side") or ""),
                "meta_label": int(net_r > 0.0),
                # Magnitude chỉ là sample weight/utility, không đi vào X.
                "sample_weight": float(np.clip(abs(net_r), 0.5, 2.0)),
                "net_r": net_r,
                "outcome_source": str(row.get("outcome_source") or "historical_replay"),
                **{name: _number(features.get(name)) for name in META_FEATURE_ORDER},
            }
        )
    return pd.DataFrame.from_records(records)


def _economic_selection(
    frame: pd.DataFrame, probability: np.ndarray, threshold: float
) -> Dict[str, Any]:
    selected = np.asarray(probability, dtype=float) >= float(threshold)

    def metrics(values: pd.Series) -> Dict[str, Any]:
        clean = pd.to_numeric(values, errors="coerce").dropna()
        positive = float(clean.loc[clean > 0].sum())
        negative = float(-clean.loc[clean < 0].sum())
        return {
            "trades": int(len(clean)),
            "positive_net_rate": float((clean > 0).mean()) if len(clean) else 0.0,
            "average_net_r": float(clean.mean()) if len(clean) else 0.0,
            "median_net_r": float(clean.median()) if len(clean) else 0.0,
            "profit_factor_r": (
                positive / negative
                if negative > 0
                else (float("inf") if positive > 0 else 0.0)
            ),
            "sum_net_r": float(clean.sum()) if len(clean) else 0.0,
        }

    selected_frame = frame.loc[selected]
    return {
        "threshold": float(threshold),
        "coverage": float(selected.mean()) if len(selected) else 0.0,
        "baseline": metrics(frame["net_r"]),
        "selected": metrics(selected_frame["net_r"]),
    }


class MetaLabelTrainer:
    """Huấn luyện candidate filter; không có đường auto-promote/live-load."""

    def __init__(self, store: LearningStore, config=LEARNING, lifecycle=TRADE_LIFECYCLE):
        self.store = store
        self.config = config
        self.lifecycle = lifecycle
        self.feature_order = list(META_FEATURE_ORDER)
        self.cost_model = CostModel(
            config.fee_bps_per_side,
            config.slippage_bps_per_side,
            config.funding_bps_per_8h,
        )

    def dataset(self) -> pd.DataFrame:
        return build_meta_label_frame(
            self.store,
            self.cost_model,
            strategy_version=self.config.strategy_version,
            policy_version=self.lifecycle.policy_version,
        )

    def status(self) -> Dict[str, Any]:
        frame = self.dataset()
        span_days = 0.0
        if len(frame) > 1:
            span_days = (
                int(frame["event_time_ms"].max()) - int(frame["event_time_ms"].min())
            ) / 86_400_000.0
        return {
            "policy_version": self.lifecycle.policy_version,
            "strategy_version": self.config.strategy_version,
            "filled_outcomes": int(len(frame)),
            "positive": int(frame["meta_label"].sum()) if len(frame) else 0,
            "negative": int((frame["meta_label"] == 0).sum()) if len(frame) else 0,
            "span_days": round(span_days, 2),
            "minimum_samples": int(self.lifecycle.meta_min_samples),
            "ready": bool(
                len(frame) >= self.lifecycle.meta_min_samples
                and frame["meta_label"].nunique() >= 2
                and span_days >= self.config.min_training_days
            ),
            "feature_count": len(self.feature_order),
            "outcome_sources": (
                {
                    str(key): int(value)
                    for key, value in frame["outcome_source"].value_counts().items()
                }
                if "outcome_source" in frame.columns else {}
            ),
        }

    @staticmethod
    def _chronological_split(frame: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        timestamps = np.sort(frame["event_time_ms"].unique())
        if len(timestamps) < 20:
            raise ValueError("Cần ít nhất 20 mốc thời gian khác nhau")
        calibration_start = timestamps[max(1, int(len(timestamps) * 0.70))]
        test_start = timestamps[max(2, int(len(timestamps) * 0.85))]
        # Purge theo outcome thật: label của train/calibration phải hoàn tất
        # trước khi cửa sổ tiếp theo bắt đầu.
        train = frame[
            (frame["event_time_ms"] < calibration_start)
            & (frame["outcome_time_ms"] < calibration_start)
        ]
        calibration = frame[
            (frame["event_time_ms"] >= calibration_start)
            & (frame["event_time_ms"] < test_start)
            & (frame["outcome_time_ms"] < test_start)
        ]
        test = frame[frame["event_time_ms"] >= test_start]
        if min(len(train), len(calibration), len(test)) < 20:
            raise ValueError(
                f"Split meta quá nhỏ: train={len(train)}, "
                f"calibration={len(calibration)}, test={len(test)}"
            )
        return train, calibration, test

    def train(self, *, force: bool = False) -> Dict[str, Any]:
        frame = self.dataset()
        minimum = 80 if force else int(self.lifecycle.meta_min_samples)
        if len(frame) < minimum:
            return {
                "status": "skipped",
                "reason": f"need_{minimum}_filled_outcomes",
                **self.status(),
            }
        if frame["meta_label"].nunique() < 2:
            return {"status": "skipped", "reason": "single_class_dataset", **self.status()}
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
            train, calibration, test = self._chronological_split(frame)
        except ValueError as exc:
            return {
                "status": "skipped",
                "reason": "insufficient_chronological_split",
                "detail": str(exc),
                **self.status(),
            }
        if train["meta_label"].nunique() < 2:
            return {"status": "skipped", "reason": "single_class_train_split", **self.status()}

        from learning.trainer import AdaptiveTrainer

        lgb, xgb, LogisticRegression, *_ = AdaptiveTrainer._imports()
        booster = AdaptiveTrainer._fit_ensemble(
            lgb, xgb,
            train[self.feature_order].to_numpy(dtype=float),
            train["meta_label"].to_numpy(dtype=int),
            train["sample_weight"].to_numpy(dtype=float),
        )
        raw_calibration = booster.predict(
            calibration[self.feature_order].to_numpy(dtype=float), as_2d=True
        )
        coef, intercept = AdaptiveTrainer._fit_calibration(
            LogisticRegression,
            raw_calibration,
            calibration["meta_label"].to_numpy(dtype=int),
            calibration["sample_weight"].to_numpy(dtype=float),
        )
        probability = AdaptiveTrainer._apply_calibration(
            booster.predict(test[self.feature_order].to_numpy(dtype=float), as_2d=True),
            coef,
            intercept,
        )
        probability_metrics = AdaptiveTrainer._probability_metrics(
            test["meta_label"].to_numpy(dtype=int),
            probability,
            test["sample_weight"].to_numpy(dtype=float),
        )
        economic = _economic_selection(
            test, probability, self.lifecycle.meta_probability_threshold
        )

        run_id = uuid.uuid4().hex
        candidate_dir = Path(self.config.candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)
        candidate_path = candidate_dir / f"meta_lgbm_{run_id}.txt"
        booster.save_model(str(candidate_path))
        metrics = {"probability": probability_metrics, "economic": economic}
        metadata = {
            "run_id": run_id,
            "model_role": "meta_label_candidate_only",
            "feature_order": self.feature_order,
            "calibration": {"method": "platt", "coef": coef, "intercept": intercept},
            "strategy_version": self.config.strategy_version,
            "plan_policy_version": self.lifecycle.policy_version,
            "threshold": self.lifecycle.meta_probability_threshold,
            "trained_at_ms": int(time.time() * 1000),
            "split": {"train": len(train), "calibration": len(calibration), "test": len(test)},
            "metrics": _json_safe(metrics),
            "safety": "candidate_only_not_loaded_by_scanner",
        }
        with Path(f"{candidate_path}.meta.json").open("w", encoding="utf-8") as handle:
            json.dump(metadata, handle, ensure_ascii=False, indent=2, allow_nan=False)

        selected = economic["selected"]
        reason = (
            "candidate_only_positive_oos_edge"
            if selected["trades"] >= 20
            and selected["average_net_r"] > 0
            and selected["profit_factor_r"] > 1
            else "candidate_only_insufficient_oos_edge"
        )
        registry_version = (
            f"meta:{self.config.strategy_version}:{self.lifecycle.policy_version}"
        )
        self.store.save_model_run(
            run_id=run_id,
            strategy_version=registry_version,
            sample_count=len(frame),
            feature_order=self.feature_order,
            metrics=_json_safe(metrics),
            model_path=str(candidate_path),
            promoted=False,
            decision_reason=reason,
            train_end_ms=int(train["event_time_ms"].max()),
            test_start_ms=int(test["event_time_ms"].min()),
            test_end_ms=int(test["event_time_ms"].max()),
        )
        metadata_key = f"{self.config.strategy_version}:{self.lifecycle.policy_version}"
        self.store.set_metadata(
            f"last_meta_training_at_ms:{metadata_key}", str(int(time.time() * 1000))
        )
        self.store.set_metadata(
            f"last_meta_trained_sample_count:{metadata_key}", str(len(frame))
        )
        return {
            "status": "trained_candidate_only",
            "run_id": run_id,
            "samples": len(frame),
            "promoted": False,
            "decision_reason": reason,
            "metrics": _json_safe(metrics),
            "candidate_path": str(candidate_path),
        }

    def maybe_train(self) -> Dict[str, Any]:
        if not self.lifecycle.meta_auto_train:
            return {"status": "skipped", "reason": "meta_auto_train_disabled"}
        stats = self.status()
        # Dataset này đã gộp replay lịch sử + paper forward outcomes và đã
        # chống trùng; dùng đúng con số đó cho auto-train gate.
        filled = int(stats["filled_outcomes"] or 0)
        if filled < self.lifecycle.meta_min_samples:
            return {
                "status": "skipped",
                "reason": "not_enough_filled_outcomes",
                "filled_outcomes": filled,
            }
        span_days = float(stats.get("span_days") or 0.0)
        if span_days < self.config.min_training_days:
            return {
                "status": "skipped",
                "reason": "not_enough_market_history",
                "span_days": round(span_days, 2),
            }
        metadata_key = f"{self.config.strategy_version}:{self.lifecycle.policy_version}"
        last_count = int(
            self.store.get_metadata(
                f"last_meta_trained_sample_count:{metadata_key}"
            )
            or 0
        )
        if filled - last_count < self.config.min_new_labels:
            return {
                "status": "skipped",
                "reason": "not_enough_new_filled_outcomes",
                "new_outcomes": filled - last_count,
            }
        last_at = int(
            self.store.get_metadata(f"last_meta_training_at_ms:{metadata_key}") or 0
        )
        if (
            int(time.time() * 1000) - last_at
            < self.config.retrain_interval_hours * 3_600_000
        ):
            return {"status": "skipped", "reason": "meta_retrain_cooldown"}
        return self.train()
