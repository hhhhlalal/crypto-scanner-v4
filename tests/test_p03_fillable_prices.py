"""P0.3: fills at prices that could have been traded, and missing data is never cash.

Review cases:
* C3: A at 100% weight, B flat at 0%. A goes 100 -> (missing) -> 80. The
  simulator returned two periods of 0%: the position silently became cash.
* C4: a trial with an entry at 100 and no exit price reported 1 settled period
  of -0.07% (costs only). Re-running the same trial id with doubled costs
  reported -0.14%.
* A decision recorded at 11:37 was filled at a price from before the decision
  (the 1h close before 11:37 in rule-paper, the 11:00 open in paper_momentum).
"""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_paper import (
    RULE_PAPER_VERSION, RulePaperTrial, TrialSpec, first_decision_ms, legacy_trial_version,
)
from learning.research.rule_portfolio import Costs, simulate
from learning.store import LearningStore

DAY, HOUR, MIN = 86_400_000, 3_600_000, 60_000
T0 = 1735689600000  # 2025-01-01 00:00 UTC
A, B = "A/USDT:USDT", "B/USDT:USDT"


# -- backtest simulator (C3) ------------------------------------------------------------
def test_c3_missing_middle_price_keeps_the_position():
    idx = T0 + np.arange(3) * DAY
    close = pd.DataFrame({"A": [100.0, np.nan, 80.0], "B": [100.0] * 3}, index=idx)
    weights = pd.DataFrame({"A": 1.0, "B": 0.0}, index=idx)
    result = simulate(weights, close, weights * 0, Costs(0, 0))
    # The loss from 100 to 80 is booked; nothing is turned into cash.
    assert float(np.prod(1 + result["net"].to_numpy()) - 1) == pytest.approx(-0.20)
    assert result["stale_marks"].tolist() == [1, 0]  # the bar that ends on the missing close
    assert not result["exit_price_missing"].any()


def test_c3_weight_cannot_change_while_the_price_is_missing():
    idx = T0 + np.arange(4) * DAY
    close = pd.DataFrame({"A": [100.0, np.nan, 80.0, 80.0], "B": [100.0] * 4}, index=idx)
    # The rule wants out at the missing bar; it cannot trade there, so it exits at the next real price.
    weights = pd.DataFrame({"A": [1.0, 0.0, 0.0, 0.0], "B": 0.0}, index=idx)
    result = simulate(weights, close, weights * 0, Costs(5, 2))
    assert result["gross"].sum() == pytest.approx(-0.20)
    assert result["turnover"].tolist() == pytest.approx([1.0, 0.0, 1.0])


def test_held_coin_that_stops_trading_is_flagged_not_cashed():
    idx = T0 + np.arange(4) * DAY
    close = pd.DataFrame({"A": [100.0, 90.0, np.nan, np.nan], "B": [100.0] * 4}, index=idx)
    weights = pd.DataFrame({"A": 0.5, "B": 0.5}, index=idx)
    result = simulate(weights, close, weights * 0, Costs(0, 0))
    assert bool(result["exit_price_missing"].iloc[1]) is True


def test_unchanged_panel_gives_unchanged_results():
    rng = np.random.default_rng(1)
    idx = T0 + np.arange(50) * DAY
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.02, (50, 3)), axis=0)), index=idx,
                         columns=list("XYZ"))
    weights = pd.DataFrame(np.sign(rng.normal(size=(50, 3))) / 3, index=idx, columns=close.columns)
    result = simulate(weights, close, close * 0, Costs(5, 2))
    asset = close.shift(-1) / close - 1
    assert result["gross"].to_numpy() == pytest.approx((weights * asset).sum(axis=1).iloc[:-1].to_numpy())
    assert result["stale_marks"].sum() == 0


