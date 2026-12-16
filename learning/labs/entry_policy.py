"""Research-only lab cho chính sách chờ và xác nhận entry.

Lab chỉ dùng paper plan đã kết thúc cùng OHLCV point-in-time trong SQLite.
Các candidate được chọn trên đoạn research cũ hơn; sau purge gap, chỉ đúng
một candidate được mở kết quả holdout. Không có đường code nào tự đổi policy
live, tín hiệu, thứ hạng hoặc vốn paper.
"""

from __future__ import annotations

from learning.labs.lifecycle import annotate_report

import json
import math
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from config import ENTRY_POLICY_LAB, LEARNING, TRADE_LIFECYCLE
from learning.backtest import R_DRAWDOWN_VERSION, CostModel, event_drawdown_r
from learning.storage.data_quality import timeframe_to_milliseconds, timestamp_to_milliseconds
from learning.evaluation.outcome_analyzer import (
    FILLED_STATUSES,
    NO_FILL_STATUSES,
    enrich_plan_outcomes,
)
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_retest_plan


@dataclass(frozen=True)
class EntryPolicyCandidate:
    name: str
    policy_version: str
    require_retest_confirmation: bool
    entry_confirmation_mode: str
    entry_expiry_bars: int
    confirmation_max_bars: int
    partial_tp_r: float
    partial_tp_fraction: float
    break_even_trigger_r: float
    time_stop_bars: int
    time_stop_min_mfe_r: float
    selection_eligible: bool = True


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


def _profit_factor(values: pd.Series) -> Any:
    net = pd.to_numeric(values, errors="coerce").dropna()
    positive = float(net.loc[net > 0].sum())
    negative = float(-net.loc[net < 0].sum())
    if negative > 0:
        return positive / negative
    if positive > 0:
        return "inf"
    return 0.0


def _pf_pass(value: Any, minimum: float) -> bool:
    if value == "inf":
        return True
    number = _finite(value)
    return number is not None and number >= minimum


def _metrics(frame: pd.DataFrame, cost: CostModel) -> Dict[str, Any]:
    """Đo cả chất lượng sau fill và utility trên mọi setup được phát hiện."""
    if frame.empty or "plan_status" not in frame.columns:
        return {
            "plans": 0,
            "terminal_plans": 0,
            "filled": 0,
            "fill_rate": 0.0,
            "average_net_r": None,
            "average_net_r_per_setup": None,
            "profit_factor_r": None,
            "max_drawdown_r": None,
            "span_days": 0.0,
        }

    valid_statuses = FILLED_STATUSES | NO_FILL_STATUSES
    valid = frame.loc[frame["plan_status"].isin(valid_statuses)].copy()
    status = {
        str(key): int(value)
        for key, value in frame["plan_status"].value_counts().items()
    }
    if valid.empty:
        return {
            "plans": int(len(frame)),
            "terminal_plans": 0,
            "filled": 0,
            "fill_rate": 0.0,
            "average_net_r": None,
            "average_net_r_per_setup": None,
            "profit_factor_r": None,
            "max_drawdown_r": None,
            "span_days": 0.0,
            "status": status,
        }

    enriched = enrich_plan_outcomes(valid, cost)
    # Recorded PnL already includes actual partial sizing and settled costs.
    # Replay frames also carry observed_* columns and must never inherit them.
    if "recorded_net_r" in enriched:
        observed = pd.to_numeric(enriched["recorded_net_r"], errors="coerce")
        enriched["net_r"] = observed.where(np.isfinite(observed), enriched["net_r"])
    filled = enriched.loc[enriched["filled"]].copy()
    utility = pd.Series(0.0, index=enriched.index, dtype=float)
    if not filled.empty:
        utility.loc[filled.index] = pd.to_numeric(
            filled["net_r"], errors="coerce"
        ).fillna(0.0)
    no_touch = int((enriched["plan_status"] == "NO_FILL_EXPIRED").sum())
    no_confirmation = int(
        (enriched["plan_status"] == "NO_CONFIRMATION_EXPIRED").sum()
    )
    touched = int(len(filled) + no_confirmation)

    # Lệnh chồng thời gian cùng chịu lỗ: cộng R theo thứ tự thoát. Plan
    # không fill mang 0R nên không đổi đường vốn.
    max_drawdown_r = event_drawdown_r(enriched.assign(utility_r=utility), "utility_r")
    net = pd.to_numeric(filled.get("net_r"), errors="coerce").dropna()
    event_times = pd.to_numeric(
        enriched.get("event_time_ms"), errors="coerce"
    ).dropna()
    first_ms = int(event_times.min()) if len(event_times) else None
    last_ms = int(event_times.max()) if len(event_times) else None
    return {
        "plans": int(len(frame)),
        "terminal_plans": int(len(enriched)),
        "invalid_or_data_gap": int(len(frame) - len(enriched)),
        "filled": int(len(filled)),
        "fill_rate": float(len(filled) / len(enriched)),
        "no_touch": no_touch,
        "no_touch_rate": float(no_touch / len(enriched)),
        "touched_no_confirmation": no_confirmation,
        "touched_no_confirmation_rate": float(no_confirmation / len(enriched)),
        "touch_rate": float(touched / len(enriched)),
        "confirmation_rate_after_touch": (
            float(len(filled) / touched) if touched else 0.0
        ),
        "tp1_rate_after_fill": (
            float((filled["plan_status"] == "TP1").mean())
            if len(filled)
            else 0.0
        ),
        "stop_rate_after_fill": (
            float(
                filled["plan_status"]
                .isin({"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"})
                .mean()
            )
            if len(filled)
            else 0.0
        ),
        "positive_net_rate_after_fill": (
            float((filled["net_r"] > 0).mean()) if len(filled) else 0.0
        ),
        "average_net_r": float(net.mean()) if len(net) else None,
        "median_net_r": float(net.median()) if len(net) else None,
        # Không fill mang utility 0R. Đây là mục tiêu chọn policy chính để
        # tránh tăng fill bằng mọi giá rồi làm expectancy sau fill xấu đi.
        "average_net_r_per_setup": float(utility.mean()),
        "cumulative_net_r": float(utility.sum()),
        "profit_factor_r": _profit_factor(net),
        "max_drawdown_r": max_drawdown_r,
        "max_drawdown_r_version": R_DRAWDOWN_VERSION,
        "first_ms": first_ms,
        "last_ms": last_ms,
        "span_days": (
            float((last_ms - first_ms) / 86_400_000.0)
            if first_ms is not None and last_ms is not None
            else 0.0
        ),
        "average_wait_bars_after_fill": (
            _finite(filled["wait_bars"].mean()) if len(filled) else None
        ),
        "status": status,
    }


