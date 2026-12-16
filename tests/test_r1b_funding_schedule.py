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

from learning.sources import funding_schedule
from learning.research.rule_portfolio import Costs, evaluate_rules, load_panel, render_markdown, rule_weights, simulate
from learning.store import LearningStore
from learning.research.trend_research import TrendGoCriteria, evaluate_trend_rules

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


def _store(tmp_path, side, *, rate=0.0, interval=None, name="", shock_at=None):
    store = LearningStore(str(tmp_path / f"{side}{name}.sqlite"))
    index = pd.to_datetime([START + i * DAY for i in range(DAYS)], unit="ms", utc=True)
    first = _prices(side)
    if shock_at is not None:
        first = first * np.where(np.arange(DAYS) >= shock_at, 0.6, 1.0)
    for symbol, price in ((A, first), (B, np.full(DAYS, 100.0))):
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


def _disputed(report):
    return {k: [item["funding_time_ms"] for item in v] for k, v in report["funding_conflicts"].items()}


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
    assert _disputed(report) == {A: [DISPUTED]}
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
    assert _disputed(report) == {B: [DISPUTED]}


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
    assert _disputed(report) == {A: [DISPUTED]}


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
    # The reason is read from the listed life, not used as a default label (review of #134).
    (late, *_rest) = [c for c in funding_conflicts_of(store) if c["funding_time_ms"] > START + 6 * DAY + 12 * HOUR]
    assert late["reason"] == "settled_outside_listed_life"


def funding_conflicts_of(store):
    close, _ = load_panel(store, EX, [A], "1d")
    return close.attrs["funding_conflicts"].get(A, [])


# -- one rule for every caller: the panel agrees with labels and the paper ledger ------

MONTH_EDGE = START + 304 * DAY            # 2025-11-01 00:00 UTC, a bar edge


@pytest.mark.parametrize("dispute", ["rate", "interval", "off_schedule", "month_edge", "none"])
def test_panel_bar_matches_the_paper_and_label_sum(tmp_path, dispute):
    from learning.storage.datasets import attach_realized_funding, realized_funding_between
    store = _store(tmp_path, "LONG", rate=0.0001, interval=8)
    at = MONTH_EDGE if dispute == "month_edge" else DISPUTED
    if dispute in ("rate", "month_edge"):
        _second_source(store, A, at, 0.03, funding_interval_hours=8)
    elif dispute == "interval":
        _second_source(store, A, at, 0.0001, funding_interval_hours=4)
    elif dispute == "off_schedule":
        _second_source(store, A, at + 4 * HOUR, 0.0001, funding_interval_hours=8)
    _, funding = load_panel(store, EX, [A], "1d")
    owner = (at - START) // DAY - (1 if (at - START) % DAY == 0 else 0)
    for day in range(owner - 2, owner + 3):
        opened = START + day * DAY
        paper = realized_funding_between(store, EX, A, opened, opened + DAY, 8)
        label = {"exchange": EX, "symbol": A, "start": opened, "end": opened + DAY, "funding_interval_hours": 8}
        attach_realized_funding(store, [label], "start", "end")
        panel = funding.loc[opened, A]
        assert label["realized_funding_rate_sum_long"] == paper
        if paper is None:
            assert np.isnan(panel), (dispute, day)
            assert label["realized_funding_status"] == "conflicting", (dispute, day)
        else:
            assert panel == pytest.approx(paper, abs=1e-15), (dispute, day)
    opened = START + owner * DAY
    assert (realized_funding_between(store, EX, A, opened, opened + DAY, 8) is None) == (dispute != "none")
    if dispute == "month_edge":
        # A settlement exactly on the bar edge belongs to the bar before ((open, next open]);
        # within the timestamp tolerance it cannot be ordered, so both sides are unknown.
        assert np.isnan(funding.loc[MONTH_EDGE - DAY, A]) and np.isnan(funding.loc[MONTH_EDGE, A])


# -- the report keeps the sources and the reason ----------------------------------------

