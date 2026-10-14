"""Matched ablation of active-learning proxies, using existing paper holdout.

Both arms refit the same probability heads on the same base training data.
Only the candidate receives Alpha.16 proxies. This is retrospective model
validation, not a prospective randomized trading experiment.
"""
from __future__ import annotations

import hashlib
import json
import math
import copy
import time
from dataclasses import asdict
from pathlib import Path
from importlib.metadata import version
import platform

import numpy as np
import pandas as pd

from config import LEARNING_EFFICACY
from learning.policy_registry import encode

EFFICACY_VERSION = "learning-efficacy-v1"


def seal_report(report):
    report = {k: v for k, v in report.items() if k != "report_fingerprint"}
    report["report_fingerprint"] = hashlib.sha256(encode(report).encode()).hexdigest()
    return report


def passes_efficacy_gate(report):
    if not isinstance(report, dict):
        return False
    try:
        return (report.get("version") == EFFICACY_VERSION
                and report.get("status") == "improved"
                and report.get("gate_required") is True and report.get("gate_passed") is True
                and report.get("report_fingerprint") == seal_report(report)["report_fingerprint"])
    except (TypeError, ValueError, OverflowError):
        return False


def frame_fingerprint(frame, columns):
    data = frame[list(columns)].to_json(orient="split", index=False, double_precision=15)
    return hashlib.sha256(data.encode()).hexdigest()


def paper_holdout(frame, feature_order, *, now_ms, config=LEARNING_EFFICACY):
    """Bound before validation and never split a simultaneous signal group.

Invalid observed-paper rows block the comparison instead of disappearing
from a favorable subset. Other sources cannot contribute evidence.
"""
    config.validate()
    info = {"input_rows": len(frame), "paper_rows": 0, "samples": 0,
            "status": "insufficient_paper_holdout", "invalid_rows": 0,
            "omitted_by_limit": 0, "max_rows": config.max_holdout_rows}
    required = ["event_time_ms", "outcome_time_ms", "label_available_at_ms", "symbol", "side",
                "outcome_source", "utility_provenance", "fill_label", "profit_label", "realized_utility_r"]
    if not set(required+list(feature_order)).issubset(frame.columns):
        return frame.iloc[:0], {**info, "status": "missing_holdout_columns"}
    paper = frame.loc[frame["outcome_source"] == "paper_tracker"].copy()
    info["paper_rows"] = len(paper)
    if paper.empty:
        return paper, info
    # A missing or nonnumeric timestamp cannot safely be placed outside the
    # bounded window. Do not let that make malformed evidence disappear.
    times = pd.to_numeric(paper["event_time_ms"], errors="coerce")
    if not np.isfinite(times).all():
        return paper.iloc[:0], {**info, "status": "invalid_paper_holdout"}
    paper = paper.sort_values(["event_time_ms", "symbol", "side"], kind="stable")
    if len(paper) > config.max_holdout_rows:
        boundary = paper.iloc[-config.max_holdout_rows]["event_time_ms"]
        previous = paper.iloc[-config.max_holdout_rows-1]["event_time_ms"]
        paper = paper.loc[paper["event_time_ms"] > boundary] if previous == boundary else paper.tail(config.max_holdout_rows)
    info["omitted_by_limit"] = info["paper_rows"]-len(paper)
    if paper.empty:
        return paper, {**info, "status": "oversized_signal_group"}
    paper = paper.reset_index(drop=True)
    numbers = paper[["event_time_ms", "outcome_time_ms", "label_available_at_ms",
                     "fill_label", "realized_utility_r", *feature_order]].apply(pd.to_numeric, errors="coerce")
    profit = pd.to_numeric(paper["profit_label"], errors="coerce")
    filled = numbers["fill_label"] == 1
    valid = (np.isfinite(numbers).all(axis=1)
             & (numbers["event_time_ms"] > 0)
             & (numbers["event_time_ms"] <= numbers["outcome_time_ms"])
             & (numbers["outcome_time_ms"] < numbers["label_available_at_ms"])
             & (numbers["label_available_at_ms"] <= now_ms)
             & numbers["fill_label"].isin([0, 1])
             & paper["utility_provenance"].eq("paper_tracker_observation")
             & paper["symbol"].map(lambda v: isinstance(v, str) and bool(v.strip()))
             & paper["side"].isin(["LONG", "SHORT"])
             & ((filled & profit.isin([0, 1]) & (profit == (numbers["realized_utility_r"] > 0).astype(float)))
                | (~filled & profit.isna() & (numbers["realized_utility_r"] == 0))))
    from learning.dataset_identity import setup_identity
    identity = pd.Series([setup_identity(row) for row in paper.to_dict('records')], index=paper.index)
    required += [name for name in ('exchange', 'timeframe') if name in paper.columns]
    valid &= ~identity.duplicated(keep=False)
    info["invalid_rows"] = int((~valid).sum())
    if not valid.all():
        return paper.iloc[:0], {**info, "status": "invalid_paper_holdout"}
    info.update(status="ok", samples=len(paper), filled_samples=int(filled.sum()),
        signal_times=int(paper["event_time_ms"].nunique()),
        span_days=float((paper["event_time_ms"].max()-paper["event_time_ms"].min())/86_400_000),
        start_ms=int(paper["event_time_ms"].min()), end_ms=int(paper["event_time_ms"].max()),
        evidence_fingerprint=frame_fingerprint(paper, required+list(feature_order)))
    return paper, info