# -- forward paper trial ----------------------------------------------------------------
def _bars(store, symbol, timeframe, step, opens, closes=None, start=T0):
    closes = opens if closes is None else closes
    index = pd.to_datetime([start + i * step for i in range(len(opens))], unit="ms", utc=True)
    frame = pd.DataFrame({"open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
                          "close": closes, "volume": 1.0}, index=index, dtype=float)
    store.append_bars("binance", symbol, timeframe, frame)


def _store(tmp_path, days=30, hourly_days=None):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    _bars(store, A, "1d", DAY, [100 + i for i in range(days)])
    _bars(store, B, "1d", DAY, [200 - i for i in range(days)])
    hours = (hourly_days or days) * 24
    # Hourly open differs from the previous close, so a test can tell which one was used.
    _bars(store, A, "1h", HOUR, [100 + i / 24 for i in range(hours)], [100 + (i + 0.5) / 24 for i in range(hours)])
    _bars(store, B, "1h", HOUR, [200 - i / 24 for i in range(hours)], [200 - (i + 0.5) / 24 for i in range(hours)])
    return store


def _trial(store, costs=Costs(0, 0), **kw):
    spec = TrialSpec(kw.pop("trial_id", "t1"), "tsmom", {"lookback": 5}, [A, B], "1d", T0)
    return RulePaperTrial(store, spec, costs=costs, **kw)


def test_fill_is_the_next_bar_open_after_the_decision():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        store = _store(Path(tmp))
        trial = _trial(store)
        decided = T0 + 10 * DAY + 11 * HOUR + 37 * MIN
        trial.step(decided)
        fills = trial.fills()
        hour = (10 * 24 + 12)  # the 12:00 bar, the first to open after 11:37 + latency
        assert set(fills["fill_time_ms"]) == {T0 + hour * HOUR}
        assert fills.set_index("symbol").loc[A, "fill_price"] == pytest.approx(100 + hour / 24)
        assert (fills["fill_time_ms"] > decided).all()
        stored = trial.decisions()
        assert (stored["decision_ms"] == decided).all()
        assert (stored["signal_ready_ms"] == T0 + 10 * DAY).all()
        assert (stored["fill_due_ms"] == decided + trial.latency_ms).all()


def test_fill_waits_when_the_next_bar_is_not_in_the_store(tmp_path):
    store = _store(tmp_path, days=30, hourly_days=10)  # hourly data ends at day 10 00:00
    trial = _trial(store)
    trial.step(T0 + 10 * DAY + 30 * MIN)
    assert trial.fills()["fill_price"].isna().all()
    # Weights are kept: a missing price is not a decision to be flat.
    assert trial.decisions().set_index("symbol")["weight"].to_dict() == {A: 0.5, B: -0.5}


def test_c4_missing_exit_price_is_pending_not_settled(tmp_path):
    store = _store(tmp_path, days=30, hourly_days=11)
    trial = _trial(store, costs=Costs(5, 2))
    trial.step(T0 + 10 * DAY + 30 * MIN)    # fills at day 10 01:00, in the store
    trial.step(T0 + 12 * DAY + 30 * MIN)    # exit fill at day 12 01:00, not in the store
    report = trial.report(now_ms=T0 + 13 * DAY)["forward"]
    assert report["periods_closed"] == 1
    assert report["periods_settled"] == 0 and report["periods_price_pending"] == 1
    assert report["status"] == "incomplete"
    assert report.get("total_return_pct") is None  # unknown, not 0
    # The prices arrive later: the same period settles without any new decision.
    _bars(store, A, "1h", HOUR, [100 + i / 24 for i in range(30 * 24)])
    _bars(store, B, "1h", HOUR, [200 - i / 24 for i in range(30 * 24)])
    report = trial.report(now_ms=T0 + 14 * DAY)["forward"]
    assert report["periods_settled"] + report["periods_funding_pending"] == 1
    assert report["periods_price_pending"] == 0


