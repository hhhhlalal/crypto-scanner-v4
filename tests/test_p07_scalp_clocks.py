"""P0.7: scalp signal clocks, intent ids and coverage (repro case C6 timing)."""

from types import SimpleNamespace as Obj

import pytest

from learning.tracking import signal_clock
from tests.test_p05_partial_quantity import NOW, RULES, _tracker


@pytest.mark.parametrize("delay_ms,status", [
    (0, "fresh"), (299_000, "fresh"), (300_000, "stale"), (720_000, "stale"),
    (-1_000, "future"),
])
def test_signal_age_classes(delay_ms, status):
    assert signal_clock.classify(NOW, NOW + delay_ms) == (status, delay_ms)


def test_missing_feature_clock_is_named():
    assert signal_clock.classify(None, NOW) == ("missing", None)


def test_intent_id_separates_strategy_and_policy_but_not_replays():
    a = signal_clock.intent_id("binance", "AAA/USDT:USDT", "LONG", NOW, "s1", "p1")
    assert a == signal_clock.intent_id("binance", "AAA/USDT:USDT", "LONG", NOW, "s1", "p1")
    assert a != signal_clock.intent_id("binance", "AAA/USDT:USDT", "LONG", NOW, "s2", "p1")
    assert a != signal_clock.intent_id("binance", "AAA/USDT:USDT", "LONG", NOW, "s1", "p2")
    assert a != signal_clock.intent_id("binance", "AAA/USDT:USDT", "SHORT", NOW, "s1", "p1")


def _signal():
    plan = Obj(side="LONG", entry=100., entry_low=99.9375, entry_high=100.025, stop_loss=99.8,
               take_profit=100.24, take_profit_2=100.384, risk_reward=1.2, basis="synthetic")
    return Obj(symbol="AAA/USDT:USDT", ripple_confirmed=True, confluence_factors=[], trade_plan=plan)


def _register(tracker, decided_ms, feature_ms=NOW, signals=None):
    symbol = "AAA/USDT:USDT"
    universe = {symbol: Obj(execution_rules=RULES, max_leverage=20, ohlcv={})}
    ta = {} if feature_ms is None else {symbol: Obj(as_of_ms=feature_ms)}
    return tracker.register_scalp_setups(exchange="binance", scalp_signals=signals or [_signal()],
                                         universe=universe, ta_by_symbol=ta, now_ms=decided_ms)


def _rows(tracker, sql):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(sql)]


@pytest.mark.parametrize("delay_ms,status", [(0, "fresh"), (299_000, "fresh"),
                                             (300_000, "stale"), (720_000, "stale")])
def test_registration_stores_each_clock(tmp_path, delay_ms, status):
    tracker = _tracker(tmp_path, 0.5)
    out = _register(tracker, NOW + delay_ms)
    assert out["registered"] == 1
    trade = _rows(tracker, "SELECT * FROM paper_trades")[0]
    assert trade["feature_available_at_ms"] == NOW
    assert trade["signal_time_ms"] == NOW  # the entry window counts from the trigger candle
    assert trade["signal_decided_at_ms"] == NOW + delay_ms
    assert trade["fill_eligible_at_ms"] == NOW + delay_ms
    assert trade["signal_clock_status"] == status
    assert trade["signal_age_ms"] == delay_ms
    log = _rows(tracker, "SELECT * FROM paper_signal_decisions")
    assert [(r["outcome"], r["clock_status"]) for r in log] == [("registered", status)]
    # A 12-minute-old signal keeps 48 of its 60 minutes, and the log says why.
    if delay_ms == 720_000:
        assert log[0]["reason"] == "clock_stale"


def test_replayed_intent_is_logged_as_duplicate_not_registered_twice(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    _register(tracker, NOW + 1_000)
    again = _register(tracker, NOW + 60_000)
    assert again["registered"] == 0 and again["duplicate"] == 1
    assert len(_rows(tracker, "SELECT 1 FROM paper_trades")) == 1
    log = _rows(tracker, "SELECT outcome, reason FROM paper_signal_decisions ORDER BY signal_decided_at_ms")
    assert log == [{"outcome": "registered", "reason": None},
                   {"outcome": "duplicate", "reason": "same_intent"}]
    # The very same call replayed adds no second log row either.
    _register(tracker, NOW + 60_000)
    assert len(_rows(tracker, "SELECT 1 FROM paper_signal_decisions")) == 2


def test_missing_clock_and_unusable_signals_are_logged(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    unconfirmed = Obj(**{**vars(_signal()), "ripple_confirmed": False})
    _register(tracker, NOW, feature_ms=None, signals=[unconfirmed, _signal()])
    log = _rows(tracker, "SELECT outcome, reason, clock_status FROM paper_signal_decisions "
                         "ORDER BY outcome")
    assert {(r["outcome"], r["reason"], r["clock_status"]) for r in log} == {
        ("invalid", "ripple_not_confirmed", "missing"),
        ("registered", "clock_missing", "missing")}


def test_coverage_by_mode_and_cycle_minute(tmp_path, monkeypatch):
    from dataclasses import replace
    import config.execution as execution
    tracker = _tracker(tmp_path, 0.5)
    monkeypatch.setattr(execution, "EXECUTION", replace(execution.EXECUTION, trading_mode="SCALP_ONLY"))
    _register(tracker, NOW + 120_000)            # minute 2 of the 15-minute cycle
    _register(tracker, NOW + 180_000)            # duplicate at minute 3
    with tracker.store._connect() as conn:
        report = signal_clock.coverage(conn)
    mode = report["modes"]["SCALP_ONLY"]
    assert mode["signals"] == 2
    assert mode["outcomes"] == {"duplicate": 1, "registered": 1}
    base = (NOW // 60_000) % 15
    assert mode["registered_by_cycle_minute"] == {(base + 2) % 15: 1}
    assert mode["signals_by_cycle_minute"] == {(base + 2) % 15: 1, (base + 3) % 15: 1}
