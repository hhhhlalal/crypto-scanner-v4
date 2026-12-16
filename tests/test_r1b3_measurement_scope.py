"""R1b-3: a verdict covers the whole requested period, and a shorter one only when its cutoff is stated.

Before R1b-3 both researches measured whatever rows were left. Deleting bar 250,
or the last bar after a 40% drop, left a profitable 198-bar run that passed as
GO in place of the 199 bars asked for. Trailing bars with no price, and the tail
cut by the funding archive, shrank the window with no cutoff anyone had chosen.

Now ``end_ms`` (``--end`` in ``learning_cli.py``) states the period. The report
says what was asked, what was measured, what was left out and why, the missing
bars and the bars whose funding is not settled. A missing bar, or a window that
ends before the stated end, or a cut nobody stated, keeps every family from GO.
A complete panel still reaches GO and NO_GO.
"""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

import learning_cli
from learning.research.rule_portfolio import evaluate_rules, load_panel
from learning.store import LearningStore
from learning.research.trend_research import evaluate_trend_rules, tradable_panel

DAY = 86_400_000
HOUR = 3_600_000
IDX = 1_735_689_600_000 + np.arange(400) * DAY            # 2025-01-01 .. 2026-02-04
SPLIT = int(IDX[200])
GRID = {"tsmom": [{"lookback": 20}]}
TREND_GRID = {"tsmom_vol": [{"lookback": 20, "allow_short": False, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2}]}


def _rising():
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.003, .01, 400)))
    close = pd.DataFrame({"A": price, "B": 100.0}, index=IDX)
    return close, close * 0


def _rule(close, funding, **kwargs):
    report = evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID, **kwargs)
    return report, report["families"]["tsmom"]


def _trend(close, funding, **kwargs):
    report = evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID,
                                  prior_trials=0, **kwargs)
    return report, report["families"]["tsmom_vol"]


# -- controls ------------------------------------------------------------------------------

def test_complete_panel_is_go_over_all_199_bars():
    report, family = _rule(*_rising())
    assert family["verdict"] == "GO" and family["out_of_sample"]["bars"] == 199
    scope = report["measurement"]
    assert scope["missing_bars"] == 0 and scope["blockers"] == []
    assert scope["requested_end_ms"] is None and scope["expected_last_bar_ms"] == int(IDX[-1])
    assert scope["measured_to_ms"] == int(IDX[-1])


def test_complete_panel_with_a_40_percent_last_bar_is_no_go():
    close, funding = _rising()
    close.loc[IDX[-1], "A"] = close.loc[IDX[-2], "A"] * .60
    _, family = _rule(close, funding)
    assert family["verdict"] == "NO_GO" and family["out_of_sample"]["bars"] == 199


# -- a missing bar blocks GO for the whole period --------------------------------------------

@pytest.mark.parametrize("evaluate", [_rule, _trend])
def test_deleting_bar_250_keeps_go_out(evaluate):
    close, funding = _rising()
    report, family = evaluate(close.drop(index=IDX[250]), funding.drop(index=IDX[250]))
    assert family["verdict"] != "GO" and report["verdict"] != "GO"
    scope = report["measurement"]
    assert scope["missing_bars"] == 1 and scope["first_missing_bar_ms"] == int(IDX[250])
    assert "missing_bars" in scope["blockers"]


def test_a_198_bar_profit_does_not_stand_in_for_199_bars_after_the_crash_bar_is_hidden():
    close, funding = _rising()
    close.loc[IDX[-1], "A"] = close.loc[IDX[-2], "A"] * .60
    # Hide the crash bar: drop the row, and the stated period still runs to it.
    report, family = _rule(close.iloc[:-1], funding.iloc[:-1], end_ms=int(IDX[-1]))
    assert family["verdict"] != "GO"
    scope = report["measurement"]
    assert scope["missing_bars"] == 1 and scope["last_missing_bar_ms"] == int(IDX[-1])
    assert scope["expected_last_bar_ms"] == int(IDX[-1])


@pytest.mark.parametrize("evaluate", [_rule, _trend])
def test_crash_bar_left_in_the_index_with_no_price_keeps_go_out(evaluate):
    close, funding = _rising()
    close.loc[IDX[-1], "A"] = np.nan
    close.loc[IDX[-1], "B"] = np.nan
    report, family = evaluate(close, funding)
    assert family["verdict"] != "GO"
    assert report["measurement"]["missing_bars"] == 1
    assert "missing_bars" in report["measurement"]["blockers"]


def test_hidden_last_price_of_the_held_coin_keeps_go_out():
    close, funding = _rising()
    close.loc[IDX[-1], "A"] = np.nan                     # B still trades on the last bar
    _, family = _rule(close, funding)
    assert family["verdict"] == "NO_GO" and "exit_price_missing" in family["certain_failures"]