def evidence_ready(paper, info, economic_config, config=LEARNING_EFFICACY):
    filled = paper.loc[paper["fill_label"] == 1] if len(paper) else paper
    return bool(info.get("status") == "ok"
        and info["samples"] >= economic_config.min_paper_holdout_samples
        and info["filled_samples"] >= economic_config.min_paper_holdout_filled
        and info["signal_times"] >= config.min_signal_times
        and info["span_days"] >= economic_config.min_paper_holdout_days
        and paper["fill_label"].nunique() == 2 and filled["profit_label"].nunique() == 2)


def compare_predictions(paper, candidate, control, economic_config, config=LEARNING_EFFICACY):
    """Primary score: normalized three-outcome Brier, balanced by signal time.

The dispersion deduction is an operational buffer, not a confidence bound:
serially dependent buckets and repeated holdouts are not independent trials.
"""
    config.validate()
    if paper.empty:
        raise ValueError("Cannot compare an empty holdout")
    n = len(paper)
    filled = paper["fill_label"].to_numpy(dtype=int) == 1
    if not filled.any():
        raise ValueError("Cannot score conditional profit without fills")
    profit = paper["profit_label"].fillna(0).to_numpy(dtype=int)
    utility = paper["realized_utility_r"].to_numpy(dtype=float)
    truth = np.eye(3)[np.where(filled, 1+profit, 0)]
    losses, metrics = {}, {}
    for arm, values in (("candidate", candidate), ("control", control)):
        pf, pp, expected = (np.asarray(values[key], dtype=float) for key in ("fill", "profit", "expected_r"))
        if (any(v.shape != (n,) or not np.isfinite(v).all() for v in (pf, pp, expected))
                or (pf < 0).any() or (pf > 1).any() or (pp < 0).any() or (pp > 1).any()):
            raise ValueError("Invalid matched predictions")
        joint = np.column_stack((1-pf, pf*(1-pp), pf*pp))
        selected = ((pf >= economic_config.min_fill_probability)
                    & (pp >= economic_config.min_profit_probability)
                    & (expected >= economic_config.min_expected_net_r))
        per_row = pd.DataFrame({"time": paper["event_time_ms"].to_numpy(),
            "joint_brier": .5*np.square(joint-truth).sum(axis=1),
            "fill_brier": np.square(pf-filled),
            "profit_brier": np.where(filled, np.square(pp-profit), np.nan),
            "utility_mae_r": np.abs(expected-utility),
            "opportunity_utility_r": np.where(selected, utility, 0.0),
            "coverage": selected.astype(float)})
        losses[arm] = per_row.groupby("time", sort=True).mean()
        metrics[arm] = {key: float(value) for key, value in losses[arm].mean().items()}
        if not all(math.isfinite(value) for value in metrics[arm].values()):
            raise ValueError("Nonfinite comparison metrics")
        metrics[arm]["selected_samples"] = int(selected.sum())
    difference = losses["control"]["joint_brier"]-losses["candidate"]["joint_brier"]
    gain = float(difference.mean())
    stderr = float(difference.std(ddof=1)/math.sqrt(len(difference))) if len(difference) > 1 else None
    buffer = config.dispersion_multiplier*stderr if stderr is not None else None
    conservative = gain-buffer if buffer is not None else None
    c, b = metrics["candidate"], metrics["control"]
    checks = {
        "joint_brier_gain": conservative is not None and conservative >= config.min_joint_brier_gain,
        "fill_brier": c["fill_brier"] <= b["fill_brier"]+config.max_head_brier_increase+1e-12,
        "profit_brier": c["profit_brier"] <= b["profit_brier"]+config.max_head_brier_increase+1e-12,
        "utility_mae": c["utility_mae_r"] <= b["utility_mae_r"]+config.max_utility_mae_increase_r+1e-12,
        "opportunity_utility": c["opportunity_utility_r"] >= b["opportunity_utility_r"]-config.max_opportunity_utility_decline_r-1e-12,
    }
    passed = all(checks.values())
    status = "improved" if passed else ("regressed" if gain < 0 or not all(v for k, v in checks.items() if k != "joint_brier_gain") else "inconclusive")
    return {"status": status, "gate_passed": passed,
            "reason": "matched_control_gates_passed" if passed else "augmentation_benefit_not_established",
            "metrics": metrics, "checks": checks,
            "paired_joint_brier": {"signal_times": len(difference), "mean_gain": gain,
                "standard_error_diagnostic": stderr, "dispersion_deduction": buffer,
                "gain_after_deduction": conservative, "minimum_gain": config.min_joint_brier_gain}}


