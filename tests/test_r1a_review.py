"""R1a review (12/12/2026): P1-1, P1-2 and P2 found after #120.

P1-1  The day that holds the last archived settlement was treated as complete.
      BTC's November file ends at 30/11 16:00, so the 30/11 bar summed 08:00 and
      16:00 and counted the missing 01/12 00:00 settlement as zero; loading the
      December file then changed the number with no flag.
P1-2  On real multi-coin data rule research said PENDING_DATA for every family,
      so it could never conclude on the part of the data that is complete.
P2    PENDING_DATA hid a NO_GO that was already certain; a whole missing bar was
      not reported; a few side numbers had no basis label; out-of-order or
      duplicated rows gave wrong numbers with no error (older than #120).

No real archive is in the repository and this environment cannot reach
data.binance.vision, so the real patterns are rebuilt here from their shape.
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_portfolio import Costs, GoCriteria, evaluate_rules, load_panel, rule_weights, simulate
from learning.store import LearningStore
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules, tradable_panel

DAY = 86_400_000
HOUR = 3_600_000
NOV25 = 1_732_492_800_000          # 2024-11-25 00:00 UTC
NOV29, NOV30, DEC01 = NOV25 + 4 * DAY, NOV25 + 5 * DAY, NOV25 + 6 * DAY
BTC = "BTC/USDT:USDT"


def _store(tmp_path, days, stamps, symbol=BTC, start=NOV25):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    index = pd.to_datetime([start + i * DAY for i in range(days)], unit="ms", utc=True)
    bars = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=index)
    store.append_bars("binance", symbol, "1d", bars)
    store.append_funding_rates("binance", symbol, [{"funding_time_ms": int(t), "funding_rate": float(r)}
                                                   for t, r in stamps])
    return store


def _eight_hourly(first, last, rate=0.0001, jitter_ms=0):
    return [(t + jitter_ms, rate) for t in range(first, last + 1, 8 * HOUR)]


# -- P1-1: the last archived day is not complete until its last settlement is in ----------

def test_btc_30_november_without_midnight_settlement_is_pending(tmp_path):
    # November file: 25/11 00:00 .. 30/11 16:00. Daily klines already run into December.
    store = _store(tmp_path, 11, _eight_hourly(NOV25, NOV30 + 16 * HOUR))
    close, funding = load_panel(store, "binance", [BTC], "1d")
    column = funding[BTC]
    assert column.loc[NOV29] == pytest.approx(0.0003)   # 29/11 08:00, 16:00 and 30/11 00:00
    # 30/11 owns 30/11 08:00, 16:00 and 01/12 00:00; the last one is not archived.
    assert np.isnan(column.loc[NOV30])
    held = pd.DataFrame(1.0, index=close.index, columns=close.columns)
    frame = simulate(held, close, funding, Costs(0, 0))
    assert frame.loc[NOV29, "funding_pending"] == 1      # weights set at 29/11 hold through 30/11
    assert np.isnan(frame.loc[NOV29, "funding"])


def test_december_file_turns_pending_day_known_never_a_silent_change(tmp_path):
    store = _store(tmp_path, 11, _eight_hourly(NOV25, NOV30 + 16 * HOUR))
    _, before = load_panel(store, "binance", [BTC], "1d")
    store.append_funding_rates("binance", BTC, [{"funding_time_ms": DEC01, "funding_rate": 0.0005},
                                                {"funding_time_ms": DEC01 + 8 * HOUR, "funding_rate": 0.0001}])
    _, after = load_panel(store, "binance", [BTC], "1d")
    assert np.isnan(before[BTC].loc[NOV30])                         # flagged as unknown before
    assert after[BTC].loc[NOV30] == pytest.approx(0.0001 + 0.0001 + 0.0005)
    # Every bar that was known before keeps exactly its value.
    known = before[BTC].notna()
    assert np.allclose(before[BTC][known], after[BTC][known], atol=0, rtol=0)


def test_settlement_times_with_millisecond_jitter_still_leave_last_day_pending(tmp_path):
    # Exchange timestamps are not always on the exact second.
    store = _store(tmp_path, 11, _eight_hourly(NOV25, NOV30 + 16 * HOUR, jitter_ms=3))
    _, funding = load_panel(store, "binance", [BTC], "1d")
    assert np.isnan(funding[BTC].loc[NOV30])


def test_interval_change_from_four_to_eight_hours_is_not_a_gap(tmp_path):
    # 60 days at 4 h, then 30 days at 8 h: the 4 h steps are the majority, so a
    # global median calls every 8 h step a gap and every later bar unknown.
    start = NOV25 - 90 * DAY
    stamps = [(t, 0.0001) for t in range(start + 4 * HOUR, start + 60 * DAY + 1, 4 * HOUR)]
    stamps += [(t, 0.0001) for t in range(start + 60 * DAY + 8 * HOUR, start + 89 * DAY + 16 * HOUR + 1, 8 * HOUR)]
    store = _store(tmp_path, 90, stamps, start=start)
    _, funding = load_panel(store, "binance", [BTC], "1d")
    column = funding[BTC].to_numpy()
    assert np.allclose(column[1:59], 0.0006) and np.allclose(column[60:89], 0.0003)
    assert np.isnan(column[89])          # last day: the next 8 h settlement is not archived


def test_real_gap_after_an_interval_change_is_still_unknown(tmp_path):
    start = NOV25 - 90 * DAY
    stamps = [(t, 0.0001) for t in range(start + 4 * HOUR, start + 60 * DAY + 1, 4 * HOUR)]
    stamps += [(t, 0.0001) for t in range(start + 60 * DAY + 8 * HOUR, start + 89 * DAY + 16 * HOUR + 1, 8 * HOUR)
               if not start + 70 * DAY <= t < start + 71 * DAY]
    store = _store(tmp_path, 90, stamps, start=start)
    _, funding = load_panel(store, "binance", [BTC], "1d")
    column = funding[BTC].to_numpy()
    assert np.isnan(column[69]) and np.isnan(column[70])   # 70/00:00 .. 70/16:00 are missing
    assert column[68] == pytest.approx(0.0003) and column[71] == pytest.approx(0.0003)


# -- P1-2: rule research concludes on the complete part of a 20-coin panel ----------------

IDX20 = 1_672_531_200_000 + np.arange(520) * DAY
SPLIT20 = int(IDX20[300])
LAG = 12        # funding archive ends 12 days before the daily klines
LATE = 40       # two coins whose funding archive starts 40 days after their prices


def _twenty_coins(hole=None):
    rng = np.random.default_rng(3)
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, .03, (520, 20)), axis=0)), index=IDX20,
                         columns=[f"C{i:02d}" for i in range(20)])
    funding = pd.DataFrame(0.0001, index=IDX20, columns=close.columns)
    funding.iloc[-LAG:] = np.nan
    funding.iloc[:LATE, -2:] = np.nan
    if hole is not None:
        funding.iloc[hole[0], hole[1]] = np.nan
    return close, funding


def _cut_by_hand(close, funding):
    """The complete part, cut by hand: closes before a coin's funding blanked, tail dropped."""
    end = len(close) - LAG                     # first row whose funding is unknown
    cut_close = close.iloc[:end].copy()
    cut_close.iloc[:LATE, -2:] = np.nan
    return cut_close, funding.iloc[:end]


