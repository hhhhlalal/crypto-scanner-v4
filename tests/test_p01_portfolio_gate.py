"""P0.1: one versioned verdict on the capital-limited portfolio (review case C1).

C1: 20 days, 10 simultaneous signals a day, 1h hold, 4 slots. Every batch has
4 signals at -0.40% and 6 at +1.00% before 0.14% costs, AUC 0.60, mean net
+0.30% per signal. Which four get funded depends on the symbol tie-break, so the
funded portfolio is -10.26% or +18.68% while the signal average is the same.
The v1 report said GO for both, and GO with only one of three windows scored.
"""
import numpy as np
import pandas as pd
import pytest

from learning.backtest import CostModel, evaluate_probability_signals, event_portfolio_metrics
from learning.governance.decision_gate import (
    GATE_VERSION,
    GateCriteria,
    evaluate_gate,
    evidence_lock,
    promotion_criteria,
)
from learning.research.report import REPORT_VERSION, evaluate_go_no_go
from learning.evaluation.robustness import walk_forward_stability

D = 86_400_000


def _auc(labels, scores):
    ranks = pd.Series(list(scores)).rank()
    labels = pd.Series(list(labels)).astype(int)
    positives = int(labels.sum())
    negatives = len(labels) - positives
    return float((ranks[labels == 1].sum() - positives * (positives + 1) / 2) / (positives * negatives))


def cohort(start_day, offset=0, draws=0, days=20):
    rows = []
    for day in range(days):
        for j in range(10):
            side = 1 if (day + j) % 2 == 0 else -1
            r = side * (-0.4 if j < 4 else 1.0)
            rows.append(dict(
                event_time_ms=(start_day + day) * D, symbol=f"S{(j + offset) % 10}",
                holding_hours=1.0, label=int(r > 0), realized_return_pct=r,
                realized_funding_rate_sum_long=0.0, probability=0.6 if side > 0 else 0.4,
            ))
    frame = pd.DataFrame(rows)
    economic = evaluate_probability_signals(
        frame, frame.probability, long_threshold=0.58, short_threshold=0.42,
        cost_model=CostModel(5, 2, 1), horizon_hours=1.0, max_open_positions=4,
        robustness_draws=draws,
    )
    return {"auc": _auc(frame.label, frame.probability), "economic": economic}


def c1_metrics(offset, *, empty_folds=False, days=20, fold_days=20):
    test = cohort(20200, offset, 1000, days=days)
    folds = [cohort(20000 + 50 * i, offset, days=fold_days) for i in range(3)]
    if empty_folds:
        folds[1:] = [{}, {}]
    return {
        "candidate": test,
        "walk_forward": {"stability": walk_forward_stability(folds, registered_folds=3)},
        "evidence_lock": evidence_lock(strategy="s", config="c", costs="k", data="d", model="m"),
    }


# Criteria sized for the 20-day synthetic cohort (80 funded positions, 20 days).
SMALL = GateCriteria(min_holdout_positions=50, min_walk_forward_positions=100,
                     min_holdout_active_days=10)


def test_c1_portfolio_counts_are_reported_separately():
    portfolio = cohort(20200, 0, 1000)["economic"]["portfolio_metrics"]
    assert portfolio["candidate_signals"] == 200
    assert portfolio["accepted_positions"] == 80
    assert portfolio["skipped_by_capacity"] == 120
    # 20 batches, each settles its 4 funded positions at the same exit time.
    assert portfolio["settlement_events"] == 20
    assert portfolio["active_days"] == 20
    assert portfolio["calendar_days"] == 20
    assert portfolio["daily_bootstrap"]["days"] == 20
    assert portfolio["daily_bootstrap"]["estimand"] == "mean_portfolio_daily_return_pct"


def test_c1_losing_portfolio_is_no_go_despite_good_signals():
    metrics = c1_metrics(0)
    port = metrics["candidate"]["economic"]["portfolio_metrics"]
    assert metrics["candidate"]["economic"]["metrics"]["average_net_return_pct"] == pytest.approx(0.30)
    assert port["cumulative_return_pct"] == pytest.approx(-10.2635, abs=1e-3)
    report = evaluate_go_no_go(metrics, SMALL)
    assert report["verdict"] == "NO_GO"
    assert "holdout_portfolio_return_pct" in report["failed"]
    assert report["groups"]["forecast"] is True


def test_c1_one_scored_window_of_three_is_insufficient():
    report = evaluate_go_no_go(c1_metrics(6, empty_folds=True), SMALL)
    assert report["verdict"] == "INSUFFICIENT_DATA"
    assert "walk_forward_fold_coverage" in report["failed"]


def test_c1_default_criteria_need_more_funded_positions():
    # 80 funded positions < 100: insufficient even though 200 signals exist.
    report = evaluate_go_no_go(c1_metrics(6))
    assert report["verdict"] == "INSUFFICIENT_DATA"
    assert "holdout_funded_positions" in report["failed"]


def test_c1_positive_portfolio_can_pass_every_independent_check():
    # Positive control: the gate is not "fail everything".
    report = evaluate_go_no_go(c1_metrics(6), SMALL)
    assert report["verdict"] == "GO", report["failed"]
    assert report["gate_version"] == GATE_VERSION and report["version"] == REPORT_VERSION


def test_positive_control_with_longer_cohort_passes_default_criteria():
    metrics = c1_metrics(6, days=40, fold_days=20)
    report = evaluate_go_no_go(metrics)
    assert metrics["candidate"]["economic"]["portfolio_metrics"]["accepted_positions"] == 160
    assert report["verdict"] == "GO", report["failed"]