def initial_report(run_id, strategy, policy, target, active_learning, *, now_ms, config=LEARNING_EFFICACY):
    required = active_learning.get("added_samples", 0) > 0
    return {"version": EFFICACY_VERSION, "run_id": run_id,
        "strategy_version": strategy, "policy_version": policy, "target_version": target,
        "generated_at_ms": now_ms, "evaluation_as_of_ms": now_ms, "config": asdict(config),
        "evaluation_kind": "matched_chronological_paper_holdout_replay",
        "source": "paper_tracker_observation", "prospective_evidence": False,
        "gate_required": required, "gate_passed": not required,
        "status": ("pending" if required else "not_applicable") if config.enabled else "disabled",
        "reason": "comparison_pending" if required else "no_added_proxy_labels",
        "augmentation": {key: active_learning.get(key) for key in
            ("added_samples", "base_train_samples", "sample_weight", "evidence_fingerprint", "cutoff_ms")},
        "limitations": ["Same terminal paper cohort, no prospective or randomized trading evidence.",
            "Signal-time balancing reduces cross-sectional concentration, not serial dependence.",
            "Repeated runs may share holdout observations; do not pool runs as independent evidence.",
            "Opportunity utility uses equal-risk simulated selections, not portfolio PnL."]}


def run_comparison(trainer, fill_booster, profit_booster, metadata, train,
                   calibration, interval_calibration, test, *, candidate_fit_seconds):
    """At most one extra pair of heads per eligible training run; no search."""
    from learning.economic_payoff import PAYOFF_FEATURES, calibrate_interval, predictions

    config = trainer.efficacy_config
    report = initial_report(metadata["run_id"], trainer.learning.strategy_version,
        trainer.lifecycle.policy_version, trainer.config.target_version, metadata["active_learning"],
        now_ms=metadata["trained_at_ms"], config=config)
    report["timing"] = {"candidate_probability_fit_seconds": candidate_fit_seconds,
                        "control_probability_fit_seconds": 0.0}
    report["minimum_evidence"] = {"samples": trainer.config.min_paper_holdout_samples,
        "filled_samples": trainer.config.min_paper_holdout_filled,
        "span_days": trainer.config.min_paper_holdout_days, "signal_times": config.min_signal_times}
    if not report["gate_required"]:
        return report, None
    if not config.enabled:
        return {**report, "status": "disabled", "reason": "comparison_disabled"}, None
    work_rows = len(train)+len(calibration)+len(interval_calibration)
    if work_rows > config.max_training_rows:
        return {**report, "status": "comparison_budget_exceeded", "reason": "base_fit_rows_exceed_budget",
                "base_fit_rows": work_rows}, None
    started = time.perf_counter()
    try:
        paper, info = paper_holdout(test, trainer.feature_order, now_ms=metadata["trained_at_ms"], config=config)
        report["holdout"] = info
        if not evidence_ready(paper, info, trainer.config, config):
            return {**report, "status": "insufficient_evidence",
                    "reason": info["status"] if info["status"] != "ok" else "need_diverse_observed_paper_holdout"}, None
        fit_columns = list(trainer.feature_order)+["event_time_ms", "label_available_at_ms",
            "fill_label", "profit_label", "fill_weight", "profit_weight"]
        report["base_data"] = {"train_rows": len(train), "calibration_rows": len(calibration),
            "interval_calibration_rows": len(interval_calibration),
            "train_fingerprint": frame_fingerprint(train, fit_columns),
            "calibration_fingerprint": frame_fingerprint(calibration, fit_columns),
            "interval_calibration_fingerprint": frame_fingerprint(interval_calibration, fit_columns),
            "feature_schema_hash": metadata["feature_schema_hash"],
            "payoff_heads_fingerprint": hashlib.sha256(encode(metadata["payoff"].get("heads", {})).encode()).hexdigest()}
        learning_dir = Path(__file__).resolve().parent.parent
        def _find(f: str) -> Path:
            for sub in ("store", "portfolio", "tracker", "governance", "labs"):
                cand = learning_dir / sub / f
                if cand.is_file():
                    return cand
            return learning_dir / f

        files = (Path(__file__), _find("economic_learning.py"),
                 _find("economic_payoff.py"), _find("trainer.py"))
        report["engine_fingerprint"] = hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()
        report["runtime"] = {"python": platform.python_version(),
            **{package: version(package) for package in ("numpy", "pandas", "lightgbm", "scikit-learn")}}
        started = time.perf_counter()
        control_fill, fill_cal = trainer._fit_head(train, calibration,
            feature_order=trainer.feature_order, label="fill_label", weight="fill_weight")
        control_profit, profit_cal = trainer._fit_head(train.loc[train["fill_label"] == 1],
            calibration.loc[calibration["fill_label"] == 1], feature_order=trainer.feature_order,
            label="profit_label", weight="profit_weight")
        report["timing"]["control_probability_fit_seconds"] = time.perf_counter()-started
        control_meta = copy.deepcopy(metadata)
        control_meta.update(run_id=metadata["run_id"]+"-control", model_role="economic_setup_ablation_control",
            control_for_run_id=metadata["run_id"], calibration={"fill": fill_cal, "profit": profit_cal},
            active_learning={"enabled": False, "added_samples": 0, "scope": "ablation_control_base_train_only"})

        def forecast(fill, profit, meta, cohort):
            pf = trainer._predict_head(fill, cohort, trainer.feature_order, meta["calibration"]["fill"])
            pp = trainer._predict_head(profit, cohort, trainer.feature_order, meta["calibration"]["profit"])
            expected = predictions(meta, cohort[PAYOFF_FEATURES].to_numpy(dtype=float), pf, pp)["expected_r"]
            return {"fill": pf, "profit": pp, "expected_r": expected}

        if len(interval_calibration):
            control_expected = forecast(control_fill, control_profit, control_meta, interval_calibration)["expected_r"]
            control_meta["payoff"] = calibrate_interval(control_meta["payoff"], interval_calibration, control_expected, trainer.config)
        candidate = forecast(fill_booster, profit_booster, metadata, paper)
        control = forecast(control_fill, control_profit, control_meta, paper)
        report.update(compare_predictions(paper, candidate, control, trainer.config, config))
        control_meta["trained_at_ms"] = int(time.time()*1000)
        report["control_run_id"] = control_meta["run_id"]
        return report, {"fill": control_fill, "profit": control_profit, "metadata": control_meta}
    except Exception as exc:
        # Optional extra fitting must neither break the normal candidate run
        # nor let an unvalidated augmented model pass its shadow gate.
        report.update(status="comparison_error", reason=type(exc).__name__, gate_passed=False)
        report["timing"]["control_probability_fit_seconds"] = time.perf_counter()-started
        return report, None