COMPLETE_END = int(IDX20[-LAG - 1])   # last bar whose funding is known


def test_twenty_coins_rule_research_reaches_a_verdict_on_complete_part():
    # R1b-3: the cut at the funding archive counts once it is stated (--end).
    close, funding = _twenty_coins()
    report = evaluate_rules(close, funding, split_ms=SPLIT20, bar_ms=DAY, end_ms=COMPLETE_END)
    for name, family in report["families"].items():
        if name != "hold":
            assert family["verdict"] in ("GO", "NO_GO"), (name, family["verdict"])
            assert family["out_of_sample"]["funding_pending_bars"] == 0
            assert family["chosen_params"] is not None
    assert report["verdict"] in ("GO", "NO_GO")
    window = report["evaluation_window"]
    assert window["end_ms"] == COMPLETE_END
    assert report["measurement"]["excluded"]["after_requested_end"] == LAG
    assert report["measurement"]["blockers"] == []
    assert window["tradable_from_ms"] == {"C18": int(IDX20[LATE]), "C19": int(IDX20[LATE])}


def test_twenty_coins_verdict_equals_the_hand_cut_complete_panel():
    close, funding = _twenty_coins()
    report = evaluate_rules(close, funding, split_ms=SPLIT20, bar_ms=DAY, end_ms=COMPLETE_END)
    cut_close, cut_funding = _cut_by_hand(close, funding)
    reference = evaluate_rules(cut_close, cut_funding, split_ms=SPLIT20, bar_ms=DAY)
    for name, family in report["families"].items():
        mine, ref = family["out_of_sample"], reference["families"][name]["out_of_sample"]
        assert family["verdict"] == reference["families"][name]["verdict"], name
        assert family["chosen_params"] == reference["families"][name]["chosen_params"], name
        assert mine["bars"] == ref["bars"], name
        assert mine["total_return_pct"] == pytest.approx(ref["total_return_pct"], abs=1e-9), name


