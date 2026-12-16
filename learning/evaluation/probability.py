"""P1.2c · probability-evaluation-v1: judge a probability model by calibration
and by the money made in each forecast band, not by accuracy or signal counts.

Each observation is one opportunity with a probability that was known at
signal time, a 0/1 outcome, the realized net result when there is one, and
labels for strategy, version and phase (``research`` or ``forward``). The
report gives, per strategy and version and per phase:

* Brier score, the base-rate Brier score and the skill against it;
* expected calibration error, log loss and the reliability table (forecast
  band, samples, mean forecast, observed rate);
* realized net result per band (count, mean and sum), so a band that is well
  calibrated but loses money is visible;
* how much each figure moved from research to forward.

Accuracy, threshold scores and the number of signals are left out on purpose:
none of them says whether the model makes money.

:func:`decision_impact` compares the decisions of a rule with the decisions
after an ML filter or ranking. When the ML changes no decision its impact is
zero by definition, whatever its scores look like.

Nothing here fits, changes or serves a model.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import numpy as np

from learning.training.regime_calibration import reliability

VERSION = "probability-evaluation-v1"
PHASES = ("research", "forward")
DEFAULT_BINS = 5
MIN_SAMPLES_PER_BIN = 20


def _finite(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _validate(row: Mapping[str, Any]) -> None:
    p, y = row.get("probability"), row.get("outcome")
    if not _finite(p) or not 0 <= p <= 1:
        raise ValueError("probability must be a finite number in [0, 1]")
    if y not in (0, 1) or isinstance(y, bool):
        raise ValueError("outcome must be 0 or 1")
    if row.get("phase") not in PHASES:
        raise ValueError("phase must be research or forward")
    net = row.get("realized_net")
    if net is not None and not _finite(net):
        raise ValueError("realized_net must be finite or None")


def _bands(rows: Sequence[Mapping[str, Any]], bins: int) -> List[Dict[str, Any]]:
    result = []
    for index in range(bins):
        members = [row for row in rows if min(int(row["probability"] * bins), bins - 1) == index]
        if not members:
            continue
        nets = [row["realized_net"] for row in members if row.get("realized_net") is not None]
        result.append({"band": index, "lower": index / bins, "upper": (index + 1) / bins,
                       "samples": len(members),
                       "mean_forecast": float(np.mean([row["probability"] for row in members])),
                       "observed_rate": float(np.mean([row["outcome"] for row in members])),
                       "realized_net_count": len(nets),
                       "realized_net_mean": float(np.mean(nets)) if nets else None,
                       "realized_net_sum": float(np.sum(nets)) if nets else None,
                       "enough_samples": len(members) >= MIN_SAMPLES_PER_BIN})
    return result


def summarize(rows: Sequence[Mapping[str, Any]], bins: int = DEFAULT_BINS) -> Optional[Dict[str, Any]]:
    if not rows:
        return None
    y = [row["outcome"] for row in rows]
    p = [row["probability"] for row in rows]
    calibration = reliability(y, p, bins)
    base = float(np.mean(y))
    base_brier = float(np.mean((base - np.asarray(y, dtype=float)) ** 2))
    nets = [row["realized_net"] for row in rows if row.get("realized_net") is not None]
    return {"samples": len(rows), "base_rate": base,
            "brier": calibration["brier"], "brier_base_rate": base_brier,
            "brier_skill": 1 - calibration["brier"] / base_brier if base_brier > 0 else None,
            "ece": calibration["ece"], "log_loss": calibration["log_loss"],
            "bands": _bands(rows, bins),
            "realized_net_count": len(nets),
            "realized_net_mean": float(np.mean(nets)) if nets else None,
            "realized_net_sum": float(np.sum(nets)) if nets else None}


def _degradation(research: Optional[Mapping[str, Any]], forward: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if research is None or forward is None:
        return None

    def change(key):
        a, b = research.get(key), forward.get(key)
        return b - a if a is not None and b is not None else None

    bands = []
    forward_bands = {band["band"]: band for band in forward["bands"]}
    for band in research["bands"]:
        other = forward_bands.get(band["band"])
        if other is None:
            continue
        bands.append({"band": band["band"],
                      "observed_rate_change": other["observed_rate"] - band["observed_rate"],
                      "realized_net_mean_change": (other["realized_net_mean"] - band["realized_net_mean"]
                                                   if other["realized_net_mean"] is not None
                                                   and band["realized_net_mean"] is not None else None)})
    return {"brier_change": change("brier"), "ece_change": change("ece"),
            "brier_skill_change": change("brier_skill"),
            "realized_net_mean_change": change("realized_net_mean"),
            "bands": bands,
            "reading": "Positive Brier or ECE change, or negative net change, means forward is worse than research."}


def evaluate(rows: Iterable[Mapping[str, Any]], *, bins: int = DEFAULT_BINS,
             net_unit: str = "usdt") -> Dict[str, Any]:
    """Calibration and realized results per strategy, version and phase."""
    if isinstance(bins, bool) or not isinstance(bins, int) or not 1 < bins <= 20:
        raise ValueError("bins must be an integer from 2 to 20")
    groups: Dict[tuple, Dict[str, List[Mapping[str, Any]]]] = defaultdict(lambda: {p: [] for p in PHASES})
    total = 0
    for row in rows:
        _validate(row)
        key = (str(row.get("strategy", "unknown")), str(row.get("version", "unknown")))
        groups[key][row["phase"]].append(row)
        total += 1
    result = []
    for (strategy, version), phases in sorted(groups.items()):
        research, forward = summarize(phases["research"], bins), summarize(phases["forward"], bins)
        result.append({"strategy": strategy, "version": version, "research": research,
                       "forward": forward, "research_to_forward": _degradation(research, forward),
                       "forward_available": forward is not None})
    return {"version": VERSION, "bins": bins, "net_unit": net_unit, "observations": total,
            "min_samples_per_band": MIN_SAMPLES_PER_BIN, "groups": result,
            "excluded_metrics": ["accuracy", "threshold_score", "signal_count"]}


def decision_impact(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Money difference between a rule's decisions and the decisions with ML.

    Each row has ``rule_takes`` and ``ml_takes`` (booleans) and ``realized_net``,
    the opportunity's result if taken (from the trade or its counterfactual
    outcome). Opportunities both take or both skip add nothing. When no
    decision differs, the impact is exactly zero.

    This is per-opportunity accounting. It does not replace the two-account
    replay, which also counts capital that one decision frees for another.
    """
    changed, missing = [], 0
    count = 0
    for row in rows:
        count += 1
        rule, ml = bool(row["rule_takes"]), bool(row["ml_takes"])
        if rule == ml:
            continue
        net = row.get("realized_net")
        if net is None:
            missing += 1
            continue
        if not _finite(net):
            raise ValueError("realized_net must be finite or None")
        changed.append((ml, float(net)))
    added = [net for ml, net in changed if ml]
    dropped = [net for ml, net in changed if not ml]
    if not changed and not missing:
        return {"version": VERSION, "status": "no_decision_change", "impact": 0.0,
                "opportunities": count, "changed_decisions": 0, "added": 0, "dropped": 0,
                "added_net": 0.0, "dropped_net": 0.0, "changed_without_outcome": 0}
    return {"version": VERSION, "status": "decisions_changed" if not missing else "incomplete_outcomes",
            "impact": sum(added) - sum(dropped) if not missing else None,
            "opportunities": count, "changed_decisions": len(changed) + missing,
            "added": len(added), "dropped": len(dropped),
            "added_net": sum(added), "dropped_net": sum(dropped),
            "changed_without_outcome": missing}


