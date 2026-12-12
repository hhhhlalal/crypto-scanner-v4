"""R1b-1: research reads the same funding schedule as paper trading and labels.

Before R1b-1, ``rule_portfolio.load_panel`` (rule research, trend research, the
rule-paper signal panel and the paper/backtest reconciler) read only the stored
rates. ``funding_schedule`` (#116) already records a second source that
disagrees with a stored rate, two interval values for one settlement, a listed
life that sources disagree on, and settlements after delisting; labels and the
paper ledger treat those as ``conflicting``. Research did not: a held coin whose
settlement was disputed was charged the first stored value and the backtest
still said GO.

Each case runs LONG and SHORT. Positive controls keep GO reachable: no
conflict, a second source that agrees, and a conflict on a coin never held.
"""
import numpy as np
import pandas as pd
import pytest

from learning import funding_schedule
from learning.rule_portfolio import Costs, evaluate_rules, load_panel, simulate
from learning.store import LearningStore
from learning.trend_research import TrendGoCriteria, evaluate_trend_rules

DAY = 86_400_000
HOUR = 3_600_000
START = 1_735_689_600_000          # 2025-01-01 00:00 UTC
DAYS = 400
SPLIT = START + 200 * DAY
EX = "binance"
A, B = "AAA/USDT:USDT", "BBB/USDT:USDT"
GRID = {"tsmom": [{"lookback": 20}]}
TREND_GRID = {"tsmom_vol": [{"lookback": 20, "allow_short": True, "btc_sma": None, "target_vol": 0.25,
                             "vol_window": 30, "max_exposure": 2.0, "band": 0.2}]}
DISPUTED = START + 300 * DAY + 8 * HOUR    # inside out-of-sample, owned by day 300


def _prices(side):
    steps = np.random.default_rng(42).normal(0.003 if side == "LONG" else -0.003, 0.002, DAYS)
    return 100 * np.exp(np.cumsum(steps))


def _store(tmp_path, side, *, rate=0.0, interval=None, name=""):
    store = LearningStore(str(tmp_path / f"{side}{name}.sqlite"))
    index = pd.to_datetime([START + i * DAY for i in range(DAYS)], unit="ms", utc=True)
    for symbol, price in ((A, _prices(side)), (B, np.full(DAYS, 100.0))):
        bars = pd.DataFrame({"open": price, "high": price, "low": price, "close": price, "volume": 1.0},
                            index=index)
        store.append_bars(EX, symbol, "1d", bars)
        # Funding runs one day past the prices so the last price bar is complete.
        rows = [{"funding_time_ms": START + h * HOUR, "funding_rate": rate,
                 **({"funding_interval_hours": interval} if interval else {})}
                for h in range(0, (DAYS + 1) * 24 + 1, 8)]
        store.append_funding_rates(EX, symbol, rows, source="binance_vision")
    return store


def _second_source(store, symbol, at_ms, rate, **extra):
    store.append_funding_rates(EX, symbol, [{"funding_time_ms": int(at_ms), "funding_rate": rate, **extra}],
                               source="exchange_api")


def _rules(store):
    close, funding = load_panel(store, EX, [A, B], "1d")
    return close, funding, evaluate_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=GRID)


def _trend(store):
    close, funding = load_panel(store, EX, [A, B], "1d")
    return evaluate_trend_rules(close, funding, split_ms=SPLIT, bar_ms=DAY, grid=TREND_GRID, prior_trials=0,
                                criteria=TrendGoCriteria(min_oos_bars=150))


SIDES = ("LONG", "SHORT")


# -- positive controls: complete, agreeing data still reaches GO ------------------------

@pytest.mark.parametrize("side", SIDES)
def test_complete_data_reaches_go(tmp_path, side):
    _, _, report = _rules(_store(tmp_path, side))
    assert report["families"]["tsmom"]["verdict"] == "GO"
    assert report["families"]["tsmom"]["out_of_sample"]["funding_pending_bars"] == 0


@pytest.mark.parametrize("side", SIDES)
def test_second_source_that_agrees_is_not_a_conflict(tmp_path, side):
    store = _store(tmp_path, side)
    _second_source(store, A, DISPUTED, 0.0)
    _, funding, report = _rules(store)
    assert funding.loc[START + 300 * DAY, A] == 0.0
    assert report["families"]["tsmom"]["verdict"] == "GO"


# -- the reproduced case: two sources disagree, research still said GO ------------------