def test_twenty_coins_hole_inside_the_window_still_blocks():
    # A held coin's unknown funding inside the complete part is never zero.
    close, funding = _twenty_coins(hole=(400, 0))
    report = evaluate_rules(close, funding, split_ms=SPLIT20, bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    family = report["families"]["tsmom"]
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
    assert family["out_of_sample"]["first_funding_pending_ms"] == int(IDX20[399])


def test_twenty_coins_trend_research_exit_is_not_unknown_at_archive_end():
    close, funding = _twenty_coins()
    report = evaluate_trend_rules(tradable_panel(close, funding), funding, split_ms=SPLIT20, bar_ms=DAY,
                                  grid=TREND_GRID, prior_trials=0)
    family = report["families"]["tsmom_vol"]
    assert family["checks"]["oos_exit_prices_known"]["pass"], family["checks"]["oos_exit_prices_known"]
    assert family["checks"]["oos_funding_known"]["pass"]
    assert report["evaluation_window"]["end_ms"] == int(IDX20[-LAG - 1])


# -- P2: a certain NO_GO is not hidden behind PENDING_DATA --------------------------------

TREND_GRID = {"tsmom_vol": [{"lookback": 20, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2}]}
IDX = 1_735_689_600_000 + np.arange(400) * DAY


def _shock_panel():
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    price[310:] *= .60
    close = pd.DataFrame({"A": price, "B": 100.0}, index=IDX)
    return close, close * 0


def test_too_few_out_of_sample_bars_is_no_go_even_with_pending_funding():
    close, funding = _shock_panel()
    funding.loc[IDX[350], "A"] = np.nan
    # 99 out-of-sample bars: fewer than the 120 needed, whatever the funding turns out to be.
    report = evaluate_rules(close, funding, split_ms=int(IDX[300]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    family = report["families"]["tsmom"]
    assert family["verdict"] == "NO_GO" and report["verdict"] == "NO_GO"
    assert family["certain_failures"] == ["oos_bars"]
    assert family["out_of_sample"]["funding_pending_bars"] == 1   # still reported


def test_unknown_exit_is_no_go_even_with_pending_funding():
    close, funding = _shock_panel()
    close.loc[IDX[380]:, "A"] = np.nan          # A stops trading, no settlement source
    funding.loc[IDX[350], "A"] = np.nan
    report = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    family = report["families"]["tsmom"]
    assert family["verdict"] == "NO_GO"
    assert "exit_price_missing" in family["certain_failures"]


def test_pending_without_a_certain_failure_stays_pending():
    close, funding = _shock_panel()
    funding.loc[IDX[310], "A"] = np.nan
    report = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    assert report["families"]["tsmom"]["verdict"] == "PENDING_DATA"
    assert report["families"]["tsmom"]["certain_failures"] == []


def test_trend_too_few_out_of_sample_bars_is_no_go_even_with_pending_funding():
    close, funding = _shock_panel()
    funding.loc[IDX[310], "A"] = np.nan
    report = evaluate_trend_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid=TREND_GRID,
                                  prior_trials=0)
    family = report["families"]["tsmom_vol"]
    assert family["verdict"] == "NO_GO"         # 199 bars, 365 needed
    assert family["certain_failures"] == ["oos_bars"]
    assert family["checks"]["oos_funding_known"]["pass"] is False


# -- P2: a whole missing bar is reported, and its funding is never dropped ----------------

def test_missing_bar_is_reported_by_both_researches():
    close, funding = _shock_panel()
    close, funding = close.drop(index=IDX[250]), funding.drop(index=IDX[250])
    rules = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    trend = evaluate_trend_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid=TREND_GRID,
                                 prior_trials=0)
    for report in (rules, trend):
        assert report["data_quality"]["missing_bars"] == 1
        assert report["data_quality"]["first_missing_bar_ms"] == int(IDX[250])


def test_funding_on_a_bar_that_is_not_in_the_prices_is_an_error_not_a_drop():
    close, funding = _shock_panel()
    funding.loc[:, "A"] = 0.001
    with pytest.raises(ValueError, match="funding"):
        simulate(rule_weights("tsmom", {"lookback": 20}, close, funding), close.drop(index=IDX[250]), funding,
                 Costs())


# -- P2: side numbers say which basis they use ----------------------------------------------

def test_side_numbers_carry_their_basis_when_funding_is_pending():
    close, funding = _shock_panel()
    funding.loc[IDX[310], "A"] = np.nan
    rules = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    oos = rules["families"]["tsmom"]["out_of_sample"]
    assert oos["net_basis"] == "known_part" and oos["funding_basis"] == "known_part"
    assert all(item["net_basis"] == "known_part" for item in rules["families"]["tsmom"]["all_out_of_sample_sharpes"])
    trend = evaluate_trend_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid=TREND_GRID,
                                 prior_trials=0, criteria=TrendGoCriteria(min_oos_bars=150))
    family = trend["families"]["tsmom_vol"]
    assert family["verdict"] == "PENDING_DATA"
    assert family["out_of_sample"]["funding_basis"] == "known_part"
    assert family["stress"]["net_basis"] == "known_part"
    assert family["one_bar_late"]["net_basis"] == "known_part"
    by_year = {row["year"]: row["net_basis"] for row in family["out_of_sample_by_year"]}
    assert by_year == {2025: "known_part", 2026: "net"}   # the pending bar is in November 2025
    assert all(row["net_basis"] in ("known_part", "net") for row in family["all_trials"])


