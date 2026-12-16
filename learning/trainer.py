"""Walk-forward LightGBM trainer với calibration và promotion gate an toàn."""

from __future__ import annotations

import json
import math
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from config import LEARNING, PAPER_PORTFOLIO
from config.performance import PERFORMANCE
from learning.backtest import CostModel, evaluate_probability_signals
from learning.data_quality import timeframe_to_milliseconds
from learning.evaluation.robustness import DEFAULT_DRAWS as ROBUSTNESS_DRAWS, walk_forward_stability
from learning.governance.decision_gate import (
    evaluate_gate,
    evidence_lock,
    failed_reason,
    file_sha256,
    frame_sha256,
    promotion_criteria,
    stable_hash,
)
from learning.feature_schema import MODEL_FEATURE_ORDER, schema_metadata, validate_schema, model_matrix
from learning.features.derivatives import (
    attach_derivatives_features,
    derivatives_feature_order,
    uses_derivatives_features,
)
from learning.features.kronos import (
    KRONOS_FEATURE_NAMES,
    apply_knowledge_cutoff,
    knowledge_cutoff_ms,
    kronos_evaluation_report,
    kronos_feature_order,
)
from learning.store import LearningStore
from utils.logger import get_logger


log = get_logger("learning.trainer")


def portfolio_max_open_positions(portfolio: Any = PAPER_PORTFOLIO) -> int:
    """Số vị thế mở tối đa cho equity danh mục backtest, theo trần rủi ro paper."""
    try:
        risk = float(portfolio.risk_per_trade_pct)
        total = float(portfolio.max_total_open_risk_pct)
    except (AttributeError, TypeError, ValueError):
        return 4
    if not (math.isfinite(risk) and math.isfinite(total)) or risk <= 0 or total <= 0:
        return 4
    return max(1, int(math.floor(total / risk + 1e-9)))


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def _uses_kronos(feature_order: Sequence[str]) -> bool:
    return any(name in KRONOS_FEATURE_NAMES for name in feature_order)


_LOCK_DATA_COLUMNS = [
    "event_time_ms", "symbol", "label", "realized_return_pct", "holding_hours",
    "label_available_at_ms", "outcome_time_ms", "sample_weight",
]


def _config_snapshot(config: Any) -> Dict[str, Any]:
    try:
        from dataclasses import asdict, is_dataclass

        if is_dataclass(config):
            return asdict(config)
    except TypeError:
        pass
    return {key: value for key, value in vars(config).items() if not key.startswith("_")}