@pytest.mark.parametrize("side", SIDES)
def test_disputed_settlement_of_a_held_coin_is_unknown_not_the_first_value(tmp_path, side):
    store = _store(tmp_path, side)
    # The other source says the held side paid 3% at 08:00 on day 300.
    _second_source(store, A, DISPUTED, 0.03 if side == "LONG" else -0.03)
    close, funding, report = _rules(store)
    assert np.isnan(funding.loc[START + 300 * DAY, A])          # not 0.0 from the first source
    assert funding.loc[START + 299 * DAY, A] == 0.0              # neighbours untouched
    assert funding.loc[START + 301 * DAY, A] == 0.0
    family = report["families"]["tsmom"]
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
    assert family["out_of_sample"]["funding_pending_bars"] == 1
    assert report["funding_conflicts"] == {A: [DISPUTED]}
    # The bar is kept with its known part, never dropped.
    oos = family["out_of_sample"]
    _, _, clean = _rules(_store(tmp_path, side, name="clean"))
    assert oos["bars"] == clean["families"]["tsmom"]["out_of_sample"]["bars"]


@pytest.mark.parametrize("side", SIDES)
def test_disputed_settlement_of_a_coin_never_held_changes_nothing(tmp_path, side):
    store = _store(tmp_path, side)
    _second_source(store, B, DISPUTED, 0.03)
    _, funding, report = _rules(store)
    assert np.isnan(funding.loc[START + 300 * DAY, B])
    assert report["families"]["tsmom"]["verdict"] == "GO"
    assert report["funding_conflicts"] == {B: [DISPUTED]}


@pytest.mark.parametrize("side", SIDES)
def test_trend_research_reads_the_same_conflict(tmp_path, side):
    clean = _trend(_store(tmp_path, side))
    assert clean["families"]["tsmom_vol"]["verdict"] == "GO"
    store = _store(tmp_path, side, name="disputed")
    _second_source(store, A, DISPUTED, 0.03 if side == "LONG" else -0.03)
    report = _trend(store)
    family = report["families"]["tsmom_vol"]
    assert family["verdict"] == "PENDING_DATA" and report["verdict"] != "GO"
    assert family["out_of_sample"]["funding_pending_bars"] == 1
    assert report["funding_conflicts"] == {A: [DISPUTED]}


@pytest.mark.parametrize("side", SIDES)
def test_two_interval_values_for_one_settlement_are_unknown(tmp_path, side):
    store = _store(tmp_path, side, interval=8)
    _second_source(store, A, DISPUTED, 0.0, funding_interval_hours=4)
    _, funding, report = _rules(store)
    assert np.isnan(funding.loc[START + 300 * DAY, A])
    assert report["families"]["tsmom"]["verdict"] == "PENDING_DATA"


@pytest.mark.parametrize("side", SIDES)
def test_sources_that_disagree_on_the_listed_life_leave_funding_unknown(tmp_path, side):
    store = _store(tmp_path, side)
    with store._connect() as conn:
        funding_schedule.record_lifecycle(conn, EX, A, listed_at_ms=START - 10 * DAY, delisted_at_ms=None,
                                          source="exchange_metadata", now_ms=START)
        funding_schedule.record_lifecycle(conn, EX, A, listed_at_ms=START - 400 * DAY, delisted_at_ms=None,
                                          source="other_metadata", now_ms=START)
    _, funding, report = _rules(store)
    assert funding[A].isna().all() and funding[B].notna().sum() > 0
    assert report["verdict"] != "GO"


# -- observed intervals: a settlement off the schedule, a missing one ------------------

@pytest.mark.parametrize("side", SIDES)
def test_settlement_off_the_observed_schedule_is_unknown(tmp_path, side):
    store = _store(tmp_path, side, interval=8)
    # A settlement at 12:00 that says its period was 8 h, while 08:00 is stored.
    _second_source(store, A, START + 300 * DAY + 12 * HOUR, 0.0, funding_interval_hours=8)
    _, funding, report = _rules(store)
    assert np.isnan(funding.loc[START + 300 * DAY, A])
    assert report["families"]["tsmom"]["verdict"] != "GO"


def test_observed_interval_finds_a_missing_settlement_the_spacing_hides(tmp_path):
    # 8 h until day 300 08:00, then the contract moves to 4 h; 12:00 is not stored.
    store = LearningStore(str(tmp_path / "db.sqlite"))
    index = pd.to_datetime([START + i * DAY for i in range(10)], unit="ms", utc=True)
    bars = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=index)
    store.append_bars(EX, A, "1d", bars)
    eight = [{"funding_time_ms": START + h * HOUR, "funding_rate": 0.0001, "funding_interval_hours": 8}
             for h in range(0, 4 * 24 + 1, 8)]                     # .. day 4 00:00
    four = [{"funding_time_ms": START + 4 * DAY + h * HOUR, "funding_rate": 0.0001, "funding_interval_hours": 4}
            for h in range(4, 6 * 24 + 1, 4) if h != 8]            # day 4 08:00 missing
    store.append_funding_rates(EX, A, eight + four)
    _, funding = load_panel(store, EX, [A], "1d")
    assert np.isnan(funding.loc[START + 4 * DAY, A])
    assert funding.loc[START + 5 * DAY, A] == pytest.approx(6 * 0.0001)
    assert funding.loc[START + 2 * DAY, A] == pytest.approx(3 * 0.0001)


