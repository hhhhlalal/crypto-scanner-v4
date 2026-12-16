import math

import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, simulate
from learning.research.trend_research import (
    apply_band,
    deflated_sharpe,
    donchian_state,
    evaluate_trend_rules,
    expected_max_sharpe,
    probabilistic_sharpe,
    render_markdown,
    trend_weights,
)

DAY = 86_400_000


def _panel(n=900, seed=0, drift=0.0):
    rng = np.random.default_rng(seed)
    index = [i * DAY for i in range(n)]
    data = {}
    for j, name in enumerate(["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "XRP/USDT:USDT",
                              "ADA/USDT:USDT", "DOGE/USDT:USDT", "LTC/USDT:USDT", "BNB/USDT:USDT"]):
        steps = rng.normal(drift, 0.03, n)
        data[name] = 100.0 * np.exp(np.cumsum(steps))
    close = pd.DataFrame(data, index=index)
    funding = pd.DataFrame(rng.normal(0.0001, 0.0002, close.shape), index=index, columns=close.columns)
    return close, funding


def test_donchian_long_enters_at_high_and_exits_at_rising_midpoint():
    close = pd.Series([10, 9, 8, 9, 11, 12, 13, 12.4, 11.9, 9.0, 8.0])
    state = donchian_state(close, 3)
    # Bar 4 closes at a new 3-bar high -> long; stop starts at mid(9, 11) = 10.
    assert state.iloc[4] == 1
    # Stop ratchets to 12 after bar 6 (mid of 11..13); close 11.9 at bar 8 exits.
    assert list(state.iloc[5:9]) == [1, 1, 1, 0]
    assert state.iloc[10] == 0


def test_donchian_short_mirror():
    close = pd.Series([10, 11, 12, 11, 9, 8, 7, 7.6, 8.1, 9.0])
    state = donchian_state(close, 3, allow_short=True)
    assert state.iloc[4] == -1
    assert state.iloc[8] == 0  # close 8.1 above the lowered stop (mid of 7..9 = 8)


def test_weights_use_only_past_data():
    close, funding = _panel(500)
    params = {"horizons": (5, 20, 60), "allow_short": True, "btc_sma": 50, "band": 0.2}
    full = trend_weights("donchian", params, close, funding)
    cut = 400
    changed = close.copy()
    changed.iloc[cut + 1:] *= 3.0  # rewrite the future
    partial = trend_weights("donchian", params, changed, funding)
    pd.testing.assert_frame_equal(full.iloc[: cut + 1], partial.iloc[: cut + 1])


@pytest.mark.parametrize("name,params", [
    ("tsmom_vol", {"lookback": 20, "allow_short": True, "btc_sma": 100}),
    ("carry_band", {"lookback": 9, "k": 2}),
])
def test_other_families_use_only_past_data(name, params):
    close, funding = _panel(400, seed=3)
    full = trend_weights(name, params, close, funding)
    changed_close, changed_funding = close.copy(), funding.copy()
    changed_close.iloc[301:] *= 0.5
    changed_funding.iloc[301:] *= -4
    partial = trend_weights(name, params, changed_close, changed_funding)
    pd.testing.assert_frame_equal(full.iloc[:301], partial.iloc[:301])


def test_vol_target_caps_sleeve_exposure():
    close, funding = _panel(600, seed=1)
    weights = trend_weights("donchian", {"horizons": (5, 10), "max_exposure": 2.0, "band": 0.0},
                            close, funding)
    assert weights.abs().max().max() <= 2.0 / close.shape[1] + 1e-12
    assert (weights >= 0).all().all()  # long only by default


def test_band_skips_small_resizes_but_follows_signal_changes():
    index = range(4)
    target = pd.DataFrame({"A": [0.5, 0.52, 0.8, 0.0]}, index=index)
    signal = pd.DataFrame({"A": [1, 1, 1, 0]}, index=index)
    close = pd.DataFrame({"A": [100.0, 100.0, 100.0, 100.0]}, index=index)
    held = apply_band(target, signal, close, 0.2)["A"].tolist()
    assert held == pytest.approx([0.5, 0.5, 0.8, 0.0])


def test_carry_band_hysteresis_holds_two_per_leg():
    close, funding = _panel(300, seed=2)
    weights = trend_weights("carry_band", {"lookback": 3, "k": 2}, close, funding)
    live = weights.iloc[50:]
    assert ((live > 0).sum(axis=1) <= 2).all()
    assert ((live < 0).sum(axis=1) <= 2).all()
    assert live.sum(axis=1).abs().max() < 1e-9  # dollar neutral
    plain = trend_weights("carry", {"lookback": 3, "k": 2}, close, funding)
    banded_turnover = simulate(weights, close, funding, Costs())["turnover"].sum()
    plain_turnover = simulate(plain, close, funding, Costs())["turnover"].sum()
    assert banded_turnover < plain_turnover


