"""Outcome Factory alpha.9: tăng tốc research bằng replay OHLCV có ngân sách.

Factory chạy offline/daily trên nến đã có trong SQLite. Nó không gọi sàn,
không dùng model active để dựng tín hiệu quá khứ và không tác động scanner,
paper account hay policy live. Mọi output đều mang provenance
``historical_ohlcv_proxy`` + ``research_only=1``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from config import (
    ENTRY_POLICY_LAB,
    EXCHANGE,
    LEARNING,
    OUTCOME_FACTORY,
    TIMEFRAMES,
    TRADE_LIFECYCLE,
)
from learning.labs.entry_policy import EntryPolicyLab
from learning.sources.historical import HistoricalFeatureBootstrapper
from learning.store import LearningStore
from learning.storage.data_quality import timeframe_to_milliseconds
from utils.logger import get_logger


log = get_logger("learning.outcome_factory")


def _now_ms() -> int:
    return int(time.time() * 1000)


class OutcomeFactory:
    """Điều phối incremental replay và policy shadow theo cursor mỗi symbol."""

    def __init__(
        self,
        store: LearningStore,
        learning_config: Any = LEARNING,
        config: Any = OUTCOME_FACTORY,
        *,
        exchange: Optional[str] = None,
    ):
        self.store = store
        self.learning_config = learning_config
        self.config = config
        self.exchange = str(exchange or EXCHANGE.exchange_id)

    @property
    def metadata_key(self) -> str:
        return (
            f"outcome_factory_latest:{self.config.factory_version}:"
            f"{self.learning_config.strategy_version}"
        )

    def _eligible_symbols(self) -> List[Dict[str, Any]]:
        required = set(TIMEFRAMES.timeframes)
        grouped: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for row in self.store.list_series(self.exchange):
            grouped.setdefault(str(row["symbol"]), {})[
                str(row["timeframe"])
            ] = row
        output: List[Dict[str, Any]] = []
        for symbol, series in grouped.items():
            if not required.issubset(series):
                continue
            label = series.get(str(self.learning_config.label_timeframe))
            if not label:
                continue
            interval_ms = timeframe_to_milliseconds(
                str(self.learning_config.label_timeframe)
            )
            latest_signal_with_outcome_ms = int(label["last_ms"]) - (
                max(1, int(self.learning_config.label_horizon_bars)) - 1
            ) * interval_ms
            output.append(
                {
                    "symbol": symbol,
                    "latest_signal_with_outcome_ms": latest_signal_with_outcome_ms,
                    "label_bars": int(label["bars"]),
                }
            )
        return output

    def status(self) -> Dict[str, Any]:
        cursors = self.store.load_outcome_factory_cursors(
            factory_version=str(self.config.factory_version),
            strategy_version=str(self.learning_config.strategy_version),
            exchange=self.exchange,
        )
        raw = self.store.get_metadata(self.metadata_key)
        latest_run = None
        if raw:
            try:
                latest_run = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                latest_run = {"status": "invalid_metadata"}
        return {
            "status": "enabled" if bool(self.config.enabled) else "disabled",
            "safety": "research_only_no_live_filter_no_rerank_no_capital_effect",
            "factory_version": str(self.config.factory_version),
            "sample_source": str(self.config.sample_source),
            "strategy_version": str(self.learning_config.strategy_version),
            "auto_run_daily": bool(self.config.auto_run_daily),
            "budget": {
                "max_symbols_per_run": int(self.config.max_symbols_per_run),
                "samples_per_symbol": int(self.config.samples_per_symbol),
                "max_runtime_seconds": int(self.config.max_runtime_seconds),
                "resolve_batch_size": int(self.config.resolve_batch_size),
                "replay_batch_size": int(self.config.replay_batch_size),
            },
            "eligible_symbols": len(self._eligible_symbols()),
            "cursor_symbols": len(cursors),
            "cursor_totals": {
                "examined_events": sum(int(row["examined_events"]) for row in cursors),
                "samples_upserted": sum(int(row["samples_upserted"]) for row in cursors),
                "plans_created": sum(int(row["plans_created"]) for row in cursors),
                "complete_symbols": sum(
                    str(row["last_status"]) == "CAUGHT_UP" for row in cursors
                ),
            },
            "dataset": self.store.outcome_factory_counts(
                str(self.config.sample_source)
            ),
            "latest_run": latest_run,
        }

    def run(
        self,
        *,
        max_symbols: Optional[int] = None,
        samples_per_symbol: Optional[int] = None,
        max_runtime_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not bool(self.config.enabled):
            return self.status()

        symbol_budget = max(
            1,
            int(
                self.config.max_symbols_per_run
                if max_symbols is None
                else max_symbols
            ),
        )
        sample_budget = max(
            1,
            int(
                self.config.samples_per_symbol
                if samples_per_symbol is None
                else samples_per_symbol
            ),
        )
        runtime_budget = max(
            5,
            int(
                self.config.max_runtime_seconds
                if max_runtime_seconds is None
                else max_runtime_seconds
            ),
        )
        started_ms = _now_ms()
        started = time.monotonic()
        deadline = started + runtime_budget

        cursors = {
            str(row["symbol"]): row
            for row in self.store.load_outcome_factory_cursors(
                factory_version=str(self.config.factory_version),
                strategy_version=str(self.learning_config.strategy_version),
                exchange=self.exchange,
            )
        }
        eligible = self._eligible_symbols()
        # Coin chưa có cursor chạy trước, sau đó ưu tiên cursor cũ nhất. Một
        # coin đã caught-up vẫn được xem lại vì DB có thể vừa nhận nến mới.
        eligible.sort(
            key=lambda item: (
                str(item["symbol"]) in cursors,
                int(cursors.get(str(item["symbol"]), {}).get("updated_at_ms") or 0),
                str(item["symbol"]),
            )
        )
        builder = HistoricalFeatureBootstrapper(
            self.store, self.exchange, str(self.learning_config.strategy_version)
        )
        batches: List[Dict[str, Any]] = []
        attempted = 0
        for item in eligible:
            if attempted >= symbol_budget or time.monotonic() >= deadline:
                break
            symbol = str(item["symbol"])
            cursor = cursors.get(symbol) or {}
            batch = builder.build_symbol_batch(
                symbol,
                timeframes=list(TIMEFRAMES.timeframes),
                label_timeframe=str(self.learning_config.label_timeframe),
                stride=max(1, int(self.learning_config.sample_stride_bars)),
                max_samples=sample_budget,
                after_event_time_ms=cursor.get("last_event_time_ms"),
                before_event_time_ms=int(item["latest_signal_with_outcome_ms"]),
                deadline_monotonic=deadline,
                sample_source=str(self.config.sample_source),
            )
            attempted += 1
            batch_dict = batch.as_dict()
            batches.append(batch_dict)
            self.store.upsert_outcome_factory_cursor(
                factory_version=str(self.config.factory_version),
                strategy_version=str(self.learning_config.strategy_version),
                exchange=self.exchange,
                symbol=symbol,
                label_timeframe=str(self.learning_config.label_timeframe),
                last_event_time_ms=batch.last_event_time_ms,
                examined_events=batch.examined_events,
                samples_upserted=batch.samples_upserted,
                plans_created=batch.plans_created,
                last_status="CAUGHT_UP" if batch.complete else "IN_PROGRESS",
            )

        deadline_reached = time.monotonic() >= deadline
        if deadline_reached:
            # Việc dựng mẫu đã dùng hết time budget. Để resolver/replay sang
            # lần chạy kế tiếp thay vì kéo dài maintenance không giới hạn.
            resolution = {
                "selected": 0,
                "resolved": 0,
                "ambiguous": 0,
                "invalid_gap": 0,
                "waiting": 0,
                "skipped": True,
                "reason": "runtime_budget_exhausted",
            }
        else:
            resolution = self.store.resolve_pending(
                int(self.learning_config.label_horizon_bars),
                float(self.learning_config.label_barrier_atr),
                sample_source=str(self.config.sample_source),
                max_samples=int(self.config.resolve_batch_size),
            )
        policy_replays: List[Dict[str, Any]] = []
        # Baseline được ghi ngay lúc resolve; các biến thể cố định sau đây chỉ
        # là shadow experiments và không sửa lifecycle active.
        lab = EntryPolicyLab(
            self.store,
            self.learning_config,
            TRADE_LIFECYCLE,
            ENTRY_POLICY_LAB,
        )
        for policy in lab.candidates():
            if time.monotonic() >= deadline:
                deadline_reached = True
                policy_replays.append(
                    {
                        "name": policy.name,
                        "selection_eligible": bool(policy.selection_eligible),
                        "computed": 0,
                        "skipped": True,
                        "reason": "runtime_budget_exhausted",
                    }
                )
                continue
            replay = self.store.replay_plan_policy(
                int(self.learning_config.label_horizon_bars),
                policy=policy,
                sample_source=str(self.config.sample_source),
                max_compute=int(self.config.replay_batch_size),
            )
            policy_replays.append(
                {
                    "name": policy.name,
                    "selection_eligible": bool(policy.selection_eligible),
                    **replay,
                }
            )

        deadline_reached = deadline_reached or time.monotonic() >= deadline
        elapsed = round(time.monotonic() - started, 3)
        generated_samples = sum(int(row["samples_upserted"]) for row in batches)
        generated_plans = sum(int(row["plans_created"]) for row in batches)
        replayed = sum(int(row["computed"]) for row in policy_replays)
        report = {
            "status": "completed",
            "safety": "research_only_no_live_filter_no_rerank_no_capital_effect",
            "factory_version": str(self.config.factory_version),
            "sample_source": str(self.config.sample_source),
            "strategy_version": str(self.learning_config.strategy_version),
            "started_at_ms": started_ms,
            "finished_at_ms": _now_ms(),
            "elapsed_seconds": elapsed,
            "budget": {
                "max_symbols": symbol_budget,
                "samples_per_symbol": sample_budget,
                "max_runtime_seconds": runtime_budget,
            },
            "eligible_symbols": len(eligible),
            "attempted_symbols": attempted,
            "deadline_reached": deadline_reached,
            "generated_samples": generated_samples,
            "generated_plans": generated_plans,
            "batches": batches,
            "resolution": resolution,
            "policy_replays": policy_replays,
            "work_performed": bool(
                generated_samples
                or generated_plans
                or int(resolution.get("resolved") or 0)
                or replayed
            ),
            "dataset": self.store.outcome_factory_counts(
                str(self.config.sample_source)
            ),
        }
        self.store.set_metadata(
            self.metadata_key,
            json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False),
        )
        log.info(
            f"Outcome Factory: {attempted} symbol, +{generated_samples} sample, "
            f"+{generated_plans} plan, {elapsed}s"
        )
        return report


def load_latest_outcome_factory(
    store: LearningStore,
    learning_config: Any = LEARNING,
    config: Any = OUTCOME_FACTORY,
) -> Optional[Dict[str, Any]]:
    raw = store.get_metadata(
        f"outcome_factory_latest:{config.factory_version}:"
        f"{learning_config.strategy_version}"
    )
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None