def test_side_numbers_say_net_when_nothing_is_pending():
    close, funding = _shock_panel()
    rules = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})
    assert rules["families"]["tsmom"]["out_of_sample"]["funding_basis"] == "net"


# -- P2 (older than #120): rows out of time order are an error ----------------------------

def _reordered(close):
    order = list(range(len(close)))
    order[250], order[251] = order[251], order[250]
    return close.iloc[order]


def test_out_of_order_rows_raise_in_simulate_and_both_researches():
    close, funding = _shock_panel()
    swapped, swapped_funding = _reordered(close), _reordered(funding)
    weights = rule_weights("tsmom", {"lookback": 20}, close, funding).loc[swapped.index]
    with pytest.raises(ValueError, match="time order"):
        simulate(weights, swapped, swapped_funding, Costs())
    with pytest.raises(ValueError, match="time order"):
        evaluate_rules(swapped, swapped_funding, split_ms=int(IDX[200]), bar_ms=DAY,
                       grid={"tsmom": [{"lookback": 20}]})
    with pytest.raises(ValueError, match="time order"):
        evaluate_trend_rules(swapped, swapped_funding, split_ms=int(IDX[200]), bar_ms=DAY, grid=TREND_GRID,
                             prior_trials=0)


def test_duplicate_rows_raise():
    close, funding = _shock_panel()
    doubled = pd.concat([close.iloc[:251], close.iloc[250:]])
    with pytest.raises(ValueError, match="time order"):
        evaluate_rules(doubled, pd.concat([funding.iloc[:251], funding.iloc[250:]]), split_ms=int(IDX[200]),
                       bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]})


def test_unknown_window_does_not_change_a_complete_panel():
    # Positive control: nothing is cut when every funding value is known.
    close, funding = _shock_panel()
    report = evaluate_rules(close, funding, split_ms=int(IDX[200]), bar_ms=DAY, grid={"tsmom": [{"lookback": 20}]},
                            criteria=GoCriteria())
    assert report["evaluation_window"]["rows_after_end"] == 0
    assert report["evaluation_window"]["tradable_from_ms"] == {}
    assert report["families"]["tsmom"]["out_of_sample"]["total_return_pct"] == pytest.approx(-14.1759, abs=1e-4)


# -- side effect of P1-1 on the forward paper trial ------------------------------------------

def test_paper_carry_waits_for_the_signal_day_funding(tmp_path):
    from learning.research.rule_paper import RulePaperTrial, TrialSpec
    start = 1_735_689_600_000
    store = LearningStore(str(tmp_path / "db.sqlite"))
    for symbol, base, rate in (("A/USDT:USDT", 100.0, 0.0003), ("B/USDT:USDT", 200.0, -0.0001)):
        for timeframe, step, count in (("1d", DAY, 12), ("1h", HOUR, 12 * 24)):
            closes = [base] * count
            index = pd.to_datetime([start + i * step for i in range(count)], unit="ms", utc=True)
            store.append_bars("binance", symbol, timeframe, pd.DataFrame(
                {"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0}, index=index))
        # Settlements up to day 9 16:00: day 9 still owes its 00:00 settlement of day 10.
        store.append_funding_rates("binance", symbol, [{"funding_time_ms": t, "funding_rate": rate}
                                                       for t in range(start, start + 9 * DAY + 16 * HOUR + 1,
                                                                      8 * HOUR)])
    spec = TrialSpec("carry1", "carry", {"lookback": 3, "k": 1}, ["A/USDT:USDT", "B/USDT:USDT"], "1d", start)
    trial = RulePaperTrial(store, spec, costs=Costs(0, 0))
    waiting = trial.step(start + 10 * DAY + 30 * 60_000)
    assert waiting["status"] == "signal_funding_pending" and waiting["signal_bar_ms"] == start + 9 * DAY
    assert trial.decisions().empty                     # nothing recorded on a partial day
    for symbol, rate in (("A/USDT:USDT", 0.0003), ("B/USDT:USDT", -0.0001)):
        store.append_funding_rates("binance", symbol, [{"funding_time_ms": start + 10 * DAY, "funding_rate": rate}])
    recorded = trial.step(start + 10 * DAY + 40 * 60_000)
    assert recorded["status"] == "recorded"
    weights = trial.decisions().set_index("symbol")["weight"]
    assert weights["A/USDT:USDT"] < 0 < weights["B/USDT:USDT"]   # short the high funding, long the low