def test_probabilistic_and_deflated_sharpe():
    rng = np.random.default_rng(7)
    good = rng.normal(0.002, 0.01, 1000)
    noise = rng.normal(0.0, 0.01, 1000)
    assert probabilistic_sharpe(good) > 0.99
    assert 0.05 < probabilistic_sharpe(noise) < 0.95 or probabilistic_sharpe(noise) <= 0.05
    trials = [float(rng.normal(0, 0.03)) for _ in range(50)]
    hurdle = expected_max_sharpe(trials, 50)
    assert hurdle > 0
    assert deflated_sharpe(good, trials, 50) < probabilistic_sharpe(good)
    assert expected_max_sharpe(trials, 1) == 0.0


def test_random_walk_gives_no_go():
    close, funding = _panel(1500, seed=11)
    split = 1000 * DAY
    report = evaluate_trend_rules(close, funding, split_ms=split, costs=Costs(5, 2))
    assert report["verdict"] == "NO_GO"
    assert report["n_trials"] == 25 + 8 + 12 + 6
    don = report["families"]["donchian"]
    assert set(don["checks"]) >= {"oos_sharpe", "in_sample_deflated_sharpe", "oos_sharpe_at_double_costs"}
    assert don["out_of_sample"]["bars"] > 400
    text = render_markdown(report)
    assert "Trend and carry research: NO_GO" in text
    assert math.isfinite(don["out_of_sample"]["sharpe"])


def test_point_in_time_universe_uses_only_past_volume_and_keeps_delisted_coins():
    from learning.research.trend_research import point_in_time_universe

    days = 200
    index = [1_704_067_200_000 + i * DAY for i in range(days)]  # from 2024-01-01
    close = pd.DataFrame({"A": 1.0, "B": 1.0, "C": 1.0}, index=index)
    close.loc[index[170]:, "C"] = np.nan  # C is delisted on day 170 (June)
    volume = pd.DataFrame({"A": 1.0, "B": 2.0, "C": 3.0}, index=index)
    universe = point_in_time_universe(close, volume, top=2, volume_window=10, min_history=30)
    months = pd.to_datetime(universe.index, unit="ms", utc=True)
    may = universe[(months.month == 5)]
    assert may["C"].all() and may["B"].all() and not may["A"].any()
    assert not universe.loc[index[170]:, "C"].any()  # never held after delisting
    assert not universe.iloc[:31].any().any()  # needs history before the first ranking
    # Volume rewritten after day 120 cannot change the picks on day 120 or before.
    changed = volume.copy()
    changed.iloc[121:] = changed.iloc[121:][["C", "B", "A"]].to_numpy()
    again = point_in_time_universe(close, changed, top=2, volume_window=10, min_history=30)
    pd.testing.assert_frame_equal(universe.iloc[:121], again.iloc[:121])


def test_universe_limits_holdings():
    from learning.research.trend_research import point_in_time_universe

    close, funding = _panel(500, seed=5)
    volume = pd.DataFrame(1.0, index=close.index, columns=close.columns)
    volume["BTC/USDT:USDT"] = 5.0
    volume["ETH/USDT:USDT"] = 4.0
    universe = point_in_time_universe(close, volume, top=2, volume_window=10, min_history=30)
    weights = trend_weights("tsmom_vol", {"lookback": 20, "allow_short": True}, close, funding, universe=universe)
    outside = weights.drop(columns=["BTC/USDT:USDT", "ETH/USDT:USDT"])
    assert (outside.abs().sum().sum()) == 0.0
    report = evaluate_trend_rules(close, funding, split_ms=350 * DAY, universe=universe,
                                  grid={"hold": [{}], "tsmom_vol": [{"lookback": 20}]})
    assert report["universe"]["ever_selected"] == ["BTC/USDT:USDT", "ETH/USDT:USDT"]
    assert "one_bar_late" in report["families"]["tsmom_vol"]


def test_tradable_panel_blanks_dead_and_unfunded_bars():
    from learning.research.trend_research import tradable_panel

    close = pd.DataFrame({"A": [1.0, 1.0, 1.0, 1.0], "B": [2.0, 2.0, 2.0, 2.0]})
    funding = pd.DataFrame({"A": [0.0, 0.0, np.nan, np.nan], "B": [0.0, 0.0, 0.0, 0.0]})
    volume = pd.DataFrame({"A": [5.0, 5.0, 5.0, 5.0], "B": [5.0, 0.0, 0.0, 5.0]})
    clean = tradable_panel(close, funding, volume)
    assert clean["A"].isna().tolist() == [False, False, True, True]
    assert clean["B"].isna().tolist() == [False, True, True, False]
