"""Immutable P10 trials and read-only projections of P9 portfolio evidence."""
from __future__ import annotations

import copy
import json
import math
import re
import time
from pathlib import Path

import numpy as np

from learning.economic_evidence import (
    HASH_FIELDS,
    canonical_hash,
    evaluate_economic_evidence,
)

MAX_COMPACT_BYTES = 2_000_000
MAX_REPORT_BYTES = 64_000_000
STAGES = frozenset(("research", "holdout", "forward"))
STAGE_FIELDS = frozenset(("window_start_ms", "window_end_ms", "contract_hash", "cohort_hash"))
STAGE_METADATA = frozenset(("stage", "registered_at_ms", "parent_registration_hash",
                            "previous_registration_hash", "selection_hash"))


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sealed(value):
    return {"payload": value, "hash": canonical_hash(value)}


def _read(path, *, limit=MAX_COMPACT_BYTES):
    if path.stat().st_size > limit:
        raise ValueError("Registry artifact exceeds bounded read: " + path.name)
    envelope = json.loads(path.read_text(encoding="utf-8"))
    if set(envelope) != {"payload", "hash"} or envelope["hash"] != canonical_hash(envelope["payload"]):
        raise ValueError("Registry artifact integrity failure: " + path.name)
    return envelope["payload"]