# -- listed life: no settlement is due before listing or after delisting ---------------

def _short_history(tmp_path, first_h, last_h, days=10):
    store = LearningStore(str(tmp_path / "life.sqlite"))
    index = pd.to_datetime([START + i * DAY for i in range(days)], unit="ms", utc=True)
    bars = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=index)
    store.append_bars(EX, A, "1d", bars)
    store.append_funding_rates(EX, A, [{"funding_time_ms": START + h * HOUR, "funding_rate": 0.0001}
                                       for h in range(first_h, last_h + 1, 8)])
    return store


def _life(store, listed=None, delisted=None):
    with store._connect() as conn:
        funding_schedule.record_lifecycle(conn, EX, A, listed_at_ms=listed, delisted_at_ms=delisted,
                                          source="exchange_metadata", now_ms=START)


def test_first_bar_after_a_known_listing_is_complete(tmp_path):
    # Listed day 2 00:00; first settlement day 2 08:00. Before: unknown (no schedule).
    store = _short_history(tmp_path, 2 * 24 + 8, 9 * 24 + 16)
    _, before = load_panel(store, EX, [A], "1d")
    assert np.isnan(before.loc[START + DAY, A])
    _life(store, listed=START + 2 * DAY)
    _, after = load_panel(store, EX, [A], "1d")
    assert after.loc[START + DAY, A] == 0.0                       # nothing was payable before listing
    assert after.loc[START + 2 * DAY, A] == pytest.approx(3 * 0.0001)


def test_listing_long_before_the_first_settlement_stays_unknown(tmp_path):
    store = _short_history(tmp_path, 5 * 24, 9 * 24 + 16)
    _life(store, listed=START + 2 * DAY)                           # days 2-4 have no stored settlement
    _, funding = load_panel(store, EX, [A], "1d")
    assert np.isnan(funding.loc[START + 3 * DAY, A])


def test_bars_after_a_known_delisting_owe_nothing(tmp_path):
    # Last settlement day 6 16:00, delisted day 7 00:00 with no settlement then.
    store = _short_history(tmp_path, 0, 6 * 24 + 16)
    _, before = load_panel(store, EX, [A], "1d")
    assert np.isnan(before.loc[START + 6 * DAY, A])
    _life(store, delisted=START + 7 * DAY - 30 * 60_000)
    _, after = load_panel(store, EX, [A], "1d")
    assert after.loc[START + 6 * DAY, A] == pytest.approx(2 * 0.0001)
    assert (after.loc[START + 7 * DAY:, A] == 0.0).all()


def test_settlement_after_delisting_is_unknown(tmp_path):
    store = _short_history(tmp_path, 0, 8 * 24)
    _life(store, delisted=START + 6 * DAY + 12 * HOUR)
    _, funding = load_panel(store, EX, [A], "1d")
    assert np.isnan(funding.loc[START + 6 * DAY, A])               # 16:00 settled after delisting


# -- one rule for every caller: the panel agrees with labels and the paper ledger ------

@pytest.mark.parametrize("dispute", ["rate", "interval", "off_schedule", "none"])
def test_panel_bar_matches_the_paper_and_label_sum(tmp_path, dispute):
    from learning._store_datasets import realized_funding_between
    store = _store(tmp_path, "LONG", rate=0.0001, interval=8)
    if dispute == "rate":
        _second_source(store, A, DISPUTED, 0.03, funding_interval_hours=8)
    elif dispute == "interval":
        _second_source(store, A, DISPUTED, 0.0001, funding_interval_hours=4)
    elif dispute == "off_schedule":
        _second_source(store, A, DISPUTED + 4 * HOUR, 0.0001, funding_interval_hours=8)
    _, funding = load_panel(store, EX, [A], "1d")
    for day in (298, 299, 300, 301, 302):
        opened = START + day * DAY
        paper = realized_funding_between(store, EX, A, opened, opened + DAY, 8)
        panel = funding.loc[opened, A]
        if paper is None:
            assert np.isnan(panel), (dispute, day)
        else:
            assert panel == pytest.approx(paper, abs=1e-15), (dispute, day)
    assert (realized_funding_between(store, EX, A, START + 300 * DAY, START + 301 * DAY, 8) is None) \
        == (dispute != "none")
