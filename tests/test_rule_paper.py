"""Forward paper trial for a fixed portfolio rule (offline, synthetic store)."""
import numpy as np
import pandas as pd
import pytest

from learning.research.rule_paper import RulePaperTrial, TrialSpec
from learning.research.rule_portfolio import Costs
from learning.store import LearningStore

DAY = 86_400_000
HOUR = 3_600_000
T0 = 1735689600000
A, B = "A/USDT:USDT", "B/USDT:USDT"


def _bars(store, symbol, timeframe, step, closes):
    index = pd.to_datetime([T0 + i * step for i in range(len(closes))], unit="ms", utc=True)
    frame = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0},
                         index=index, dtype=float)
    store.append_bars("binance", symbol, timeframe, frame)


def _store(tmp_path, days=30):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    # A trends up, B trends down, on both the signal (1d) and price (1h) bars.
    _bars(store, A, "1d", DAY, [100 + i for i in range(days)])
    _bars(store, B, "1d", DAY, [200 - i for i in range(days)])
    hours = days * 24
    _bars(store, A, "1h", HOUR, [100 + i / 24 for i in range(hours)])
    _bars(store, B, "1h", HOUR, [200 - i / 24 for i in range(hours)])
    return store


def _trial(store, **kw):
    spec = TrialSpec("t1", "tsmom", {"lookback": 5}, [A, B], "1d", kw.pop("start_ms", T0))
    return RulePaperTrial(store, spec, costs=Costs(0, 0), **kw)


def test_records_once_per_closed_signal_bar(tmp_path):
    trial = _trial(_store(tmp_path))
    now = T0 + 10 * DAY + 30 * 60_000  # 00:30 on day 10: bar 9 has closed
    first = trial.step(now)
    assert first["status"] == "recorded" and first["signal_bar_ms"] == T0 + 9 * DAY
    assert trial.step(now + HOUR)["status"] == "already_recorded"
    weights = trial.decisions().set_index("symbol")["weight"]
    assert weights[A] == pytest.approx(0.5) and weights[B] == pytest.approx(-0.5)


def test_missed_bars_are_skipped_not_backfilled(tmp_path):
    trial = _trial(_store(tmp_path))
    trial.step(T0 + 10 * DAY + 60_000)
    result = trial.step(T0 + 13 * DAY + 60_000)
    assert result["status"] == "recorded" and result["missed_signal_bars"] == 2
    assert sorted(trial.decisions()["signal_bar_ms"].unique()) == [T0 + 9 * DAY, T0 + 12 * DAY]


def test_changing_a_running_trial_is_refused(tmp_path):
    store = _store(tmp_path)
    _trial(store)
    with pytest.raises(ValueError):
        RulePaperTrial(store, TrialSpec("t1", "tsmom", {"lookback": 20}, [A, B], "1d", T0))


def test_stale_price_means_pending_not_flat(tmp_path):
    trial = _trial(_store(tmp_path, days=12))
    # 1h bars end at day 12; deciding on day 14 has no fill price yet. Before P0.3 the
    # weights were zeroed here, which turned a missing price into a decision to be flat.
    trial.step(T0 + 14 * DAY)
    assert (trial.decisions()["weight"] != 0).all()
    assert trial.fills()["fill_price"].isna().all()


def test_period_pnl_uses_recorded_fills_and_funding(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    t1, t2 = T0 + 10 * DAY + 60_000, T0 + 11 * DAY + 60_000
    trial.step(t1)
    trial.step(t2)
    periods = trial.periods()
    assert len(periods) == 1 and bool(periods["funding_pending"].iloc[0])  # no funding stored yet
    decisions = trial.fills().pivot(index="signal_bar_ms", columns="symbol", values="fill_price")
    ra = decisions[A].iloc[1] / decisions[A].iloc[0] - 1
    rb = decisions[B].iloc[1] / decisions[B].iloc[0] - 1
    assert periods["gross"].iloc[0] == pytest.approx(0.5 * ra - 0.5 * rb)
    entry_fill = int(trial.fills()["fill_time_ms"].min())
    for symbol in (A, B):
        # A full 8h schedule across the holding window (P0.4: a gap would keep it pending).
        store.append_funding_rates("binance", symbol, [
            {"funding_time_ms": entry_fill + (4 + 8 * k) * HOUR, "funding_rate": 0.001 if k == 0 else 0.0}
            for k in range(-1, 5)])
    periods = trial.periods()
    assert not bool(periods["funding_pending"].iloc[0])
    # Long A pays 0.05%, short B receives 0.05%.
    assert periods["funding"].iloc[0] == pytest.approx(0.0)
    report = trial.report()
    assert report["forward"]["periods_settled"] == 1 and report["paper_only"] is True


def test_signal_ignores_the_bar_still_open(tmp_path):
    store = _store(tmp_path)
    trial = _trial(store)
    result = trial.step(T0 + 10 * DAY - 1)  # bar 9 not closed yet
    assert result["signal_bar_ms"] == T0 + 8 * DAY


def test_backtest_reference_stops_before_the_first_forward_decision(tmp_path):
    """P0.2: the reference window must end where the forward trial's first decision begins."""
    from learning.research.rule_paper import first_decision_ms
    from learning.research.rule_portfolio import selection_slice

    store = _store(tmp_path)
    trial = _trial(store)
    assert first_decision_ms(store, "t1") is None
    trial.step(T0 + 10 * DAY + 60_000)
    trial.step(T0 + 13 * DAY + 60_000)
    forward = first_decision_ms(store, "t1")
    assert forward == T0 + 9 * DAY
    index = pd.Index([T0 + i * DAY for i in range(30)])
    result = pd.DataFrame({"net": np.full(30, 0.01)}, index=index)
    kept = selection_slice(result, index, split_ms=forward)
    # The row for day 8 earns its return at the day-9 close, which the trial already traded.
    assert kept.index.max() == T0 + 7 * DAY