class AdaptiveTrainer:
    def __init__(self, store: LearningStore, config=LEARNING):
        self.store = store
        self.config = config
        # Kronos and derivatives features join the order only when their flags are on.
        self.feature_order = derivatives_feature_order(kronos_feature_order(MODEL_FEATURE_ORDER))
        self._kronos_masked_rows = 0
        self._derivatives_report: Dict[str, Any] = {"enabled": False}
        self.cost_model = CostModel(
            fee_bps_per_side=config.fee_bps_per_side,
            slippage_bps_per_side=config.slippage_bps_per_side,
            funding_bps_per_8h=config.funding_bps_per_8h,
        )

    @staticmethod
    def _imports():
        try:
            import lightgbm as lgb
            import xgboost as xgb
            from sklearn.linear_model import LogisticRegression
            from sklearn.metrics import (
                accuracy_score,
                brier_score_loss,
                log_loss,
                roc_auc_score,
            )
        except ImportError as exc:
            raise RuntimeError(
                "Training cần lightgbm, xgboost và scikit-learn; hãy chạy pip install -r requirements.txt"
            ) from exc
        return lgb, xgb, LogisticRegression, accuracy_score, brier_score_loss, log_loss, roc_auc_score

    class EnsembleBooster:
        def __init__(self, lgb_model, xgb_model):
            self.lgb_model = lgb_model
            self.xgb_model = xgb_model
    
        def predict(self, X, as_2d=False):
            import xgboost as xgb
            p1 = self.lgb_model.predict(X)
            p2 = self.xgb_model.predict(xgb.DMatrix(X))
            if as_2d:
                return np.column_stack((p1, p2))
            return (p1 + p2) / 2.0
            
        def save_model(self, path):
            self.lgb_model.save_model(path)
            # Keep the registered .xgb filename. Specify the wire format instead
            # of relying on XGBoost to infer it from a non-standard suffix.
            Path(str(path) + ".xgb").write_bytes(self.xgb_model.save_raw(raw_format="ubj"))

    @staticmethod
    def _fit_ensemble(lgb, xgb, X: np.ndarray, y: np.ndarray, weights: np.ndarray):
        positives = max(1, int((y == 1).sum()))
        negatives = max(1, int((y == 0).sum()))
        
        # Train LGBM
        lgb_params = {
            "objective": "binary",
            "metric": "binary_logloss",
            "learning_rate": 0.035,
            "num_leaves": 15,
            "max_depth": 5,
            "min_data_in_leaf": 35,
            "feature_fraction": 0.85,
            "bagging_fraction": 0.85,
            "bagging_freq": 1,
            "lambda_l1": 0.2,
            "lambda_l2": 1.0,
            "scale_pos_weight": negatives / positives,
            "verbosity": -1,
            "seed": 42,
            "feature_fraction_seed": 42,
            "bagging_seed": 42,
            "num_threads": PERFORMANCE.training_threads,
        }
        dataset = lgb.Dataset(X, label=y, weight=weights, free_raw_data=False)
        lgb_model = lgb.train(lgb_params, dataset, num_boost_round=180)
        
        # Train XGBoost
        xgb_params = {
            "objective": "binary:logistic",
            "eval_metric": "logloss",
            "learning_rate": 0.035,
            "max_depth": 5,
            "min_child_weight": 35,
            "colsample_bytree": 0.85,
            "subsample": 0.85,
            "alpha": 0.2,
            "lambda": 1.0,
            "scale_pos_weight": negatives / positives,
            "seed": 42,
            "nthread": PERFORMANCE.training_threads,
        }
        dtrain = xgb.DMatrix(X, label=y, weight=weights, nthread=PERFORMANCE.training_threads)
        xgb_model = xgb.train(xgb_params, dtrain, num_boost_round=180)
        
        return AdaptiveTrainer.EnsembleBooster(lgb_model, xgb_model)

    @staticmethod
    def _fit_calibration(LogisticRegression, raw_probability, y, weights) -> Tuple[Any, float]:
        raw = np.clip(np.asarray(raw_probability, dtype=float), 1e-6, 1 - 1e-6)
        if len(np.unique(y)) < 2:
            width = raw.shape[1] if raw.ndim > 1 else 1
            return [1.0 / width] * width, 0.0
        if raw.ndim == 1:
            logits = np.log(raw / (1.0 - raw)).reshape(-1, 1)
        else:
            logits = np.log(raw / (1.0 - raw))
        # Unit regularization is the default under both the C and alpha APIs.
        model = LogisticRegression(solver="lbfgs", random_state=42)
        model.fit(logits, y, sample_weight=weights)
        return model.coef_[0].tolist(), float(model.intercept_[0])

    @staticmethod
    def _apply_calibration(raw_probability, coef: Any, intercept: float) -> np.ndarray:
        raw = np.asarray(raw_probability, dtype=float)
        if raw.ndim not in (1, 2) or not np.isfinite(raw).all():
            raise ValueError('Invalid probability array')
        raw = np.clip(raw, 1e-7, 1 - 1e-7)
        logits = np.log(raw / (1.0 - raw)).reshape(len(raw), -1)
        weights = np.atleast_1d(np.asarray(coef, dtype=float))
        if (weights.shape != (logits.shape[1],) or not np.isfinite(weights).all()
                or not np.isfinite(intercept)):
            raise ValueError('Calibration does not match model heads')
        calibrated_logit = np.clip(np.dot(logits, weights) + intercept, -35.0, 35.0)
        return 1.0 / (1.0 + np.exp(-calibrated_logit))

    @staticmethod
    def _probability_metrics(y, probability, weights) -> Dict[str, float]:
        (
            _, _, _, accuracy_score, brier_score_loss, log_loss, roc_auc_score
        ) = AdaptiveTrainer._imports()
        probability = np.clip(np.asarray(probability, dtype=float), 1e-7, 1 - 1e-7)
        if len(np.unique(y)) < 2:
            auc = 0.5
        else:
            auc = float(roc_auc_score(y, probability, sample_weight=weights))
        return {
            "auc": auc,
            "brier": float(brier_score_loss(y, probability, sample_weight=weights)),
            "log_loss": float(log_loss(y, probability, sample_weight=weights, labels=[0, 1])),
            "accuracy_0_5": float(accuracy_score(y, probability >= 0.5, sample_weight=weights)),
        }

    def _chronological_split(self, frame: pd.DataFrame):
        timestamps = np.sort(frame["event_time_ms"].unique())
        if len(timestamps) < 20:
            raise ValueError("Cần ít nhất 20 mốc thời gian khác nhau để walk-forward")
        calibration_start = timestamps[max(1, int(len(timestamps) * 0.70))]
        test_start = timestamps[max(2, int(len(timestamps) * 0.85))]
        purge_ms = (
            timeframe_to_milliseconds(self.config.label_timeframe)
            * self.config.label_horizon_bars
        )
        train = frame[frame["event_time_ms"] < calibration_start - purge_ms]
        calibration = frame[
            (frame["event_time_ms"] >= calibration_start)
            & (frame["event_time_ms"] < test_start - purge_ms)
        ]
        test = frame[frame["event_time_ms"] >= test_start]
        available = frame.get('label_available_at_ms', frame.get('outcome_time_ms', frame['event_time_ms'] + purge_ms))
        train = train[available.loc[train.index] < calibration_start]
        calibration = calibration[available.loc[calibration.index] < test_start]
        if min(len(train), len(calibration), len(test)) < 20:
            raise ValueError(
                f"Split quá nhỏ sau purge: train={len(train)}, calibration={len(calibration)}, test={len(test)}"
            )
        return train, calibration, test

    def _walk_forward(self, frame: pd.DataFrame) -> Dict[str, Any]:
        lgb, xgb, *_ = self._imports()
        timestamps = np.sort(frame["event_time_ms"].unique())
        purge_ms = timeframe_to_milliseconds(self.config.label_timeframe) * self.config.label_horizon_bars
        fold_metrics = []
        skipped_folds = []
        windows = []
        # Holdout dùng [85%, cuối] (xem _chronological_split). Ba cửa sổ
        # walk-forward nằm hoàn toàn trong giai đoạn phát triển, trước holdout
        # trừ purge, để hai bộ bằng chứng không dùng chung dữ liệu (P0.2).
        holdout_start = timestamps[max(2, int(len(timestamps) * 0.85))]
        fractions = (0.46, 0.59, 0.72)
        # Mọi train sample phải kết thúc label trước test. Cửa sổ bị bỏ qua
        # vẫn được tính là đã đăng ký (registered) để gate không coi một cửa sổ
        # có lệnh là đủ thay cho hai cửa sổ rỗng.
        for fraction in fractions:
            start_index = int(len(timestamps) * fraction)
            if start_index >= len(timestamps) - 2:
                skipped_folds.append({"fraction": fraction, "reason": "window_after_last_timestamp"})
                continue
            end_index = min(len(timestamps), start_index + max(2, int(len(timestamps) * 0.12)))
            test_start, test_end = timestamps[start_index], timestamps[end_index - 1]
            calibration_start = timestamps[int(start_index * 0.80)]
            available = frame.get('label_available_at_ms', frame.get(
                'outcome_time_ms', frame['event_time_ms'] + purge_ms))
            train = frame[(frame['event_time_ms'] < calibration_start - purge_ms)
                          & (available < calibration_start)]
            calibration = frame[(frame['event_time_ms'] >= calibration_start)
                                & (frame['event_time_ms'] < test_start - purge_ms)
                                & (available < test_start)]
            test = frame[
                (frame["event_time_ms"] >= test_start)
                & (frame["event_time_ms"] <= test_end)
                & (frame["event_time_ms"] < holdout_start - purge_ms)
                & (available < holdout_start)
            ]
            if not test.empty:
                windows.append({"fraction": fraction, "test_start_ms": int(test["event_time_ms"].min()),
                                "test_end_ms": int(test["event_time_ms"].max()),
                                "label_available_end_ms": int(available.loc[test.index].max())})
            if len(train) < 50 or len(calibration) < 20 or len(test) < 15 or train["label"].nunique() < 2 or test["label"].nunique() < 2:
                skipped_folds.append({"fraction": fraction, "reason": "too_few_rows_or_one_class"})
                continue
            X_train = train[self.feature_order].to_numpy(dtype=float)
            y_train = train["label"].to_numpy(dtype=int)
            w_train = train["sample_weight"].to_numpy(dtype=float)
            booster = self._fit_ensemble(lgb, xgb, X_train, y_train, w_train)
            probability = booster.predict(test[self.feature_order].to_numpy(dtype=float), as_2d=True)
            coef, intercept = self._fit_calibration(
                self._imports()[2], # LogisticRegression
                booster.predict(calibration[self.feature_order].to_numpy(dtype=float), as_2d=True),
                calibration["label"].to_numpy(dtype=int),
                calibration["sample_weight"].to_numpy(dtype=float)
            )
            probability_metrics = self._probability_metrics(
                test["label"].to_numpy(dtype=int),
                self._apply_calibration(probability, coef, intercept),
                test["sample_weight"].to_numpy(dtype=float),
            )
            economic_test, economic_probability = self._with_ambiguous(
                test, self._apply_calibration(probability, coef, intercept),
                lambda X: self._apply_calibration(booster.predict(X, as_2d=True), coef, intercept),
            )
            economic = evaluate_probability_signals(
                economic_test,
                economic_probability,
                long_threshold=self.config.probability_long_threshold,
                short_threshold=self.config.probability_short_threshold,
                cost_model=self.cost_model,
                horizon_hours=(
                    timeframe_to_milliseconds(self.config.label_timeframe) / 3_600_000
                    * self.config.label_horizon_bars
                ),
                max_open_positions=portfolio_max_open_positions(),
            )
            fold_metrics.append({**probability_metrics, "economic": economic})

        stability = walk_forward_stability(fold_metrics, registered_folds=len(fractions))
        if not fold_metrics:
            return {"folds": 0, "registered_folds": len(fractions), "skipped_folds": skipped_folds,
                    "holdout_start_ms": int(holdout_start), "windows": windows,
                    "auc_mean": None, "auc_std": None, "fold_metrics": [], "stability": stability}
        aucs = np.array([fold["auc"] for fold in fold_metrics])
        return {
            "folds": len(fold_metrics),
            "registered_folds": len(fractions),
            "skipped_folds": skipped_folds,
            "holdout_start_ms": int(holdout_start),
            "windows": windows,
            "auc_mean": float(aucs.mean()),
            "auc_std": float(aucs.std()),
            "fold_metrics": fold_metrics,
            "stability": stability,
        }

    def _evaluate_incumbent(self, test: pd.DataFrame) -> Optional[Dict[str, Any]]:
        path = self.config.active_model_path
        if not os.path.exists(path):
            return None
        try:
            lgb, xgb, *_ = self._imports()
            with open(f"{path}.meta.json", "r", encoding="utf-8") as handle:
                metadata = json.load(handle)
            if list(metadata.get("feature_order") or []) != self.feature_order:
                return None
            if metadata.get("strategy_version") not in (None, self.config.strategy_version):
                return None
            validate_schema(metadata)
            lgb_model = lgb.Booster(model_file=path)
            xgb_path = f"{path}.xgb"
            if os.path.exists(xgb_path):
                xgb_model = xgb.Booster()
                xgb_model.load_model(bytearray(Path(xgb_path).read_bytes()))
                booster = AdaptiveTrainer.EnsembleBooster(lgb_model, xgb_model)
                is_2d = True
            else:
                booster = lgb_model
                is_2d = False
            calibration = metadata.get("calibration") or {}
            
            coef_val = calibration.get("coef", 1.0)
            if not isinstance(coef_val, list):
                coef_val = float(coef_val)
                
            def incumbent_predict(X):
                matrix = model_matrix(X, metadata)
                raw = booster.predict(matrix, as_2d=True) if is_2d else booster.predict(matrix)
                return self._apply_calibration(raw, coef_val, float(calibration.get("intercept", 0.0)))

            probability = incumbent_predict(test[self.feature_order].to_numpy(dtype=float))
            probability_metrics = self._probability_metrics(
                test["label"].to_numpy(dtype=int), probability,
                test["sample_weight"].to_numpy(dtype=float),
            )
            economic_test, economic_probability = self._with_ambiguous(test, probability, incumbent_predict)
            economic = evaluate_probability_signals(
                economic_test,
                economic_probability,
                long_threshold=self.config.probability_long_threshold,
                short_threshold=self.config.probability_short_threshold,
                cost_model=self.cost_model,
                horizon_hours=(
                    timeframe_to_milliseconds(self.config.label_timeframe) / 3_600_000
                    * self.config.label_horizon_bars
                ),
                max_open_positions=portfolio_max_open_positions(),
            )
            return {**probability_metrics, "economic": economic}
        except Exception as exc:
            log.warning(f"Không đánh giá được active model: {exc}")
            return None

    def _promotion_decision(
        self,
        candidate: Dict[str, Any],
        incumbent: Optional[Dict[str, Any]],
        promote_requested: bool,
        evidence: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Quyết định promote. Mọi nhánh (có/không có incumbent, CLI ``train``
        hay lịch huấn luyện) phải qua cùng ``learning.decision_gate`` với
        ``evidence`` = {candidate, walk_forward, evidence_lock}; thiếu bằng
        chứng thì không promote."""
        if not promote_requested:
            return False, "candidate_only"
        if self.config.mode == "live":
            return False, "blocked_in_live_mode"
        if uses_derivatives_features(self.feature_order):
            # The live scanner does not keep OI / long-short history yet, so
            # these features would be missing at inference time.
            return False, "derivatives_features_research_only"
        candidate_econ = candidate["economic"]["metrics"]
        base_checks = [
            (candidate["auc"] >= self.config.min_candidate_auc, "auc_below_minimum"),
            (candidate["brier"] <= self.config.max_candidate_brier, "brier_above_maximum"),
            (candidate_econ["trades"] >= 20, "too_few_oos_trades"),
            (candidate_econ["average_net_return_pct"] > 0, "negative_oos_expectancy"),
        ]
        for passed, reason in base_checks:
            if not passed:
                return False, reason
        if incumbent:
            incumbent_econ = incumbent["economic"]["metrics"]
            candidate_portfolio = candidate["economic"].get("portfolio_metrics", candidate_econ)
            incumbent_portfolio = incumbent["economic"].get("portfolio_metrics", incumbent_econ)
            if candidate["auc"] < incumbent["auc"] + self.config.min_auc_improvement:
                return False, "auc_not_better_than_incumbent"
            if candidate["brier"] > incumbent["brier"] + self.config.brier_tolerance:
                return False, "calibration_worse_than_incumbent"
            if candidate_econ["average_net_return_pct"] < incumbent_econ["average_net_return_pct"]:
                return False, "expectancy_worse_than_incumbent"
            # Chỉ so drawdown khi hai báo cáo cùng cách tính danh mục; số v1
            # (trung bình theo timestamp) và v2 (theo sự kiện) không so được.
            if (
                candidate_portfolio.get("portfolio_metrics_version")
                != incumbent_portfolio.get("portfolio_metrics_version")
            ):
                log.warning(
                    "Bỏ qua gate drawdown: portfolio_metrics_version khác nhau "
                    f"({candidate_portfolio.get('portfolio_metrics_version')} vs "
                    f"{incumbent_portfolio.get('portfolio_metrics_version')})"
                )
            elif (
                candidate_portfolio["max_drawdown_pct"]
                < incumbent_portfolio["max_drawdown_pct"] - 2.0
            ):
                return False, "drawdown_worse_than_incumbent"
        if evidence is None:
            return False, "missing_portfolio_gate_evidence"
        gate = evaluate_gate(evidence, promotion_criteria())
        if gate["verdict"] != "GO":
            return False, failed_reason(gate)
        return True, "all_promotion_gates_passed"

    def _load_frame(self) -> pd.DataFrame:
        frame = self.store.load_training_frame(
            self.feature_order, strategy_version=self.config.strategy_version
        )
        self._kronos_masked_rows = 0
        if uses_derivatives_features(self.feature_order) and not frame.empty:
            attrs = dict(frame.attrs)
            frame, self._derivatives_report = attach_derivatives_features(
                self.store, frame, self.feature_order)
            frame.attrs.update(attrs)
        if _uses_kronos(self.feature_order) and not frame.empty:
            # Kronos may have seen pre-cutoff candles in pretraining: blank its
            # features there so they never look predictive in-sample.
            frame, self._kronos_masked_rows = apply_knowledge_cutoff(frame, knowledge_cutoff_ms())
        return frame

    def _with_ambiguous(self, test: pd.DataFrame, probability, predict):
        """Add same-bar ambiguous samples in the test window, for economics only.

        Training rightly skips them (no direction label), but a trade the model
        would have taken there hit a barrier; leaving them out flatters the
        backtest. They enter as a one-barrier loss for either side.
        """
        probability = np.asarray(probability, dtype=float)
        loader = getattr(self.store, "load_ambiguous_frame", None)
        if test.empty or loader is None:
            return test, probability
        ambiguous = loader(
            self.feature_order,
            barrier_atr=float(self.config.label_barrier_atr),
            strategy_version=self.config.strategy_version,
            start_ms=int(test["event_time_ms"].min()),
            end_ms=int(test["event_time_ms"].max()),
        )
        if ambiguous.empty:
            return test, probability
        if uses_derivatives_features(self.feature_order):
            ambiguous, _ = attach_derivatives_features(self.store, ambiguous, self.feature_order)
        if _uses_kronos(self.feature_order):
            ambiguous, _ = apply_knowledge_cutoff(ambiguous, knowledge_cutoff_ms())
        extra = predict(ambiguous[self.feature_order].to_numpy(dtype=float))
        combined = pd.concat([test, ambiguous], ignore_index=True, sort=False)
        return combined, np.concatenate([probability, np.asarray(extra, dtype=float)])

    def train(self, *, force: bool = False, promote: Optional[bool] = None) -> Dict[str, Any]:
        frame = self._load_frame()
        minimum = 80 if force else self.config.min_training_samples
        if len(frame) < minimum:
            return {"status": "skipped", "reason": f"need_{minimum}_samples", "samples": len(frame)}
        if frame["label"].nunique() < 2:
            return {"status": "skipped", "reason": "single_class_dataset", "samples": len(frame)}
        span_days = (
            int(frame["event_time_ms"].max()) - int(frame["event_time_ms"].min())
        ) / 86_400_000
        if not force and span_days < self.config.min_training_days:
            return {
                "status": "skipped",
                "reason": f"need_{self.config.min_training_days}_days",
                "samples": len(frame),
                "span_days": round(span_days, 2),
            }

        lgb, xgb, LogisticRegression, *_ = self._imports()
        train, calibration, test = self._chronological_split(frame)
        booster = self._fit_ensemble(
            lgb, xgb,
            train[self.feature_order].to_numpy(dtype=float),
            train["label"].to_numpy(dtype=int),
            train["sample_weight"].to_numpy(dtype=float),
        )
        raw_calibration = booster.predict(calibration[self.feature_order].to_numpy(dtype=float), as_2d=True)
        coef, intercept = self._fit_calibration(
            LogisticRegression,
            raw_calibration,
            calibration["label"].to_numpy(dtype=int),
            calibration["sample_weight"].to_numpy(dtype=float),
        )
        probability = self._apply_calibration(
            booster.predict(test[self.feature_order].to_numpy(dtype=float), as_2d=True), coef, intercept
        )
        probability_metrics = self._probability_metrics(
            test["label"].to_numpy(dtype=int), probability,
            test["sample_weight"].to_numpy(dtype=float),
        )
        economic_test, economic_probability = self._with_ambiguous(
            test, probability,
            lambda X: self._apply_calibration(booster.predict(X, as_2d=True), coef, intercept),
        )
        economic = evaluate_probability_signals(
            economic_test,
            economic_probability,
            long_threshold=self.config.probability_long_threshold,
            short_threshold=self.config.probability_short_threshold,
            cost_model=self.cost_model,
            max_open_positions=portfolio_max_open_positions(),
            horizon_hours=(
                timeframe_to_milliseconds(self.config.label_timeframe) / 3_600_000
                * self.config.label_horizon_bars
            ),
            robustness_draws=ROBUSTNESS_DRAWS,
        )
        candidate_metrics = {**probability_metrics, "economic": economic}
        kronos_report = kronos_evaluation_report(
            frame, test, cutoff_ms=knowledge_cutoff_ms(), masked_rows=self._kronos_masked_rows
        )
        if kronos_report.get("enabled") and kronos_report["status"] != "test_after_cutoff":
            log.warning(
                "Kronos features: test window is not fully after the knowledge cutoff "
                f"({kronos_report['status']}); judge them on post-cutoff rows or paper results"
            )
        walk_forward = self._walk_forward(frame)
        incumbent_metrics = self._evaluate_incumbent(test)

        run_id = uuid.uuid4().hex
        candidate_dir = Path(self.config.candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)
        candidate_path = candidate_dir / f"lgbm_{run_id}.txt"
        booster.save_model(str(candidate_path))
        metadata = {
            "run_id": run_id,
            "model_role": "direction_probability",
            "target_version": "symmetric-triple-barrier-v1",
            **schema_metadata(self.feature_order),
            "training_data_quality": {
                "dataset": frame.attrs.get("data_quality", {}),
                "schema_counts": frame['feature_schema_version'].value_counts().to_dict() if 'feature_schema_version' in frame else {"legacy_unknown": len(frame)},
                "missing_rates": frame[self.feature_order].isna().mean().to_dict(),
            },
            "calibration": {"method": "platt", "coef": coef, "intercept": intercept},
            "strategy_version": self.config.strategy_version,
            "label_timeframe": self.config.label_timeframe,
            "label_horizon_bars": self.config.label_horizon_bars,
            "trained_at_ms": int(time.time() * 1000),
            "evaluation_window": {
                "train_end_ms": int(train["event_time_ms"].max()),
                "calibration_start_ms": int(calibration["event_time_ms"].min()),
                "test_start_ms": int(test["event_time_ms"].min()),
                "test_end_ms": int(test["event_time_ms"].max()),
            },
            "candidate_metrics": _json_safe(candidate_metrics),
            "walk_forward": _json_safe(walk_forward),
            "kronos": _json_safe(kronos_report),
            "derivatives_features": _json_safe(self._derivatives_report),
        }
        candidate_meta = Path(f"{candidate_path}.meta.json")
        with candidate_meta.open("w", encoding="utf-8") as handle:
            json.dump(metadata, handle, ensure_ascii=False, indent=2, allow_nan=False)

        lock = evidence_lock(
            strategy=stable_hash({"strategy_version": self.config.strategy_version,
                                  "feature_order": list(self.feature_order)}),
            config=stable_hash(_config_snapshot(self.config)),
            costs=stable_hash({"cost_model": vars(self.cost_model),
                               "max_open_positions": portfolio_max_open_positions(),
                               "long_threshold": self.config.probability_long_threshold,
                               "short_threshold": self.config.probability_short_threshold}),
            data=frame_sha256(frame, _LOCK_DATA_COLUMNS + list(self.feature_order)),
            model=file_sha256(str(candidate_path)),
        )
        evidence = {"candidate": candidate_metrics, "walk_forward": walk_forward, "evidence_lock": lock}
        decision_gate = evaluate_gate(evidence, promotion_criteria())
        promote_requested = self.config.auto_promote if promote is None else bool(promote)
        promoted, decision_reason = self._promotion_decision(
            candidate_metrics, incumbent_metrics, promote_requested, evidence
        )
        if promoted:
            active_path = Path(self.config.active_model_path)
            active_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate_path, active_path)
            shutil.copy2(candidate_meta, Path(f"{active_path}.meta.json"))
            xgb_cand = Path(f"{candidate_path}.xgb")
            if xgb_cand.exists():
                shutil.copy2(xgb_cand, Path(f"{active_path}.xgb"))
            log.info(f"Model {run_id} đã vượt promotion gate và trở thành active model")
        else:
            log.info(f"Model {run_id} giữ ở candidate: {decision_reason}")

        metrics = {
            "candidate": candidate_metrics,
            "incumbent": incumbent_metrics,
            "walk_forward": walk_forward,
            "split": {"train": len(train), "calibration": len(calibration), "test": len(test)},
            "kronos": kronos_report,
            "evidence_lock": lock,
            "decision_gate": decision_gate,
        }
        self.store.save_model_run(
            run_id=run_id,
            strategy_version=self.config.strategy_version,
            sample_count=len(frame),
            feature_order=self.feature_order,
            metrics=_json_safe(metrics),
            model_path=str(candidate_path),
            promoted=promoted,
            decision_reason=decision_reason,
            train_end_ms=int(train["event_time_ms"].max()),
            test_start_ms=int(test["event_time_ms"].min()),
            test_end_ms=int(test["event_time_ms"].max()),
        )
        metadata_suffix = self.config.strategy_version
        self.store.set_metadata(
            f"last_training_at_ms:{metadata_suffix}", str(int(time.time() * 1000))
        )
        self.store.set_metadata(
            f"last_trained_sample_count:{metadata_suffix}", str(len(frame))
        )
        return {
            "status": "trained",
            "run_id": run_id,
            "samples": len(frame),
            "promoted": promoted,
            "decision_reason": decision_reason,
            "metrics": _json_safe(metrics),
            "candidate_path": str(candidate_path),
        }

    def maybe_train(self) -> Dict[str, Any]:
        if not self.config.auto_train:
            return {"status": "skipped", "reason": "auto_train_disabled"}
        status = self.store.label_stats(self.config.strategy_version)
        labeled = int(status["labeled"] or 0)
        if labeled < self.config.min_training_samples:
            return {"status": "skipped", "reason": "not_enough_samples", "samples": labeled}
        first_ms, last_ms = status.get("first_ms"), status.get("last_ms")
        span_days = ((last_ms - first_ms) / 86_400_000) if first_ms is not None and last_ms is not None else 0.0
        if span_days < self.config.min_training_days:
            return {
                "status": "skipped",
                "reason": "not_enough_market_history",
                "span_days": round(span_days, 2),
            }
        metadata_suffix = self.config.strategy_version
        last_count = int(
            self.store.get_metadata(f"last_trained_sample_count:{metadata_suffix}") or 0
        )
        if labeled - last_count < self.config.min_new_labels:
            return {"status": "skipped", "reason": "not_enough_new_labels", "new_labels": labeled - last_count}
        last_at = int(
            self.store.get_metadata(f"last_training_at_ms:{metadata_suffix}") or 0
        )
        interval_ms = self.config.retrain_interval_hours * 3_600_000
        if int(time.time() * 1000) - last_at < interval_ms:
            return {"status": "skipped", "reason": "retrain_cooldown"}
        return self.train()

    def backtest_active(self) -> Dict[str, Any]:
        frame = self._load_frame()
        metadata_path = f"{self.config.active_model_path}.meta.json"
        if (
            frame.empty
            or not os.path.exists(self.config.active_model_path)
            or not os.path.exists(metadata_path)
        ):
            return {"status": "unavailable", "samples": len(frame)}
        with open(metadata_path, "r", encoding="utf-8") as handle:
            metadata = json.load(handle)
        if list(metadata.get("feature_order") or []) != self.feature_order:
            return {"status": "incompatible_feature_schema"}
        if metadata.get("strategy_version") not in (None, self.config.strategy_version):
            return {"status": "incompatible_strategy_version"}
        evaluation_window = metadata.get("evaluation_window") or {}
        test_start_ms = evaluation_window.get("test_start_ms")
        if test_start_ms is None:
            return {"status": "unavailable_missing_oos_boundary", "samples": len(frame)}
        # Không báo cáo lại train/calibration dưới tên backtest. Giữ toàn bộ
        # mẫu từ test_start trở đi: test promotion ban đầu + dữ liệu mới thật
        # sự chưa từng được model nhìn thấy sau khi được thăng hạng.
        frame = frame[frame["event_time_ms"] >= int(test_start_ms)].copy()
        if frame.empty:
            return {"status": "unavailable_no_oos_samples", "samples": 0}
        from scoring.ml_predictor import MLTrendPredictor
        predictor = MLTrendPredictor(self.config.active_model_path,
                                     expected_strategy_version=self.config.strategy_version)
        if not predictor.is_ready:
            return {'status': 'unavailable_invalid_model_bundle'}
        def active_predict(X):
            return self._apply_calibration(
                predictor.model.predict(model_matrix(X, predictor.metadata)),
                predictor.calibration_coef, predictor.calibration_intercept)

        probability = active_predict(frame[self.feature_order].to_numpy(dtype=float))
        economic_frame, economic_probability = self._with_ambiguous(frame, probability, active_predict)
        report = evaluate_probability_signals(
            economic_frame,
            economic_probability,
            long_threshold=self.config.probability_long_threshold,
            short_threshold=self.config.probability_short_threshold,
            cost_model=self.cost_model,
            max_open_positions=portfolio_max_open_positions(),
            horizon_hours=(
                timeframe_to_milliseconds(self.config.label_timeframe) / 3_600_000
                * self.config.label_horizon_bars
            ),
        )
        return {"status": "ok", "samples": len(frame), "report": _json_safe(report)}