# -- a shorter window counts only when its cutoff is stated ----------------------------------

def _funding_tail(lag=12):
    close, funding = _rising()
    funding.iloc[-lag:] = np.nan                         # the funding archive ends 12 bars early
    return close, funding


@pytest.mark.parametrize("evaluate", [_rule, _trend])
def test_unstated_cut_at_the_funding_archive_keeps_go_out(evaluate):
    close, funding = _funding_tail()
    if evaluate is _trend:
        close = tradable_panel(close, funding)
    report, family = evaluate(close, funding)
    assert family["verdict"] != "GO"
    scope = report["measurement"]
    assert "cutoff_not_stated" in scope["blockers"] or "missing_bars" in scope["blockers"]
    assert scope["suggested_end_ms"] == int(IDX[-13])


def test_stated_cut_at_the_funding_archive_is_measured_and_reported():
    close, funding = _funding_tail()
    report, family = _rule(close, funding, end_ms=int(IDX[-13]))
    reference, ref_family = _rule(close.iloc[:-12], funding.iloc[:-12])
    assert family["verdict"] == ref_family["verdict"] == "GO"
    assert family["out_of_sample"]["bars"] == ref_family["out_of_sample"]["bars"] == 187
    assert family["out_of_sample"]["total_return_pct"] == pytest.approx(
        ref_family["out_of_sample"]["total_return_pct"], abs=1e-12)
    scope = report["measurement"]
    assert scope["blockers"] == [] and scope["requested_end_ms"] == int(IDX[-13])
    assert scope["excluded"]["after_requested_end"] == 12


def test_stated_end_after_the_known_funding_keeps_go_out():
    close, funding = _funding_tail()
    report, family = _rule(close, funding, end_ms=int(IDX[-1]))
    assert family["verdict"] != "GO"
    assert "requested_end_after_known_funding" in report["measurement"]["blockers"]


def test_stated_earlier_end_reports_what_was_asked_and_left_out():
    close, funding = _rising()
    report, family = _rule(close, funding, end_ms=int(IDX[350]))
    scope = report["measurement"]
    assert scope["requested_start_ms"] == int(IDX[0]) and scope["requested_end_ms"] == int(IDX[350])
    assert scope["measured_from_ms"] == int(IDX[0]) and scope["measured_to_ms"] == int(IDX[350])
    assert scope["excluded"]["after_requested_end"] == 49
    assert family["out_of_sample"]["bars"] == 150 and family["verdict"] == "GO"


def test_unsettled_funding_bars_are_reported_in_the_scope():
    close, funding = _rising()
    funding.loc[IDX[300], "A"] = np.nan                   # held coin, inside the period
    report, family = _rule(close, funding)
    assert family["verdict"] == "PENDING_DATA"
    assert report["measurement"]["unsettled_funding_bars"] == {"tsmom": 1}


# -- 20 coins, daily klines, monthly funding files: GO and NO_GO with a stated end -----------

COINS = [f"C{i:02d}/USDT:USDT" for i in range(20)]
START = 1_704_067_200_000                                # 2024-01-01
FUNDED_TO = 1_727_654_400_000 + 16 * HOUR                 # 2024-09-30 16:00, end of the September file
KLINES = 285                                              # klines run to 2024-10-11


def _store(tmp_path, drift):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    rng = np.random.default_rng(7)
    index = pd.to_datetime(START + np.arange(KLINES) * DAY, unit="ms", utc=True)
    for i, coin in enumerate(COINS):
        price = 100 * np.exp(np.cumsum(rng.normal(drift, .01, KLINES)))
        store.append_bars("binance", coin, "1d", pd.DataFrame(
            {"open": price, "high": price, "low": price, "close": price, "volume": 1e6}, index=index))
        first = START + (40 * DAY if i >= 18 else 0)       # two coins' funding starts 40 days late
        store.append_funding_rates("binance", coin, [
            {"funding_time_ms": int(t), "funding_rate": 0.00001}
            for t in range(first, FUNDED_TO + 1, 8 * HOUR)])
    return store


def _twenty(tmp_path, drift, end_ms):
    store = _store(tmp_path, drift)
    close, funding = load_panel(store, "binance", COINS, "1d")
    return evaluate_rules(close, funding, split_ms=START + 140 * DAY, bar_ms=DAY,
                          grid=GRID, end_ms=end_ms)


LAST_FUNDED_BAR = FUNDED_TO - 16 * HOUR - DAY             # 29/09: 30/09 still owes 01/10 00:00


def test_twenty_coins_monthly_funding_reaches_go_with_a_stated_end(tmp_path):
    report = _twenty(tmp_path, .004, LAST_FUNDED_BAR)
    family = report["families"]["tsmom"]
    assert family["verdict"] == "GO", family
    assert report["measurement"]["blockers"] == []
    assert report["measurement"]["measured_to_ms"] == LAST_FUNDED_BAR