def test_c4_same_trial_id_cannot_change_costs_or_fill_rule(tmp_path):
    store = _store(tmp_path)
    _trial(store, costs=Costs(5, 2))
    with pytest.raises(ValueError, match="new trial id"):
        _trial(store, costs=Costs(10, 4))
    with pytest.raises(ValueError, match="new trial id"):
        _trial(store, costs=Costs(5, 2), latency_ms=5 * MIN)
    with pytest.raises(ValueError, match="new trial id"):
        _trial(store, costs=Costs(5, 2), max_price_age_ms=4 * HOUR)
    _trial(store, costs=Costs(5, 2))  # the same settings reopen the trial


def test_restarting_twice_adds_no_trade_or_cost(tmp_path):
    store = _store(tmp_path)
    costs = Costs(5, 2)
    _trial(store, costs=costs).step(T0 + 10 * DAY + 30 * MIN)
    _trial(store, costs=costs).step(T0 + 12 * DAY + 30 * MIN)
    once = _trial(store, costs=costs).periods()
    for _ in range(2):  # two restarts, each stepping again at the same moment and an hour later
        again = _trial(store, costs=costs)
        assert again.step(T0 + 12 * DAY + 30 * MIN)["status"] == "already_recorded"
        assert again.step(T0 + 12 * DAY + 90 * MIN)["status"] == "already_recorded"
    pd.testing.assert_frame_equal(_trial(store, costs=costs).periods(), once)
    assert len(_trial(store, costs=costs).decisions()) == 4


def test_v1_trial_is_kept_but_not_continued(tmp_path):
    store = _store(tmp_path)
    with store._connect() as conn:
        conn.executescript(
            "CREATE TABLE rule_paper_trials (trial_id TEXT PRIMARY KEY, rule TEXT, params_json TEXT, "
            "symbols_json TEXT, signal_timeframe TEXT, start_ms INTEGER, created_at_ms INTEGER);"
            "CREATE TABLE rule_paper_decisions (trial_id TEXT, signal_bar_ms INTEGER, symbol TEXT, weight REAL, "
            "fill_price REAL, fill_time_ms INTEGER, recorded_at_ms INTEGER);")
        conn.execute("INSERT INTO rule_paper_trials VALUES ('old', 'tsmom', '{}', '[]', '1d', 0, 0)")
        conn.execute("INSERT INTO rule_paper_decisions VALUES ('old', 1, 'A', 1.0, 100.0, 1, 1)")
    assert legacy_trial_version(store, "old") == 1
    with pytest.raises(ValueError, match="v1"):
        _trial(store, trial_id="old")
    with store._connect() as conn:  # old rows untouched
        assert conn.execute("SELECT COUNT(*) FROM rule_paper_decisions WHERE trial_id='old'").fetchone()[0] == 1
    assert legacy_trial_version(store, "new") is None
    assert RULE_PAPER_VERSION == 2


def test_first_decision_reads_the_v2_table(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    assert first_decision_ms(store, "t1") is None
    trial.step(T0 + 10 * DAY + 30 * MIN)
    assert first_decision_ms(store, "t1") == T0 + 9 * DAY


def test_research_reports_block_a_held_coin_without_exit_price():
    from learning.research.rule_portfolio import evaluate_rules
    from learning.research.trend_research import evaluate_trend_rules

    rng = np.random.default_rng(2)
    idx = T0 + np.arange(200) * DAY
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, (200, 2)), axis=0)), index=idx,
                         columns=["X", "Y"])
    close.loc[idx[170]:, "Y"] = np.nan  # Y stops trading out of sample, with no settlement price
    rules = evaluate_rules(close, close * 0, split_ms=int(idx[120]), bar_ms=DAY, grid={"hold": [{}]})
    assert rules["families"]["hold"]["out_of_sample"]["exit_price_missing_bars"] == 1
    trend = evaluate_trend_rules(close, close * 0, split_ms=int(idx[120]), bar_ms=DAY,
                                 grid={"hold": [{}]})
    check = trend["families"]["hold"]["checks"]["oos_exit_prices_known"]
    assert check["pass"] is False and check["value"] == 1
