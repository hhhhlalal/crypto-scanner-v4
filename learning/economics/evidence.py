"""Preregistered inference over paired, funded P9 portfolio ledgers.

The basic moving-block interval is an approximation for a stationary dependent
series, not a guarantee supplied by a sample floor. Concurrent contracts remain
in one daily vector. Probability calibration never substitutes for money gates.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections import defaultdict
from typing import Any

import numpy as np

VERSION = "economic-evidence-v1"
DAY_MS = 86_400_000
DEFAULTS = {"alpha": .05, "min_fills": 200, "min_observation_days": 30,
            "min_blocks": 30, "block_ms": DAY_MS, "bootstrap_block_length": 7,
            "draws": 1000, "seed": 20261013, "max_drawdown_pct": 10,
            "max_cvar_pct": 5}
HASH_FIELDS = ("contract_hash", "config_hash", "engine_hash", "cost_hash")
ROUTING_SCOPE = ("method", "producer_version", "regime", "regime_version",
                 "exchange", "symbol", "timeframe", "routing_engine_hash", "routing_config_hash")


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _integer(value, minimum=0):
    number = _finite(value)
    return int(number) if number is not None and number >= minimum and number == int(number) else None


def cost_fingerprint(report: dict) -> str:
    """Bind the common cost configuration, independent of candidate geometry."""
    from learning.research.economic_portfolio import portfolio_cost_fingerprint
    return portfolio_cost_fingerprint(report.get("effective_configs", {}), report.get("cost_semantics"))


def _thresholds(registration: dict, reasons: list) -> dict:
    thresholds = registration.get("thresholds", {})
    if not isinstance(thresholds, dict):
        reasons.append("invalid_registration:thresholds")
        thresholds = {}
    config = {**DEFAULTS, **thresholds}
    for key, floor in (("min_fills", 200), ("min_blocks", 30), ("draws", 1000),
                       ("bootstrap_block_length", 1), ("seed", 0)):
        value = _integer(config.get(key), floor)
        if value is None or (key == "draws" and value > 100_000):
            reasons.append("invalid_registration:" + key)
            config[key] = DEFAULTS[key]
        else:
            config[key] = value
    alpha = _finite(config.get("alpha"))
    budget = _integer(registration.get("trial_budget", 1), 1)
    if alpha is None or not 0 < alpha <= .05 or budget is None:
        reasons.append("invalid_registration:alpha_or_trial_budget")
        config["adjusted_alpha"] = None
    else:
        config["adjusted_alpha"] = alpha / budget
    for key, floor in (("min_observation_days", 30), ("min_improvement_usdt", 0)):
        value = _finite(config.get(key))
        if value is None or value < floor or (key == "min_improvement_usdt" and value <= 0):
            reasons.append("invalid_registration:" + key)
            config[key] = .000001 if key == "min_improvement_usdt" else floor
        else:
            config[key] = value
    for key, ceiling in (("max_drawdown_pct", 10), ("max_cvar_pct", 5)):
        value = _finite(config.get(key))
        if value is None or not 0 <= value <= ceiling:
            reasons.append("invalid_registration:" + key)
            config[key] = ceiling
        else:
            config[key] = value
    horizon = _integer(registration.get("horizon_ms"), 1)
    if config.get("block_ms") != DAY_MS or horizon is None or horizon > DAY_MS:
        reasons.append("invalid_registration:block_or_horizon")
    return config


def _coverage(coverage, prefix, reasons):
    if not isinstance(coverage, dict):
        reasons.append(prefix + ":ineligible_coverage")
        return
    for reason in coverage.get("blocking_reasons", []):
        reasons.append(prefix + ":" + str(reason))
    if coverage.get("missing_metadata"):
        reasons.append(prefix + ":missing_metadata")
    for key in ("missing_outcomes", "pending_outcomes", "quarantine", "duplicate_opportunities"):
        if coverage.get(key):
            reasons.append(prefix + ":" + key)
    if coverage.get("eligible_for_economic_evidence") is not True:
        reasons.append(prefix + ":ineligible_coverage")


def _branch(branch, name, report, config, reasons):
    if not isinstance(branch, dict):
        reasons.append(name + ":missing_branch")
        return None
    _coverage(branch.get("coverage"), name, reasons)
    metrics = branch.get("metrics", {})
    if not isinstance(metrics, dict):
        reasons.append(name + ":invalid_metrics")
        return None
    ledger = branch.get("ledger")
    if not isinstance(ledger, list) or branch.get("ledger_hash") != canonical_hash(ledger):
        reasons.append(name + ":ledger_integrity")
        return None
    closed, funded, ids, by_day = [], [], set(), defaultdict(lambda: [0.0, 0])
    for row in ledger:
        if not isinstance(row, dict):
            reasons.append(name + ":invalid_ledger_row")
            continue
        trade_id = row.get("paper_trade_id")
        if not trade_id or trade_id in ids:
            reasons.append(name + ":duplicate_or_missing_trade_id")
        ids.add(trade_id)
        status = row.get("allocation_status")
        if status in ("OPEN", "CLOSED"):
            funded.append(row)
            scope = report.get("scope", {})
            if isinstance(scope, dict):
                for label in ("method", "regime"):
                    if scope.get(label) and row.get(label) != scope[label]:
                        reasons.append(name + ":funded_scope_mismatch:" + label)
        if status == "OPEN":
            reasons.append(name + ":unsettled_positions")
        if status != "CLOSED":
            continue
        pnl, gross, cost = (_finite(row.get(key)) for key in
                            ("net_pnl_usdt", "gross_pnl_usdt", "cost_usdt"))
        close = _integer(row.get("close_received_ms"), 1)
        signal = _integer(row.get("signal_time_ms"), 0)
        cutoff = _integer(report.get("as_of_ms"), 1)
        if (pnl is None or gross is None or cost is None or cost < 0 or close is None
                or signal is None or cutoff is None or close < signal or close > cutoff
                or not math.isclose(pnl, gross - cost, rel_tol=1e-8, abs_tol=1e-7)):
            reasons.append(name + ":invalid_funded_settlement")
            continue
        closed.append(row)
        by_day[close // DAY_MS * DAY_MS][0] += pnl
        by_day[close // DAY_MS * DAY_MS][1] += 1
    for key, value in (("funded_fills", len(funded)), ("closed_positions", len(closed)),
                       ("open_positions", len(funded) - len(closed))):
        if metrics.get(key) != value:
            reasons.append(name + ":count_reconciliation:" + key)
    pnl = sum(row["net_pnl_usdt"] for row in closed)
    if _finite(metrics.get("net_pnl_usdt")) is None or not math.isclose(
            metrics["net_pnl_usdt"], pnl, rel_tol=1e-8, abs_tol=1e-7):
        reasons.append(name + ":pnl_reconciliation")
    if len(closed) < config.get("min_fills", 200):
        reasons.append(name + ":insufficient_mature_fills")
    days = _finite(metrics.get("observation_days"))
    if days is None or days < config.get("min_observation_days", 30):
        reasons.append(name + ":insufficient_observation_time")
    for key, limit in (("max_drawdown_pct", "max_drawdown_pct"), ("cvar_95_pct", "max_cvar_pct")):
        value = _finite(metrics.get(key))
        if value is None:
            reasons.append(name + ":missing_tail_or_drawdown:" + key)
        elif value < 0 or value > config.get(limit, DEFAULTS[limit]):
            reasons.append(name + ":risk_limit:" + key)
    initial = _finite(metrics.get("initial_capital_usdt"))
    if initial is None or initial <= 0:
        reasons.append(name + ":invalid_capital")
    curve = branch.get("equity_curve")
    if not isinstance(curve, list) or not curve:
        reasons.append(name + ":missing_equity_curve")
    else:
        peak, mdd = initial or 0, 0.0
        portfolio = report.get("effective_configs", {}).get("portfolio", {})
        for point in curve:
            equity = _finite(point.get("equity_usdt"))
            risk = _finite(point.get("total_open_risk_usdt"))
            margin = _finite(point.get("reserved_margin_usdt"))
            if equity is None or equity <= 0 or point.get("missing_marks") or risk is None or margin is None:
                reasons.append(name + ":missing_equity_or_risk")
                continue
            peak = max(peak, equity)
            mdd = max(mdd, (peak - equity) / peak * 100)
            cap = _finite(portfolio.get("max_total_open_risk_pct"))
            if risk < 0 or margin < 0 or margin > equity or cap is None or risk > equity * cap / 100 + 1e-7:
                reasons.append(name + ":portfolio_risk_or_margin_limit")
        reported = _finite(metrics.get("max_drawdown_pct"))
        if reported is not None and not math.isclose(reported, mdd, abs_tol=1e-6):
            reasons.append(name + ":drawdown_reconciliation")
        stamps = [_integer(point.get("received_ms")) for point in curve]
        if any(stamp is None for stamp in stamps) or stamps != sorted(stamps):
            reasons.append(name + ":invalid_observation_clock")
        elif days is None or not math.isclose(days, (stamps[-1] - stamps[0]) / DAY_MS, abs_tol=1e-6):
            reasons.append(name + ":observation_time_reconciliation")
    funding = branch.get("semantics", {}).get("funding")
    if funded and funding not in ("actual_settlement", "observed_settlement"):
        reasons.append(name + ":missing_actual_funding_settlement")
    return {"pnl": pnl, "days": days, "closed_fills": len(closed), "by_day": dict(by_day),
            "initial": initial}


def _paired(report, reconciled, reasons):
    blocks = report.get("paired_blocks")
    if not isinstance(blocks, list) or not blocks:
        reasons.append("missing_paired_blocks")
        return None, 0
    values, active, previous = [], 0, None
    for row in blocks:
        stamp = _integer(row.get("block_start_ms"))
        if stamp is None or stamp % DAY_MS or (previous is not None and stamp != previous + DAY_MS):
            reasons.append("invalid_or_noncontiguous_paired_blocks")
            return None, 0
        previous = stamp
        pair, counts = [], []
        for name in ("baseline", "candidate"):
            pnl = _finite(row.get(name + "_pnl_usdt"))
            count = _integer(row.get(name + "_settlements"))
            expected = reconciled.get(name, {}).get("by_day", {}).get(stamp, [0., 0])
            if pnl is None or count is None or count != expected[1] or not math.isclose(
                    pnl, expected[0], rel_tol=1e-8, abs_tol=1e-7):
                reasons.append("paired_block_ledger_reconciliation")
                return None, 0
            pair.append(pnl)
            counts.append(count)
        active += int(max(counts) > 0)
        values.append(pair)
    for i, name in enumerate(("baseline", "candidate")):
        if reconciled.get(name) and not math.isclose(sum(row[i] for row in values),
                reconciled[name]["pnl"], abs_tol=1e-7, rel_tol=1e-8):
            reasons.append("paired_blocks_omit_settlements")
    return np.asarray(values, dtype=float), active


def paired_block_interval(values, *, block_length=7, draws=1000, seed=20261013, alpha=.05):
    """One-sided basic moving-block CI for mean daily USDT, paired in every draw."""
    array = np.asarray(values, dtype=float)
    if array.ndim != 2 or array.shape[1] != 2 or not np.isfinite(array).all():
        raise ValueError("Finite paired two-column vectors are required")
    n = len(array)
    if not 1 <= block_length <= n or draws < 1000 or not 0 < alpha <= .05:
        raise ValueError("Invalid locked bootstrap parameters")
    rng = np.random.default_rng(seed)
    chunks = math.ceil(n / block_length)
    offsets = np.arange(block_length)
    boot = np.empty((draws, 2))
    for draw in range(draws):
        starts = rng.integers(0, n - block_length + 1, size=chunks)
        indexes = (starts[:, None] + offsets).ravel()[:n]
        sample = array[indexes]
        boot[draw] = [(sample[:, 1] - sample[:, 0]).mean(), sample[:, 1].mean()]
    observed = np.array([(array[:, 1] - array[:, 0]).mean(), array[:, 1].mean()])
    lower = 2 * observed - np.quantile(boot, 1 - alpha, axis=0)
    return {"method": "basic-moving-block-bootstrap", "estimand": "mean_daily_net_pnl_usdt",
            "one_sided_confidence": 1 - alpha, "adjusted_alpha": alpha,
            "delta_mean_usdt": float(observed[0]), "delta_lower_usdt": float(lower[0]),
            "candidate_mean_usdt": float(observed[1]), "candidate_lower_usdt": float(lower[1]),
            "calendar_blocks": n, "block_length": block_length, "draws": draws, "seed": seed,
            "assumption": "stationary dependent daily paired returns; approximate finite-sample interval"}


def evaluate_economic_evidence(report: dict, registration: dict) -> dict:
    """Reconcile supplied P9 data and evaluate only its preregistered economic gates."""
    reasons = []
    config = _thresholds(registration, reasons)
    if report.get("version") != "economic-portfolio-v1":
        reasons.append("unsupported_economic_report")
    source = report.get("source")
    if source not in ("observed_feed", "prospective_capture"):
        reasons.append("synthetic_or_unknown_source")
    unsigned = {key: value for key, value in report.items() if key != "report_hash"}
    report_hash = canonical_hash(unsigned)
    if report.get("report_hash") != report_hash:
        reasons.append("report_integrity")
    cost_hash = report.get("cost_hash") or cost_fingerprint(report)
    if report.get("cost_hash") is not None and report["cost_hash"] != cost_fingerprint(report):
        reasons.append("cost_configuration_integrity")
    if report.get("config_hash") != canonical_hash(report.get("effective_configs")):
        reasons.append("effective_configuration_integrity")
    fingerprints = {key: report.get(key) for key in HASH_FIELDS}
    fingerprints["cost_hash"] = cost_hash
    for key, value in fingerprints.items():
        if not value or registration.get(key) != value:
            reasons.append("registration_mismatch:" + key)
    if not report.get("cohort_hash") or (registration.get("cohort_hash") is not None
                                        and registration["cohort_hash"] != report.get("cohort_hash")):
        reasons.append("registration_mismatch:cohort_hash")
    scope = registration.get("scope")
    if not isinstance(scope, dict) or not scope or report.get("scope") != scope:
        reasons.append("registration_mismatch:scope")
    start, end = (_integer(registration.get(key), 1) for key in ("window_start_ms", "window_end_ms"))
    as_of = _integer(report.get("as_of_ms"), 1)
    horizon = _integer(registration.get("horizon_ms"), 1)
    if start is None or end is None or end <= start or as_of is None or horizon is None:
        reasons.append("invalid_registered_window")
    elif as_of < end + horizon:
        reasons.append("immature_registered_window")
    if registration.get("stage") in ("holdout", "forward"):
        registered = _integer(registration.get("registered_at_ms"), 1)
        if registered is None or start is None or registered >= start:
            reasons.append("registration_after_window_start")
    _coverage(report.get("coverage"), "cohort", reasons)
    if registration.get("branch_policies") != report.get("branch_policies"):
        reasons.append("registration_mismatch:branch_policies")
    reconciled = {}
    for name in ("baseline", "candidate"):
        value = _branch(report.get("branches", {}).get(name), name, report, config, reasons)
        if value is not None:
            reconciled[name] = value
    if len(reconciled) == 2 and reconciled["baseline"]["initial"] != reconciled["candidate"]["initial"]:
        reasons.append("unequal_initial_capital")
    values, active = _paired(report, reconciled, reasons)
    if start is not None and end is not None:
        blocks = report.get("paired_blocks", [])
        if blocks and (blocks[0].get("block_start_ms") != start // DAY_MS * DAY_MS
                       or blocks[-1].get("block_start_ms") != end // DAY_MS * DAY_MS):
            reasons.append("registered_window_block_coverage")
    if active < config.get("min_blocks", 30):
        reasons.append("insufficient_observed_settlement_blocks")
    if config.get("adjusted_alpha") is not None and config["draws"] * config["adjusted_alpha"] < 20:
        reasons.append("insufficient_bootstrap_tail_resolution")
    if values is not None and len(values) >= 20:
        for i, name in enumerate(("baseline", "candidate")):
            initial = reconciled.get(name, {}).get("initial")
            if initial:
                losses = np.sort(values[:, i] / initial * 100)[:max(1, math.ceil(len(values) * .05))]
                cvar = max(0., -float(losses.mean()))
                reported = _finite(report["branches"][name]["metrics"].get("cvar_95_pct"))
                if reported is None or not math.isclose(cvar, reported, abs_tol=1e-6):
                    reasons.append(name + ":tail_reconciliation")
    ci = None
    if (values is not None and len(values) >= config.get("bootstrap_block_length", 7)
            and "insufficient_bootstrap_tail_resolution" not in reasons
            and not any(reason.startswith("invalid_registration") for reason in reasons)):
        ci = paired_block_interval(values, block_length=config["bootstrap_block_length"],
                                   draws=config["draws"], seed=config["seed"], alpha=config["adjusted_alpha"])
        if ci["delta_lower_usdt"] <= config["min_improvement_usdt"]:
            reasons.append("improvement_ci_below_registered_minimum")
        if ci["candidate_lower_usdt"] <= 0:
            reasons.append("absolute_utility_ci_not_positive")
    else:
        reasons.append("insufficient_or_invalid_bootstrap_data")
    required_stress = registration.get("stress")
    if not isinstance(required_stress, list) or not required_stress:
        reasons.append("missing_preregistered_stress")
    else:
        for requirement in required_stress:
            if not isinstance(requirement, dict):
                reasons.append("invalid_preregistered_stress")
                continue
            matches = [item for item in report.get("stress", []) if all(
                item.get(key) == requirement.get(key) for key in
                ("extra_roundtrip_bps", "latency_ms", "depth_multiplier"))]
            if len(matches) != 1:
                reasons.append("missing_or_duplicate_registered_stress")
                continue
            scenario = matches[0]
            stress_values = {}
            for name in ("baseline", "candidate"):
                value = _branch(scenario.get("branches", {}).get(name), "stress:" + name,
                                report, config, reasons)
                if value is not None:
                    stress_values[name] = value
            if len(stress_values) == 2:
                a, b = stress_values["baseline"], stress_values["candidate"]
                days = b["days"] or 0
                if days <= 0 or b["pnl"] <= 0 or (b["pnl"] - a["pnl"]) / days <= config.get("min_improvement_usdt", math.inf):
                    reasons.append("stress_utility_not_positive_or_improved")
    probability = None
    if registration.get("probability_model"):
        quality = report.get("probability_quality", {})
        probability = quality.get("passed") if isinstance(quality.get("passed"), bool) else None
    reasons = sorted(set(reasons))
    result = {"version": VERSION, "economic_evidence_passed": not reasons,
              "probability_quality_passed": probability,
              "probability_quality_status": "not_applicable" if not registration.get("probability_model") else "reported_separately",
              "paper_ready": False, "blocking_reasons": reasons, "ci": ci, "config": config,
              "counts": {"observed_blocks": active, "calendar_blocks": len(values) if values is not None else 0,
                         **{name + "_closed_fills": value["closed_fills"] for name, value in reconciled.items()}},
              "source": source, "scope": scope, "cohort_hash": report.get("cohort_hash"),
              "report_hash": report_hash, "registration_hash": canonical_hash(registration),
              "validity_ms": registration.get("validity_ms"), **fingerprints}
    result["evidence_id"] = canonical_hash(result)
    return result


def verify_evidence_cell(cell: dict, *, registry=None, now_ms=None) -> dict:
    """Recompute a cell. Only a persisted prospective result can authorize paper."""
    failure = {"valid": False, "paper_ready": False, "economic_evidence_passed": False,
               "blocking_reasons": ["invalid_evidence_cell"]}
    if not isinstance(cell, dict) or not all(isinstance(cell.get(key), dict) for key in
                                           ("report", "registration", "evaluation")):
        return failure
    try:
        evaluated = evaluate_economic_evidence(cell["report"], cell["registration"])
        valid = canonical_hash(evaluated) == canonical_hash(cell["evaluation"])
        reasons = [] if valid else ["evaluation_seal_mismatch"]
        scope = evaluated.get("scope")
        if not isinstance(scope, dict) or any(not scope.get(key) for key in ROUTING_SCOPE):
            reasons.append("routing_scope_incomplete")
        if not evaluated["economic_evidence_passed"]:
            reasons.extend(evaluated["blocking_reasons"])
        ready = False
        if registry is None or not cell.get("forward_reference"):
            reasons.append("verified_prospective_forward_required")
        elif valid and not reasons:
            forward = registry.verify_forward(cell["forward_reference"], expected=evaluated,
                                              now_ms=int(time.time() * 1000) if now_ms is None else now_ms)
            ready = forward.get("valid") is True and forward.get("paper_ready") is True
            reasons.extend(forward.get("blocking_reasons", []))
        return {**evaluated, "valid": valid and "routing_scope_incomplete" not in reasons,
                "paper_ready": ready, "blocking_reasons": sorted(set(reasons))}
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return failure