def _write_once(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as output:
            output.write(_encode(_sealed(value)))
    except FileExistsError:
        if _read(path, limit=MAX_REPORT_BYTES) != value:
            raise ValueError("Immutable artifact already exists: " + path.name) from None


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        raise ValueError("Unsafe or missing experiment identifier")
    return value


def _timestamp(value, name, *, minimum=1):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError("Invalid locked " + name)
    return value


def _window(spec):
    start = _timestamp(spec.get("window_start_ms"), "window_start_ms")
    end = _timestamp(spec.get("window_end_ms"), "window_end_ms")
    horizon = _timestamp(spec.get("horizon_ms"), "horizon_ms")
    embargo = _timestamp(spec.get("embargo_ms"), "embargo_ms", minimum=0)
    if end <= start:
        raise ValueError("Invalid locked window")
    return start, end, horizon, embargo


def _check_stage_fields(spec, original):
    for key, value in spec.items():
        if key not in STAGE_FIELDS and (key not in original or value != original[key]):
            raise ValueError("Stage cannot edit locked or unknown field: " + key)


class ExperimentRegistry:
    """File-backed locked trials. Failed searches consume the family budget too.

    Reads never create directories. A corrupt artifact is returned as a visible
    blocked entry by list(), rather than silently disappearing from the search.
    capture_recorder is a trusted local reader supplied by the application; a
    caller's self-hashed receipt alone cannot establish prospective provenance.
    """

    def __init__(self, root, *, capture_recorder=None):
        self.root = Path(root).resolve()
        self.capture_recorder = capture_recorder

    def _directory(self, experiment_id):
        return self.root / "experiments" / _id(experiment_id)

    def register(self, spec):
        spec = copy.deepcopy(spec)
        spec.setdefault("embargo_ms", 0)
        _timestamp(spec["embargo_ms"], "embargo_ms", minimum=0)
        family = spec.get("family_id")
        budget = spec.get("trial_budget")
        hypotheses = spec.get("hypotheses")
        if (not isinstance(family, str) or not family or isinstance(budget, bool)
                or not isinstance(budget, int) or not 1 <= budget <= 1000
                or not isinstance(hypotheses, list) or not hypotheses
                or len(set(hypotheses)) != len(hypotheses) or len(hypotheses) > budget
                or spec.get("candidate_id") not in hypotheses or not spec.get("baseline_id")):
            raise ValueError("Preregister a finite family, hypotheses, candidate and trial budget")
        experiment_id = _id(spec.get("experiment_id") or canonical_hash(spec))
        spec["experiment_id"] = experiment_id
        directory = self._directory(experiment_id)
        registration_path = directory / "registration.json"
        if registration_path.exists():
            existing = _read(registration_path)
            requested = {key: value for key, value in spec.items() if key not in ("registered_at_ms", "stage")}
            original = {key: value for key, value in existing.items() if key not in ("registered_at_ms", "stage")}
            if requested != original:
                raise ValueError("Candidate, window and thresholds are immutable")
            return self.get(experiment_id)
        alpha = spec.get("thresholds", {}).get("alpha", .05)
        family_path = self.root / "families" / canonical_hash(family)
        family_spec = {"family_id": family, "hypotheses": hypotheses,
                       "trial_budget": budget, "alpha": alpha, "correction": "bonferroni"}
        _write_once(family_path / "family.json", family_spec)
        reserved = False
        for slot in range(budget):
            path = family_path / f"trial-{slot:04d}.json"
            if path.exists():
                if _read(path).get("experiment_id") == experiment_id:
                    reserved = True
                    break
                continue
            try:
                with path.open("x", encoding="utf-8") as output:
                    output.write(_encode(_sealed({"experiment_id": experiment_id})))
                reserved = True
                break
            except FileExistsError:
                continue
        if not reserved:
            raise ValueError("Preregistered trial budget exhausted; failed trials remain counted")
        spec["experiment_id"] = experiment_id
        spec["registered_at_ms"] = int(time.time() * 1000)
        spec["stage"] = "research"
        _write_once(registration_path, spec)
        return self.get(experiment_id)

    def select_holdout(self, experiment_id, candidate_id):
        directory = self._directory(experiment_id)
        spec = _read(directory / "registration.json")
        if candidate_id != spec.get("candidate_id"):
            raise ValueError("Holdout candidate differs from preregistered candidate")
        path = directory / "selection.json"
        if path.exists():
            selected = _read(path)
            if (selected["candidate_id"] != candidate_id
                    or selected.get("registration_hash") != canonical_hash(spec)):
                raise ValueError("Holdout selection is immutable")
            return selected
        if (directory / "results" / "holdout.json").exists():
            raise ValueError("Holdout already opened")
        selected = {"candidate_id": candidate_id, "selected_at_ms": int(time.time() * 1000),
                    "registration_hash": canonical_hash(spec)}
        _write_once(path, selected)
        return selected

    def _validate_registration(self, experiment_id, stage, *, proposed=None):
        """Check semantic bindings as well as seals, including old saved artifacts.

        get/list remain diagnostic readers. Certification requires explicit safety
        fields; missing legacy bindings are never filled in or rewritten here.
        """
        directory = self._directory(experiment_id)
        original = _read(directory / "registration.json")
        _window(original)
        if original.get("experiment_id") != experiment_id or original.get("stage") != "research":
            raise ValueError("Parent registration identity mismatch")
        registered = _timestamp(original.get("registered_at_ms"), "registered_at_ms")
        family_path = self.root / "families" / canonical_hash(original.get("family_id"))
        family = _read(family_path / "family.json")
        if family != {"family_id": original.get("family_id"), "hypotheses": original.get("hypotheses"),
                      "trial_budget": original.get("trial_budget"), "correction": "bonferroni",
                      "alpha": original.get("thresholds", {}).get("alpha", .05)}:
            raise ValueError("Locked family registration mismatch")
        budget = _timestamp(original.get("trial_budget"), "trial_budget")
        if budget > 1000 or not any(
                path.exists() and _read(path).get("experiment_id") == experiment_id
                for path in (family_path / f"trial-{slot:04d}.json" for slot in range(budget))):
            raise ValueError("Locked trial reservation missing")
        if stage == "research":
            return original
        selected = _read(directory / "selection.json")
        selected_at = _timestamp(selected.get("selected_at_ms"), "selected_at_ms")
        if (selected.get("candidate_id") != original.get("candidate_id")
                or selected.get("registration_hash") != canonical_hash(original)
                or selected_at < registered):
            raise ValueError("Selection parent binding mismatch")
        previous = original
        for current in ("holdout", "forward"):
            registration = (proposed if current == stage and proposed is not None else
                            _read(directory / "stage-registration" / (current + ".json")))
            immutable = set(original) - STAGE_FIELDS - STAGE_METADATA
            if (set(registration) - set(original) - STAGE_FIELDS - STAGE_METADATA
                    or any(key not in registration or registration[key] != original[key] for key in immutable)):
                raise ValueError("Stage cannot edit locked parent fields")
            start, _, _, _ = _window(registration)
            _, previous_end, horizon, embargo = _window(previous)
            stamp = _timestamp(registration.get("registered_at_ms"), "registered_at_ms")
            if (registration.get("stage") != current
                    or registration.get("parent_registration_hash") != canonical_hash(original)
                    or registration.get("previous_registration_hash") != canonical_hash(previous)
                    or registration.get("selection_hash") != canonical_hash(selected)):
                raise ValueError("Stage parent/selection/previous registration binding mismatch")
            if not registration.get("contract_hash"):
                raise ValueError("Lock the future capture contract")
            if stamp < max(selected_at, previous["registered_at_ms"]) or stamp >= start:
                raise ValueError("Stage registration must precede the locked future window")
            if start <= previous_end + horizon + embargo:
                raise ValueError("Stage window must be disjoint after previous outcome horizon and embargo")
            if current == stage:
                return registration
            previous = registration
        raise ValueError("Unknown evaluation stage")

    @staticmethod
    def _validate_result_binding(experiment_id, stage, result, registration):
        registration_hash = canonical_hash(registration)
        if (result.get("experiment_id") != experiment_id or result.get("stage") != stage
                or result.get("registration") != registration
                or result.get("registration_hash") != registration_hash
                or result.get("evaluation", {}).get("registration_hash") != registration_hash
                or result.get("report_hash") != result.get("evaluation", {}).get("report_hash")):
            raise ValueError("Result registration binding mismatch")

    def register_stage(self, experiment_id, stage, spec):
        if stage not in ("holdout", "forward"):
            raise ValueError("Only holdout and forward need a separate future window")
        directory = self._directory(experiment_id)
        original = _read(directory / "registration.json")
        selected = _read(directory / "selection.json")
        now = int(time.time() * 1000)
        spec = copy.deepcopy(spec)
        _check_stage_fields(spec, original)
        existing_path = directory / "stage-registration" / (stage + ".json")
        if existing_path.exists():
            existing = self._validate_registration(experiment_id, stage)
            if any(existing.get(key) != value for key, value in spec.items()
                   if key not in ("registered_at_ms", "stage")):
                raise ValueError("Stage registration is immutable")
            return existing
        start, end = spec.get("window_start_ms"), spec.get("window_end_ms")
        if (isinstance(start, bool) or not isinstance(start, int) or start <= now
                or isinstance(end, bool) or not isinstance(end, int) or end <= start):
            raise ValueError("Stage registration must precede the locked future window")
        previous = (original if stage == "holdout" else
                    self._validate_registration(experiment_id, "holdout"))
        merged = {**original, **spec, "stage": stage, "registered_at_ms": now,
                  "parent_registration_hash": canonical_hash(original),
                  "previous_registration_hash": canonical_hash(previous),
                  "selection_hash": canonical_hash(selected)}
        # A future feed cannot have a known realized dataset hash at registration.
        if "cohort_hash" not in spec:
            merged.pop("cohort_hash", None)
        if not merged.get("contract_hash"):
            raise ValueError("Lock the future capture contract")
        self._validate_registration(experiment_id, stage, proposed=merged)
        _write_once(directory / "stage-registration" / (stage + ".json"), merged)
        return merged

    def register_forward(self, experiment_id, spec):
        return self.register_stage(experiment_id, "forward", spec)

    def evaluate(self, experiment_id, report, *, stage="research"):
        if stage not in STAGES:
            raise ValueError("Unknown evaluation stage")
        directory = self._directory(experiment_id)
        registration = self._validate_registration(experiment_id, stage)
        evaluation = evaluate_economic_evidence(report, registration)
        status = "passed" if evaluation["economic_evidence_passed"] else "blocked"
        compact = {"experiment_id": experiment_id, "stage": stage, "registration": registration,
                   "registration_hash": canonical_hash(registration), "report_hash": evaluation["report_hash"],
                   "evaluation": evaluation, "status": status,
                   "metrics": {name: report.get("branches", {}).get(name, {}).get("metrics", {})
                               for name in ("baseline", "candidate")},
                   "ledger_hashes": {name: report.get("branches", {}).get(name, {}).get("ledger_hash")
                                     for name in ("baseline", "candidate")}}
        result_path = directory / "results" / (stage + ".json")
        if result_path.exists():
            existing = _read(result_path)
            self._validate_result_binding(experiment_id, stage, existing, registration)
            if existing != compact:
                raise ValueError("Holdout/result is immutable and cannot be reopened with changed data")
            return {**existing, "report": _read(directory / "raw" / (stage + ".json"), limit=MAX_REPORT_BYTES)}
        _write_once(directory / "raw" / (stage + ".json"), report)
        _write_once(result_path, compact)
        return {**compact, "report": copy.deepcopy(report)}

    def get(self, experiment_id, *, include_reports=False):
        directory = self._directory(experiment_id)
        registration = _read(directory / "registration.json")
        result = {"experiment_id": experiment_id, "registration": registration,
                  "registration_hash": canonical_hash(registration), "results": {}, "stages": {}}
        for stage in sorted(STAGES):
            path = directory / "results" / (stage + ".json")
            if path.exists():
                item = _read(path)
                if include_reports:
                    item["report"] = _read(directory / "raw" / (stage + ".json"), limit=MAX_REPORT_BYTES)
                result["results"][stage] = item
            path = directory / "stage-registration" / (stage + ".json")
            if path.exists():
                result["stages"][stage] = _read(path)
        return result

    def list(self, *, limit=100):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("Bound registry results to 1..1000")
        base = self.root / "experiments"
        if not base.exists():
            return []
        output = []
        for directory in sorted(base.iterdir(), key=lambda path: path.name)[:limit]:
            if not directory.is_dir():
                continue
            try:
                output.append(self.get(directory.name))
            except (ValueError, OSError, TypeError, KeyError, json.JSONDecodeError) as error:
                output.append({"experiment_id": directory.name, "status": "blocked",
                               "blocking_reasons": ["registry_integrity:" + type(error).__name__]})
        return output

    def summaries(self, *, limit=100):
        return self.list(limit=limit)

    def verify_forward(self, reference, *, expected, now_ms=None):
        reasons = []
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        try:
            if not isinstance(reference, dict) or reference.get("stage") != "forward":
                raise ValueError("An explicit persisted forward reference is required")
            experiment = self.get(reference["experiment_id"], include_reports=True)
            result = experiment["results"]["forward"]
            holdout = experiment["results"]["holdout"]
            historical = experiment["results"].get("research")
            for stage, item in (("holdout", holdout), ("forward", result), ("research", historical)):
                if item is not None:
                    locked = self._validate_registration(reference["experiment_id"], stage)
                    self._validate_result_binding(reference["experiment_id"], stage, item, locked)
                    if evaluate_economic_evidence(item["report"], locked) != item["evaluation"]:
                        raise ValueError("Saved result integrity mismatch")
            if expected.get("evidence_id") not in {
                    item["evaluation"].get("evidence_id") for item in (holdout, historical) if item}:
                reasons.append("historical_evidence_not_registered_with_forward_trial")
            if not holdout["evaluation"].get("economic_evidence_passed"):
                reasons.append("passing_locked_holdout_required")
            holdout_report = holdout["report"]
            if evaluate_economic_evidence(holdout_report, holdout["registration"]) != holdout["evaluation"]:
                reasons.append("holdout_result_integrity")
            report, registration = result["report"], result["registration"]
            recomputed = evaluate_economic_evidence(report, registration)
            if recomputed != result["evaluation"] or reference.get("report_hash") != recomputed["report_hash"]:
                reasons.append("forward_result_integrity")
            if not recomputed["economic_evidence_passed"]:
                reasons.extend(recomputed["blocking_reasons"])
            for key in (*HASH_FIELDS, "scope"):
                # Future contract/cohort differs; capture contract stays stage-locked.
                if key == "contract_hash":
                    continue
                if expected.get(key) != recomputed.get(key):
                    reasons.append("forward_binding_mismatch:" + key)
            end, horizon = registration["window_end_ms"], registration["horizon_ms"]
            if (registration.get("stage") != "forward" or registration["registered_at_ms"] >= registration["window_start_ms"]
                    or now_ms < end + horizon or report.get("source") != "prospective_capture"):
                reasons.append("forward_not_prospective_or_mature")
            proof = report.get("capture_proof")
            if not isinstance(proof, dict) or self.capture_recorder is None:
                reasons.append("trusted_capture_verification_required")
            else:
                from learning.market_router import verify_capture_receipt
                verified = verify_capture_receipt(proof, recorder=self.capture_recorder)
                if verified.get("valid") is not True:
                    reasons.extend(verified.get("blocking_reasons", ["capture_integrity"]))
                if (proof.get("status") != "complete" or not proof.get("decision_count")
                        or proof.get("missing_capture") != 0 or proof.get("late_capture") != 0
                        or proof.get("start_ms") != registration["window_start_ms"]
                        or proof.get("end_ms") != registration["window_end_ms"]):
                    reasons.append("incomplete_registered_capture")
                bounds = proof.get("event_window_bounds", {})
                if (not isinstance(bounds, dict) or not isinstance(bounds.get("min_ms"), int)
                        or not isinstance(bounds.get("max_ms"), int)
                        or not registration["window_start_ms"] <= bounds["min_ms"] <= bounds["max_ms"] <= end):
                    reasons.append("capture_outside_registered_window")
            validity = expected.get("validity_ms")
            if (not isinstance(validity, dict) or not isinstance(validity.get("start_ms"), int)
                    or not isinstance(validity.get("end_ms"), int)
                    or not validity["start_ms"] <= now_ms <= validity["end_ms"]):
                reasons.append("outside_registered_validity")
            return {**recomputed, "valid": not reasons, "paper_ready": not reasons,
                    "blocking_reasons": sorted(set(reasons))}
        except (ValueError, OSError, KeyError, TypeError, ImportError):
            return {"valid": False, "paper_ready": False,
                    "blocking_reasons": ["invalid_or_missing_forward_artifact"]}


def build_matrix(experiments):
    """Project stored P9 numbers, preserving missing cells and blocked trials."""
    rows = []
    for experiment in experiments:
        registration = experiment.get("registration", {})
        if not experiment.get("results"):
            rows.append({"experiment_id": experiment.get("experiment_id"), "stage": None,
                         "status": experiment.get("status", "registered"),
                         "blocking_reasons": experiment.get("blocking_reasons", []),
                         "scope": registration.get("scope"), "delta_net_pnl_usdt": None,
                         "ci": None, "economic_evidence_passed": False})
        for stage, result in sorted(experiment.get("results", {}).items()):
            metrics = result.get("metrics", {})
            a, b = metrics.get("baseline", {}), metrics.get("candidate", {})
            baseline, candidate = a.get("net_pnl_usdt"), b.get("net_pnl_usdt")
            evaluation = result.get("evaluation", {})
            row = {"experiment_id": experiment["experiment_id"], "candidate_id": registration.get("candidate_id"),
                   "stage": stage, "status": result.get("status"), "scope": evaluation.get("scope"),
                   "cohort_hash": evaluation.get("cohort_hash"), "report_hash": result.get("report_hash"),
                   "ledger_hashes": result.get("ledger_hashes"), "ci": evaluation.get("ci"),
                   "counts": evaluation.get("counts"), "blocking_reasons": evaluation.get("blocking_reasons", []),
                   "economic_evidence_passed": evaluation.get("economic_evidence_passed", False),
                   "paper_ready": False, "baseline_net_pnl_usdt": baseline, "candidate_net_pnl_usdt": candidate,
                   "delta_net_pnl_usdt": candidate - baseline if baseline is not None and candidate is not None else None}
            for key in ("max_drawdown_pct", "cvar_95_pct", "fill_rate", "allocation_rate",
                        "net_cost_usdt", "signal_to_fill_ms", "observation_days"):
                row[key] = b.get(key)
            row["metrics"] = {key: row[key] for key in ("baseline_net_pnl_usdt", "candidate_net_pnl_usdt",
                "delta_net_pnl_usdt", "max_drawdown_pct", "cvar_95_pct", "fill_rate", "allocation_rate",
                "net_cost_usdt", "signal_to_fill_ms", "observation_days")}
            row["confidence_interval"] = row["ci"]
            rows.append(row)
    cells = [{"experiment_id": row["experiment_id"], "stage": row["stage"],
              "method": (row.get("scope") or {}).get("method"),
              "regime": (row.get("scope") or {}).get("regime"),
              "side": (row.get("scope") or {}).get("side"),
              "exchange": (row.get("scope") or {}).get("exchange"),
              "producer_version": (row.get("scope") or {}).get("producer_version"),
              "regime_version": (row.get("scope") or {}).get("regime_version"),
              "scope_coverage": "registered_cell" if (row.get("scope") or {}).get("method")
                                and (row.get("scope") or {}).get("regime") else "missing_subgroup_evidence",
              "metrics": row.get("metrics"), "ci": row.get("ci"), "counts": row.get("counts"),
              "status": row["status"], "blocking_reasons": row["blocking_reasons"]}
             for row in rows if isinstance(row.get("scope"), (dict, type(None)))]
    return {"version": "experiment-matrix-v1", "rows": rows, "method_regime_cells": cells,
            "semantics": "Each cell is a locked P9 portfolio comparison; subgroup cells require their own registration.",
            "auto_promote": False}


def interaction_matrix(baseline, a, b, ab):
    """Four independent P9 branch ledgers; no summation of virtual setup R."""
    reports = (baseline, a, b, ab)
    reasons = []
    for field in ("cohort_hash", "config_hash", "cost_hash", "engine_hash", "scope"):
        if not baseline.get(field) or any(report.get(field) != baseline.get(field) for report in reports):
            reasons.append("interaction_binding_mismatch:" + field)
    values, hashes, provenance = [], [], []
    for report in reports:
        branch = report.get("branches", {}).get("candidate", {})
        ledger = branch.get("ledger")
        if not isinstance(ledger, list) or branch.get("ledger_hash") != canonical_hash(ledger):
            reasons.append("interaction_ledger_integrity")
            values.append(None)
        else:
            closed = [row for row in ledger if row.get("allocation_status") == "CLOSED"]
            pnl = branch.get("metrics", {}).get("net_pnl_usdt")
            actual = sum(row["net_pnl_usdt"] for row in closed)
            if pnl is None or not math.isclose(actual, pnl, rel_tol=1e-8, abs_tol=1e-7):
                reasons.append("interaction_pnl_reconciliation")
            values.append(pnl)
        hashes.append(branch.get("ledger_hash"))
        claim = branch.get("ledger_provenance", {})
        if claim.get("isolated") is not True or not claim.get("branch_id"):
            reasons.append("missing_isolated_branch_provenance")
        provenance.append(claim.get("branch_id"))
    if len(set(provenance)) != 4:
        reasons.append("four_independent_branch_ledgers_required")
    interaction = None if reasons else values[3] - values[1] - values[2] + values[0]
    return {"version": "portfolio-interaction-v1", "valid": not reasons,
            "interaction_usdt": interaction, "branch_net_pnl_usdt": dict(zip(("baseline", "A", "B", "AB"), values)),
            "blocking_reasons": sorted(set(reasons)), "cohort_hash": baseline.get("cohort_hash"),
            "ledger_hashes": hashes, "auto_promote": False}


def covariance_diagnostics(returns_by_symbol, signed_exposures, *, as_of_ms, horizon_ms,
                           shrinkage=.1, min_observations=30):
    """Complete-case causal covariance and signed exposure stress, diagnostics only."""
    reasons, columns = [], {}
    symbols = sorted(signed_exposures)
    if (not symbols or isinstance(horizon_ms, bool) or not isinstance(horizon_ms, int) or horizon_ms <= 0
            or not 0 <= shrinkage <= 1 or min_observations < 30):
        raise ValueError("Invalid causal covariance specification")
    missing, excluded = {}, {}
    for symbol in symbols:
        rows, rejected = {}, 0
        exposure = signed_exposures[symbol]
        if isinstance(exposure, bool) or not isinstance(exposure, (int, float)) or not math.isfinite(exposure):
            raise ValueError("Signed exposures must be finite")
        for row in returns_by_symbol.get(symbol, []):
            stamp, closed, value = row.get("event_time_ms"), row.get("close_time_ms"), row.get("return")
            if (isinstance(stamp, bool) or not isinstance(stamp, int) or not isinstance(closed, int)
                    or closed != stamp + horizon_ms or closed > as_of_ms
                    or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)):
                rejected += 1
                continue
            if stamp in rows:
                reasons.append("duplicate_return_timestamp:" + symbol)
                continue
            rows[stamp] = float(value)
        columns[symbol] = rows
        excluded[symbol] = rejected
    aligned = sorted(set.intersection(*(set(rows) for rows in columns.values())))
    union = set.union(*(set(rows) for rows in columns.values()))
    for symbol in symbols:
        missing[symbol] = len(union - set(columns[symbol]))
    if len(aligned) < min_observations:
        reasons.append("insufficient_aligned_closed_returns")
    result = {"version": "covariance-diagnostics-v1", "symbols": symbols, "observations": len(aligned),
              "missingness": missing, "excluded_unclosed_or_invalid": excluded,
              "horizon_ms": horizon_ms, "as_of_ms": as_of_ms, "shrinkage": shrinkage,
              "covariance": None, "raw_covariance": None, "psd": None,
              "signed_portfolio_variance": None, "all_correlated_stress_variance": None,
              "diagnostic_only": True, "changes_p8_caps": False}
    if len(aligned) >= min_observations:
        array = np.array([[columns[symbol][stamp] for symbol in symbols] for stamp in aligned])
        raw = np.atleast_2d(np.cov(array, rowvar=False, ddof=1))
        covariance = (1 - shrinkage) * raw + shrinkage * np.diag(np.diag(raw))
        eigenvalues = np.linalg.eigvalsh(covariance)
        psd = bool(eigenvalues.min() >= -1e-12)
        if not psd:
            reasons.append("covariance_not_psd")
        if np.any(np.diag(raw) <= 0):
            reasons.append("zero_or_missing_volatility")
        exposure = np.array([signed_exposures[symbol] for symbol in symbols])
        result.update(raw_covariance=raw.tolist(), covariance=covariance.tolist(), psd=psd,
                      minimum_eigenvalue=float(eigenvalues.min()),
                      signed_portfolio_variance=float(exposure @ covariance @ exposure),
                      all_correlated_stress_variance=float(np.square(np.abs(exposure) @ np.sqrt(np.diag(covariance)))))
    result["blocking_reasons"] = sorted(set(reasons))
    result["valid"] = not reasons
    return result