def _captured(event: Mapping[str, Any], field: str) -> Optional[float]:
    for source in (event.get("ranking_features") or {}, event.get("metadata") or {}, event):
        if field in source:
            value = source[field]
            return float(value) if _finite(value) and 0 <= value <= 1 else None
    return None


def rows_from_replay(events: Sequence[Mapping[str, Any]], branch: Mapping[str, Any], *,
                     probability_field: str, target: str, phase: str,
                     strategy: str = "unknown", version: str = "unknown") -> Dict[str, Any]:
    """Build observations from one branch of an economic portfolio replay.

    ``target`` is ``fill`` (did a registered setup fill) or
    ``net_profit_if_filled`` (was a filled trade profitable after costs,
    funded or not). ``realized_net`` is the funded trade's net USDT when the
    branch funded it, and ``None`` otherwise, so band money is account money.
    The probability must be captured with the setup at signal time.
    """
    from learning.research import opportunity_accounting

    if target not in ("fill", "net_profit_if_filled"):
        raise ValueError("target must be fill or net_profit_if_filled")
    if phase not in PHASES:
        raise ValueError("phase must be research or forward")
    by_key = {}
    for index, event in enumerate(events):
        if event.get("kind") in ("setup", "opportunity"):
            by_key.setdefault(opportunity_accounting.opportunity_key(event, index), event)
    trades = {row["paper_trade_id"]: row for row in branch["virtual_outcomes"]}
    positions = {row["paper_trade_id"]: row for row in branch["ledger"]}
    rows, skipped = [], defaultdict(int)
    for item in branch["opportunity_accounting"]["opportunities"]:
        trade_id = item.get("paper_trade_id")
        if trade_id is None:
            skipped["not_registered"] += 1
            continue
        trade = trades.get(trade_id, {})
        if target == "fill":
            if item["state"] == "pending_unfilled":
                skipped["outcome_not_known_yet"] += 1
                continue
            outcome = int(trade.get("fill_time_ms") is not None)
        else:
            if trade.get("fill_time_ms") is None:
                skipped["not_filled"] += 1
                continue
            if trade.get("net_r") is None:
                skipped["outcome_not_known_yet"] += 1
                continue
            outcome = int(float(trade["net_r"]) > 0)
        probability = _captured(by_key.get(item["opportunity_id"], {}), probability_field)
        if probability is None:
            skipped["missing_probability"] += 1
            continue
        position = positions.get(trade_id)
        funded = position is not None and position["allocation_status"] == "CLOSED"
        rows.append({"probability": probability, "outcome": outcome, "phase": phase,
                     "strategy": strategy, "version": version,
                     "realized_net": float(position["net_pnl_usdt"]) if funded else None,
                     "opportunity_id": item["opportunity_id"]})
    return {"version": VERSION, "target": target, "probability_field": probability_field,
            "rows": rows, "skipped": dict(sorted(skipped.items()))}
