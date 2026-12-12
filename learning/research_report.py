"""Go/no-go verdict for the latest direction model, from out-of-sample evidence only.

The trainer already stores holdout economics after fees, slippage and funding,
a moving-block bootstrap of expectancy and walk-forward stability. This module
turns those numbers into one verdict a person can act on:

* ``GO``: every gate passes. This means "worth forward paper testing", never
  "trade real money".
* ``NO_GO``: enough trades were scored and at least one gate fails.
* ``INSUFFICIENT_DATA``: too few out-of-sample trades to judge.

Nothing here trains, promotes or places orders.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

REPORT_VERSION = "research-go-no-go-v1"


@dataclass(frozen=True)
class GoNoGoCriteria:
    min_holdout_trades: int = 100
    min_walk_forward_trades: int = 150
    min_holdout_expectancy_pct: float = 0.0
    min_bootstrap_low_pct: float = 0.0
    min_walk_forward_pooled_pct: float = 0.0
    min_fold_consistency: float = 2 / 3
    min_auc: float = 0.53
    max_portfolio_drawdown_pct: float = -20.0


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _get(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _check(name: str, value: Any, threshold: float, *, at_least: bool = True) -> Dict[str, Any]:
    number = _number(value)
    if number is None:
        passed = False
    else:
        passed = number >= threshold if at_least else number <= threshold
    return {
        "name": name,
        "value": number,
        "threshold": threshold,
        "rule": ">=" if at_least else "<=",
        "passed": bool(passed),
    }


def evaluate_go_no_go(metrics: Dict[str, Any], criteria: GoNoGoCriteria = GoNoGoCriteria()) -> Dict[str, Any]:
    """Judge a trainer ``metrics`` dict (as stored in ``model_runs.metrics_json``)."""
    candidate = _get(metrics, "candidate") or {}
    economic = _get(candidate, "economic") or {}
    holdout = _get(economic, "metrics") or {}
    stability = _get(metrics, "walk_forward", "stability") or {}
    expectancy = _get(economic, "robustness", "expectancy") or {}

    holdout_trades = int(_number(holdout.get("trades")) or 0)
    wf_trades = int(_number(stability.get("total_trades")) or 0)
    sample_checks = [
        _check("holdout_trades", holdout_trades, criteria.min_holdout_trades),
        _check("walk_forward_trades", wf_trades, criteria.min_walk_forward_trades),
    ]
    edge_checks = [
        _check("holdout_net_expectancy_pct", holdout.get("average_net_return_pct"),
               criteria.min_holdout_expectancy_pct + 1e-12),
        _check("bootstrap_expectancy_low_pct", expectancy.get("interval_low_pct"),
               criteria.min_bootstrap_low_pct + 1e-12),
        _check("walk_forward_pooled_expectancy_pct", stability.get("pooled_mean_pct"),
               criteria.min_walk_forward_pooled_pct + 1e-12),
        _check("walk_forward_profitable_fold_share", stability.get("consistency_rate"),
               criteria.min_fold_consistency - 1e-9),
        _check("holdout_auc", candidate.get("auc"), criteria.min_auc),
        _check("holdout_portfolio_max_drawdown_pct",
               _get(economic, "portfolio_metrics", "max_drawdown_pct"),
               criteria.max_portfolio_drawdown_pct),
    ]
    checks = sample_checks + edge_checks
    if not all(check["passed"] for check in sample_checks):
        verdict = "INSUFFICIENT_DATA"
    elif all(check["passed"] for check in edge_checks):
        verdict = "GO"
    else:
        verdict = "NO_GO"
    return {
        "version": REPORT_VERSION,
        "verdict": verdict,
        "meaning": {
            "GO": "Out-of-sample edge after costs on every gate; next step is forward paper testing, not real money.",
            "NO_GO": "No reliable out-of-sample edge after costs; do not trade this model.",
            "INSUFFICIENT_DATA": "Too few out-of-sample trades to judge; collect more history first.",
        }[verdict],
        "failed": [check["name"] for check in checks if not check["passed"]],
        "checks": checks,
        "criteria": asdict(criteria),
        "ambiguous_trades": economic.get("ambiguous_trades"),
    }


def latest_direction_run(store: Any, strategy_version: Optional[str] = None) -> Optional[Dict[str, Any]]:
    query = (
        "SELECT run_id, created_at_ms, strategy_version, sample_count, metrics_json, promoted, "
        "decision_reason FROM model_runs WHERE strategy_version NOT LIKE 'meta:%' "
        "AND strategy_version NOT LIKE 'economic:%'"
    )
    params: List[Any] = []
    if strategy_version:
        query += " AND strategy_version=?"
        params.append(strategy_version)
    query += " ORDER BY created_at_ms DESC LIMIT 1"
    with store._connect() as conn:
        row = conn.execute(query, params).fetchone()
    if row is None:
        return None
    run = dict(row)
    try:
        run["metrics"] = json.loads(run.pop("metrics_json"))
    except (TypeError, json.JSONDecodeError):
        run["metrics"] = {}
    return run


def build_research_report(
    store: Any,
    strategy_version: Optional[str] = None,
    criteria: GoNoGoCriteria = GoNoGoCriteria(),
) -> Dict[str, Any]:
    run = latest_direction_run(store, strategy_version)
    if run is None:
        return {
            "version": REPORT_VERSION,
            "verdict": "INSUFFICIENT_DATA",
            "meaning": "No trained model run found; run collect, bootstrap and train first.",
            "failed": ["model_run"],
            "checks": [],
            "criteria": asdict(criteria),
        }
    report = evaluate_go_no_go(run["metrics"], criteria)
    report["run"] = {key: run.get(key) for key in (
        "run_id", "created_at_ms", "strategy_version", "sample_count", "promoted", "decision_reason")}
    report["split"] = _get(run["metrics"], "split")
    return report


def render_markdown(report: Dict[str, Any]) -> str:
    run = report.get("run") or {}
    lines = [
        f"# Research verdict: {report['verdict']}",
        "",
        report["meaning"],
        "",
    ]
    if run:
        lines += [
            f"Model run `{run.get('run_id')}` ({run.get('strategy_version')}), "
            f"{run.get('sample_count')} samples, promoted: {bool(run.get('promoted'))}.",
            "",
        ]
    if report.get("checks"):
        lines += ["| Check | Value | Needs | Pass |", "|---|---|---|---|"]
        for check in report["checks"]:
            value = "n/a" if check["value"] is None else f"{check['value']:.4g}"
            lines.append(
                f"| {check['name']} | {value} | {check['rule']} {check['threshold']:.4g} | "
                f"{'yes' if check['passed'] else 'no'} |"
            )
        lines.append("")
    lines += [
        "All returns are per trade, in percent, after fees, slippage and funding, on data the model",
        "never trained on. Passing these gates does not prove future profit; it only earns a forward",
        "paper trial.",
        "",
    ]
    return "\n".join(lines)
