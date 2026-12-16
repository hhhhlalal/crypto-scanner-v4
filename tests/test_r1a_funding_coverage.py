"""R1a: a missing funding value must not drop a loss day or count as zero.

Before the fix, ``simulate`` dropped every bar where any coin lacked the next
funding value, held or not. One missing cell on the shock day turned an
out-of-sample loss of -14.18% (NO_GO) into a gain of +7.15% (GO).
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, evaluate_rules, rule_weights, simulate
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules

DAY = 86_400_000
IDX = 1_735_689_600_000 + np.arange(400) * DAY
SPLIT = int(IDX[200])


def _shock_panel(drift=0.001, shock=True):
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(drift, .002, 400)))
    if shock:
        price[310:] *= .60
    close = pd.DataFrame({"A": price, "B": 100.0}, index=IDX)
    return close, close * 0


def run_tsmom(missing=None, at=310, grid=None):
    close, funding = _shock_panel()
    params = {"lookback": 20}
    if missing is not None:
        funding.loc[IDX[at], missing] = np.nan
    w = rule_weights("tsmom", params, close, funding).iloc[309]
    assert w["A"] > 0 and w["B"] == 0
    out = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=grid or {"tsmom": [params]})
    return out, out["families"]["tsmom"]["out_of_sample"]


# -- the reproduced case -----------------------------------------------------------

def test_flat_coin_missing_funding_keeps_loss():
    reference, complete = run_tsmom()
    report, actual = run_tsmom("B")
    assert reference["verdict"] == "NO_GO" and complete["bars"] == 199
    assert complete["total_return_pct"] == pytest.approx(-14.1759, abs=1e-4)
    assert actual["bars"] == complete["bars"]
    assert np.isclose(actual["total_return_pct"], complete["total_return_pct"], atol=1e-9, rtol=0)
    assert report["verdict"] == reference["verdict"]
    assert actual.get("funding_pending_bars", 0) == 0


def test_flat_coin_missing_funding_keeps_every_row_and_value():
    close, funding = _shock_panel()
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding)
    reference = simulate(weights, close, funding, Costs())
    gap = funding.copy()
    gap.loc[IDX[310], "B"] = np.nan
    actual = simulate(weights, close, gap, Costs())
    assert actual.index.equals(reference.index)
    for column in ("gross", "funding", "cost", "turnover", "net"):
        assert np.allclose(actual[column], reference[column], atol=1e-12, rtol=0), column


def test_held_coin_unknown_funding_blocks_go():
    report, actual = run_tsmom("A")
    assert report["verdict"] != "GO"
    assert report["families"]["tsmom"]["verdict"] == "PENDING_DATA"
    # The day is kept, with its known price move and cost; its funding is pending, not zero.
    assert actual["bars"] == 199 and actual["funding_pending_bars"] == 1
    assert actual["first_funding_pending_ms"] == int(IDX[309])
    assert actual["funding_pending_symbols"] == ["A"]
    assert actual["net_basis"] == "known_part"
    assert actual["total_return_pct"] == pytest.approx(-14.1759, abs=1e-4)


def test_unknown_funding_is_not_booked_as_zero():
    close, funding = _shock_panel()
    funding = funding + 0.001  # longs pay 0.1% per bar
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding)
    gap = funding.copy()
    gap.loc[IDX[310], "A"] = np.nan
    frame = simulate(weights, close, gap, Costs())
    row = frame.loc[IDX[309]]
    assert row["funding_pending"] == 1
    assert np.isnan(row["funding"]) and np.isnan(row["net"])
    assert row["gross"] == pytest.approx(weights.loc[IDX[309], "A"] * (close["A"].iloc[310] / close["A"].iloc[309] - 1))
    assert row["net_known_part"] == pytest.approx(row["gross"] - row["cost"])
    # Every other row still pays its known funding.
    other = frame.drop(index=IDX[309])
    assert (other["funding_pending"] == 0).all() and other["net"].notna().all()


def test_late_funding_restores_the_reference_without_moving_other_rows():
    close, funding = _shock_panel()
    funding = funding + 0.0002
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding)
    full = simulate(weights, close, funding, Costs())
    gap = funding.copy()
    gap.loc[IDX[310], "A"] = np.nan
    pending = simulate(weights, close, gap, Costs())
    assert pending.index.equals(full.index)
    same = pending.index != IDX[309]
    assert np.allclose(pending.loc[same, "net"], full.loc[same, "net"], atol=1e-15, rtol=0)
    assert pending.loc[IDX[309], "net_known_part"] == pytest.approx(
        full.loc[IDX[309], "net"] - full.loc[IDX[309], "funding"])


def test_pending_in_sample_blocks_parameter_choice():
    close, funding = _shock_panel()
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding)
    held_in_sample = int(np.flatnonzero((weights["A"] != 0).to_numpy() & (IDX < SPLIT - 2 * DAY))[-1])
    funding.loc[IDX[held_in_sample + 1], "A"] = np.nan
    report = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY,
                            grid={"tsmom": [{"lookback": 10}, {"lookback": 20}]})
    family = report["families"]["tsmom"]
    assert family["verdict"] == "PENDING_DATA" and family["chosen_params"] is None
    assert family["in_sample"]["funding_pending_bars"] >= 1
    assert report["verdict"] == "PENDING_DATA"


# -- edges ------------------------------------------------------------------------------

def test_short_position_with_unknown_funding_is_pending_and_known_funding_is_received():
    index = IDX[:6]
    close = pd.DataFrame({"A": [100.0, 99, 98, 97, 96, 95]}, index=index)
    weights = pd.DataFrame({"A": [-1.0] * 6}, index=index)
    funding = pd.DataFrame({"A": [0.001] * 6}, index=index)
    known = simulate(weights, close, funding, Costs(0, 0))
    assert known["funding"].iloc[0] == pytest.approx(0.001)  # shorts receive
    funding.iloc[3, 0] = np.nan
    frame = simulate(weights, close, funding, Costs(0, 0))
    assert frame["funding_pending"].tolist() == [0, 0, 1, 0, 0]
    assert np.isnan(frame["net"].iloc[2])


def test_only_the_bar_still_held_needs_funding_when_the_position_changes():
    index = IDX[:6]
    close = pd.DataFrame({"A": [100.0, 101, 102, 103, 104, 105]}, index=index)
    weights = pd.DataFrame({"A": [1.0, 1.0, 0.0, 0.0, 1.0, 1.0]}, index=index)
    funding = pd.DataFrame({"A": [0.0] * 6}, index=index)
    # Funding settled during bar 3 is owed by the row-2 position, which is flat.
    funding.iloc[3, 0] = np.nan
    frame = simulate(weights, close, funding, Costs(0, 0))
    assert frame["funding_pending"].sum() == 0 and frame["net"].notna().all()
    # Funding settled during bar 2 is owed by the row-1 position, which is long.
    funding.iloc[3, 0] = 0.0
    funding.iloc[2, 0] = np.nan
    frame = simulate(weights, close, funding, Costs(0, 0))
    assert frame["funding_pending"].tolist() == [0, 1, 0, 0, 0]


def test_zero_funding_is_known_not_missing():
    close, funding = _shock_panel()
    assert (funding == 0).all().all()
    frame = simulate(rule_weights("tsmom", {"lookback": 20}, close, funding), close, funding, Costs())
    assert frame["funding_pending"].sum() == 0 and frame["net"].notna().all()


def test_many_coins_only_held_coins_count():
    index = IDX[:5]
    close = pd.DataFrame({"A": [100.0, 101, 102, 103, 104], "B": 50.0, "C": [10.0, 9, 8, 7, 6]}, index=index)
    weights = pd.DataFrame({"A": 0.5, "B": 0.0, "C": -0.5}, index=index)
    funding = pd.DataFrame(0.0001, index=index, columns=close.columns)
    funding.loc[index[2], "B"] = np.nan  # flat coin
    funding.loc[index[3], "C"] = np.nan  # held short
    frame = simulate(weights, close, funding, Costs(0, 0))
    assert len(frame) == 4
    assert frame["funding_pending"].tolist() == [0, 0, 1, 0]


def test_conflicting_funding_given_as_unknown_is_pending():
    # A conflicting record (funding-schedule-v1) is unknown funding: NaN in the panel.
    index = IDX[:4]
    close = pd.DataFrame({"A": [100.0, 100, 100, 100]}, index=index)
    weights = pd.DataFrame({"A": [1.0] * 4}, index=index)
    funding = pd.DataFrame({"A": [0.0, np.nan, 0.0, 0.0]}, index=index)
    frame = simulate(weights, close, funding, Costs(0, 0))
    assert frame["funding_pending"].tolist() == [1, 0, 0]


def test_last_row_has_no_next_bar_by_design_and_is_not_pending():
    index = IDX[:4]
    close = pd.DataFrame({"A": [100.0, 101, 102, 103]}, index=index)
    weights = pd.DataFrame({"A": [1.0] * 4}, index=index)
    funding = pd.DataFrame({"A": [0.0, 0.0, 0.0, np.nan]}, index=index)
    frame = simulate(weights, close, funding, Costs(0, 0))
    # Row 2 holds over bar 3, whose funding is unknown: pending. Row 3 has no next bar.
    assert list(frame.index) == list(index[:3])
    assert frame["funding_pending"].tolist() == [0, 0, 1]


def test_delisted_coin_owes_no_funding_after_settlement():
    index = IDX[:6]
    close = pd.DataFrame({"A": [100.0, 100, 100, 100, 100, 100], "B": [10.0, 10, 10, np.nan, np.nan, np.nan]},
                         index=index)
    weights = pd.DataFrame({"A": 0.5, "B": 0.5}, index=index)
    funding = pd.DataFrame({"A": 0.0, "B": [0.0, 0.0, 0.0, np.nan, np.nan, np.nan]}, index=index)
    settlements = {"B": {"settled_at_ms": int(index[2]) + DAY // 2, "price": 9.0}}
    frame = simulate(weights, close, funding, Costs(0, 0), settlements=settlements)
    assert frame["funding_pending"].sum() == 0
    assert int(frame["settled_exits"].sum()) == 1 and not frame["exit_price_missing"].any()


def test_appending_future_data_does_not_change_past_rows():
    close, funding = _shock_panel()
    funding = funding + 0.0001
    funding.loc[IDX[150], "A"] = np.nan
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding)
    full = simulate(weights, close, funding, Costs())
    cut = 300
    prefix = simulate(weights.iloc[:cut], close.iloc[:cut], funding.iloc[:cut], Costs())
    shared = prefix.index[:-1]  # the prefix's last row has no next bar yet
    for column in ("gross", "cost", "turnover", "funding_pending", "net_known_part"):
        assert np.allclose(prefix.loc[shared, column], full.loc[shared, column], atol=1e-15, rtol=0), column


def test_carry_signal_funding_is_separate_from_settlement_funding():
    rng = np.random.default_rng(7)
    index = IDX[:60]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, .01, (60, 4)), axis=0)),
                         index=index, columns=list("ABCD"))
    funding = pd.DataFrame(rng.normal(0, .0005, (60, 4)), index=index, columns=list("ABCD"))
    params = {"lookback": 3, "k": 1}
    weights = rule_weights("carry", params, close, funding)
    row = 40
    flat = [c for c in close.columns if weights.iloc[row][c] == 0.0][0]
    gap = funding.copy()
    gap.iloc[row + 1, gap.columns.get_loc(flat)] = np.nan
    # The signal sees the gap (that coin cannot be ranked for a few closes) ...
    signal = rule_weights("carry", params, close, gap)
    # ... and settlement charges only what the rule held, so no bar is lost.
    reference = simulate(signal, close, funding, Costs())
    actual = simulate(signal, close, gap, Costs())
    assert actual.index.equals(reference.index)
    assert actual.loc[index[row], "funding_pending"] == 0


# -- positive control: complete good evidence can still pass -------------------------------

def test_complete_strong_evidence_still_passes():
    close, funding = _shock_panel(drift=0.003, shock=False)
    report = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    assert report["verdict"] == "GO"
    assert report["families"]["tsmom"]["out_of_sample"]["funding_pending_bars"] == 0


# -- trend research shares simulate --------------------------------------------------------

TREND_GRID = {"tsmom_vol": [{"lookback": 20, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2}]}


def _trend(missing=None, **kwargs):
    close, funding = _shock_panel()
    if missing is not None:
        funding.loc[IDX[310], missing] = np.nan
    report = evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID, prior_trials=0,
                                  **kwargs)
    return report, report["families"]["tsmom_vol"], None


def test_trend_flat_coin_missing_funding_keeps_loss():
    reference, ref_family, _ = _trend()
    report, family, _ = _trend("B")
    assert family["out_of_sample"]["bars"] == ref_family["out_of_sample"]["bars"]
    assert family["out_of_sample"]["total_return_pct"] == pytest.approx(
        ref_family["out_of_sample"]["total_return_pct"], abs=1e-9)
    assert report["verdict"] == reference["verdict"]


def test_trend_held_coin_unknown_funding_blocks_go():
    # 199 out-of-sample days with the default 365 needed is a NO_GO whatever the
    # funding turns out to be (R1a review, P2); the pending bar is still shown.
    report, family, _ = _trend("A")
    assert family["verdict"] == "NO_GO" and report["verdict"] != "GO"
    assert family["certain_failures"] == ["oos_bars"]
    assert family["out_of_sample"]["funding_pending_bars"] == 1
    assert family["checks"]["oos_funding_known"]["pass"] is False
    # With no certain failure the same pending bar reads PENDING_DATA, never GO.
    report, family, _ = _trend("A", criteria=TrendGoCriteria(min_oos_bars=150))
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
    assert family["certain_failures"] == []
