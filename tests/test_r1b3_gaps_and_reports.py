"""R1b-3 (2/3): gaps inside the period, certain NO_GO with pending bars, known-part labels.

Plan of 13/12/2026, R1b-3:
  P2-1  NO_GO before the data is complete only when a check no funding value can
        change has already decided it; the pending bars are still reported, and no
        funding cap is invented to turn a pending bar into a verdict.
  P2-2  A gap inside the period: a held coin with no price at the end of a bar
        (its mark carried forward) cannot back a GO.
  P2-3  The known part, and why the rest waits, are shown in the rule-paper
        Markdown too, not only "n/a".

The panels are synthetic; no real archive is in the repository.
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, GoCriteria, evaluate_rules, render_markdown, rule_weights, simulate
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules, trend_weights
from learning.research.trend_research import render_markdown as render_trend_markdown

DAY = 86_400_000
IDX = 1_735_689_600_000 + np.arange(400) * DAY          # 2025-01-01, daily
SPLIT = int(IDX[200])
GRID = {"tsmom": [{"lookback": 20}]}
TREND_GRID = {"tsmom_vol": [{"lookback": 20, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2}]}
TREND_CRITERIA = TrendGoCriteria(min_oos_bars=120, min_deflated_sharpe=0.0, min_positive_year_share=0.0)


def _panel(drift=0.003):
    price = 100.0 * np.exp(np.cumsum(np.random.default_rng(42).normal(drift, 0.01, len(IDX))))
    close = pd.DataFrame({"A": price, "B": 100.0}, index=IDX)
    return close, close * 0.0


def _rule(close, funding, split=SPLIT):
    return evaluate_rules(close, funding, split_ms=split, bar_ms=DAY, grid=GRID)


def _trend(close, funding):
    return evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID, prior_trials=0,
                                criteria=TREND_CRITERIA)


def _held_row(weights, symbol, after):
    """First row after ``after`` whose previous row holds ``symbol`` (so a gap there is a stale mark)."""
    for i in range(after, len(IDX) - 5):
        if weights.iloc[i - 1][symbol] != 0.0:
            return i
    raise AssertionError("the rule never holds the coin")


# -- P2-2: a held coin's missing price inside the period ---------------------------------

def test_clean_panel_is_go_positive_control():
    close, funding = _panel()
    family = _rule(close, funding)["families"]["tsmom"]
    assert family["verdict"] == "GO"
    assert family["out_of_sample"]["stale_marks"] == 0


def test_held_coin_price_gap_mid_period_cannot_back_go():
    close, funding = _panel()
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 250)
    close.loc[IDX[row], "A"] = np.nan          # B still has a price: the row is not a missing bar
    report = _rule(close, funding)
    family = report["families"]["tsmom"]
    oos = family["out_of_sample"]
    assert oos["stale_marks"] == 1
    assert oos["exit_price_missing_bars"] == 0
    # Before R1b-3 this was GO over 199 bars: the move across the gap was booked
    # a bar late and nothing in the verdict said a held coin had no price.
    assert family["verdict"] == "PENDING_DATA"
    assert "held_price_missing" in family["pending_reasons"]
    assert oos["stale_mark_symbols"] == ["A"]
    assert oos["first_stale_mark_ms"] == int(IDX[row - 1])
    assert report["verdict"] != "GO"


def test_price_gap_on_a_coin_not_held_changes_nothing_control():
    close, funding = _panel()
    weights = rule_weights("tsmom", GRID["tsmom"][0], close, funding)
    assert (weights["B"] == 0.0).all()         # flat price: tsmom never holds B
    close.loc[IDX[260], "B"] = np.nan
    gapped = _rule(close, funding)["families"]["tsmom"]
    # tsmom spreads its weight over the coins that have a price, so A's weight moves
    # on that bar; that is the rule, not the gap check. No held coin lost its mark.
    assert gapped["verdict"] == "GO"
    assert gapped["out_of_sample"]["stale_marks"] == 0
    assert gapped["pending_reasons"] == []


def test_loading_the_missing_price_restores_go():
    close, funding = _panel()
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 250)
    gapped = close.copy()
    gapped.loc[IDX[row], "A"] = np.nan
    assert _rule(gapped, funding)["families"]["tsmom"]["verdict"] == "PENDING_DATA"
    assert _rule(close, funding)["families"]["tsmom"]["verdict"] == "GO"


def test_price_gap_on_a_losing_rule_is_never_go_negative_control():
    # No drift: the rule fails on its numbers. A held-coin gap does not turn that
    # into GO; it waits like a pending funding bar, since the split of the move
    # across the two bars changes Sharpe and the bootstrap.
    close, funding = _panel(drift=0.0)
    assert _rule(close, funding)["families"]["tsmom"]["verdict"] == "NO_GO"
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 250)
    close.loc[IDX[row], "A"] = np.nan
    family = _rule(close, funding)["families"]["tsmom"]
    assert family["verdict"] == "PENDING_DATA"


def test_certain_failure_wins_over_a_price_gap_and_still_lists_it():
    close, funding = _panel()
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 330)
    close.loc[IDX[row], "A"] = np.nan
    family = _rule(close, funding, split=int(IDX[320]))["families"]["tsmom"]   # < 120 OOS bars
    assert family["certain_failures"] == ["oos_bars"]
    assert family["verdict"] == "NO_GO"
    assert family["pending_reasons"] == ["held_price_missing"]


def test_trend_held_coin_price_gap_cannot_back_go():
    close, funding = _panel()
    assert _trend(close, funding)["families"]["tsmom_vol"]["verdict"] == "GO"
    weights = trend_weights("tsmom_vol", TREND_GRID["tsmom_vol"][0], close, funding, bars_per_year=365.0)
    row = _held_row(weights, "A", 250)
    close.loc[IDX[row], "A"] = np.nan
    family = _trend(close, funding)["families"]["tsmom_vol"]
    assert family["out_of_sample"]["stale_marks"] >= 1
    assert family["checks"]["oos_prices_known"]["pass"] is False
    assert family["verdict"] == "PENDING_DATA"
    assert "held_price_missing" in family["pending_reasons"]


def test_trend_price_gap_on_a_coin_not_held_is_still_go():
    close, funding = _panel()
    close.loc[IDX[260], "B"] = np.nan
    family = _trend(close, funding)["families"]["tsmom_vol"]
    assert family["verdict"] == "GO"
    assert family["checks"]["oos_prices_known"]["pass"] is True


def test_markdown_says_why_a_family_waits_for_a_price():
    close, funding = _panel()
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 250)
    close.loc[IDX[row], "A"] = np.nan
    text = render_markdown(_rule(close, funding))
    assert "PENDING_DATA (A has no price for 1 bar" in text


# -- P2-1: an early NO_GO still reports its pending bars, and no funding cap ---------------

def _shock_panel():
    close, funding = _panel()
    close.loc[IDX[300]:, "A"] = close.loc[IDX[300], "A"] * 0.5      # a held coin halves
    return close, funding


def test_pending_shock_without_a_certain_failure_stays_pending_no_funding_cap():
    close, funding = _shock_panel()
    funding.loc[IDX[310], "A"] = np.nan
    weights = rule_weights("tsmom", GRID["tsmom"][0], close, funding)
    assert weights.loc[IDX[309], "A"] != 0.0
    family = _rule(close, funding)["families"]["tsmom"]
    # The known part loses money, but an unknown funding value has no bound here:
    # the plan says do not invent a cap, so the family waits.
    assert family["out_of_sample"]["total_return_pct"] < 0.0
    assert family["certain_failures"] == []
    assert family["verdict"] == "PENDING_DATA"
    assert family["pending_reasons"] == ["funding_pending_out_of_sample"]
    assert "funding_cap" not in str(family)


def test_certain_no_go_still_shows_its_pending_bars_in_markdown():
    close, funding = _panel()
    funding.loc[IDX[340], "A"] = np.nan
    weights = rule_weights("tsmom", GRID["tsmom"][0], close, funding)
    assert weights.loc[IDX[339], "A"] != 0.0
    report = _rule(close, funding, split=int(IDX[320]))
    family = report["families"]["tsmom"]
    assert family["verdict"] == "NO_GO"
    assert family["certain_failures"] == ["oos_bars"]
    assert family["out_of_sample"]["funding_pending_bars"] == 1
    text = render_markdown(report)
    assert "NO_GO (too few out-of-sample bars; 1 bar waits for funding)" in text


def test_known_part_numbers_are_marked_in_both_markdowns():
    close, funding = _panel()
    funding.loc[IDX[300], "A"] = np.nan
    rule_text = render_markdown(_rule(close, funding))
    assert "* known part only" in rule_text
    trend_text = render_trend_markdown(_trend(close, funding))
    assert "* known part only" in trend_text


def test_complete_markdown_has_no_known_part_marker_control():
    close, funding = _panel()
    assert "known part only" not in render_markdown(_rule(close, funding))
    assert "known part only" not in render_trend_markdown(_trend(close, funding))


# -- P2-3: rule-paper's backtest reference ---------------------------------------------------

def _paper_report(reference):
    return {"trial_id": "t1", "rule": "tsmom", "params": {"lookback": 20}, "decisions_recorded": 3,
            "forward": {"periods_closed": 2, "periods_settled": 2, "periods_price_pending": 0,
                        "periods_cost_pending": 0, "periods_funding_pending": 0, "total_return_pct": 0.5,
                        "mean_pct_per_period": 0.25, "sharpe_annualized": 1.0, "max_drawdown_pct": 0.0,
                        "cost_pct": 0.1, "funding_pct": -0.01},
            "backtest_reference": reference, "current_target": {}}


def test_rule_paper_reference_waiting_for_funding_shows_the_known_part():
    from learning.research.rule_paper import backtest_reference, render_paper_markdown

    close, funding = _panel()
    funding.loc[IDX[150], "A"] = np.nan
    result = simulate(rule_weights("tsmom", GRID["tsmom"][0], close, funding), close, funding, Costs())
    reference = backtest_reference(result, close.index, reference_start_ms=int(IDX[100]),
                                   forward_start_ms=int(IDX[250]))
    assert reference["status"] == "pending_data"
    assert reference["funding_pending_bars"] == 1
    assert reference["funding_pending_symbols"] == ["A"]
    known = reference["known_part"]
    assert known["net_basis"] == "known_part"
    assert known["sharpe"] is not None and known["total_return_pct"] is not None
    text = render_paper_markdown(_paper_report(reference))
    # Before R1b-3 every backtest cell read "n/a" and nothing said why.
    assert "Backtest reference waits for funding on 1 of" in text
    assert "A" in text.split("waits for funding", 1)[1].splitlines()[0]
    assert f"| Total return % | 0.50 | {known['total_return_pct']:.2f}* |" in text
    assert "* known part only" in text


def test_rule_paper_complete_reference_is_unchanged_control():
    from learning.research.rule_paper import backtest_reference, render_paper_markdown
    from learning.research.rule_portfolio import selection_slice, summarize

    close, funding = _panel()
    result = simulate(rule_weights("tsmom", GRID["tsmom"][0], close, funding), close, funding, Costs())
    reference = backtest_reference(result, close.index, reference_start_ms=int(IDX[100]),
                                   forward_start_ms=int(IDX[250]))
    plain = summarize(selection_slice(result, close.index, split_ms=int(IDX[250]),
                                      start_ms=int(IDX[100]))["net"], 365.0)
    assert reference["total_return_pct"] == pytest.approx(plain["total_return_pct"])
    assert reference["sharpe"] == pytest.approx(plain["sharpe"])
    assert "known_part" not in reference
    text = render_paper_markdown(_paper_report(reference))
    assert "waits for funding" not in text and "known part only" not in text
    assert f"| Total return % | 0.50 | {plain['total_return_pct']:.2f} |" in text


def test_rule_paper_reference_with_a_held_price_gap_says_so():
    from learning.research.rule_paper import backtest_reference, render_paper_markdown

    close, funding = _panel()
    row = _held_row(rule_weights("tsmom", GRID["tsmom"][0], close, funding), "A", 150)
    close.loc[IDX[row], "A"] = np.nan
    result = simulate(rule_weights("tsmom", GRID["tsmom"][0], close, funding), close, funding, Costs())
    reference = backtest_reference(result, close.index, reference_start_ms=int(IDX[100]),
                                   forward_start_ms=int(IDX[250]))
    assert reference["stale_marks"] == 1
    text = render_paper_markdown(_paper_report(reference))
    assert "A has no price for 1 bar" in text
