"""R1b-2: what a backtest books for a bar must not depend on prices after it.

``simulate`` used ``close.bfill()`` to decide whether a held coin had a later
price. Without one, the coin was dropped from the position on the bar it was
bought (no entry fee) and the row still counted as known; once the later prices
were loaded the same row booked the fee. Parameter choice and certification
read those rows. Now holdings, turnover and cost come only from prices up to
the bar; a held coin with no later price yet leaves the bar's net unknown
(``exit_price_missing``), and an unpriced exit in sample blocks the parameter
choice and certification.

Spec: docs/reviews/agent-trao-doi.md, "Hàng đợi của Agent 2", R1b-2.
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, evaluate_rules, rule_weights, simulate
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules

DAY = 86_400_000
T = 1_735_689_600_000
NAN = np.nan


def _six():
    index = T + np.arange(6) * DAY
    close = pd.DataFrame({"A": [100, 100, NAN, NAN, 95, 95], "B": 100.0}, index=index, dtype=float)
    weights = pd.DataFrame({"A": [0, 1, 0, 0, 0, 0], "B": 0.0}, index=index, dtype=float)
    return close, weights, close * 0


@pytest.mark.parametrize("cut", [3, 4])
def test_entry_fee_does_not_wait_for_later_prices(cut):
    close, weights, funding = _six()
    full = simulate(weights, close, funding, Costs())
    early = simulate(weights.iloc[:cut], close.iloc[:cut], funding.iloc[:cut], Costs())
    # The position was bought at the close of bar 1 at 100: 7 bps of fee and slippage.
    assert full.loc[T + DAY, "cost"] == pytest.approx(0.0007, abs=1e-15)
    assert early.loc[T + DAY, "cost"] == pytest.approx(0.0007, abs=1e-15)
    for column in ("cost", "turnover"):
        assert np.allclose(early[column], full.loc[early.index, column], atol=1e-15, rtol=0), column
    # Until a later price exists the held coin's move is unknown: flagged, net not a number.
    assert early.loc[T + DAY, "exit_price_missing"] and np.isnan(early.loc[T + DAY, "net"])
    assert not full["exit_price_missing"].any()
    assert full["cost"].sum() == pytest.approx(0.0014, abs=1e-15)      # in at 100, out at 95


def test_every_known_value_survives_appending_prices():
    close, weights, funding = _six()
    full = simulate(weights, close, funding, Costs())
    for cut in range(2, 6):
        early = simulate(weights.iloc[:cut], close.iloc[:cut], funding.iloc[:cut], Costs())
        known = early["net"].notna()
        assert np.allclose(early.loc[known, "net"], full.loc[early.index[known], "net"], atol=1e-15, rtol=0), cut


# -- appendix B series for A and B, A deleted from row 150 -------------------------------

IDX = T + np.arange(400) * DAY
SPLIT = int(IDX[200])
GRID = {"tsmom": [{"lookback": 10}, {"lookback": 20}]}


def _series(cut_a=150):
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    close = pd.DataFrame({"A": price, "B": price}, index=IDX)
    if cut_a is not None:
        close.loc[IDX[cut_a]:, "A"] = np.nan
    # Funding is zero and known for both coins, so only the missing prices can block.
    return close, pd.DataFrame(0.0, index=close.index, columns=close.columns)


def test_unpriced_exit_in_sample_blocks_the_choice_and_certification():
    close, funding = _series()
    for lookback in (10, 20):
        assert rule_weights("tsmom", {"lookback": lookback}, close, funding).loc[IDX[149], "A"] > 0
    report = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)
    family = report["families"]["tsmom"]
    assert family["selection_blocked"] and family["chosen_params"] is None
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
    assert family["params_with_pending_in_sample"] == []      # funding is not what blocks
    assert family["params_with_unpriced_exit_in_sample"] == [{"lookback": 10}, {"lookback": 20}]
    assert family["out_of_sample"]["unpriced_held_bars"] > 0  # A is still held, unpriced, out of sample


def test_known_rows_do_not_move_when_the_missing_prices_arrive():
    cut, _ = _series()
    full, funding = _series(cut_a=None)
    for lookback in (10, 20):
        params = {"lookback": lookback}
        # Weights decided up to bar 149 see the same data in both panels.
        early = simulate(rule_weights("tsmom", params, cut, funding), cut, funding, Costs())
        late = simulate(rule_weights("tsmom", params, full, funding), full, funding, Costs())
        rows = early.index[early.index < IDX[149]]
        for column in ("net", "cost", "turnover", "gross"):
            assert np.allclose(early.loc[rows, column], late.loc[rows, column], atol=1e-15, rtol=0), column
        # Bar 149 is where A's next price is missing: unknown, never a number that changes.
        assert np.isnan(early.loc[IDX[149], "net"]) and not np.isnan(late.loc[IDX[149], "net"])
        assert early.loc[IDX[149], "cost"] == pytest.approx(late.loc[IDX[149], "cost"], abs=1e-15)


def test_verified_settlement_price_prices_the_exit():
    close, funding = _series()
    close.attrs["contract_settlements"] = {
        "A": {"settled_at_ms": int(IDX[149]) + DAY // 2, "price": float(close.loc[IDX[149], "A"]),
              "sources": ["binance_delivery"]}}
    report = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)
    family = report["families"]["tsmom"]
    assert not family["selection_blocked"] and family["chosen_params"] is not None
    assert family["params_with_unpriced_exit_in_sample"] == []
    assert family["out_of_sample"]["exit_price_missing_bars"] == 0


def test_complete_series_still_chooses_and_can_pass():
    close, funding = _series(cut_a=None)
    family = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)["families"]["tsmom"]
    assert family["chosen_params"] is not None and family["verdict"] in ("GO", "NO_GO")


TREND_GRID = {"tsmom_vol": [{"lookback": n, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2} for n in (10, 20)]}


def test_trend_unpriced_exit_in_sample_blocks_the_choice():
    close, funding = _series()
    report = evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID, prior_trials=0,
                                  criteria=TrendGoCriteria(min_oos_bars=150))
    family = report["families"]["tsmom_vol"]
    assert family["selection_blocked"] and family["chosen_params"] is None
    assert family["checks"]["in_sample_exit_prices_known"]["pass"] is False
    assert family["checks"]["in_sample_funding_known"]["pass"] is True
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