def _observed_outcomes(plans: pd.DataFrame) -> pd.DataFrame:
    if plans.empty:
        return plans.copy()
    mapping = {
        "observed_plan_status": "plan_status",
        "observed_net_r": "recorded_net_r",
        "observed_partial_fraction": "partial_fraction_used",
        "observed_plan_r_multiple": "plan_r_multiple",
        "observed_fill_time_ms": "fill_time_ms",
        "observed_actual_entry_price": "actual_entry_price",
        "observed_entry_touch_time_ms": "entry_touch_time_ms",
        "observed_confirmation_time_ms": "confirmation_time_ms",
        "observed_partial_time_ms": "partial_time_ms",
        "observed_wait_bars": "wait_bars",
        "observed_holding_bars": "holding_bars",
        "observed_mfe_pct": "mfe_pct",
        "observed_mae_pct": "mae_pct",
        "observed_mfe_r": "mfe_r",
        "observed_mae_r": "mae_r",
        "observed_outcome_time_ms": "outcome_time_ms",
        "observed_realized_funding_rate_sum_long": (
            "realized_funding_rate_sum_long"
        ),
    }
    frame = plans.rename(columns=mapping).copy()
    exits = []
    for _, row in frame.iterrows():
        outcome = row.get("outcome_time_ms")
        exits.append(
            int(outcome) + timeframe_to_milliseconds(str(row["timeframe"]))
            if pd.notna(outcome)
            else None
        )
    frame["funding_exit_time_ms"] = exits
    return frame


def _diagnostics(metrics: Dict[str, Any]) -> List[str]:
    notes: List[str] = []
    plans = int(metrics.get("terminal_plans") or 0)
    if not plans:
        return ["Chưa có paper outcome terminal của đúng strategy/policy hiện tại."]
    no_touch = float(metrics.get("no_touch_rate") or 0.0)
    no_confirmation = float(metrics.get("touched_no_confirmation_rate") or 0.0)
    touched = int(metrics.get("touched_no_confirmation") or 0) + int(
        metrics.get("filled") or 0
    )
    confirmation_after_touch = float(
        metrics.get("confirmation_rate_after_touch") or 0.0
    )
    fill_rate = float(metrics.get("fill_rate") or 0.0)
    average = _finite(metrics.get("average_net_r"))
    if no_touch >= 0.50:
        notes.append(
            "Nút thắt chính là giá không chạm vùng entry; cần kiểm định thời gian chờ dài hơn trước khi nới xác nhận."
        )
    # Không so tỷ lệ no-confirmation trên toàn bộ setup với no-touch: khi cả
    # hai cùng lớn, phép so đó che mất một gate xác nhận quá chặt. Thước đo
    # đúng ở đây là conversion có điều kiện trên những setup ĐÃ chạm vùng.
    if (
        no_confirmation >= 0.20
        and touched >= 10
        and confirmation_after_touch < 0.25
    ):
        notes.append(
            "Gate xác nhận cũng là nút thắt: dưới 25% setup đã chạm vùng được xác nhận; directional-zone là candidate cần kiểm định."
        )
    if fill_rate < 0.10:
        notes.append(
            "Fill dưới 10%; chưa nên đánh giá TP/SL chỉ từ số lệnh đã khớp rất nhỏ."
        )
    if average is not None and average <= 0:
        notes.append(
            "Expectancy sau fill chưa dương; không được nới entry nếu holdout không giữ được net-R sau phí/funding."
        )
    if not notes:
        notes.append(
            "Chưa có failure mode entry áp đảo; tiếp tục tách research/holdout trước khi đổi policy live."
        )
    return notes


