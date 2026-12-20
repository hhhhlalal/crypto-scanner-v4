"""Read-only application service for the local training dashboard.

The service deliberately reuses :class:`PaperTradeTracker` and
:class:`PaperPortfolio` instead of duplicating PnL or lifecycle formulas in
the UI.  It never advances a trade, settles a position, trains a model, or
calls an exchange.  The scanner remains the sole writer of market state.
"""

from __future__ import annotations

import copy
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from app_version import APP_VERSION
from config import (
    LEARNING,
    OUTCOME_FACTORY,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    TRADE_LIFECYCLE,
)
from learning.labs.entry_policy import load_latest_entry_policy_lab
from learning.economic_learning import EconomicSetupTrainer
from learning.labs.exit_policy import load_latest_exit_policy_lab
from learning.training.outcome_factory import OutcomeFactory
from learning.paper_trade_tracker import PaperTradeTracker
from learning.evaluation.regime import load_latest_regime_evaluation
from learning.labs.execution import load_latest_execution_lab
from learning.evaluation.feedback import load_latest_feedback
from learning.forward_trial import trial_status
from learning.governance.model_governance import governance_status
from learning.tracking.recovery import recovery_status
from learning.governance.policy_governance import load_latest_policy_governance
from learning.store import LearningStore
from learning.training.jobs import training_diagnostics, training_schedule_snapshot


