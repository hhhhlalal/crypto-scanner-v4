"""Go/no-go verdict for the latest direction model, from out-of-sample evidence only.

The trainer already stores holdout economics after fees, slippage and funding,
a moving-block bootstrap of expectancy and walk-forward stability. This module
turns those numbers into one verdict a person can act on:

* ``GO``: every gate passes. This means "worth forward paper testing", never
  "trade real money".
* ``NO_GO``: enough funded positions were scored and at least one gate fails.
* ``INSUFFICIENT_DATA``: too few funded positions, active days or scored
  walk-forward windows, or a run written before those inputs existed.

The rules live in ``learning.decision_gate`` so the trainer's promotion path
uses the same verdict.

Nothing here trains, promotes or places orders.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from learning.governance.decision_gate import GateCriteria, _get, evaluate_gate

# v2: verdict comes from learning.decision_gate (capital-limited portfolio,
# registered walk-forward windows, evidence groups). v1 counted every signal as
# traded and scored walk-forward consistency over scored windows only.
REPORT_VERSION = "research-go-no-go-v2"

# One criteria type for report, CLI and trainer.
GoNoGoCriteria = GateCriteria

MEANING = {
    "GO": "Capital-limited portfolio edge after costs on every gate; next step is forward paper testing, not real money.",
    "NO_GO": "No reliable out-of-sample portfolio edge after costs; do not trade this model.",
    "INSUFFICIENT_DATA": (
        "Too few funded positions, active days or scored walk-forward windows to judge, "
        "or the run predates portfolio-gate inputs (reference only); collect more history or retrain."
    ),
}


def evaluate_go_no_go(metrics: Dict[str, Any], criteria: GateCriteria = GateCriteria()) -> Dict[str, Any]:
    """Judge a trainer ``metrics`` dict (as stored in ``model_runs.metrics_json``)."""
    gate = evaluate_gate(metrics, criteria)
    economic = _get(metrics, "candidate", "economic") or {}
    return {
        "version": REPORT_VERSION,
        **gate,
        "meaning": MEANING[gate["verdict"]],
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
    criteria: GateCriteria = GateCriteria(),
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
        lines += ["| Group | Check | Value | Needs | Pass |", "|---|---|---|---|---|"]
        for check in report["checks"]:
            value = "n/a" if check["value"] is None else f"{check['value']:.4g}"
            lines.append(
                f"| {check.get('group', '')} | {check['name']} | {value} | "
                f"{check['rule']} {check['threshold']:.4g} | {'yes' if check['passed'] else 'no'} |"
            )
        lines.append("")
    counts = report.get("counts") or {}
    if any(value is not None for value in counts.values()):
        lines += [
            "Holdout funnel: "
            + ", ".join(f"{key} {int(value) if value is not None else 'n/a'}" for key, value in counts.items()),
            "",
        ]
    if report.get("legacy_inputs"):
        lines += ["This run predates the portfolio gate inputs: reference only.", ""]
    lines += [
        "Portfolio returns are for the capital-limited portfolio (funded positions only), in percent,",
        "after fees, slippage and funding, on data the model never trained on. Passing these gates",
        "does not prove future profit; it only earns a forward paper trial.",
        "",
    ]
    return "\n".join(lines)
