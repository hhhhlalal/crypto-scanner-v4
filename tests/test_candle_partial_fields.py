"""Candle partial fills and optional economic annotations have distinct provenance."""
from types import SimpleNamespace

import pytest
import test_learning_pipeline as fixtures

from learning.economic_learning import EconomicSetupPredictor


@pytest.fixture
def fx():
    tracker = fixtures.PaperTradeTrackerTests()
    tracker.setUp()
    try:
        yield tracker
    finally:
        tracker.tearDown()


def _register(fx, score):
    result = fx.tracker.register_setups(exchange="binance", setups=[score],
        ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=fx.start_ms, atr_primary=1)},
        strategy_version="strategy")
    assert result["registered"] == 1


def _trade(fx):
    with fx.store._connect() as conn:
        return dict(conn.execute("SELECT * FROM paper_trades").fetchone())


@pytest.mark.parametrize("side, direction", [("LONG", 1), ("SHORT", -1)])
def test_candle_partial_before_breakeven_is_written_once(fx, side, direction):
    fx.policy.partial_tp_r = .8
    fx.policy.partial_tp_fraction = .5
    fx.policy.break_even_trigger_r = 1.
    _register(fx, fx._score("BTC/USDT", side))
    assert _trade(fx)["partial_realized_r"] is None

    def candle(*values):
        prices = [100+direction*x for x in values]
        return [prices[0], max(prices), min(prices), prices[-1], 10]

    rows = [candle(-.5, .1, -.5, 0), candle(0, 2.1, -.5, 2),
            candle(1., 1.5, -.5, 0), candle(0, .2, -.2, .1)]
    fx.tracker.sync_active_bars(exchange="binance", universe={"BTC/USDT":
        SimpleNamespace(ohlcv={"1h": fixtures._frame(fx.start_ms, rows)})})
    fx.tracker.update_active()
    fx.tracker.update_active()
    trade = _trade(fx)
    assert trade["status"] == "BREAKEVEN_AFTER_PARTIAL"
    assert trade["gross_r"] == pytest.approx(.4)
    with fx.store._connect() as conn:
        events = conn.execute("SELECT price, r_multiple FROM paper_trade_events "
                              "WHERE event_type='PARTIAL_TP'").fetchall()
    assert len(events) == 1
    assert trade["partial_realized_r"] == events[0]["r_multiple"] == pytest.approx(.8)
    assert trade["partial_exit_price"] == events[0]["price"] == pytest.approx(100+direction*1.6)


def test_economic_fields_are_absent_without_a_model_not_a_zero_prediction(fx, monkeypatch):
    monkeypatch.setattr(EconomicSetupPredictor, "reload", lambda self: False)
    score = fx._score("BTC/USDT", "LONG")
    score.economic_expected_net_r = 9.  # a stale value must be cleared
    _register(fx, EconomicSetupPredictor().annotate(score))
    trade = _trade(fx)
    assert trade["economic_expected_net_r"] is None
    assert trade["economic_model_run_id"] is None


@pytest.mark.parametrize("expected", [0., -.12])
def test_economic_prediction_survives_registration(fx, expected):
    score = fx._score("BTC/USDT", "LONG")
    score.economic_expected_net_r = expected
    score.economic_prediction_mode = "shadow"
    score.economic_model_run_id = "test-run"
    _register(fx, score)
    trade = _trade(fx)
    assert trade["economic_expected_net_r"] == expected
    assert trade["economic_model_run_id"] == "test-run"