@pytest.mark.parametrize("side", SIDES)
def test_report_names_the_sources_and_reason(tmp_path, side):
    store = _store(tmp_path, side, interval=8)
    _second_source(store, A, DISPUTED, 0.0003, funding_interval_hours=8)
    _second_source(store, B, DISPUTED + 4 * HOUR, 0.0, funding_interval_hours=8)
    _, _, report = _rules(store)
    (rate,) = report["funding_conflicts"][A]
    assert rate["status"] == "conflicting" and rate["reason"] == "rate_disagrees"
    # Both sides are named: the archive that stored 0.0 and the source that said 0.0003.
    assert rate["sources"] == ["binance_vision", "exchange_api"]
    assert rate["incoming_rate"] == 0.0003 and rate["stored_rate"] == 0.0
    # 08:00, 12:00 and 16:00 all say 8 h: either 08:00 or 12:00 is off the schedule.
    # Each names the source that reported it (review of #134): the archive for 08:00,
    # the second source for 12:00.
    assert report["funding_conflicts"][B] == [
        {"funding_time_ms": DISPUTED, "status": "conflicting", "reason": "settlement_off_observed_schedule",
         "sources": ["binance_vision"]},
        {"funding_time_ms": DISPUTED + 4 * HOUR, "status": "conflicting",
         "reason": "settlement_off_observed_schedule", "sources": ["exchange_api"]}]
    assert "disagree" in render_markdown(report)


# -- negative control on complete data, and carry's own use of funding ---------------------

def test_complete_data_with_a_real_loss_is_no_go(tmp_path):
    store = _store(tmp_path, "LONG", shock_at=310)
    close, _, report = _rules(store)
    assert close.loc[START + 310 * DAY, A] == pytest.approx(0.6 * _prices("LONG")[310])
    family = report["families"]["tsmom"]
    assert family["verdict"] == "NO_GO" and family["out_of_sample"]["funding_pending_bars"] == 0
    assert report["funding_conflicts"] == {}


def test_carry_signal_does_not_rank_a_coin_on_a_disputed_rate(tmp_path):
    store = LearningStore(str(tmp_path / "carry.sqlite"))
    index = pd.to_datetime([START + i * DAY for i in range(60)], unit="ms", utc=True)
    coins = {"C1/USDT:USDT": 0.0001, "C2/USDT:USDT": 0.0002, "C3/USDT:USDT": 0.0003, "HI/USDT:USDT": 0.001}
    for symbol, rate in coins.items():
        store.append_bars(EX, symbol, "1d", pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0,
                                                          "close": 100.0, "volume": 1.0}, index=index))
        store.append_funding_rates(EX, symbol, [{"funding_time_ms": START + h * HOUR, "funding_rate": rate}
                                                for h in range(0, 61 * 24 + 1, 8)])
    params = {"lookback": 3, "k": 1}
    close, funding = load_panel(store, EX, list(coins), "1d")
    clean = rule_weights("carry", params, close, funding)
    assert (clean.loc[START + 30 * DAY:START + 32 * DAY, "HI/USDT:USDT"] < 0).all()  # shorted: highest funding
    _second_source(store, "HI/USDT:USDT", START + 30 * DAY + 8 * HOUR, 0.0)
    close, funding = load_panel(store, EX, list(coins), "1d")
    disputed = rule_weights("carry", params, close, funding)
    # The 3-bar mean that holds the disputed day is unknown, so the coin is not ranked
    # on the first stored value; once the window is past it, the signal comes back.
    assert (disputed.loc[START + 30 * DAY:START + 32 * DAY, "HI/USDT:USDT"] == 0).all()
    assert disputed.loc[START + 33 * DAY, "HI/USDT:USDT"] < 0
    assert disputed.loc[START + 29 * DAY].equals(clean.loc[START + 29 * DAY])


# -- cost: the schedule is read once per contract, not per bar -----------------------------

def test_schedule_queries_grow_with_contracts_not_bars(tmp_path):
    from contextlib import contextmanager

    def count(store, symbols):
        statements = []
        original = store._connect

        @contextmanager
        def traced():
            with original() as conn:
                conn.set_trace_callback(statements.append)
                yield conn
        store._connect = traced
        load_panel(store, EX, symbols, "1d")
        store._connect = original
        return sum(1 for s in statements if "funding_" in s or "contract_lifecycle" in s)

    short = _short_history(tmp_path, 0, 9 * 24)
    long_store = _store(tmp_path, "LONG")
    per_contract = count(short, [A])
    assert count(long_store, [A]) == per_contract          # 10 bars or 400 bars
    assert count(long_store, [A, B]) == 2 * per_contract