def test_legacy_v1_metrics_are_reference_only():
    legacy = {
        "candidate": {"auc": 0.6, "economic": {
            "metrics": {"trades": 500, "average_net_return_pct": 0.3},
            "portfolio_metrics": {"max_drawdown_pct": -5.0, "portfolio_metrics_version": 2},
            "robustness": {"expectancy": {"interval_low_pct": 0.1}},
        }},
        "walk_forward": {"stability": {"pooled_mean_pct": 0.2, "consistency_rate": 1.0,
                                       "total_trades": 900}},
    }
    report = evaluate_go_no_go(legacy)
    assert report["verdict"] == "INSUFFICIENT_DATA"
    assert report["legacy_inputs"] is True
    assert evaluate_go_no_go({})["verdict"] == "INSUFFICIENT_DATA"


def test_walk_forward_counts_registered_windows():
    one = cohort(20000, 6)
    stability = walk_forward_stability([one], registered_folds=3)
    assert stability["registered_folds"] == 3
    assert stability["scored_folds"] == 1
    assert stability["fold_coverage"] == pytest.approx(1 / 3)
    # Old signal-level field keeps its meaning (1/1); verdicts use the portfolio block.
    assert stability["consistency_rate"] == 1.0
    assert stability["portfolio"]["profitable_share_registered"] == pytest.approx(1 / 3)


def test_promotion_criteria_require_a_complete_lock():
    metrics = c1_metrics(6, days=40)
    assert evaluate_gate(metrics, promotion_criteria())["verdict"] == "GO"
    metrics["evidence_lock"] = evidence_lock(strategy="s", config="c", costs="k", data="d", model=None)
    gate = evaluate_gate(metrics, promotion_criteria())
    assert gate["verdict"] == "INSUFFICIENT_DATA" and "evidence_lock_complete" in gate["failed"]
    del metrics["evidence_lock"]
    assert evaluate_gate(metrics, promotion_criteria())["verdict"] == "INSUFFICIENT_DATA"


def test_daily_returns_include_flat_days_and_active_days():
    # Two positions, entries 5 days apart: 6 calendar days, 2 active days.
    result = event_portfolio_metrics([0, 5 * D], [3_600_000, 5 * D + 3_600_000], [1.0, -1.0],
                                     max_open_positions=1, bootstrap_draws=0)
    assert result["calendar_days"] == 6
    assert result["active_days"] == 2
    assert result["settlement_days"] == 2
    # Daily series [+1, 0, 0, 0, 0, -1]: flat days count, mean is 0.
    assert result["daily_return_mean_pct"] == pytest.approx(0.0, abs=1e-12)
    assert np.isclose(result["cumulative_return_pct"], (1.01 * 0.99 - 1) * 100)


def test_real_training_run_stores_lock_and_gate_and_does_not_promote_noise(tmp_path):
    pytest.importorskip("lightgbm")
    pytest.importorskip("xgboost")
    pytest.importorskip("sklearn")
    from dataclasses import replace
    from unittest import mock

    from config import LEARNING
    from learning.feature_schema import MODEL_FEATURE_ORDER
    from learning.store import LearningStore
    from learning.trainer import AdaptiveTrainer

    rng = np.random.default_rng(7)
    rows = 2400
    frame = pd.DataFrame(rng.normal(size=(rows, len(MODEL_FEATURE_ORDER))), columns=MODEL_FEATURE_ORDER)
    frame["event_time_ms"] = 1_735_689_600_000 + (np.arange(rows) // 8) * 3_600_000
    frame["symbol"] = [f"S{i % 8}" for i in range(rows)]
    frame["label"] = rng.integers(0, 2, rows)
    frame["realized_return_pct"] = np.where(frame["label"] == 1, 0.5, -0.5)
    frame["holding_hours"] = 4.0
    frame["sample_weight"] = 1.0
    frame["realized_funding_rate_sum_long"] = 0.0
    config = replace(LEARNING, mode="paper", candidate_dir=str(tmp_path / "cand"),
                     active_model_path=str(tmp_path / "active" / "model.txt"))
    trainer = AdaptiveTrainer(LearningStore(str(tmp_path / "l.db")), config)
    with mock.patch.object(trainer, "_load_frame", return_value=frame):
        result = trainer.train(force=True, promote=True)
    assert result["status"] == "trained"
    metrics = result["metrics"]
    lock = metrics["evidence_lock"]
    assert lock["complete"] is True and lock["gate_version"] == GATE_VERSION
    assert metrics["walk_forward"]["registered_folds"] == 3
    assert metrics["walk_forward"]["stability"]["registered_folds"] == 3
    # Walk-forward windows and their label outcomes end before the holdout starts.
    wf = metrics["walk_forward"]
    holdout_start = trainer._chronological_split(frame)[2]["event_time_ms"].min()
    assert wf["holdout_start_ms"] == holdout_start
    assert len(wf["windows"]) == 3
    for window in wf["windows"]:
        assert window["test_end_ms"] < holdout_start
        assert window["label_available_end_ms"] < holdout_start
    assert metrics["decision_gate"]["verdict"] != "GO"
    # Random labels: the direct CLI path (promote=True, no incumbent) is still gated.
    assert result["promoted"] is False
    assert not (tmp_path / "active" / "model.txt").exists()
    assert result["decision_reason"].startswith(("portfolio_gate_", "auc_", "brier_",
                                                 "too_few", "negative_"))
