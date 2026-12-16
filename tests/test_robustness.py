import json

import numpy as np
import pandas as pd
import pytest

from learning.backtest import CostModel, evaluate_probability_signals, metrics_from_returns
from learning.evaluation.robustness import (
    bootstrap_expectancy,
    max_drawdown_pct,
    robustness_report,
    trade_order_monte_carlo,
    walk_forward_stability,
)


def _returns(n=60, seed=3, mean=0.2, std=1.0):
    return np.random.default_rng(seed).normal(mean, std, size=n)


def test_max_drawdown_matches_backtest_metric_at_full_fraction():
    values = _returns()
    assert max_drawdown_pct(values) == pytest.approx(metrics_from_returns(values).max_drawdown_pct)


def test_max_drawdown_shrinks_with_smaller_position_fraction():
    values = [-5.0, -5.0, 10.0, -8.0]
    assert max_drawdown_pct(values, 0.25) > max_drawdown_pct(values, 1.0)
    assert max_drawdown_pct([1.0, 2.0]) == 0.0
    assert max_drawdown_pct([-150.0]) == -100.0


def test_shuffle_monte_carlo_is_seeded_and_ordered():
    values = _returns()
    first = trade_order_monte_carlo(values, draws=200, seed=7)
    second = trade_order_monte_carlo(values, draws=200, seed=7)
    assert first == second
    assert first["status"] == "ok"
    pct = first["simulated_max_drawdown_pct"]
    assert pct["p5"] <= pct["p25"] <= pct["p50"] <= pct["p75"] <= pct["p95"] <= 0.0
    assert 0.0 <= first["share_as_deep_or_deeper"] <= 1.0


def test_all_losses_first_is_flagged_as_rough_path():
    # Same trades: losses bunched at the start give the deepest possible drawdown.
    values = [-2.0] * 10 + [2.0] * 10
    result = trade_order_monte_carlo(values, draws=300, seed=1)
    assert result["observed_max_drawdown_pct"] <= result["simulated_max_drawdown_pct"]["p5"]
    assert result["share_as_deep_or_deeper"] < 0.05


def test_block_resample_runs_and_records_block_length():
    result = trade_order_monte_carlo(_returns(), draws=100, method="block", block_length=4)
    assert result["status"] == "ok"
    assert result["block_length"] == 4


def test_expectancy_interval_brackets_mean_and_flags_negative_edge():
    good = bootstrap_expectancy(_returns(mean=0.8, std=0.5), draws=300)
    assert good["interval_low_pct"] <= good["observed_mean_pct"] <= good["interval_high_pct"]
    assert good["share_mean_not_positive"] == 0.0
    bad = bootstrap_expectancy(_returns(mean=-0.8, std=0.5), draws=300)
    assert bad["share_mean_not_positive"] == 1.0


def test_small_samples_are_reported_not_scored():
    assert trade_order_monte_carlo([1.0, -1.0], draws=10)["status"] == "insufficient_trades"
    assert bootstrap_expectancy([1.0], draws=10)["status"] == "insufficient_trades"


@pytest.mark.parametrize("kwargs", [
    {"draws": 0}, {"draws": True}, {"seed": -1}, {"block_length": 0},
    {"position_fraction": 0.0}, {"position_fraction": 1.5}, {"draws": 10**6},
])
def test_invalid_parameters_raise(kwargs):
    with pytest.raises(ValueError):
        trade_order_monte_carlo(_returns(), **kwargs)


def test_nonfinite_values_are_dropped():
    values = list(_returns(20)) + [float("nan"), float("inf")]
    assert trade_order_monte_carlo(values, draws=20)["trades"] == 20


def test_report_is_json_safe_and_advisory():
    report = robustness_report(_returns(), draws=50)
    assert report["advisory_only"] is True
    json.dumps(report, allow_nan=False)


def test_walk_forward_stability_summary():
    folds = [
        {"economic": {"metrics": {"trades": 10, "average_net_return_pct": 0.5,
                                   "cumulative_return_pct": 5.0, "max_drawdown_pct": -2.0}}},
        {"economic": {"metrics": {"trades": 30, "average_net_return_pct": -0.1,
                                   "cumulative_return_pct": -3.0, "max_drawdown_pct": -6.0}}},
        {"economic": {"metrics": {"trades": 0, "average_net_return_pct": 0.0}}},
    ]
    result = walk_forward_stability(folds)
    assert result["folds"] == 3 and result["scored_folds"] == 2
    assert result["profitable_folds"] == 1
    assert result["consistency_rate"] == 0.5
    assert result["pooled_mean_pct"] == pytest.approx((0.5 * 10 - 0.1 * 30) / 40)
    assert result["worst_fold_mean_pct"] == -0.1
    assert result["worst_fold_drawdown_pct"] == -6.0
    assert walk_forward_stability([])["status"] == "no_scored_folds"


def _signal_frame(n=40):
    rng = np.random.default_rng(5)
    return pd.DataFrame({
        "event_time_ms": np.arange(n)[::-1] * 3_600_000,
        "future_return_pct": rng.normal(0.3, 1.0, n),
        "label": (rng.random(n) > 0.5).astype(int),
    })


def test_evaluate_probability_signals_only_adds_robustness_when_asked():
    frame = _signal_frame()
    probability = np.full(len(frame), 0.9)
    kwargs = dict(long_threshold=0.6, short_threshold=0.4, cost_model=CostModel(), horizon_hours=1.0)
    plain = evaluate_probability_signals(frame, probability, **kwargs)
    assert "robustness" not in plain
    with_report = evaluate_probability_signals(frame, probability, robustness_draws=50, **kwargs)
    assert with_report["metrics"] == plain["metrics"]
    report = with_report["robustness"]
    assert report["trades"] == len(frame)
    # Trades are put in time order before the path-dependent checks.
    per_trade = np.array([
        evaluate_probability_signals(frame.iloc[[i]], [0.9], **kwargs)["metrics"]["average_net_return_pct"]
        for i in range(len(frame))
    ])
    in_time_order = per_trade[np.argsort(frame["event_time_ms"].to_numpy())]
    assert report["order_shuffle"]["observed_max_drawdown_pct"] == pytest.approx(
        max_drawdown_pct(in_time_order)
    )
