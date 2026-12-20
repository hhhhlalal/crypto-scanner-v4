"""Điều phối recorder, label resolver và retraining cho scanner live."""

from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Any, Dict, Optional

from config import (
    EXCHANGE,
    EXECUTION_LAB,
    LEARNING,
    OUTCOME_FACTORY,
    PAPER_TRACKER,
    POLICY_GOVERNANCE,
    REGIME_EVALUATION,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel, evaluate_retest_plans
from learning.labs.entry_policy import EntryPolicyLab
from learning.labs.exit_policy import ExitPolicyLab
from learning.labs.execution import ExecutionLab
from learning.training.feedback import FeedbackEngine
from learning.evaluation.feedback import FeedbackEvaluator
from learning.forward_trial import ForwardTrial
from learning.governance.model_governance import ModelGovernance
from learning.governance.policy_governance import PolicyGovernance
from learning.economic_learning import EconomicSetupTrainer
from learning.training.meta_label import MetaLabelTrainer
from learning.evaluation.outcome_analyzer import analyze_plan_outcomes
from learning.training.outcome_factory import OutcomeFactory
from learning.paper_trade_tracker import PaperTradeTracker
from learning.tracking.recovery import PaperRecovery
from learning.evaluation.regime import RegimeAwareEvaluator
from learning.store import LearningStore
from learning.training.jobs import DailyTrainingScheduler
from learning.trainer import AdaptiveTrainer
from utils.logger import get_logger


log = get_logger("learning.pipeline")


def prediction_sources(scorer, scores):
    """Measure actual scorer output, separately from whether the model is loaded."""
    ml = getattr(scorer, "ml", None)
    ready = getattr(ml, "is_ready", None)
    metadata = getattr(ml, "metadata", None)
    used = sum(getattr(score, "ml_probability", None) is not None for score in scores.values())
    return {
        "loaded": ready,
        "run_id": metadata.get("run_id") if ready and isinstance(metadata, dict) else None,
        "model_scores": used,
        "rule_only_scores": len(scores) - used,
    }


class AdaptiveLearningCoordinator:
    def __init__(
        self,
        scorer: Optional[Any] = None,
        config=LEARNING,
        economic_predictor: Optional[Any] = None,
    ):
        self.config = config
        self.scorer = scorer
        self.economic_predictor = economic_predictor
        self.store = LearningStore(
            config.database_path,
            reuse_connections=bool(getattr(config, "sqlite_reuse_connections", False)),
        )
        self.trainer = AdaptiveTrainer(self.store, config)
        self.meta_trainer = MetaLabelTrainer(self.store, config)
        self.economic_trainer = EconomicSetupTrainer(self.store, config)
        self.entry_policy_lab = EntryPolicyLab(self.store, config)
        self.exit_policy_lab = ExitPolicyLab(self.store, config)
        self.execution_lab = ExecutionLab(self.store, config)
        self.policy_governance = PolicyGovernance(self.store, config)
        self.outcome_factory = OutcomeFactory(
            self.store, config, OUTCOME_FACTORY, exchange=EXCHANGE.exchange_id
        )
        self.regime_evaluator = RegimeAwareEvaluator(
            self.store, config, TRADE_LIFECYCLE, REGIME_EVALUATION, OUTCOME_FACTORY
        )
        self.paper_tracker = PaperTradeTracker(self.store, PAPER_TRACKER)
        self.paper_recovery = PaperRecovery(self.paper_tracker)
        self.feedback = FeedbackEngine(self.store, config)
        self.forward_trial = ForwardTrial(self.store, config)
        self.model_governance = ModelGovernance(self.store, config)
        self.feedback_evaluator = FeedbackEvaluator(self.store, config)
        self.training_scheduler = DailyTrainingScheduler(
            self.store, self.maintenance, config
        )

    @staticmethod
    def _quality_summary(universe: Dict[str, Any]) -> Dict[str, Any]:
        reports = [
            report
            for bundle in universe.values()
            for report in getattr(bundle, "quality_reports", {}).values()
        ]
        issues = Counter(
            str(issue).split(":", 1)[0]
            for report in reports
            for issue in getattr(report, "issues", [])
        )
        return {
            "frames_checked": len(reports),
            "frames_valid": sum(bool(getattr(report, "valid", False)) for report in reports),
            "frames_rejected": sum(not bool(getattr(report, "valid", False)) for report in reports),
            "open_candles_removed": sum(
                int(getattr(report, "dropped_open_candles", 0)) for report in reports
            ),
            "missing_intervals": sum(
                int(getattr(report, "missing_intervals", 0)) for report in reports
            ),
            "top_issues": dict(issues.most_common(5)),
        }

    def record_cycle(
        self,
        *,
        universe: Dict[str, Any],
        scores: Dict[str, Any],
        ta_by_symbol: Dict[str, Any],
        trade_setups: Optional[list] = None,
        collection_cutoff_ms: Optional[int] = None,
        server_clock: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        import time
        started = time.perf_counter()
        bars = self.store.record_universe(
            EXCHANGE.exchange_id, universe, tail=self.config.live_bar_tail
        )
        samples = self.store.record_scores(
            exchange=EXCHANGE.exchange_id,
            scores=scores,
            ta_by_symbol=ta_by_symbol,
            strategy_version=self.config.strategy_version,
            timeframe=self.config.label_timeframe,
            sample_stride_bars=self.config.sample_stride_bars,
            notified_symbols={score.symbol for score in (trade_setups or [])},
        )
        # Tracker dùng mọi setup thật đã qua gate, không phụ thuộc
        # sample_stride của dataset dự đoán hướng. Vì bars được ghi trước,
        # trạng thái của các setup cũ cũng được cập nhật ngay trong chu kỳ này.
        stored = time.perf_counter()
        paper_registration = self.paper_tracker.register_setups(
            scan_ms=collection_cutoff_ms,
            exchange=EXCHANGE.exchange_id,
            setups=trade_setups or [],
            rr_candidates=scores.values(),
            ta_by_symbol=ta_by_symbol,
            strategy_version=self.config.strategy_version,
            timeframe=PAPER_TRACKER.timeframe,
            universe=universe,
            server_clock=server_clock,
        )
        self.paper_phases = dict(sqlite_bars_scores=(stored-started)*1000,
                                 wave_registration=(time.perf_counter()-stored)*1000)
        feedback_result = {}
        try:
            feedback_result["capture"] = self.feedback.capture(
                scores=scores, ta_by_symbol=ta_by_symbol, registration=paper_registration,
                selected_symbols=[score.symbol for score in (trade_setups or [])],
                exchange=EXCHANGE.exchange_id,
            )
        except Exception as exc:
            log.exception("Feedback capture lỗi: {}", exc)
            feedback_result["capture"] = {"status": "error", "reason": type(exc).__name__}
        governance = getattr(self, "model_governance", None)
        if governance is not None:
            try:
                feedback_result['model_governance'] = governance.capture(paper_registration)
            except Exception as exc:
                log.exception('Managed forecast capture failed: {}', type(exc).__name__)
                feedback_result['model_governance'] = {'status':'error','reason':type(exc).__name__}
        trial = getattr(self, "forward_trial", None)
        if trial is not None:
            try:
                feedback_result["forward_trial"] = trial.capture(paper_registration)
            except Exception as exc:
                log.exception(f"Forward trial capture lỗi: {exc}")
                feedback_result["forward_trial"] = {"status": "error", "reason": type(exc).__name__}
        paper_bar_sync = self.paper_tracker.sync_active_bars(
            exchange=EXCHANGE.exchange_id,
            universe=universe,
        )
        paper_update = (self.paper_tracker.update_active() if collection_cutoff_ms is None
                        else self.paper_tracker.update_active(collection_cutoff_ms=collection_cutoff_ms))
        try:
            feedback_result["resolution"] = self.feedback.resolve()
        except Exception as exc:
            log.exception("Feedback resolution lỗi: {}", exc)
            feedback_result["resolution"] = {"status": "error", "reason": type(exc).__name__}
        # Giá intrabar/live chỉ dành cho bảng quan sát; lưu ở cột riêng để
        # không thể vô tình kích hoạt TP/SL hoặc đi vào feature training.
        paper_live_marks = self.paper_tracker.refresh_live_marks(universe)
        paper_board = self.paper_tracker.active_board(universe=universe)
        resolution = self.store.resolve_pending(
            self.config.label_horizon_bars,
            self.config.label_barrier_atr,
            sample_source="live_scanner",
            max_samples=int(getattr(self.config, "live_resolve_batch_size", 250)),
        )
        # A day without fills can only enter the daily cost report with
        # positive evidence that the scanner actually ran throughout it.
        if collection_cutoff_ms and server_clock and universe:
            from learning.wave.health import record_interval
            try:
                record_interval(self.store, EXCHANGE.exchange_id, self.config.strategy_version,
                                self.paper_tracker.policy.policy_version, collection_cutoff_ms,
                                server_clock, universe, PAPER_TRACKER.timeframe, paper_update)
            except (AttributeError, ValueError, TypeError, sqlite3.Error) as exc:
                log.warning("WAVE interval unavailable: {}", type(exc).__name__)
        self._last_prediction_sources = prediction_sources(getattr(self, "scorer", None), scores)
        return {
            "prediction_sources": self._last_prediction_sources,
            "new_bars": bars,
            "new_or_updated_samples": samples,
            "labels": resolution,
            "feedback": feedback_result,
            "paper_tracker": {
                "registration": paper_registration,
                "bar_sync": paper_bar_sync,
                "update": paper_update,
                "live_marks": paper_live_marks,
                "board": paper_board,
            },
            "data_quality": self._quality_summary(universe),
        }

    def close(self) -> None:
        """Đóng kết nối SQLite store còn giữ (R8). Gọi lúc dịch vụ dừng."""
        self.store.close()

    def maintenance(self) -> Dict[str, Any]:
        factory_result: Dict[str, Any]
        if bool(OUTCOME_FACTORY.auto_run_daily):
            try:
                factory_result = self.outcome_factory.run()
            except Exception as exc:  # research acceleration phải fail-open
                log.exception(f"Outcome Factory lỗi: {exc}")
                factory_result = {
                    "status": "error",
                    "decision_reason": type(exc).__name__,
                    "safety": "research_only_no_live_effect",
                    "work_performed": False,
                }
        else:
            factory_result = {
                "status": "disabled_daily",
                "work_performed": False,
            }
        result = self.trainer.maybe_train()
        # Keep the last scored cycle separate from a model reloaded after training.
        result["prediction_sources"] = getattr(self, "_last_prediction_sources", None)
        result["training_inputs"] = {
            **self.store.label_stats(self.config.strategy_version),
            "strategy_version": self.config.strategy_version,
            "minimum_samples": self.config.min_training_samples,
            "minimum_days": self.config.min_training_days,
            "auto_promote": self.config.auto_promote,
            "model_loaded_at_maintenance": getattr(getattr(self.scorer, "ml", None), "is_ready", None),
        }
        try:
            result["feedback_worker"] = self.feedback.resolve()
            result["economic_forward_report"] = self.feedback_evaluator.run()
        except Exception as exc:
            log.exception("Feedback daily report lỗi: {}", exc)
            result["economic_forward_report"] = {"status": "error", "reason": type(exc).__name__}
        try:
            result["forward_trial"] = self.forward_trial.evaluate()
        except Exception as exc:
            log.exception(f"Forward trial report lỗi: {exc}")
            result["forward_trial"] = {"status": "error", "reason": type(exc).__name__}
        result["outcome_factory"] = factory_result
        if result.get("promoted") and self.scorer is not None:
            reloaded = bool(self.scorer.ml.reload())
            result["active_model_reloaded"] = reloaded
        # Chỉ tạo meta candidate để đánh giá; scanner không tự load model này.
        result["meta_label_candidate"] = self.meta_trainer.maybe_train()
        # Hai head economic chỉ được promote vào vùng SHADOW để forward-test;
        # không lọc/rerank setup hay thay đổi cấp vốn paper.
        from learning.training.adaptive_cycle import AdaptiveCycle, enabled as adaptive_enabled
        result["economic_setup_shadow"] = (AdaptiveCycle(self.store,self.config).run()
            if adaptive_enabled() else self.economic_trainer.maybe_train())
        if (
            result["economic_setup_shadow"].get("promoted")
            and self.economic_predictor is not None
        ):
            result["economic_setup_shadow"]["active_shadow_reloaded"] = bool(
                self.economic_predictor.reload()
            )
        result["economic_shadow_backtest"] = self.economic_trainer.backtest_active()
        # Báo cáo hằng ngày dùng đúng dữ liệu OOS/plan-policy hiện tại. Không
        # có đường nào ở đây tự nới gate hoặc sửa tham số theo mẫu nhỏ.
        result["active_model_backtest"] = self.trainer.backtest_active()
        cost = CostModel(
            self.config.fee_bps_per_side,
            self.config.slippage_bps_per_side,
            self.config.funding_bps_per_8h,
        )
        plan_frame = self.store.load_plan_outcomes(
            plan_policy_version=TRADE_LIFECYCLE.policy_version
        )
        result["retest_plan_backtest"] = evaluate_retest_plans(plan_frame, cost)
        result["outcome_analysis"] = analyze_plan_outcomes(
            plan_frame,
            cost,
            minimum_sample=TRADE_LIFECYCLE.outcome_minimum_sample,
        )
        try:
            result["entry_policy_lab"] = self.entry_policy_lab.run()
        except Exception as exc:  # research tùy chọn không được phá daily job
            log.exception("Entry Policy Lab lỗi: {}", exc)
            result["entry_policy_lab"] = {
                "status": "error",
                "decision_reason": type(exc).__name__,
                "advisory_only": True,
                "auto_applied": False,
            }
        try:
            result["exit_policy_lab"] = self.exit_policy_lab.run()
        except Exception as exc:  # optional research không được làm hỏng daily job
            log.exception("Exit Policy Lab lỗi: {}", exc)
            result["exit_policy_lab"] = {
                "status": "error",
                "decision_reason": type(exc).__name__,
                "advisory_only": True,
                "auto_applied": False,
            }
        if bool(REGIME_EVALUATION.auto_run_daily):
            try:
                result["regime_evaluation"] = self.regime_evaluator.run()
            except Exception as exc:  # lát cắt advisory phải luôn fail-open
                log.exception("Regime-aware evaluation lỗi: {}", exc)
                result["regime_evaluation"] = {
                    "status": "error",
                    "decision_reason": type(exc).__name__,
                    "advisory_only": True,
                    "auto_applied": False,
                }
        else:
            result["regime_evaluation"] = {
                "status": "disabled_daily",
                "advisory_only": True,
                "auto_applied": False,
            }
        if EXECUTION_LAB.auto_run_daily:
            try:
                result["execution_lab"] = self.execution_lab.run()
            except Exception as exc:
                log.exception("Execution Lab lỗi: {}", exc)
                result["execution_lab"] = {"status": "error", "reason": type(exc).__name__,
                                           "advisory_only": True}
        if POLICY_GOVERNANCE.auto_run_daily:
            try:
                result["policy_governance"] = self.policy_governance.run()
            except Exception as exc:
                log.exception("Policy governance lỗi: {}", exc)
                result["policy_governance"] = {"status": "error", "reason": type(exc).__name__,
                                              "scope": "shadow_registry_only"}
        else:
            result["policy_governance"] = {"status": "disabled_daily", "scope": "shadow_registry_only"}
        return result

    def scheduled_maintenance(self) -> Dict[str, Any]:
        """Chạy tối đa một maintenance slot/ngày, có ledger chống trùng."""
        return self.training_scheduler.run_due(trigger_source="scanner")
