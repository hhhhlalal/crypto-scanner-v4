"""Regime-aware outcome evaluation for paper and historical research data.

Reports keep forward paper evidence and OHLCV historical proxy evidence in
separate buckets.  The module is advisory-only: it cannot mutate a strategy,
trade plan, ranking, paper allocation, or exchange state.
"""

from __future__ import annotations

from learning.labs.lifecycle import annotate_report

import json
import math
import time
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from config import (
    LEARNING,
    OUTCOME_FACTORY,
    REGIME_EVALUATION,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel
from learning.evaluation.outcome_analyzer import (
    FILLED_STATUSES,
    NO_FILL_STATUSES,
    enrich_plan_outcomes,
)
from learning.regime import (
    MARKET_REGIMES,
    TREND_REGIMES,
    VOLATILITY_REGIMES,
    RegimeSnapshot,
    alignment_for_side,
    classify_regime,
    effective_regime_version,
    regime_thresholds,
)
from learning.store import LearningStore


REPORT_VERSION = "regime-evaluation-v1"
TERMINAL_STATUSES = frozenset(FILLED_STATUSES | NO_FILL_STATUSES)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else str(number)
    return value


def _stored_snapshot(row: Dict[str, Any], version: str) -> Optional[RegimeSnapshot]:
    trend = str(row.get("trend_regime") or "")
    volatility = str(row.get("volatility_regime") or "")
    market = str(row.get("market_regime") or "")
    quality = str(row.get("regime_quality") or "")
    if (
        str(row.get("regime_version") or "") != version
        or trend not in TREND_REGIMES
        or volatility not in VOLATILITY_REGIMES
        or market not in MARKET_REGIMES
        or quality not in {"COMPLETE", "PARTIAL", "UNKNOWN"}
    ):
        return None
    return RegimeSnapshot(
        regime_version=version,
        market_regime=market,
        trend_regime=trend,
        volatility_regime=volatility,
        regime_quality=quality,
        regime_alignment=alignment_for_side(trend, row.get("side")),
        combined_regime=f"{trend}__{volatility}",
    )


def attach_regime_tags(frame: pd.DataFrame, config: Any = REGIME_EVALUATION) -> pd.DataFrame:
    """Attach deterministic tags without changing the caller's DataFrame."""
    if frame.empty:
        output = frame.copy()
        for column in (
            "regime_version",
            "market_regime",
            "trend_regime",
            "volatility_regime",
            "regime_quality",
            "regime_alignment",
            "combined_regime",
            "regime_tag_source",
        ):
            if column not in output.columns:
                output[column] = pd.Series(dtype="object")
        return output

    version = effective_regime_version(config)
    tags = []
    for row in frame.to_dict(orient="records"):
        snapshot = _stored_snapshot(row, version)
        source = "stored_snapshot" if snapshot is not None else "feature_reconstruction"
        if snapshot is None:
            snapshot = classify_regime(
                row.get("feature_json", {}), side=row.get("side"), config=config
            )
        record = snapshot.to_dict()
        record["regime_tag_source"] = source
        tags.append(record)
    output = frame.copy().reset_index(drop=True)
    tag_frame = pd.DataFrame.from_records(tags)
    for column in tag_frame.columns:
        output[column] = tag_frame[column]
    return output


def _profit_factor(net: pd.Series) -> Any:
    values = pd.to_numeric(net, errors="coerce").dropna()
    positive = float(values.loc[values > 0].sum())
    negative = float(-values.loc[values < 0].sum())
    if negative > 0:
        return positive / negative
    if positive > 0:
        return "inf"
    return 0.0


def _segment_metrics(frame: pd.DataFrame, config: Any) -> Dict[str, Any]:
    terminal = int(len(frame))
    if not terminal:
        return {
            "terminal_outcomes": 0,
            "filled": 0,
            "sample_gate_passed": False,
            "evidence_status": "empty",
        }
    filled_mask = frame["filled"].astype(bool)
    filled = frame.loc[filled_mask].copy()
    net = pd.to_numeric(filled.get("net_r"), errors="coerce").dropna()
    utility = pd.Series(0.0, index=frame.index, dtype=float)
    if len(filled):
        utility.loc[filled.index] = pd.to_numeric(
            filled.get("net_r"), errors="coerce"
        ).fillna(0.0)
    by_time = (
        frame.assign(utility_r=utility)
        .groupby("event_time_ms", sort=True)["utility_r"]
        .mean()
        .to_numpy(dtype=float)
        if "event_time_ms" in frame.columns
        else utility.to_numpy(dtype=float)
    )
    curve = np.concatenate(([0.0], np.cumsum(by_time)))
    drawdown = curve - np.maximum.accumulate(curve)
    event_times = pd.to_numeric(
        frame.get(
            "event_time_ms", pd.Series(dtype="float64", index=frame.index)
        ),
        errors="coerce",
    ).dropna()
    first_ms = int(event_times.min()) if len(event_times) else None
    last_ms = int(event_times.max()) if len(event_times) else None
    gate = (
        terminal >= int(getattr(config, "min_segment_terminal", 30))
        and len(filled) >= int(getattr(config, "min_segment_filled", 10))
    )
    return {
        "terminal_outcomes": terminal,
        "filled": int(len(filled)),
        "no_fill": int(terminal - len(filled)),
        "fill_rate": float(len(filled) / terminal),
        "positive_net_rate_after_fill": (
            float((net > 0).mean()) if len(net) else 0.0
        ),
        "average_net_r_after_fill": float(net.mean()) if len(net) else None,
        "median_net_r_after_fill": float(net.median()) if len(net) else None,
        "average_utility_r_per_setup": float(utility.mean()),
        "cumulative_utility_r": float(utility.sum()),
        "profit_factor_r": _profit_factor(net),
        "max_drawdown_r": float(drawdown.min()) if len(drawdown) else 0.0,
        "first_ms": first_ms,
        "last_ms": last_ms,
        "span_days": (
            float((last_ms - first_ms) / 86_400_000.0)
            if first_ms is not None and last_ms is not None
            else 0.0
        ),
        "sample_gate_passed": bool(gate),
        "evidence_status": "sufficient" if gate else "descriptive_only",
        "status": {
            str(key): int(value)
            for key, value in frame["plan_status"].value_counts().items()
        },
    }


def _group_metrics(
    frame: pd.DataFrame, column: str, config: Any
) -> Dict[str, Dict[str, Any]]:
    if column not in frame.columns or frame.empty:
        return {}
    return {
        str(key): _segment_metrics(group, config)
        for key, group in frame.groupby(column, dropna=False, sort=True)
    }


def _ranked_extremes(
    segments: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    eligible = []
    for name, metrics in segments.items():
        utility = _finite(metrics.get("average_utility_r_per_setup"))
        if bool(metrics.get("sample_gate_passed")) and utility is not None:
            eligible.append((name, utility))
    eligible.sort(key=lambda item: (item[1], item[0]))
    if not eligible:
        return {
            "eligible_regimes": [],
            "best_regime": None,
            "worst_regime": None,
            "utility_spread_r": None,
        }
    return {
        "eligible_regimes": [name for name, _ in eligible],
        "best_regime": {
            "name": eligible[-1][0],
            "average_utility_r_per_setup": eligible[-1][1],
        },
        "worst_regime": {
            "name": eligible[0][0],
            "average_utility_r_per_setup": eligible[0][1],
        },
        "utility_spread_r": float(eligible[-1][1] - eligible[0][1]),
    }


def regime_breakdown(
    frame: pd.DataFrame,
    cost_model: Optional[CostModel],
    config: Any = REGIME_EVALUATION,
    *,
    already_enriched: bool = False,
) -> Dict[str, Any]:
    """Return stable segmented metrics for terminal plan outcomes."""
    version = effective_regime_version(config)
    source_column = (
        "outcome_source"
        if "outcome_source" in frame.columns
        else "sample_source"
        if "sample_source" in frame.columns
        else None
    )
    provenance = (
        sorted(str(value) for value in frame[source_column].dropna().unique())
        if source_column
        else []
    )
    common = {
        "report_version": REPORT_VERSION,
        "classifier_version": version,
        "advisory_only": True,
        "auto_applied": False,
        "provenance_field": source_column,
        "provenance_values": provenance,
        "minimum_segment_terminal": int(
            getattr(config, "min_segment_terminal", 30)
        ),
        "minimum_segment_filled": int(getattr(config, "min_segment_filled", 10)),
    }
    if frame.empty or "plan_status" not in frame.columns:
        return {
            **common,
            "status": "no_data",
            "terminal_outcomes": 0,
            "filled_outcomes": 0,
            "classification_coverage": {
                "complete": 0,
                "partial": 0,
                "unknown": 0,
                "complete_rate": 0.0,
            },
            "by_market_regime": {},
            "by_trend_regime": {},
            "by_volatility_regime": {},
            "by_alignment": {},
            "by_combined_regime": {},
            "robustness": _ranked_extremes({}),
        }
    if len(provenance) > 1:
        return {
            **common,
            "status": "mixed_provenance_rejected",
            "decision_reason": "split_sources_before_regime_evaluation",
            "terminal_outcomes": 0,
            "filled_outcomes": 0,
            "classification_coverage": {
                "complete": 0,
                "partial": 0,
                "unknown": 0,
                "complete_rate": 0.0,
            },
            "by_market_regime": {},
            "by_trend_regime": {},
            "by_volatility_regime": {},
            "by_alignment": {},
            "by_combined_regime": {},
            "robustness": _ranked_extremes({}),
        }

    valid = frame.loc[frame["plan_status"].isin(TERMINAL_STATUSES)].copy()
    if valid.empty:
        return {**regime_breakdown(pd.DataFrame(), cost_model, config), **common}
    if already_enriched:
        enriched = valid.copy()
        if "filled" not in enriched.columns or "net_r" not in enriched.columns:
            raise ValueError("already_enriched cần cột filled và net_r")
    else:
        if cost_model is None:
            raise ValueError("cost_model là bắt buộc khi frame chưa enrich")
        enriched = enrich_plan_outcomes(valid, cost_model)
    tagged = attach_regime_tags(enriched, config)
    quality = tagged["regime_quality"].value_counts()
    complete = int(quality.get("COMPLETE", 0))
    partial = int(quality.get("PARTIAL", 0))
    unknown = int(quality.get("UNKNOWN", 0))
    market = _group_metrics(tagged, "market_regime", config)
    coverage_source = tagged["regime_tag_source"].value_counts()
    return {
        **common,
        "status": "evaluated",
        "terminal_outcomes": int(len(tagged)),
        "filled_outcomes": int(tagged["filled"].sum()),
        "overall": _segment_metrics(tagged, config),
        "classification_coverage": {
            "complete": complete,
            "partial": partial,
            "unknown": unknown,
            "complete_rate": float(complete / len(tagged)),
            "stored_snapshot": int(coverage_source.get("stored_snapshot", 0)),
            "feature_reconstruction": int(
                coverage_source.get("feature_reconstruction", 0)
            ),
        },
        "by_market_regime": market,
        "by_trend_regime": _group_metrics(tagged, "trend_regime", config),
        "by_volatility_regime": _group_metrics(
            tagged, "volatility_regime", config
        ),
        "by_alignment": _group_metrics(tagged, "regime_alignment", config),
        "by_combined_regime": _group_metrics(tagged, "combined_regime", config),
        "robustness": _ranked_extremes(market),
    }


class RegimeAwareEvaluator:
    """Evaluate active-policy outcomes without mixing evidence provenance."""

    def __init__(
        self,
        store: LearningStore,
        learning_config: Any = LEARNING,
        lifecycle: Any = TRADE_LIFECYCLE,
        config: Any = REGIME_EVALUATION,
        outcome_factory_config: Any = OUTCOME_FACTORY,
    ):
        self.store = store
        self.learning = learning_config
        self.lifecycle = lifecycle
        self.config = config
        self.outcome_factory_config = outcome_factory_config
        self.cost = CostModel(
            float(getattr(learning_config, "fee_bps_per_side", 4.0)),
            float(getattr(learning_config, "slippage_bps_per_side", 2.0)),
            float(getattr(learning_config, "funding_bps_per_8h", 1.0)),
        )

    @property
    def metadata_key(self) -> str:
        strategy = str(getattr(self.learning, "strategy_version", "unknown"))
        return f"regime_evaluation_latest:{strategy}"

    def _paper_frame(self, limit: int) -> pd.DataFrame:
        return self.store.load_paper_trade_outcomes(
            strategy_version=str(getattr(self.learning, "strategy_version", "")),
            policy_version=str(getattr(self.lifecycle, "policy_version", "")),
            include_no_fill=True,
            limit=limit,
        )

    def _historical_frame(self, limit: int) -> pd.DataFrame:
        return self.store.load_plan_outcomes(
            plan_policy_version=str(getattr(self.lifecycle, "policy_version", "")),
            strategy_version=str(getattr(self.learning, "strategy_version", "")),
            sample_source=str(
                getattr(
                    self.outcome_factory_config,
                    "sample_source",
                    "historical_ohlcv_proxy",
                )
            ),
            limit=limit,
        )

    def run(
        self,
        *,
        source: str = "all",
        limit: Optional[int] = None,
        backfill: bool = True,
    ) -> Dict[str, Any]:
        selected_source = str(source or "all").strip().lower()
        if selected_source not in {"all", "paper", "historical"}:
            raise ValueError("source phải là all, paper hoặc historical")
        configured_max = max(
            1, int(getattr(self.config, "max_outcomes_per_source", 5000))
        )
        requested_limit = configured_max if limit is None else max(1, int(limit))
        max_rows = min(configured_max, requested_limit)
        generated_at_ms = _now_ms()
        common = {
            "report_version": REPORT_VERSION,
            "classifier_version": effective_regime_version(self.config),
            "generated_at_ms": generated_at_ms,
            "strategy_version": str(
                getattr(self.learning, "strategy_version", "unknown")
            ),
            "policy_version": str(
                getattr(self.lifecycle, "policy_version", "unknown")
            ),
            "requested_source": selected_source,
            "requested_limit": requested_limit,
            "max_outcomes_per_source": max_rows,
            "limit_clamped": bool(requested_limit > configured_max),
            "advisory_only": True,
            "auto_applied": False,
            "safety": "point_in_time_features_no_filter_no_rerank_no_capital_effect",
            "source_isolation": "paper_forward_never_merged_with_historical_proxy",
            "thresholds": regime_thresholds(self.config),
        }
        if not bool(getattr(self.config, "enabled", True)):
            report = {**common, "status": "disabled", "datasets": {}}
            return self._persist(report)

        backfill_report: Dict[str, Any] = {"skipped": True}
        batch_size = int(getattr(self.config, "backfill_batch_size", 0))
        if backfill and batch_size > 0 and hasattr(self.store, "backfill_regime_tags"):
            backfill_report = self.store.backfill_regime_tags(
                config=self.config,
                strategy_version=str(
                    getattr(self.learning, "strategy_version", "")
                ),
                max_rows=batch_size,
            )

        datasets: Dict[str, Any] = {}
        if selected_source in {"all", "paper"}:
            paper = regime_breakdown(self._paper_frame(max_rows), self.cost, self.config)
            paper.update(
                {
                    "outcome_source": "paper_forward",
                    "research_only": False,
                    "evidence_grade": "forward_observation",
                }
            )
            datasets["paper_forward"] = paper
        if selected_source in {"all", "historical"}:
            historical_source = str(
                getattr(
                    self.outcome_factory_config,
                    "sample_source",
                    "historical_ohlcv_proxy",
                )
            )
            historical = regime_breakdown(
                self._historical_frame(max_rows), self.cost, self.config
            )
            historical.update(
                {
                    "outcome_source": historical_source,
                    "research_only": True,
                    "evidence_grade": "historical_proxy_hypothesis_only",
                }
            )
            datasets["historical_proxy"] = historical

        total = sum(int(item.get("terminal_outcomes") or 0) for item in datasets.values())
        complete = sum(
            int((item.get("classification_coverage") or {}).get("complete") or 0)
            for item in datasets.values()
        )
        report = {
            **common,
            "status": "evaluated" if total else "no_data",
            "decision_reason": (
                "regime_segments_available" if total else "no_terminal_outcomes"
            ),
            "terminal_outcomes_inspected": total,
            "complete_regime_tags": complete,
            "backfill": backfill_report,
            "datasets": datasets,
        }
        return self._persist(report)

    def _persist(self, report: Dict[str, Any]) -> Dict[str, Any]:
        safe = _json_safe(annotate_report(self.store, "regime_evaluation", str(getattr(self.learning, "strategy_version", "unknown")), report))
        requested_source = str(safe.get("requested_source") or "all")
        key = (
            self.metadata_key
            if requested_source == "all"
            else f"{self.metadata_key}:{requested_source}"
        )
        self.store.set_metadata(
            key,
            json.dumps(safe, ensure_ascii=False, sort_keys=True, allow_nan=False),
        )
        return safe


def load_latest_regime_evaluation(
    store: LearningStore, strategy_version: str, *, source: str = "all"
) -> Optional[Dict[str, Any]]:
    selected_source = str(source or "all").strip().lower()
    if selected_source not in {"all", "paper", "historical"}:
        raise ValueError("source phải là all, paper hoặc historical")
    suffix = "" if selected_source == "all" else f":{selected_source}"
    raw = store.get_metadata(
        f"regime_evaluation_latest:{strategy_version}{suffix}"
    )
    if not raw:
        return None
    try:
        decoded = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return annotate_report(store, "regime_evaluation", strategy_version, decoded) if isinstance(decoded, dict) else None
