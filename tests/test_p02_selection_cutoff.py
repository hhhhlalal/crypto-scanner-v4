"""P0.2: prices, funding and labels from the split onwards must not change parameter selection.

Review case C2: 180 daily bars, seed 6, split at index 140. Changing only the
first out-of-sample close from 95% to 105% of the previous close moved the
chosen tsmom lookback 40 -> 20 and the tsmom_vol lookback 60 -> 20, because the
last in-sample row's return ran to that close.
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import (
    RULE_PORTFOLIO_VERSION,
    Costs,
    evaluate_rules,
    outcome_known_before,
    selection_slice,
    simulate,
    summarize,
)
from learning.research.trend_research import TREND_RESEARCH_VERSION, evaluate_trend_rules

D, T = 86_400_000, 1_735_689_600_000


def _c2_close(ratio):
    idx = T + np.arange(180) * D
    base = 100 * np.exp(np.cumsum(np.random.default_rng(6).normal(0, 0.02, 180)))
    prices = base.copy()
    prices[140] = base[139] * ratio
    return pd.DataFrame({"A": prices}, index=idx), int(idx[140])


def test_c2_rule_choice_ignores_first_out_of_sample_close():
    # Before the fix the choice was lookback 40 at 0.95 and 20 at 1.05.
    chosen = []
    for ratio in (0.95, 1.05):
        close, split = _c2_close(ratio)
        report = evaluate_rules(close, close * 0, split_ms=split, bar_ms=D,
                                grid={"tsmom": [{"lookback": n} for n in (5, 10, 20, 40, 60)]})
        assert report["version"] == RULE_PORTFOLIO_VERSION >= 2
        assert report["selection"] == "outcome_known_before_split"
        chosen.append(report["families"]["tsmom"]["chosen_params"])
    assert chosen[0] == chosen[1] == {"lookback": 20}


def test_c2_trend_choice_ignores_first_out_of_sample_close():
    # Before the fix the choice was lookback 60 at 0.95 and 20 at 1.05.
    chosen = []
    for ratio in (0.95, 1.05):
        close, split = _c2_close(ratio)
        report = evaluate_trend_rules(close, close * 0, split_ms=split, bar_ms=D,
                                      grid={"tsmom_vol": [{"lookback": n} for n in (20, 60, 120)]})
        assert report["version"] == TREND_RESEARCH_VERSION >= 2
        chosen.append(report["families"]["tsmom_vol"]["chosen_params"]["lookback"])
    assert chosen[0] == chosen[1] == 20


def _panel(seed=3, bars=260, symbols=("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA"), gaps=()):
    rng = np.random.default_rng(seed)
    idx = T + np.arange(bars) * D
    close = pd.DataFrame(
        100 * np.exp(np.cumsum(rng.normal(0.0005, 0.03, (bars, len(symbols))), axis=0)),
        index=idx, columns=list(symbols))
    funding = pd.DataFrame(rng.normal(0.0001, 0.0002, close.shape), index=idx, columns=close.columns)
    keep = np.ones(bars, dtype=bool)
    keep[list(gaps)] = False  # missing bars: the next row is two days later
    return close.loc[keep], funding.loc[keep]


def _scramble_from(frame, split, seed):
    rng = np.random.default_rng(seed)
    out = frame.copy()
    later = out.index >= split
    out.loc[later] = out.loc[later].to_numpy() * rng.uniform(0.5, 1.5, out.loc[later].shape)
    return out


def _in_sample(report):
    return {name: (family["chosen_params"], family["in_sample"]) for name, family in report["families"].items()}


@pytest.mark.parametrize("gaps", [(), (120, 151, 199)])
def test_every_rule_family_is_invariant_to_data_from_the_split(gaps):
    close, funding = _panel(gaps=gaps)
    split = int(close.index[150])
    base = evaluate_rules(close, funding, split_ms=split, bar_ms=D)
    for seed in (1, 2):
        changed = evaluate_rules(_scramble_from(close, split, seed), _scramble_from(funding, split, seed + 9),
                                 split_ms=split, bar_ms=D)
        assert _in_sample(changed) == _in_sample(base)


@pytest.mark.parametrize("gaps", [(), (120, 151)])
def test_every_trend_family_is_invariant_to_data_from_the_split(gaps):
    close, funding = _panel(gaps=gaps)
    split = int(close.index[150])
    grid = {
        "donchian": [{"windows": (5, 10, 20), "allow_short": True}],
        "tsmom_vol": [{"lookback": n} for n in (10, 20, 60)],
        "carry_band": [{"lookback": 7, "k": 2}],
    }
    grid = {name: options for name, options in grid.items()}
    try:
        base = evaluate_trend_rules(close, funding, split_ms=split, bar_ms=D, grid=grid)
    except (KeyError, ValueError):
        grid.pop("carry_band")
        base = evaluate_trend_rules(close, funding, split_ms=split, bar_ms=D, grid=grid)
    changed = evaluate_trend_rules(_scramble_from(close, split, 4), _scramble_from(funding, split, 5),
                                   split_ms=split, bar_ms=D, grid=grid)
    for name in grid:
        a, b = base["families"][name], changed["families"][name]
        assert a["chosen_params"] == b["chosen_params"]
        assert a["in_sample"] == b["in_sample"]


def test_boundary_row_is_embargoed_and_gaps_use_the_next_existing_bar():
    idx = pd.Index(T + np.array([0, 1, 2, 4, 5]) * D)  # day 3 missing
    known = outcome_known_before(idx, idx, T + 4 * D)
    # Row day 2 has its outcome at day 4 (next existing bar): not known before day 4.
    assert known.tolist() == [True, True, False, False, False]
    result = pd.DataFrame({"net": [0.01, 0.02, 0.03, 0.04, 0.05]}, index=idx)
    assert selection_slice(result, idx, split_ms=T + 4 * D, start_ms=T + D).index.tolist() == [T + D]


def test_multiple_symbols_same_timestamp_share_one_cutoff():
    close, funding = _panel(bars=80)
    result = simulate(close * 0 + 1 / close.shape[1], close, funding, Costs(5, 2))
    split = int(close.index[60])
    chosen = selection_slice(result, close.index, split_ms=split)
    assert chosen.index.max() == close.index[58]


def test_summary_separates_arithmetic_annualized_from_cagr():
    values = pd.Series([0.12, -0.11] * 10)
    stats = summarize(values, 365.0)
    assert stats["arithmetic_annualized_return_pct"] == stats["annualized_return_pct"]
    total = (1.12 * 0.89) ** 10 - 1
    assert stats["total_return_pct"] == pytest.approx(total * 100)
    assert stats["cagr_pct"] == pytest.approx(((1 + total) ** (365 / 20) - 1) * 100)
    # Mean +0.5%/bar looks like +182.5%/yr arithmetic while the account shrank.
    assert stats["arithmetic_annualized_return_pct"] > 0 > stats["cagr_pct"]
