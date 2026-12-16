"""Offline fill/profit/conditional-payoff walk-forward. No registry writes."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import numpy as np

from config import ECONOMIC_LEARNING, LEARNING, TRADE_LIFECYCLE
from learning.backtest import CostModel
from learning.features.candle_context import CANDLE_FEATURES
from learning.economic_learning import (
    ECONOMIC_FEATURE_ORDER, ECONOMIC_MISSING_POLICY, build_economic_learning_frame,
)
from learning.economics.payoff import PAYOFF_FEATURES, fit_payoff, predict_payoffs
from learning.store import LearningStore

FEATURES = [*ECONOMIC_FEATURE_ORDER, *CANDLE_FEATURES]
DAY = 86_400_000
# Inverse L2 strength. scikit-learn >= 1.10 takes alpha = 1 / C and removes C in 1.14.
REGULARIZATION_C = .1


def _logistic():
    from sklearn.linear_model import LogisticRegression

    if "alpha" in LogisticRegression().get_params():
        return LogisticRegression(alpha=1 / REGULARIZATION_C, max_iter=1000, random_state=0)
    return LogisticRegression(C=REGULARIZATION_C, max_iter=1000, random_state=0)


def _predict(train, sample, label):
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    # No fitting, scaling, missing-value policy or class statistics from the test window.
    model = make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                          StandardScaler(), _logistic())
    model.fit(train[FEATURES], train[label].astype(int))
    return model.predict_proba(sample[FEATURES])[:, 1]


def _tp_first(filled, sample, cfg):
    """Competing barriers only. Time exits and BE are censored, never invented SLs."""
    if "plan_status" not in filled:
        return {"status": "missing_labels"}
    decisive = ("TP1", "SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "SL_GAP", "SL_GAP_AFTER_PARTIAL")
    train = filled.loc[filled.plan_status.isin(decisive)].copy()
    test = sample.loc[sample.plan_status.isin(decisive) & (sample.fill_label == 1)]
    train["tp_first"] = (train.plan_status == "TP1").astype(int)
    counts = dict(training=len(train), evaluation=len(test), censored=int(sample.fill_label.sum())-len(test))
    if len(train) < cfg.min_filled_samples or train.tp_first.nunique() < 2 or test.empty:
        return dict(counts, status="insufficient_data")
    prediction = _predict(train, test, "tp_first")
    actual = (test.plan_status == "TP1").to_numpy(dtype=float)
    return dict(counts, status="shadow", predicted_mean=float(prediction.mean()),
                observed_rate=float(actual.mean()), brier=float(np.mean((prediction-actual)**2)),
                constant_brier=float(np.mean((train.tp_first.mean()-actual)**2)))


def _fold(train, sample, cfg):
    filled = train.loc[train.fill_label == 1]
    span = (train.clock.max() - train.clock.min()) / DAY if len(train) else 0.
    reasons = []
    if len(train) < cfg.min_terminal_samples:
        reasons.append("terminal_samples")
    if len(filled) < cfg.min_filled_samples:
        reasons.append("filled_samples")
    if span < cfg.min_training_days:
        reasons.append("training_span")
    if train.fill_label.nunique() < 2 or filled.profit_label.nunique() < 2:
        reasons.append("single_class")
    if sample.empty:
        reasons.append("empty_evaluation")
    row = dict(training_rows=len(train), training_fills=len(filled), evaluation_rows=len(sample),
               training_days=float(span), blockers=reasons)
    if reasons:
        return row
    pf = _predict(train, sample, "fill_label")
    pp = _predict(filled, sample, "profit_label")
    y = filled.realized_utility_r
    model = fit_payoff(train, cfg)
    wins, losses = predict_payoffs(model, sample[PAYOFF_FEATURES].to_numpy(),
                                    float(y[y > 0].mean()), float(y[y <= 0].mean()))
    ev = pf * (pp * wins + (1-pp) * losses)
    take = ((pf >= cfg.min_fill_probability) & (pp >= cfg.min_profit_probability)
            & (ev >= cfg.min_expected_net_r))
    actual = sample.realized_utility_r.to_numpy()
    matched = sample.fill_label.to_numpy() == 1
    profit = sample.profit_label.to_numpy()[matched]
    # Same denominator. Skipped signals contribute zero utility, with no fictitious capital.
    baseline = float(actual.mean())
    selected = float(np.where(take, actual, 0.).mean())
    return dict(row, payoff_mode=model["mode"], training_label_max_ms=int(train.label_available_at_ms.max()),
                tp_before_sl=_tp_first(filled, sample, cfg),
                mean_predicted_net_r=float(ev.mean()), expected_net_r_mae=float(np.mean(abs(ev-actual))),
                constant_net_r_mae=float(np.mean(abs(train.realized_utility_r.mean()-actual))),
                fill_constant_brier=float(np.mean((train.fill_label.mean()-matched.astype(float))**2)),
                profit_constant_brier=float(np.mean((filled.profit_label.mean()-profit)**2)) if matched.any() else None,
                fill_brier=float(np.mean((pf-matched.astype(float))**2)),
                profit_brier=float(np.mean((pp[matched]-profit)**2)) if matched.any() else None,
                accepted=int(take.sum()), accepted_fills=int((take & matched).sum()),
                baseline_r_per_setup=baseline, filtered_r_per_setup=selected,
                delta_r_per_setup=selected-baseline)


def walk_forward(frame, *, holdout=False, config=ECONOMIC_LEARNING, decision_times=None):
    """Three expanding development folds. The last 15% is a separate, explicit run."""
    mask = ((frame.outcome_source == "paper_tracker") &
            (frame.utility_provenance == "paper_tracker_observation") &
            (frame.decision_snapshot_version == 1))
    data = frame.loc[mask].copy()
    data["clock"] = data.signal_decided_at_ms.fillna(data.event_time_ms)
    data = data.loc[(data.clock >= data.event_time_ms) &
                    (data.label_available_at_ms >= data.clock)].sort_values("clock", kind="stable")
    report = dict(version="shadow-walk-v1", paper_only=True, auto_promote=False,
                  eligible_for_economic_evidence=False, missing_policy=ECONOMIC_MISSING_POLICY,
                  features=FEATURES, mode="holdout" if holdout else "development",
                  thresholds=dict(fill=config.min_fill_probability, profit=config.min_profit_probability,
                                  net_r=config.min_expected_net_r),
                  eligible_rows=len(data), excluded_rows=len(frame)-len(data), folds=[],
                  status="insufficient_data")
    # Paired lab can supply the shared split before dropping unlabeled rows.
    times = data.clock.unique() if decision_times is None else sorted(set(decision_times))
    if len(times) < 20:
        return dict(report, blockers=["insufficient_distinct_decision_times"])
    report["holdout_start_ms"] = int(times[len(times)*85//100])
    windows = [(85, 100)] if holdout else [(55, 65), (65, 75), (75, 85)]
    for left, right in windows:
        start = int(times[len(times)*left//100])
        end = int(times[len(times)*right//100]) if right < 100 else None
        before = data.clock < start
        train = data.loc[before & (data.label_available_at_ms < start)]
        test = data.loc[~before]
        if end is not None:
            test = test.loc[(test.clock < end) & (test.label_available_at_ms < end)]
        result = _fold(train, test, config)
        report["folds"].append(dict(result, start_ms=start, end_exclusive_ms=end,
                                    purged_training_rows=int(before.sum())-len(train)))
    if all(not row["blockers"] for row in report["folds"]):
        report["status"] = "diagnostic_only"
    return report


def from_database(database, *, strategy=None, policy=None, holdout=False):
    """Migrate a disposable copy. Never initialize or write the caller's database."""
    source = Path(database).resolve(strict=True)
    strategy = strategy or LEARNING.strategy_version
    policy = policy or TRADE_LIFECYCLE.policy_version
    with TemporaryDirectory() as tmp:
        clone = str(Path(tmp) / "snapshot.db")
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as original, \
                closing(sqlite3.connect(clone)) as target:
            if not original.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_trades'").fetchone():
                raise ValueError("Expected a paper tracker database")
            original.backup(target)
        with closing(LearningStore(clone)) as store:
            costs = CostModel(LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side, LEARNING.funding_bps_per_8h)
            frame = build_economic_learning_frame(store, costs, strategy_version=strategy,
                                                  policy_version=policy, shadow_context=True)
    return dict(walk_forward(frame, holdout=holdout), strategy_version=strategy, policy_version=policy)
