"""R1b-3 (2/3) merged with R1b-2: each reason a family waits names what is missing.

R1b-2 (main) blocks the parameter choice when a held coin's in-sample exit has no
price; R1b-3 (2/3) lists ``pending_reasons``. Merged naively, an unpriced exit read
``funding_pending_in_sample`` although funding was known. The panel is R1b-2's
appendix series: A is deleted from row 150, funding is zero and known.
"""
import numpy as np
import pandas as pd

from learning.research.rule_portfolio import evaluate_rules, verdict_note
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules

DAY = 86_400_000
IDX = 1_735_689_600_000 + np.arange(400) * DAY
SPLIT = int(IDX[200])
GRID = {"tsmom": [{"lookback": 10}, {"lookback": 20}]}
TREND_GRID = {"tsmom_vol": [{"lookback": n, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2} for n in (10, 20)]}


def _series(cut_a=150, funding_gap=False):
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    close = pd.DataFrame({"A": price, "B": price}, index=IDX)
    if cut_a is not None:
        close.loc[IDX[cut_a]:, "A"] = np.nan
    funding = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    if funding_gap:
        funding.loc[IDX[100], ["A", "B"]] = np.nan
    return close, funding


def test_rule_unpriced_in_sample_exit_is_its_own_reason():
    close, funding = _series()
    family = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)["families"]["tsmom"]
    assert family["verdict"] == "PENDING_DATA"
    assert "exit_price_missing_in_sample" in family["pending_reasons"]
    assert "funding_pending_in_sample" not in family["pending_reasons"]
    note = verdict_note(family)
    assert "in-sample exit price is unknown" in note and "funding pending" not in note


def test_rule_funding_and_exit_both_listed():
    close, funding = _series(funding_gap=True)
    family = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)["families"]["tsmom"]
    assert {"exit_price_missing_in_sample", "funding_pending_in_sample"} <= set(family["pending_reasons"])


def test_rule_complete_series_has_no_in_sample_reason():
    close, funding = _series(cut_a=None)
    family = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)["families"]["tsmom"]
    assert not {"exit_price_missing_in_sample", "funding_pending_in_sample"} & set(family["pending_reasons"])


def test_trend_unpriced_in_sample_exit_is_its_own_reason():
    close, funding = _series()
    report = evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID, prior_trials=0,
                                  criteria=TrendGoCriteria(min_oos_bars=150))
    family = report["families"]["tsmom_vol"]
    assert family["verdict"] == "PENDING_DATA"
    assert "exit_price_missing_in_sample" in family["pending_reasons"]
    assert "funding_pending_in_sample" not in family["pending_reasons"]
