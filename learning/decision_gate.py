"""One versioned verdict for direction-model evidence, shared by report, CLI and trainer.

Before this module the research report and the trainer promotion path used
different rules, and both counted every signal as if it had been traded. With
four slots and ten simultaneous signals only some signals are funded, and the
funded portfolio can lose while the average signal wins (review case C1).

This gate keeps three groups apart:

* ``evidence``: are the inputs there at all? Registered walk-forward windows,
  share of them actually scored, funded positions, active days and an
  evidence lock (hashes of strategy, config, costs, data and model). A report
  written before these inputs existed only gets ``INSUFFICIENT_DATA``: it is
  reference material, not a verdict.
* ``forecast``: prediction quality (AUC). Necessary, never sufficient.
* ``economic``: money in the capital-limited portfolio after costs: holdout
  portfolio return, block-bootstrap lower bound of the mean *daily* portfolio
  return (flat days included), walk-forward profitable windows counted over
  registered windows, and drawdown.

Verdicts: ``INSUFFICIENT_DATA`` when any evidence check fails, ``GO`` when
every forecast and economic check passes, otherwise ``NO_GO``. ``GO`` means
"may start a forward paper trial", never "trade real money". Nothing here
trains, promotes or places orders.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Optional

GATE_VERSION = "portfolio-gate-v1"
LOCK_FIELDS = ("strategy", "config", "costs", "data", "model")
MIN_PORTFOLIO_METRICS_VERSION = 3


@dataclass(frozen=True)
class GateCriteria:
    # evidence
    min_holdout_positions: int = 100
    min_walk_forward_positions: int = 150
    min_registered_folds: int = 3
    min_fold_coverage: float = 1.0
    min_holdout_active_days: int = 30
    require_evidence_lock: bool = False
    # forecast
    min_auc: float = 0.53
    # economic
    min_holdout_portfolio_return_pct: float = 0.0
    min_daily_bootstrap_low_pct: float = 0.0
    min_holdout_signal_expectancy_pct: float = 0.0
    min_walk_forward_profitable_share: float = 2 / 3
    min_walk_forward_compounded_pct: float = 0.0
    max_portfolio_drawdown_pct: float = -20.0


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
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


def _check(group: str, name: str, value: Any, threshold: float, *, rule: str = ">=") -> Dict[str, Any]:
    number = _number(value)
    if number is None:
        passed = False
    elif rule == ">":
        passed = number > threshold
    else:
        passed = number >= threshold - 1e-12
    return {
        "group": group,
        "name": name,
        "value": number,
        "threshold": float(threshold),
        "rule": rule,
        "passed": bool(passed),
    }


def stable_hash(payload: Any) -> str:
    """sha256 of canonical JSON (sorted keys, no NaN)."""
    text = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha256(path: str) -> Optional[str]:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def frame_sha256(frame: Any, columns: Iterable[str]) -> str:
    """Hash of the evaluation rows: order-independent over the given columns."""
    import pandas as pd

    present = [column for column in columns if column in frame.columns]
    data = frame[present].copy()
    data = data.sort_values(present, kind="mergesort").reset_index(drop=True)
    hashed = pd.util.hash_pandas_object(data, index=False).to_numpy()
    digest = hashlib.sha256()
    digest.update(json.dumps(present).encode("utf-8"))
    digest.update(hashed.tobytes())
    return digest.hexdigest()


def evidence_lock(**hashes: Optional[str]) -> Dict[str, Any]:
    """Bundle the hashes that identify one evaluation. Missing ones stay ``None``."""
    lock = {field: hashes.get(field) for field in LOCK_FIELDS}
    lock["gate_version"] = GATE_VERSION
    lock["complete"] = all(isinstance(lock[field], str) and lock[field] for field in LOCK_FIELDS)
    lock["lock_hash"] = stable_hash({field: lock[field] for field in LOCK_FIELDS})
    return lock


def evaluate_gate(metrics: Dict[str, Any], criteria: GateCriteria = GateCriteria()) -> Dict[str, Any]:
    """Judge a trainer ``metrics`` dict (as stored in ``model_runs.metrics_json``)."""
    metrics = metrics if isinstance(metrics, dict) else {}
    candidate = _get(metrics, "candidate") or {}
    economic = _get(candidate, "economic") or {}
    signals = _get(economic, "metrics") or {}
    portfolio = _get(economic, "portfolio_metrics") or {}
    stability = _get(metrics, "walk_forward", "stability") or {}
    wf_portfolio = _get(stability, "portfolio") or {}
    lock = _get(metrics, "evidence_lock") or {}

    version = _number(portfolio.get("portfolio_metrics_version"))
    legacy = version is None or version < MIN_PORTFOLIO_METRICS_VERSION or not wf_portfolio
    evidence = [
        _check("evidence", "portfolio_metrics_version", version, MIN_PORTFOLIO_METRICS_VERSION),
        _check("evidence", "holdout_funded_positions", portfolio.get("accepted_positions"),
               criteria.min_holdout_positions),
        _check("evidence", "holdout_active_days", portfolio.get("active_days"),
               criteria.min_holdout_active_days),
        _check("evidence", "walk_forward_registered_folds", wf_portfolio.get("registered_folds"),
               criteria.min_registered_folds),
        _check("evidence", "walk_forward_fold_coverage", wf_portfolio.get("fold_coverage"),
               criteria.min_fold_coverage),
        _check("evidence", "walk_forward_funded_positions", wf_portfolio.get("total_positions"),
               criteria.min_walk_forward_positions),
    ]
    if criteria.require_evidence_lock:
        evidence.append(_check(
            "evidence", "evidence_lock_complete",
            1.0 if lock.get("complete") is True and lock.get("gate_version") == GATE_VERSION else 0.0,
            1.0,
        ))
    forecast = [_check("forecast", "holdout_auc", candidate.get("auc"), criteria.min_auc)]
    economic_checks = [
        _check("economic", "holdout_portfolio_return_pct", portfolio.get("cumulative_return_pct"),
               criteria.min_holdout_portfolio_return_pct, rule=">"),
        _check("economic", "holdout_daily_bootstrap_low_pct",
               _get(portfolio, "daily_bootstrap", "interval_low_pct"),
               criteria.min_daily_bootstrap_low_pct, rule=">"),
        _check("economic", "holdout_signal_expectancy_pct", signals.get("average_net_return_pct"),
               criteria.min_holdout_signal_expectancy_pct, rule=">"),
        _check("economic", "walk_forward_profitable_share_registered",
               wf_portfolio.get("profitable_share_registered"),
               criteria.min_walk_forward_profitable_share),
        _check("economic", "walk_forward_compounded_return_pct",
               wf_portfolio.get("compounded_return_pct"),
               criteria.min_walk_forward_compounded_pct, rule=">"),
        _check("economic", "holdout_portfolio_max_drawdown_pct", portfolio.get("max_drawdown_pct"),
               criteria.max_portfolio_drawdown_pct),  # both negative: value >= limit
    ]

    checks = evidence + forecast + economic_checks
    if not all(check["passed"] for check in evidence):
        verdict = "INSUFFICIENT_DATA"
    elif all(check["passed"] for check in forecast + economic_checks):
        verdict = "GO"
    else:
        verdict = "NO_GO"
    return {
        "gate_version": GATE_VERSION,
        "verdict": verdict,
        "legacy_inputs": bool(legacy),
        "failed": [check["name"] for check in checks if not check["passed"]],
        "checks": checks,
        "groups": {
            group: all(check["passed"] for check in checks if check["group"] == group)
            for group in ("evidence", "forecast", "economic")
        },
        "counts": {
            "candidate_signals": _number(portfolio.get("candidate_signals")),
            "accepted_positions": _number(portfolio.get("accepted_positions")),
            "skipped_by_capacity": _number(portfolio.get("skipped_by_capacity")),
            "settlement_events": _number(portfolio.get("settlement_events")),
            "active_days": _number(portfolio.get("active_days")),
            "calendar_days": _number(portfolio.get("calendar_days")),
        },
        "evidence_lock": lock.get("lock_hash"),
        "criteria": asdict(criteria),
    }


def promotion_criteria() -> GateCriteria:
    """Promotion needs the same gate as the report, plus a complete evidence lock."""
    return GateCriteria(require_evidence_lock=True)


def failed_reason(gate: Dict[str, Any]) -> str:
    failed: List[str] = gate.get("failed") or []
    head = failed[0] if failed else "unknown"
    return f"portfolio_gate_{str(gate.get('verdict', 'unknown')).lower()}:{head}"