class EntryPolicyLab:
    """A/B policy entry cố định; chỉ phát hành báo cáo advisory."""

    def __init__(
        self,
        store: LearningStore,
        learning_config: Any = LEARNING,
        lifecycle: Any = TRADE_LIFECYCLE,
        config: Any = ENTRY_POLICY_LAB,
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
        return f"entry_policy_lab_latest:{strategy}"

    def _persist(self, report: Dict[str, Any]) -> Dict[str, Any]:
        safe = _json_safe(annotate_report(self.store, "entry_policy", self.learning_config.strategy_version, report))
        self.store.set_metadata(
            self.metadata_key,
            json.dumps(safe, ensure_ascii=False, sort_keys=True, allow_nan=False),
        )
        return safe

    def _candidate(
        self,
        name: str,
        *,
        selection_eligible: bool = True,
        **updates: Any,
    ) -> EntryPolicyCandidate:
        lab_version = str(getattr(self.config, "lab_version", "entry-lab-v1"))
        base_version = str(getattr(self.lifecycle, "policy_version", "policy"))
        values = {
            "name": name,
            "policy_version": f"{base_version}__{lab_version}__{name}",
            "require_retest_confirmation": bool(
                getattr(self.lifecycle, "require_retest_confirmation", True)
            ),
            "entry_confirmation_mode": "directional_midpoint",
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
            "selection_eligible": bool(selection_eligible),
        }
        values.update(updates)
        return EntryPolicyCandidate(**values)

    def baseline_policy(self) -> EntryPolicyCandidate:
        return self._candidate("active_baseline", selection_eligible=False)

    def candidates(self) -> List[EntryPolicyCandidate]:
        """Candidate ít và cố định trước khi xem holdout để hạn chế overfit."""
        expiry = int(getattr(self.lifecycle, "entry_expiry_bars", 8))
        confirmation = int(getattr(self.lifecycle, "confirmation_max_bars", 2))
        return [
            self._candidate(
                "patient_midpoint",
                entry_expiry_bars=max(expiry, 12),
                confirmation_max_bars=max(confirmation, 3),
            ),
            self._candidate(
                "directional_zone",
                entry_confirmation_mode="directional_zone",
            ),
            # Chỉ là trần fill-rate để biết confirmation đang loại bao nhiêu
            # setup. Không bao giờ được chọn vì OHLCV không biết tick path.
            self._candidate(
                "touch_only_upper_bound",
                require_retest_confirmation=False,
                selection_eligible=False,
            ),
        ]

    def _split(self, plans: pd.DataFrame) -> Optional[Dict[str, int]]:
        times = sorted(
            int(value)
            for value in pd.to_numeric(
                plans.get("event_time_ms"), errors="coerce"
            ).dropna().unique()
        )
        if len(times) < 3:
            return None
        fraction = float(getattr(self.config, "research_fraction", 0.70))
        cut_index = min(len(times) - 1, max(1, int(len(times) * fraction)))
        holdout_start = int(times[cut_index])
        purge_ms = 0
        for _, row in plans.iterrows():
            purge_ms = max(
                purge_ms,
                timeframe_to_milliseconds(str(row["timeframe"]))
                * max(1, int(row["tracking_horizon_bars"])),
            )
        return {
            "research_end_ms": holdout_start - purge_ms,
            "holdout_start_ms": holdout_start,
            "purge_ms": purge_ms,
        }

    @staticmethod
    def _slice(
        plans: pd.DataFrame, split: Dict[str, int], segment: str
    ) -> pd.DataFrame:
        event_time = pd.to_numeric(plans.get("event_time_ms"), errors="coerce")
        if segment == "research":
            return plans.loc[event_time <= split["research_end_ms"]].copy()
        return plans.loc[event_time >= split["holdout_start_ms"]].copy()

    def _bar_cache(
        self, plans: pd.DataFrame
    ) -> Dict[Tuple[str, str, str], Dict[int, Dict[str, Any]]]:
        cache: Dict[Tuple[str, str, str], Dict[int, Dict[str, Any]]] = {}
        if plans.empty:
            return cache
        ranges: Dict[Tuple[str, str, str], Tuple[int, int]] = {}
        for key, group in plans.groupby(
            ["exchange", "symbol", "timeframe"], sort=False
        ):
            exchange, symbol, timeframe = (str(value) for value in key)
            interval_ms = timeframe_to_milliseconds(timeframe)
            start_ms = int(group["event_time_ms"].min())
            end_ms = max(
                int(row["event_time_ms"])
                + (max(1, int(row["tracking_horizon_bars"])) - 1) * interval_ms
                for _, row in group.iterrows()
            )
            ranges[(exchange, symbol, timeframe)] = (start_ms, end_ms)

        if hasattr(self.store, "load_bar_ranges"):
            batches = self.store.load_bar_ranges(ranges)
            for key, rows in batches.items():
                cache[key] = {
                    int(row["event_time_ms"]): {
                        "event_time_ms": int(row["event_time_ms"]),
                        "open": float(row["open"]),
                        "high": float(row["high"]),
                        "low": float(row["low"]),
                        "close": float(row["close"]),
                        "volume": float(row["volume"]),
                    }
                    for row in rows
                }
            return cache

        for (exchange, symbol, timeframe), (start_ms, end_ms) in ranges.items():
            bars = self.store.load_bars(
                exchange,
                symbol,
                timeframe,
                start_ms=start_ms,
                end_ms=end_ms,
            )
            indexed: Dict[int, Dict[str, Any]] = {}
            for timestamp, bar in bars.iterrows():
                event_ms = timestamp_to_milliseconds(timestamp)
                indexed[event_ms] = {
                    "event_time_ms": event_ms,
                    "open": float(bar["open"]),
                    "high": float(bar["high"]),
                    "low": float(bar["low"]),
                    "close": float(bar["close"]),
                    "volume": float(bar["volume"]),
                }
            cache[(exchange, symbol, timeframe)] = indexed
        return cache

    def _replay(
        self,
        plans: pd.DataFrame,
        policy: EntryPolicyCandidate,
        cache: Dict[Tuple[str, str, str], Dict[int, Dict[str, Any]]],
    ) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        missing_bars = 0
        for source in plans.to_dict(orient="records"):
            # A nullable SQL integer becomes NaN in a mixed historical frame.
            # Never renew expiry or use the first wick before a known decision.
            if source.get("strategy_type") == "WAVE":
                source["fill_eligible_at_ms"] = max(
                    (int(source[k]) for k in ("fill_eligible_at_ms", "signal_decided_at_ms")
                     if pd.notna(source.get(k))), default=None,
                )
            interval_ms = timeframe_to_milliseconds(str(source["timeframe"]))
            horizon = max(1, int(source["tracking_horizon_bars"]))
            series = cache.get(
                (
                    str(source["exchange"]),
                    str(source["symbol"]),
                    str(source["timeframe"]),
                ),
                {},
            )
            expected = [
                int(source["event_time_ms"]) + index * interval_ms
                for index in range(horizon)
            ]
            future = [series.get(event_ms) for event_ms in expected]
            output = dict(source)
            output["plan_policy_version"] = policy.policy_version
            if any(bar is None for bar in future):
                output["plan_status"] = "DATA_GAP"
                missing_bars += 1
            else:
                result = simulate_retest_plan(
                    source,
                    future,  # type: ignore[arg-type]
                    interval_ms=interval_ms,
                    policy=policy,
                    observation_complete=True,
                )
                output.update(result)
                output["partial_fraction_used"] = policy.partial_tp_fraction
                outcome = result.get("outcome_time_ms")
                output["funding_exit_time_ms"] = (
                    int(outcome) + interval_ms if outcome is not None else None
                )
            records.append(output)
        if records and hasattr(self.store, "_attach_realized_funding"):
            self.store._attach_realized_funding(  # noqa: SLF001
                records, "fill_time_ms", "funding_exit_time_ms"
            )
            # Use the same funding history on both sides of a partial exit.
            spans = [(r, dict(r, until_partial_ms=int(r["partial_time_ms"]) +
                              timeframe_to_milliseconds(r["timeframe"])))
                     for r in records if r.get("strategy_type") == "WAVE"
                     and r.get("partial_time_ms") is not None]
            if spans:
                self.store._attach_realized_funding(
                    [prefix for _, prefix in spans], "fill_time_ms", "until_partial_ms"
                )
                for record, prefix in spans:
                    record["funding_before_partial"] = prefix.get("realized_funding_rate_sum_long")
        frame = pd.DataFrame.from_records(records)
        evaluated = len(records) - missing_bars
        return frame, {
            "source_plans": int(len(records)),
            "evaluated": int(evaluated),
            "data_gap": int(missing_bars),
            "bar_coverage": float(evaluated / len(records)) if records else 0.0,
        }

    @staticmethod
    def _validation_progress(
        observed: Dict[str, Any], minimum_total: int, minimum_days: float
    ) -> Dict[str, Any]:
        terminal = int(observed.get("terminal_plans") or 0)
        days = float(observed.get("span_days") or 0.0)
        return {
            "terminal_outcomes": terminal,
            "required_terminal_outcomes": int(minimum_total),
            "remaining_terminal_outcomes": max(0, int(minimum_total) - terminal),
            "terminal_progress": min(1.0, terminal / max(1, int(minimum_total))),
            "observation_days": days,
            "required_observation_days": float(minimum_days),
            "remaining_observation_days": max(0.0, float(minimum_days) - days),
            "day_progress": min(1.0, days / max(1.0, float(minimum_days))),
        }

    def _early_research_preview(
        self,
        *,
        common: Dict[str, Any],
        plans: pd.DataFrame,
        observed: Dict[str, Any],
        diagnosis: List[str],
        minimum_total: int,
        minimum_days: float,
        full_gate_reason: str,
    ) -> Optional[Dict[str, Any]]:
        """Replay sớm chỉ trên research; holdout không được đọc/chấm.

        Preview giúp phát hiện candidate đáng theo dõi ngay khi dữ liệu forward
        còn non trẻ. Nó không phải OOS evidence và không có đường auto-apply.
        """
        if not bool(getattr(self.config, "preview_enabled", True)):
            return None

        preview_total = int(
            getattr(self.config, "preview_min_total_terminal", 120)
        )
        preview_days = float(
            getattr(self.config, "preview_min_observation_days", 2.0)
        )
        preview_research = int(
            getattr(self.config, "preview_min_research_terminal", 50)
        )
        preview_filled = int(
            getattr(self.config, "preview_min_research_filled", 10)
        )
        preview_requirements = {
            "minimum_total_terminal": preview_total,
            "minimum_observation_days": preview_days,
            "minimum_research_terminal": preview_research,
            "minimum_candidate_research_filled": preview_filled,
        }
        terminal = int(observed.get("terminal_plans") or 0)
        days = float(observed.get("span_days") or 0.0)
        if terminal < preview_total or days < preview_days:
            return None

        split = self._split(plans)
        if split is None:
            return {
                **common,
                "status": "insufficient_data",
                "decision_reason": "early_preview_split_unavailable",
                "full_gate_reason": full_gate_reason,
                "full_validation_progress": self._validation_progress(
                    observed, minimum_total, minimum_days
                ),
                "preview_requirements": preview_requirements,
                "observed_active": observed,
                "diagnostics": diagnosis,
            }

        research_plans = self._slice(plans, split, "research")
        # Chỉ đếm phần mới hơn; tuyệt đối không fetch bar hoặc replay outcome
        # holdout trong nhánh preview.
        holdout_count = int(len(self._slice(plans, split, "holdout")))
        if len(research_plans) < preview_research:
            return {
                **common,
                "status": "insufficient_data",
                "decision_reason": "early_preview_research_too_small_after_purge",
                "full_gate_reason": full_gate_reason,
                "full_validation_progress": self._validation_progress(
                    observed, minimum_total, minimum_days
                ),
                "preview_requirements": preview_requirements,
                "split": {
                    **split,
                    "research_plans": int(len(research_plans)),
                    "holdout_plans_locked": holdout_count,
                    "holdout_locked": True,
                },
                "observed_active": observed,
                "diagnostics": diagnosis,
            }

        research_cache = self._bar_cache(research_plans)
        baseline_frame, baseline_replay = self._replay(
            research_plans, self.baseline_policy(), research_cache
        )
        baseline = _metrics(baseline_frame, self.cost)
        candidate_reports: List[Dict[str, Any]] = []
        for policy in self.candidates():
            frame, replay = self._replay(research_plans, policy, research_cache)
            candidate_reports.append(
                {
                    "name": policy.name,
                    "policy_version": policy.policy_version,
                    "selection_eligible": policy.selection_eligible,
                    "parameters": asdict(policy),
                    "research_replay": replay,
                    "research": _metrics(frame, self.cost),
                }
            )

        eligible = [
            item
            for item in candidate_reports
            if bool(item["selection_eligible"])
            and int(item["research"].get("terminal_plans") or 0)
            >= preview_research
            and int(item["research"].get("filled") or 0) >= preview_filled
            and float(item["research_replay"].get("bar_coverage") or 0.0)
            >= 0.95
            and _finite(item["research"].get("average_net_r_per_setup"))
            is not None
        ]
        leader: Optional[Dict[str, Any]] = None
        utility_delta = None
        fill_delta = None
        if eligible:
            chosen = max(
                eligible,
                key=lambda item: (
                    float(item["research"]["average_net_r_per_setup"]),
                    float(item["research"].get("average_net_r") or -1e9),
                    float(item["research"].get("fill_rate") or 0.0),
                ),
            )
            leader = dict(chosen)
            utility_delta = float(
                chosen["research"]["average_net_r_per_setup"]
            ) - float(baseline.get("average_net_r_per_setup") or 0.0)
            fill_delta = float(chosen["research"].get("fill_rate") or 0.0) - float(
                baseline.get("fill_rate") or 0.0
            )
            leader["research_utility_delta_r_per_setup"] = utility_delta
            leader["research_fill_rate_delta"] = fill_delta

        return {
            **common,
            "status": "research_preview",
            "decision_reason": (
                "early_shadow_hypothesis_available"
                if leader is not None
                else "early_preview_no_candidate_with_enough_fills"
            ),
            "full_gate_reason": full_gate_reason,
            "evidence_scope": "research_only_holdout_locked",
            "evidence_level": "hypothesis_only_not_oos",
            "full_validation_progress": self._validation_progress(
                observed, minimum_total, minimum_days
            ),
            "preview_requirements": preview_requirements,
            "split": {
                **split,
                "research_fraction": float(
                    getattr(self.config, "research_fraction", 0.70)
                ),
                "research_plans": int(len(research_plans)),
                "holdout_plans_locked": holdout_count,
                "holdout_locked": True,
            },
            "observed_active": observed,
            "baseline": {
                "research": baseline,
                "research_replay": baseline_replay,
            },
            "preview_leader": leader,
            "preview_research_utility_delta_r_per_setup": utility_delta,
            "preview_research_fill_rate_delta": fill_delta,
            "candidates": candidate_reports,
            "diagnostics": diagnosis,
            "recommendation": (
                "Đã có giả thuyết dẫn đầu trên research; tiếp tục paper forward-test. Holdout vẫn khóa và policy live không đổi."
                if leader is not None
                else "Đã replay research sớm nhưng chưa candidate nào đủ fill; tiếp tục paper tracking. Holdout vẫn khóa."
            ),
        }

    def run(self) -> Dict[str, Any]:
        generated_at_ms = int(time.time() * 1000)
        strategy_version = str(
            getattr(self.learning_config, "strategy_version", "unknown")
        )
        active_policy_version = str(
            getattr(self.lifecycle, "policy_version", "unknown")
        )
        common = {
            "lab_version": str(
                getattr(self.config, "lab_version", "entry-lab-v1")
            ),
            "generated_at_ms": generated_at_ms,
            "strategy_version": strategy_version,
            "active_policy_version": active_policy_version,
            "source": "paper_tracker_point_in_time_bars",
            "selection_target": "average_net_r_per_setup",
            "advisory_only": True,
            "auto_applied": False,
        }
        if not bool(getattr(self.config, "enabled", True)):
            return self._persist(
                {**common, "status": "disabled", "decision_reason": "lab_disabled"}
            )

        plans = self.store.load_paper_trade_plans(
            strategy_version=strategy_version,
            policy_version=active_policy_version,
            terminal_only=True,
        )
        observed = _metrics(_observed_outcomes(plans), self.cost)
        diagnosis = _diagnostics(observed)
        minimum_total = int(getattr(self.config, "min_total_terminal", 300))
        minimum_days = float(getattr(self.config, "min_observation_days", 30.0))
        terminal_short = int(observed.get("terminal_plans") or 0) < minimum_total
        history_short = float(observed.get("span_days") or 0.0) < minimum_days
        if terminal_short or history_short:
            full_gate_reason = (
                "not_enough_terminal_entry_outcomes"
                if terminal_short
                else "not_enough_entry_observation_days"
            )
            preview = self._early_research_preview(
                common=common,
                plans=plans,
                observed=observed,
                diagnosis=diagnosis,
                minimum_total=minimum_total,
                minimum_days=minimum_days,
                full_gate_reason=full_gate_reason,
            )
            if preview is not None:
                return self._persist(preview)
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": full_gate_reason,
                    "minimum_total_terminal": minimum_total,
                    "minimum_observation_days": minimum_days,
                    "full_validation_progress": self._validation_progress(
                        observed, minimum_total, minimum_days
                    ),
                    "preview_requirements": {
                        "minimum_total_terminal": int(
                            getattr(
                                self.config,
                                "preview_min_total_terminal",
                                120,
                            )
                        ),
                        "minimum_observation_days": float(
                            getattr(
                                self.config,
                                "preview_min_observation_days",
                                2.0,
                            )
                        ),
                    },
                    "observed_active": observed,
                    "diagnostics": diagnosis,
                    "recommendation": (
                        "Tiếp tục paper tracking; preview research sẽ tự chạy sớm trước cổng OOS đầy đủ."
                    ),
                }
            )

        split = self._split(plans)
        if split is None:
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "not_enough_distinct_entry_timestamps",
                    "observed_active": observed,
                    "diagnostics": diagnosis,
                }
            )

        research_plans = self._slice(plans, split, "research")
        holdout_plans = self._slice(plans, split, "holdout")
        min_research_terminal = int(
            getattr(self.config, "min_research_terminal", 120)
        )
        min_holdout_terminal = int(
            getattr(self.config, "min_holdout_terminal", 60)
        )
        if (
            len(research_plans) < min_research_terminal
            or len(holdout_plans) < min_holdout_terminal
        ):
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "entry_split_too_small_after_purge",
                    "split": {
                        **split,
                        "research_plans": int(len(research_plans)),
                        "holdout_plans": int(len(holdout_plans)),
                    },
                    "observed_active": observed,
                    "diagnostics": diagnosis,
                }
            )

        research_cache = self._bar_cache(research_plans)
        baseline_research_frame, baseline_research_replay = self._replay(
            research_plans, self.baseline_policy(), research_cache
        )
        baseline_research = _metrics(baseline_research_frame, self.cost)
        candidate_reports: List[Dict[str, Any]] = []
        candidate_policies: Dict[str, EntryPolicyCandidate] = {}
        min_research_filled = int(
            getattr(self.config, "min_research_filled", 40)
        )
        for policy in self.candidates():
            frame, replay = self._replay(research_plans, policy, research_cache)
            candidate_policies[policy.policy_version] = policy
            candidate_reports.append(
                {
                    "name": policy.name,
                    "policy_version": policy.policy_version,
                    "selection_eligible": policy.selection_eligible,
                    "parameters": asdict(policy),
                    "research_replay": replay,
                    "research": _metrics(frame, self.cost),
                }
            )

        eligible = [
            item
            for item in candidate_reports
            if bool(item["selection_eligible"])
            and int(item["research"].get("terminal_plans") or 0)
            >= min_research_terminal
            and int(item["research"].get("filled") or 0) >= min_research_filled
            and float(item["research_replay"].get("bar_coverage") or 0.0) >= 0.95
            and _finite(item["research"].get("average_net_r_per_setup"))
            is not None
        ]
        if not eligible:
            return self._persist(
                {
                    **common,
                    "status": "insufficient_data",
                    "decision_reason": "not_enough_research_entry_fills",
                    "split": {
                        **split,
                        "research_plans": int(len(research_plans)),
                        "holdout_plans": int(len(holdout_plans)),
                    },
                    "observed_active": observed,
                    "baseline": {
                        "research": baseline_research,
                        "research_replay": baseline_research_replay,
                    },
                    "candidates": candidate_reports,
                    "diagnostics": diagnosis,
                }
            )

        selected = max(
            eligible,
            key=lambda item: (
                float(item["research"]["average_net_r_per_setup"]),
                float(item["research"].get("average_net_r") or -1e9),
                float(item["research"].get("fill_rate") or 0.0),
            ),
        )
        holdout_cache = self._bar_cache(holdout_plans)
        baseline_holdout_frame, baseline_holdout_replay = self._replay(
            holdout_plans, self.baseline_policy(), holdout_cache
        )
        selected_holdout_frame, selected_holdout_replay = self._replay(
            holdout_plans,
            candidate_policies[selected["policy_version"]],
            holdout_cache,
        )
        baseline_holdout = _metrics(baseline_holdout_frame, self.cost)
        selected["holdout"] = _metrics(selected_holdout_frame, self.cost)
        selected["holdout_replay"] = selected_holdout_replay

        research_utility_delta = float(
            selected["research"]["average_net_r_per_setup"]
        ) - float(baseline_research.get("average_net_r_per_setup") or 0.0)
        holdout_utility = _finite(
            selected["holdout"].get("average_net_r_per_setup")
        )
        baseline_holdout_utility = _finite(
            baseline_holdout.get("average_net_r_per_setup")
        )
        holdout_utility_delta = (
            holdout_utility - baseline_holdout_utility
            if holdout_utility is not None
            and baseline_holdout_utility is not None
            else None
        )
        holdout_fill_delta = float(selected["holdout"].get("fill_rate") or 0.0) - float(
            baseline_holdout.get("fill_rate") or 0.0
        )
        selected_average = _finite(selected["holdout"].get("average_net_r"))
        baseline_average = _finite(baseline_holdout.get("average_net_r"))
        filled_expectancy_delta = (
            selected_average - baseline_average
            if selected_average is not None and baseline_average is not None
            else None
        )
        selected_dd = _finite(selected["holdout"].get("max_drawdown_r"))
        baseline_dd = _finite(baseline_holdout.get("max_drawdown_r"))

        min_holdout_filled = int(getattr(self.config, "min_holdout_filled", 20))
        min_fill_lift = float(
            getattr(self.config, "min_holdout_fill_rate_lift", 0.02)
        )
        min_utility = float(
            getattr(self.config, "min_holdout_utility_improvement_r", 0.01)
        )
        max_expectancy_loss = float(
            getattr(
                self.config,
                "max_holdout_filled_expectancy_degradation_r",
                0.05,
            )
        )
        min_pf = float(getattr(self.config, "min_holdout_profit_factor", 1.0))
        dd_tolerance = float(
            getattr(self.config, "max_drawdown_worsening_r", 0.50)
        )
        gates = {
            "research_utility_improved": research_utility_delta > 0,
            "holdout_terminal_sample": int(
                selected["holdout"].get("terminal_plans") or 0
            )
            >= min_holdout_terminal,
            "holdout_filled_sample": int(selected["holdout"].get("filled") or 0)
            >= min_holdout_filled,
            "holdout_bar_coverage": float(
                selected_holdout_replay.get("bar_coverage") or 0.0
            )
            >= 0.95,
            "holdout_fill_rate_lift": holdout_fill_delta >= min_fill_lift,
            "holdout_utility": holdout_utility_delta is not None
            and holdout_utility_delta >= min_utility,
            "holdout_filled_expectancy": selected_average is not None
            and (
                baseline_average is None
                or (
                    filled_expectancy_delta is not None
                    and filled_expectancy_delta >= -max_expectancy_loss
                )
            ),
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
                "decision_reason": (
                    "all_entry_oos_gates_passed"
                    if ready
                    else "failed:" + ",".join(failed)
                ),
                "split": {
                    **split,
                    "research_fraction": float(
                        getattr(self.config, "research_fraction", 0.70)
                    ),
                    "research_plans": int(len(research_plans)),
                    "holdout_plans": int(len(holdout_plans)),
                },
                "observed_active": observed,
                "baseline": {
                    "research": baseline_research,
                    "research_replay": baseline_research_replay,
                    "holdout": baseline_holdout,
                    "holdout_replay": baseline_holdout_replay,
                },
                "selected_candidate": selected,
                "research_utility_delta_r_per_setup": research_utility_delta,
                "holdout_utility_delta_r_per_setup": holdout_utility_delta,
                "holdout_fill_rate_delta": holdout_fill_delta,
                "holdout_filled_expectancy_delta_r": filled_expectancy_delta,
                "gates": gates,
                "thresholds": {
                    "min_total_terminal": minimum_total,
                    "min_observation_days": minimum_days,
                    "min_research_terminal": min_research_terminal,
                    "min_holdout_terminal": min_holdout_terminal,
                    "min_research_filled": min_research_filled,
                    "min_holdout_filled": min_holdout_filled,
                    "min_holdout_fill_rate_lift": min_fill_lift,
                    "min_holdout_utility_improvement_r": min_utility,
                    "max_holdout_filled_expectancy_degradation_r": (
                        max_expectancy_loss
                    ),
                    "min_holdout_profit_factor": min_pf,
                    "max_drawdown_worsening_r": dd_tolerance,
                },
                "candidates": candidate_reports,
                "diagnostics": diagnosis,
                "recommendation": (
                    "Candidate vượt holdout; chỉ đề xuất chạy paper song song, không tự đổi entry live."
                    if ready
                    else "Giữ entry policy hiện tại; candidate chưa tăng fill mà vẫn bảo toàn net-R ngoài mẫu."
                ),
            }
        )


def load_latest_entry_policy_lab(
    store: LearningStore, strategy_version: str
) -> Optional[Dict[str, Any]]:
    raw = store.get_metadata(f"entry_policy_lab_latest:{strategy_version}")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return annotate_report(store, "entry_policy", strategy_version, value) if isinstance(value, dict) else None
