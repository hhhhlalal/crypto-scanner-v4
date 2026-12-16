"""P0.4b: the rebalance band works on one shared account, and the BTC filter never silently disappears.

Review case C8: A and B at 50% each both rise 100 -> 110 with no signal change and a
20% band. The band drifted each coin with its own denominator, giving 52.381% each:
104.762% in total and 4.762% turnover, although the shared account is still 50/50.
With only coin A, ``btc_sma=200`` and no BTC gave exactly the unfiltered weights.
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, simulate
from learning.research.trend_research import (
    TREND_RESEARCH_VERSION, MissingRegimeInput, apply_band, evaluate_trend_rules, trend_weights,
)

DAY = 86_400_000


def _frame(values, columns=("A", "B")):
    return pd.DataFrame(values, index=range(len(values)), columns=list(columns), dtype=float)


def test_c8_equal_rise_needs_no_rebalance():
    close = _frame([[100, 100], [110, 110], [110, 110]])
    target = _frame([[0.5, 0.5]] * 3)
    held = apply_band(target, target * 2, close, 0.2)
    assert held.iloc[1].tolist() == pytest.approx([0.5, 0.5])
    assert held.iloc[1].sum() == pytest.approx(1.0)
    result = simulate(held, close, close * 0, Costs(0, 0))
    assert result["turnover"].iloc[1] == pytest.approx(0.0)


def test_one_up_one_down_drifts_on_the_shared_account():
    close = _frame([[100, 100], [110, 90], [110, 90]])
    target = _frame([[0.5, 0.5]] * 3)
    held = apply_band(target, target * 2, close, 0.2)
    # Account 1.0: legs 0.55 and 0.45, both inside the 20% band of 0.5.
    assert held.iloc[1].tolist() == pytest.approx([0.55, 0.45])
    result = simulate(held, close, close * 0, Costs(0, 0))
    assert result["turnover"].iloc[1] == pytest.approx(0.0)


def test_long_short_drift_uses_the_net_account():
    close = _frame([[100, 100], [110, 110], [110, 110]])
    target = _frame([[0.5, -0.5]] * 3)
    signal = _frame([[1, -1]] * 3)
    held = apply_band(target, signal, close, 0.2)
    # Long gains 0.05, short loses 0.05: the account stays 1.0 and each leg is worth 0.55.
    assert held.iloc[1].tolist() == pytest.approx([0.55, -0.55])
    result = simulate(held, close, close * 0, Costs(0, 0))
    assert result["turnover"].iloc[1] == pytest.approx(0.0)


def test_band_breach_trades_back_to_target():
    close = _frame([[100, 100], [200, 100], [200, 100]])
    target = _frame([[0.5, 0.5]] * 3)
    held = apply_band(target, target * 2, close, 0.2)
    # A grows to 1.0 of an account worth 1.5: 0.667 is more than 20% above 0.5.
    assert held.iloc[1].tolist() == pytest.approx([0.5, 0.5])


def test_missing_price_is_no_return_for_the_drift():
    close = _frame([[100, 100], [np.nan, 110], [100, 110]])
    target = _frame([[0.5, 0.5]] * 3)
    held = apply_band(target, target * 2, close, 0.2)
    assert np.isfinite(held.to_numpy()).all()
    assert held.iloc[1].tolist() == pytest.approx([0.5 / 1.05, 0.55 / 1.05])


def test_btc_filter_without_btc_is_refused():
    rng = np.random.default_rng(0)
    close = pd.DataFrame({"A/USDT:USDT": 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 300)))},
                         index=[i * DAY for i in range(300)])
    with pytest.raises(MissingRegimeInput, match="BTC"):
        trend_weights("tsmom_vol", {"lookback": 20, "btc_sma": 200}, close, close * 0)


def test_btc_filter_does_not_match_other_btc_named_contracts():
    rng = np.random.default_rng(0)
    close = pd.DataFrame({"BTCDOM/USDT:USDT": 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 300)))},
                         index=[i * DAY for i in range(300)])
    with pytest.raises(MissingRegimeInput):
        trend_weights("tsmom_vol", {"lookback": 20, "btc_sma": 200}, close, close * 0)


def test_btc_filter_with_short_history_blocks_longs():
    rng = np.random.default_rng(0)
    index = [i * DAY for i in range(300)]
    close = pd.DataFrame({"BTC/USDT:USDT": 100 * np.exp(np.cumsum(rng.normal(0.003, 0.02, 300))),
                          "ETH/USDT:USDT": 100 * np.exp(np.cumsum(rng.normal(0.003, 0.02, 300)))}, index=index)
    close.iloc[:150, 0] = np.nan  # BTC only from bar 150: no 200-bar average before bar 349
    weights = trend_weights("tsmom_vol", {"lookback": 20, "btc_sma": 200, "allow_short": False},
                            close, close * 0)
    assert (weights.clip(lower=0) == 0).all().all()


def test_evaluation_reports_a_family_that_cannot_run():
    rng = np.random.default_rng(4)
    index = [i * DAY for i in range(400)]
    close = pd.DataFrame({f"{c}/USDT:USDT": 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 400))) for c in ("ETH", "SOL")},
                         index=index)
    report = evaluate_trend_rules(close, close * 0, split_ms=index[300], bar_ms=DAY,
                                  grid={"hold": [{}], "tsmom_vol": [{"lookback": 20, "btc_sma": 200}]})
    assert report["version"] == TREND_RESEARCH_VERSION
    family = report["families"]["tsmom_vol"]
    assert family["verdict"] == "INSUFFICIENT_DATA"
    assert family["skipped"] == [{"params": {"lookback": 20, "btc_sma": 200}, "reason": "btc_filter_needs_btc"}]
    assert report["verdict"] != "GO"
    from learning.research.trend_research import render_markdown

    assert "INSUFFICIENT_DATA (btc_filter_needs_btc)" in render_markdown(report)


def test_basket_switch_keeps_the_shared_drift():
    close = _frame([[100, 100, 100], [110, 110, 100], [110, 110, 100]], columns=("A", "B", "C"))
    target = _frame([[0.5, 0.5, 0.0], [0.5, 0.0, 0.5], [0.5, 0.0, 0.5]], columns=("A", "B", "C"))
    signal = _frame([[1, 1, 0], [1, 0, 1], [1, 0, 1]], columns=("A", "B", "C"))
    held = apply_band(target, signal, close, 0.2)
    # B leaves and C enters at once (signal change); A keeps its shared-account drift (0.5).
    assert held.iloc[1].tolist() == pytest.approx([0.5, 0.0, 0.5])
