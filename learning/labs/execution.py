"""Bounded daily execution research, separate from the paper ledger."""
from __future__ import annotations

from learning.labs.lifecycle import annotate_report

import json
import time
from dataclasses import asdict, replace
from typing import Any

from config import EXECUTION_LAB, LEARNING, TRADE_LIFECYCLE
from learning.execution.replay import (
    BOOK_WALK_FILL_MODEL, FLAT_FILL_MODEL, ExecutionScenario, funding_lookup_for, load_mark_paths,
    load_paths,
    load_plan_batch, policy_snapshot, replay_execution, summarize,
)


class ExecutionLab:
    def __init__(self, store: Any, learning_config: Any = LEARNING,
                 lifecycle: Any = TRADE_LIFECYCLE, config: Any = EXECUTION_LAB):
        self.store, self.learning, self.lifecycle, self.config = store, learning_config, lifecycle, config

    def run(self, *, limit=None, now_ms=None):
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        cap = min(2000, self.config.max_plans, max(1, int(limit or self.config.max_plans)))
        report = {"report_version": "execution-lab-v1", "generated_at_ms": now,
                  "strategy_version": self.learning.strategy_version,
                  "policy_version": self.lifecycle.policy_version,
                  "advisory_only": True, "auto_applied": False,
                  "source": "paper_forward_execution_proxy", "max_plans": cap,
                  "assumptions": ["signal_book_capacity_proxy_not_fill_book",
                      "latency_in_whole_bars_not_measured_milliseconds",
                      "taker_fees_and_adverse_exit_slippage",
                      "realized_funding_settlements_else_signal_estimate_on_full_notional",
                      "no_queue_or_intrabar_tick_path", "fixed_planned_risk_utility"],
                  "scenarios": {}, "status": "disabled"}
        if self.config.enabled:
            plans = load_plan_batch(self.store, self.learning.strategy_version,
                                    self.lifecycle.policy_version, cap)
            paths = load_paths(self.store, plans, now)
            funding_lookup = funding_lookup_for(self.store)
            base = ExecutionScenario(notional_usdt=self.config.requested_notional_usdt,
                max_snapshot_age_ms=self.config.max_snapshot_age_ms,
                fee_bps_per_side=self.learning.fee_bps_per_side,
                slippage_bps=self.learning.slippage_bps_per_side,
                funding_bps_per_8h=self.learning.funding_bps_per_8h)
            scenarios = [base, replace(base, name="stress", latency_bars=1,
                spread_multiplier=2.0, depth_haircut=0.5, slippage_bps=max(5.0, base.slippage_bps),
                impact_bps_at_cap=8.0)]
            fill_models = {scenario.name: FLAT_FILL_MODEL for scenario in scenarios}
            if getattr(self.config, "book_walk_scenario", False):
                scenarios.append(replace(base, name="book_walk"))
                fill_models["book_walk"] = BOOK_WALK_FILL_MODEL
            leverage = float(getattr(self.config, "liquidation_leverage", 0.0) or 0.0)
            mark_paths = {}
            if leverage > 0:
                scenarios.append(replace(base, name="mark_liquidation"))
                fill_models["mark_liquidation"] = FLAT_FILL_MODEL
                mark_paths = load_mark_paths(self.store, plans, now)
            outputs = {}
            for scenario in scenarios:
                rows = []
                for plan in plans:
                    try:
                        policy = policy_snapshot(plan)
                    except ValueError:
                        rows.append({"plan_status": "UNSUPPORTED_POLICY", "terminal": False})
                        continue
                    liquidation = None
                    if scenario.name == "mark_liquidation":
                        liquidation = {"leverage": leverage,
                            "maintenance_rate": float(self.config.maintenance_margin_rate_pct) / 100.0,
                            "mark_bars": mark_paths.get(plan["paper_trade_id"], [])}
                    rows.append(replay_execution(plan, paths[plan["paper_trade_id"]],
                        policy, scenario, now_ms=now, fill_model=fill_models[scenario.name],
                        funding_lookup=funding_lookup, liquidation=liquidation))
                outputs[scenario.name] = rows
                version = scenario.version
                if fill_models[scenario.name] != FLAT_FILL_MODEL:
                    version = f"{version}:book-walk-v1"
                if scenario.name == "mark_liquidation":
                    version = f"{version}:mark-liquidation-v1:{leverage:g}x"
                report["scenarios"][scenario.name] = {"version": version,
                    "parameters": asdict(scenario), "fill_model": fill_models[scenario.name],
                    **summarize(rows)}
            pairs = [(a, b) for a, b in zip(outputs["conservative"], outputs["stress"])
                     if a["terminal"] and b["terminal"]]
            report.update(status="evaluated" if plans else "no_data", plans=len(plans),
                matched_terminal_plans=len(pairs),
                stress_delta_utility_r=(sum(b["utility_r"] - a["utility_r"] for a, b in pairs) / len(pairs)
                                        if pairs else None))
        report = annotate_report(self.store, "execution", self.learning.strategy_version, report)
        self.store.set_metadata(f"execution_lab_latest:{self.learning.strategy_version}",
                                json.dumps(report, sort_keys=True, allow_nan=False))
        return report


def load_latest_execution_lab(store, strategy_version):
    raw = store.get_metadata(f"execution_lab_latest:{strategy_version}")
    try:
        report = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return annotate_report(store, "execution", strategy_version, report) if isinstance(report, dict) else None