class EfficacyLedger:
    def __init__(self, store):
        self.store = store
        with store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS learning_efficacy_runs (
                    run_id TEXT PRIMARY KEY, strategy_version TEXT NOT NULL,
                    policy_version TEXT NOT NULL, target_version TEXT NOT NULL,
                    generated_at_ms INTEGER NOT NULL, report_json TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS ix_learning_efficacy_latest ON learning_efficacy_runs
                    (strategy_version,policy_version,target_version,generated_at_ms DESC,run_id DESC);
                CREATE TRIGGER IF NOT EXISTS learning_efficacy_no_update
                    BEFORE UPDATE ON learning_efficacy_runs BEGIN
                    SELECT RAISE(ABORT,'learning comparisons are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS learning_efficacy_no_delete
                    BEFORE DELETE ON learning_efficacy_runs BEGIN
                    SELECT RAISE(ABORT,'learning comparisons are immutable'); END;
            """)

    def record(self, report):
        if report != seal_report(report):
            raise ValueError("Unsealed learning comparison")
        with self.store._connect() as conn:
            conn.execute("INSERT INTO learning_efficacy_runs VALUES (?,?,?,?,?,?)",
                (report["run_id"], report["strategy_version"], report["policy_version"], report["target_version"],
                 report["generated_at_ms"], encode(report)))


def load_efficacy_report(store, strategy, policy, target, *, history=False):
    with store._connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='learning_efficacy_runs'").fetchone():
            return None
        rows = conn.execute("""SELECT report_json FROM learning_efficacy_runs
            WHERE strategy_version=? AND policy_version=? AND target_version=?
            ORDER BY generated_at_ms DESC,run_id DESC LIMIT ?""",
            (strategy, policy, target, 20 if history else 1)).fetchall()
    if not rows:
        return None
    reports = []
    try:
        for row in rows:
            report = json.loads(row[0])
            if report != seal_report(report):
                raise ValueError("Comparison fingerprint mismatch")
            reports.append(report)
    except (TypeError, ValueError, AttributeError):
        return {"status": "invalid_report", "gate_passed": False}
    latest = reports[0]
    if history:
        latest = {"status": latest["status"], "latest": latest, "recent_runs": [{"run_id": r["run_id"], "generated_at_ms": r["generated_at_ms"],
            "status": r["status"], "gate_required": r["gate_required"], "gate_passed": r["gate_passed"],
            "paired_joint_brier": r.get("paired_joint_brier"),
            "evidence_fingerprint": (r.get("holdout") or {}).get("evidence_fingerprint")}
            for r in reports], "history_limit": 20}
    return latest