def test_twenty_coins_monthly_funding_reaches_no_go_with_a_stated_end(tmp_path):
    report = _twenty(tmp_path, 0.0, LAST_FUNDED_BAR)        # no trend to follow
    assert report["families"]["tsmom"]["verdict"] == "NO_GO"
    assert report["measurement"]["blockers"] == []


def test_twenty_coins_monthly_funding_without_a_stated_end_names_the_cut(tmp_path):
    report = _twenty(tmp_path, .004, None)
    assert report["families"]["tsmom"]["verdict"] != "GO"
    scope = report["measurement"]
    assert scope["blockers"] == ["cutoff_not_stated"]
    assert scope["suggested_end_ms"] == LAST_FUNDED_BAR


# -- CLI: one --end for both commands --------------------------------------------------------

@pytest.mark.parametrize("command", ["rule-research", "trend-research"])
def test_cli_takes_end_for_both_research_commands(command):
    args = learning_cli.build_parser().parse_args(
        [command, "--symbols", "BTC/USDT", "--split", "2024-06-01", "--end", "2024-09-29"])
    assert args.end == "2024-09-29"


@pytest.mark.parametrize("command", ["rule-research", "trend-research"])
def test_cli_reports_the_stated_period(tmp_path, monkeypatch, capsys, command):
    store = _store(tmp_path, .004)
    monkeypatch.setattr(learning_cli, "LEARNING", replace(learning_cli.LEARNING,
                                                          database_path=str(tmp_path / "db.sqlite")))
    monkeypatch.setattr(learning_cli, "EXCHANGE", replace(learning_cli.EXCHANGE, exchange_id="binance"))
    json_path = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["learning_cli.py", command, "--symbols",
                                     ",".join(c.split(":")[0] for c in COINS), "--split", "2024-05-20",
                                     "--end", "2024-09-29", "--json", str(json_path)])
    learning_cli.main()
    import json
    report = json.loads(json_path.read_text())
    assert report["measurement"]["requested_end_ms"] == LAST_FUNDED_BAR
    assert report["measurement"]["end_stated"] is True
    assert "Requested period" in capsys.readouterr().out
    del store


def test_cli_without_end_expects_bars_up_to_the_last_closed_one():
    now = START + 300 * DAY + 5 * HOUR
    assert learning_cli.research_end_ms(None, DAY, now_ms=now) == START + 299 * DAY
    assert learning_cli.research_end_ms("2024-09-29", DAY, now_ms=now) == LAST_FUNDED_BAR
    assert learning_cli.research_end_ms("2024-09-29", 4 * HOUR, now_ms=now) == LAST_FUNDED_BAR + 20 * HOUR


# -- load_panel: the last bar closes one timeframe after it opens ------------------------------

def _two_coin_store(tmp_path, crash):
    store = LearningStore(str(tmp_path / "two.sqlite"))
    close, _ = _rising()
    if crash:
        close.loc[IDX[-1], "A"] = close.loc[IDX[-2], "A"] * .60
    index = pd.to_datetime(IDX, unit="ms", utc=True)
    for name in ("A", "B"):
        coin = f"{name}{name}{name}/USDT:USDT"
        price = close[name].to_numpy()
        store.append_bars("binance", coin, "1d", pd.DataFrame(
            {"open": price, "high": price, "low": price, "close": price, "volume": 1.0}, index=index))
        # Funding runs to the close of the last bar, so every bar is complete.
        store.append_funding_rates("binance", coin, [
            {"funding_time_ms": int(t), "funding_rate": 0.0}
            for t in range(int(IDX[0]), int(IDX[-1]) + DAY + 1, 8 * HOUR)])
    return load_panel(store, "binance", ["AAA/USDT:USDT", "BBB/USDT:USDT"], "1d")


def test_last_bar_funding_is_known_when_its_closing_settlement_is_stored(tmp_path):
    close, funding = _two_coin_store(tmp_path, crash=False)
    assert funding.iloc[-1].notna().all()
    report, family = _rule(close, funding)
    assert family["verdict"] == "GO" and family["out_of_sample"]["bars"] == 199
    assert report["measurement"]["blockers"] == []


def test_the_move_into_the_last_bar_is_measured_from_stored_data(tmp_path):
    # Before R1b-3 the last bar's funding was unknown whatever was stored, so the
    # window stopped a bar early and the 40% drop into the last bar was never seen.
    close, funding = _two_coin_store(tmp_path, crash=True)
    _, family = _rule(close, funding)
    assert family["verdict"] == "NO_GO" and family["out_of_sample"]["bars"] == 199