API_SCHEMA_VERSION = "4.0-alpha.10"
_TRADE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso_ms(value: Any) -> Optional[str]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(number / 1000.0, tz=timezone.utc).isoformat()


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class DashboardService:
    """Compose stable JSON snapshots from the existing paper/learning stores."""

    def __init__(
        self,
        database_path: Optional[str] = None,
        *,
        cache_seconds: float = 2.0,
        refresh_seconds: float = 5.0,
        tracker_config: Any = PAPER_TRACKER,
        portfolio_config: Any = PAPER_PORTFOLIO,
        policy: Any = TRADE_LIFECYCLE,
        learning_config: Any = LEARNING,
    ):
        self.database_path = str(database_path or learning_config.database_path)
        self.learning_config = learning_config
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        self.store = LearningStore(self.database_path)
        self.tracker = PaperTradeTracker(
            self.store,
            tracker_config,
            policy,
            learning_config,
            portfolio_config,
        )
        self.economic_trainer = EconomicSetupTrainer(
            self.store, learning_config
        )
        self.outcome_factory = OutcomeFactory(
            self.store, learning_config, OUTCOME_FACTORY
        )
        self._lock = threading.RLock()
        self._cache: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}
        self._price_lock = threading.Lock()
        self._price_cache = None
        from learning.capture.market_observatory import MarketObservatory
        self.observatory = MarketObservatory(self.store)
        self._chart_lock = threading.Lock()
        self._benchmark_cache = None

    def _cached(
        self,
        key: Tuple[Any, ...],
        factory: Callable[[], Any],
        *,
        ttl: Optional[float] = None,
        force: bool = False,
    ) -> Any:
        lifetime = self.cache_seconds if ttl is None else max(0.0, float(ttl))
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if not force and cached and now - cached[0] <= lifetime:
                return copy.deepcopy(cached[1])
            value = factory()
            self._cache[key] = (now, value)
            return copy.deepcopy(value)

    @staticmethod
    def _model_summary(model: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(model, dict):
            return None
        metrics = model.get("metrics_json")
        metrics = metrics if isinstance(metrics, dict) else {}
        candidate = metrics.get("candidate")
        candidate = candidate if isinstance(candidate, dict) else {}
        economic = candidate.get("economic")
        economic = economic if isinstance(economic, dict) else {}
        portfolio = economic.get("portfolio_metrics")
        portfolio = portfolio if isinstance(portfolio, dict) else {}
        return {
            "run_id": model.get("run_id"),
            "created_at_ms": model.get("created_at_ms"),
            "created_at_utc": _iso_ms(model.get("created_at_ms")),
            "strategy_version": model.get("strategy_version"),
            "sample_count": model.get("sample_count"),
            "promoted": bool(model.get("promoted")),
            "decision_reason": model.get("decision_reason"),
            "auc": _finite(candidate.get("auc")),
            "brier": _finite(candidate.get("brier")),
            "portfolio_trades": portfolio.get("trades"),
            "portfolio_average_net_return_pct": _finite(
                portfolio.get("average_net_return_pct")
            ),
            "portfolio_profit_factor": _finite(portfolio.get("profit_factor")),
            "portfolio_max_drawdown_pct": _finite(
                portfolio.get("max_drawdown_pct")
            ),
            # v2 = equity theo sự kiện (lệnh chồng thời gian); v1/None = số cũ.
            "portfolio_metrics_version": portfolio.get("portfolio_metrics_version"),
            "portfolio_skipped_by_capacity": portfolio.get("skipped_by_capacity"),
        }

    def research_summary(self) -> Dict[str, Any]:
        from app_dashboard.research import read_summary
        return self._cached(("research",), lambda: read_summary(
            self.database_path, learning=self.learning_config,
            economic=self.economic_trainer.config, policy=self.economic_trainer.lifecycle), ttl=10)

    def learning_summary(self, *, force: bool = False) -> Dict[str, Any]:
        def build() -> Dict[str, Any]:
            raw = self.store.status()
            samples = int(raw.get("samples") or 0)
            funding_samples = int(raw.get("samples_with_funding_snapshot") or 0)
            first_ms = raw.get("labeled_first_ms")
            last_ms = raw.get("labeled_last_ms")
            training_days = None
            if first_ms is not None and last_ms is not None:
                training_days = round(max(0, int(last_ms) - int(first_ms)) / 86_400_000, 2)
            return {
                "bars": int(raw.get("bars") or 0),
                "funding_rows": int(raw.get("funding_rows") or 0),
                "samples": samples,
                "labeled": int(raw.get("labeled") or 0),
                "pending": int(raw.get("pending") or 0),
                "funding_coverage_pct": round(100.0 * funding_samples / samples, 2)
                if samples
                else 0.0,
                "training_days": training_days,
                "label_status": dict(raw.get("label_status") or {}),
                "plan_status": dict(raw.get("plan_status") or {}),
                "last_model_run": self._model_summary(raw.get("last_model_run")),
                "economic_shadow": self.economic_trainer.status(),
                "model_governance": governance_status(self.store,self.economic_trainer.config),
                "forward_trial": trial_status(self.store, self.learning_config.strategy_version,
                    self.economic_trainer.lifecycle.policy_version, self.economic_trainer.config.target_version),
                "paper_recovery": recovery_status(self.store),
                "outcome_factory": self.outcome_factory.status(),
                "execution_lab": load_latest_execution_lab(self.store, self.learning_config.strategy_version),
                "feedback": load_latest_feedback(self.store, self.learning_config.strategy_version),
                "policy_governance": load_latest_policy_governance(
                    self.store, self.learning_config.strategy_version, self.economic_trainer.lifecycle),
                "regime_evaluation": load_latest_regime_evaluation(
                    self.store,
                    str(
                        getattr(
                            self.learning_config,
                            "strategy_version",
                            "unknown-strategy",
                        )
                    ),
                ),
                "entry_policy_lab": load_latest_entry_policy_lab(
                    self.store,
                    str(
                        getattr(
                            self.learning_config,
                            "strategy_version",
                            "unknown-strategy",
                        )
                    ),
                ),
                "exit_policy_lab": load_latest_exit_policy_lab(
                    self.store,
                    str(
                        getattr(
                            self.learning_config,
                            "strategy_version",
                            "unknown-strategy",
                        )
                    ),
                ),
            }

        # Counts/model registry change slowly and should not compete with the
        # scanner every time the browser polls the live positions.
        return self._cached(("learning",), build, ttl=60.0, force=force)

    def tracker_summary(self, *, force: bool = False) -> Dict[str, Any]:
        def build() -> Dict[str, Any]:
            raw = dict(self.tracker.status())
            raw.pop("portfolio", None)
            return raw

        return self._cached(("tracker",), build, ttl=10.0, force=force)

    @staticmethod
    def _training_job_summary(job: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(job, dict):
            return None
        result = job.get("result")
        result = result if isinstance(result, dict) else {}
        candidate = result.get("metrics")
        candidate = candidate if isinstance(candidate, dict) else {}
        candidate = candidate.get("candidate")
        candidate = candidate if isinstance(candidate, dict) else {}
        candidate_economic = candidate.get("economic")
        candidate_economic = (
            candidate_economic if isinstance(candidate_economic, dict) else {}
        )
        candidate_portfolio = candidate_economic.get("portfolio_metrics")
        candidate_portfolio = (
            candidate_portfolio if isinstance(candidate_portfolio, dict) else {}
        )
        active = result.get("active_model_backtest")
        active = active if isinstance(active, dict) else {}
        active_report = active.get("report")
        active_report = active_report if isinstance(active_report, dict) else {}
        active_portfolio = active_report.get("portfolio_metrics")
        active_portfolio = active_portfolio if isinstance(active_portfolio, dict) else {}
        meta = result.get("meta_label_candidate")
        meta = meta if isinstance(meta, dict) else {}
        economic_shadow = result.get("economic_setup_shadow")
        economic_shadow = (
            economic_shadow if isinstance(economic_shadow, dict) else {}
        )
        retest = result.get("retest_plan_backtest")
        retest = retest if isinstance(retest, dict) else {}
        outcome = result.get("outcome_analysis")
        outcome = outcome if isinstance(outcome, dict) else {}
        overall = outcome.get("overall")
        overall = overall if isinstance(overall, dict) else {}
        policy_lab = result.get("exit_policy_lab")
        policy_lab = policy_lab if isinstance(policy_lab, dict) else {}
        selected_policy = policy_lab.get("selected_candidate")
        selected_policy = (
            selected_policy if isinstance(selected_policy, dict) else {}
        )
        entry_lab = result.get("entry_policy_lab")
        entry_lab = entry_lab if isinstance(entry_lab, dict) else {}
        selected_entry = entry_lab.get("selected_candidate")
        if not isinstance(selected_entry, dict):
            selected_entry = entry_lab.get("preview_leader")
        selected_entry = (
            selected_entry if isinstance(selected_entry, dict) else {}
        )
        entry_fill_delta = _finite(entry_lab.get("holdout_fill_rate_delta"))
        entry_utility_delta = _finite(
            entry_lab.get("holdout_utility_delta_r_per_setup")
        )
        if entry_fill_delta is None:
            entry_fill_delta = _finite(
                entry_lab.get("preview_research_fill_rate_delta")
            )
        if entry_utility_delta is None:
            entry_utility_delta = _finite(
                entry_lab.get("preview_research_utility_delta_r_per_setup")
            )
        factory = result.get("outcome_factory")
        factory = factory if isinstance(factory, dict) else {}
        return {
            "job_id": job.get("job_id"),
            "job_type": job.get("job_type"),
            "status": job.get("status"),
            "trigger_source": job.get("trigger_source"),
            "attempt_count": job.get("attempt_count"),
            "scheduled_for_ms": job.get("scheduled_for_ms"),
            "scheduled_for_utc": _iso_ms(job.get("scheduled_for_ms")),
            "started_at_ms": job.get("started_at_ms"),
            "started_at_utc": _iso_ms(job.get("started_at_ms")),
            "finished_at_ms": job.get("finished_at_ms"),
            "finished_at_utc": _iso_ms(job.get("finished_at_ms")),
            "error_message": str(job.get("error_message") or "")[:300] or None,
            "diagnostics": training_diagnostics(job),
            "model_status": result.get("status"),
            "model_reason": result.get("reason") or result.get("decision_reason"),
            "model_run_id": result.get("run_id"),
            "model_promoted": bool(result.get("promoted")),
            "candidate_auc": _finite(candidate.get("auc")),
            "candidate_profit_factor": _finite(candidate_portfolio.get("profit_factor")),
            "active_backtest_status": active.get("status"),
            "active_oos_trades": active_portfolio.get("trades"),
            "active_oos_profit_factor": _finite(active_portfolio.get("profit_factor")),
            "retest_plans": retest.get("plans"),
            "retest_fill_rate_pct": (
                round(float(retest["fill_rate"]) * 100.0, 2)
                if _finite(retest.get("fill_rate")) is not None
                else None
            ),
            "retest_tp_rate_pct": (
                round(float(retest["tp1_rate_after_fill"]) * 100.0, 2)
                if _finite(retest.get("tp1_rate_after_fill")) is not None
                else None
            ),
            "outcome_data_sufficient": bool(outcome.get("data_sufficient")),
            "outcome_filled": overall.get("filled"),
            "meta_status": meta.get("status"),
            "meta_reason": meta.get("reason") or meta.get("decision_reason"),
            "economic_status": economic_shadow.get("status"),
            "economic_reason": economic_shadow.get("reason")
            or economic_shadow.get("decision_reason"),
            "economic_promoted": bool(economic_shadow.get("promoted")),
            "economic_run_id": economic_shadow.get("run_id"),
            "factory_status": factory.get("status"),
            "factory_work_performed": bool(factory.get("work_performed")),
            "factory_generated_samples": factory.get("generated_samples"),
            "factory_generated_plans": factory.get("generated_plans"),
            "factory_elapsed_seconds": _finite(factory.get("elapsed_seconds")),
            "policy_lab_status": policy_lab.get("status"),
            "policy_lab_candidate": selected_policy.get("name"),
            "policy_lab_holdout_delta_r": _finite(
                policy_lab.get("holdout_average_net_r_delta")
            ),
            "entry_lab_status": entry_lab.get("status"),
            "entry_lab_candidate": selected_entry.get("name"),
            "entry_lab_evidence_scope": entry_lab.get("evidence_scope"),
            "entry_lab_utility_delta_r": entry_utility_delta,
            "entry_lab_fill_delta": entry_fill_delta,
            # Giữ các field cũ để dashboard/client alpha.7 không bị vỡ.
            "entry_lab_holdout_utility_delta_r": _finite(
                entry_lab.get("holdout_utility_delta_r_per_setup")
            ),
            "entry_lab_holdout_fill_delta": _finite(
                entry_lab.get("holdout_fill_rate_delta")
            ),
        }

    def automation_summary(self, *, force: bool = False) -> Dict[str, Any]:
        def build() -> Dict[str, Any]:
            current_ms = _now_ms()
            schedule = dict(
                training_schedule_snapshot(
                    self.store, self.learning_config, now_ms=current_ms
                )
            )
            latest_raw = schedule.pop("latest_job", None)
            jobs = [
                summary
                for row in self.store.list_training_jobs(10)
                if (summary := self._training_job_summary(row)) is not None
            ]
            schedule["current_slot_utc"] = _iso_ms(schedule.get("current_slot_ms"))
            schedule["next_run_utc"] = _iso_ms(schedule.get("next_run_ms"))
            schedule["latest_job"] = self._training_job_summary(latest_raw)
            return {"schedule": schedule, "jobs": jobs}

        return self._cached(("automation",), build, ttl=10.0, force=force)

    def account_history(self, limit: int = 50, *, force: bool = False) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))

        def build() -> list[Dict[str, Any]]:
            rows = self.tracker.portfolio.history(safe_limit)
            output = []
            for row in rows:
                item = dict(row)
                item["opened_at_utc"] = _iso_ms(item.get("opened_at_ms"))
                item["closed_at_utc"] = _iso_ms(item.get("closed_at_ms"))
                output.append(item)
            return output

        return self._cached(("history", safe_limit), build, ttl=10.0, force=force)

    def dashboard(
        self,
        *,
        waiting_limit: int = 100,
        position_limit: int = 100,
        history_limit: int = 50,
        force: bool = False,
    ) -> Dict[str, Any]:
        waiting_limit = max(1, min(500, int(waiting_limit)))
        position_limit = max(1, min(500, int(position_limit)))
        history_limit = max(1, min(500, int(history_limit)))

        def build() -> Dict[str, Any]:
            board = self.tracker.active_board(
                waiting_limit=waiting_limit,
                position_limit=position_limit,
            )
            generated_at_ms = _now_ms()
            return {
                "schema_version": API_SCHEMA_VERSION,
                "app_version": APP_VERSION,
                "generated_at_ms": generated_at_ms,
                "generated_at_utc": _iso_ms(generated_at_ms),
                "mode": "paper",
                "read_only": True,
                "refresh_seconds": self.refresh_seconds,
                "board": board,
                "account": dict(board.get("portfolio") or {}),
                "tracker": self.tracker_summary(force=force),
                "learning": self.learning_summary(force=force),
                "automation": self.automation_summary(force=force),
                "history": self.account_history(history_limit, force=force),
            }

        key = ("dashboard", waiting_limit, position_limit, history_limit)
        return self._cached(key, build, force=force)

    def live_board(self) -> Dict[str, Any]:
        """Small display snapshot; never waits on training/history report cache."""
        with self._price_lock:
            now = time.monotonic()
            if self._price_cache and now-self._price_cache[0] < 0.5:
                return copy.deepcopy(self._price_cache[1])
            board = self.tracker.active_board(waiting_limit=100, position_limit=100, lightweight=True)
            value = {'board':board, 'account':dict(board.get('portfolio') or {}),
                     'generated_at_ms':board.get('generated_at_ms', _now_ms()),
                     'refresh_seconds':1, 'read_only':True}
            self._price_cache = (now, value)
            return copy.deepcopy(value)

    def trade_events(self, paper_trade_id: str) -> list[Dict[str, Any]]:
        trade_id = str(paper_trade_id or "").strip()
        if not _TRADE_ID_RE.fullmatch(trade_id):
            raise ValueError("paper_trade_id không hợp lệ")
        return self.tracker.portfolio.enrich_events(self.tracker.events(trade_id))

    def market_chart(self, trade_id: str = '') -> Dict[str, Any]:
        if len(trade_id) > 128:
            raise ValueError('paper_trade_id quá dài')
        return self.observatory.chart(self.live_board()['board'],trade_id)

    def market_benchmark(self) -> Dict[str, Any]:
        with self._chart_lock:
            now = time.monotonic()
            if self._benchmark_cache and now-self._benchmark_cache[0]<30:
                return copy.deepcopy(self._benchmark_cache[1])
            result = self.observatory.benchmark(self.live_board()['account'])
            self._benchmark_cache = (now,result)
            return copy.deepcopy(result)

    def health(self) -> Dict[str, Any]:
        generated_at_ms = _now_ms()
        with self.store._connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return {
            "status": "ok",
            "app_version": APP_VERSION,
            "schema_version": API_SCHEMA_VERSION,
            "generated_at_ms": generated_at_ms,
            "generated_at_utc": _iso_ms(generated_at_ms),
            "database_name": os.path.basename(self.database_path),
            "read_only": True,
        }
