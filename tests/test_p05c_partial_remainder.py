"""P0.5 remainder: funding on what is still held after a partial, and the same
contract rounding in the candle engine and the execution replay."""

import json
import sqlite3
from types import SimpleNamespace as Obj

import pytest

from learning.tracking import candle_evaluation as _candle_evaluation
from learning.execution.replay import ExecutionScenario, replay_execution
from learning.execution.partial_exit import (
    CANDLE_ROUNDING_POLICY,
    PARTIAL_EXIT_POLICY_VERSION,
    candle_partial_sizing,
    split_funding_pct,
)
from tests.test_execution_replay import INTERVAL as REPLAY_INTERVAL
from tests.test_execution_replay import START as REPLAY_START
from tests.test_execution_replay import bars_fixture, plan_fixture
from tests.test_p05_partial_quantity import _quote, _register, _trade, _tracker

H = 3_600_000


def _schedule(settlements):
    """funding_pct(start, end) for full size: sum of settlement rates in (start, end]."""
    return lambda start, end: sum(rate for stamp, rate in settlements if start < stamp <= end)


def test_split_counts_settlements_after_the_partial_on_the_remainder_only():
    pay = _schedule([(1 * H, .01), (9 * H, .02), (17 * H, .03)])
    assert split_funding_pct(pay, .5, 0, 2 * H, 20 * H) == pytest.approx(.01 + .5 * (.02 + .03))
    # A settlement exactly at the partial time is paid on the full size.
    assert split_funding_pct(pay, .5, 0, 9 * H, 20 * H) == pytest.approx(.01 + .02 + .5 * .03)


@pytest.mark.parametrize("fraction,partial", [(0.0, 2 * H), (.5, None)])
def test_split_without_a_partial_is_the_full_hold(fraction, partial):
    pay = _schedule([(1 * H, .01), (9 * H, .02)])
    assert split_funding_pct(pay, fraction, 0, partial, 20 * H) == pytest.approx(.03)


def _close_after_partial(tracker, symbol, d, plan, hours_after):
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    # Back to the entry hours later: the remainder stops out at break-even.
    _quote(tracker, symbol, 100., 2 + int(hours_after * 3600), d)
    return _trade(tracker)[0]


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_live_matcher_charges_funding_after_partial_on_remainder(tmp_path, monkeypatch, side):
    on = _tracker(tmp_path / "on", .5)
    symbol, d, plan = _register(on, side)
    trade_on = _close_after_partial(on, symbol, d, plan, 8)

    monkeypatch.setattr("learning.tracking.live_matching.remainder_costs_enabled", lambda: False)
    off = _tracker(tmp_path / "off", .5)
    _register(off, side)
    trade_off = _close_after_partial(off, symbol, d, plan, 8)

    assert trade_on["status"] == trade_off["status"] == "BREAKEVEN_AFTER_PARTIAL"
    f = trade_on["partial_fraction_applied"]
    assert 0 < f < 1
    entry = trade_on["actual_entry_price"]
    risk_pct = abs(entry - trade_on["stop_loss"]) / entry * 100
    # No funding rate on the signal: the flat 1 bps per 8 h fallback applies.
    after_hours = (trade_on["exit_time_ms"] - trade_on["partial_time_ms"]) / H
    after_pct = 1.0 * after_hours / 8 / 100
    saved_r = (trade_off["cost_r"] - trade_on["cost_r"])
    assert saved_r == pytest.approx(f * after_pct / risk_pct, rel=1e-6)
    assert trade_on["gross_r"] == pytest.approx(trade_off["gross_r"])


def _candle_trade(symbol="AAA/USDT", rate=.0001):
    return {"symbol": symbol, "exchange": "binance", "side": "LONG", "stop_loss": 99.,
            "funding_rate": rate, "funding_rate_mean": rate, "funding_interval_hours": 8.,
            "next_funding_time_ms": 1 * H, "spread_bps_at_signal": None}


def _candle_result(fraction, partial_ms=1 * H):
    # funding exit = outcome + interval = 20 h; the partial bar closes at 2 h.
    return {"actual_entry_price": 100., "fill_time_ms": 0, "partial_time_ms": partial_ms,
            "outcome_time_ms": 19 * H, "plan_r_multiple": 0.0, "partial_fraction_used": fraction}


def test_candle_engine_schedule_funding_after_partial_on_remainder(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, .5)
    trade = _candle_trade()
    on = _candle_evaluation.cost_r(tracker, trade, _candle_result(.5), [], H)
    monkeypatch.setattr(_candle_evaluation, "remainder_costs_enabled", lambda: False)
    off = _candle_evaluation.cost_r(tracker, trade, _candle_result(.5), [], H)
    # Settlements at 1 h, 9 h, 17 h: one before the partial bar closes, two after.
    assert (off["cost_r"] - on["cost_r"]) == pytest.approx(.5 * 2 * .0001 * 100 / 1.0)


def test_candle_engine_realized_funding_after_partial_on_remainder(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, .5)
    symbol = "AAA/USDT"
    tracker.store.append_funding_rates("binance", symbol, [
        {"funding_time_ms": 1 * H, "funding_rate": .0001},
        {"funding_time_ms": 9 * H, "funding_rate": .0002},
        {"funding_time_ms": 17 * H, "funding_rate": .0003}])
    trade = _candle_trade(symbol)
    on = _candle_evaluation.cost_r(tracker, trade, _candle_result(.5), [], H)
    assert on["realized_funding_rate_sum_long"] == pytest.approx(.0006)  # market sum kept
    monkeypatch.setattr(_candle_evaluation, "remainder_costs_enabled", lambda: False)
    off = _candle_evaluation.cost_r(tracker, trade, _candle_result(.5), [], H)
    assert (off["cost_r"] - on["cost_r"]) == pytest.approx(.5 * (.0002 + .0003) * 100)


def _positions_db(filled, rules):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE paper_portfolio_positions(account_id TEXT, paper_trade_id TEXT,
                    allocation_status TEXT, filled_contracts REAL, execution_json TEXT)""")
    conn.execute("INSERT INTO paper_portfolio_positions VALUES ('acct','t1','OPEN',?,?)",
                 (filled, json.dumps({"rules": rules})))
    return conn


def _row(**extra):
    row = {"paper_trade_id": "t1", "exit_policy_version": PARTIAL_EXIT_POLICY_VERSION,
           "partial_fraction_applied": None, "fill_time_ms": 1, "partial_time_ms": None}
    row.update(extra)
    return row


@pytest.mark.parametrize("steps,applied,reason", [
    (1, 0.0, "partial_below_minimum_no_partial"),
    (2, .5, "exact"), (3, 1 / 3, "rounded_down_to_step"), (11, 5 / 11, "rounded_down_to_step"),
])
def test_candle_sizing_rounds_to_steps_or_skips_the_partial(steps, applied, reason):
    conn = _positions_db(.1 * steps, {"quantity_step": .1, "min_quantity": .1})
    sized = candle_partial_sizing(conn, "acct", _row(), .5)
    assert sized["applied_fraction"] == pytest.approx(applied)
    assert sized["reason"] == reason
    assert sized["rounding_policy"] == CANDLE_ROUNDING_POLICY
    assert sized["entry_quantity"] == pytest.approx(sized["exit_quantity"] + sized["remaining_quantity"])


def test_candle_sizing_keeps_stored_size_and_ratio_cases():
    conn = _positions_db(.3, {"quantity_step": .1})
    # Stored once: replays and restarts reuse it.
    assert candle_partial_sizing(conn, "acct", _row(partial_fraction_applied=1 / 3), .5) == {
        "applied_fraction": pytest.approx(1 / 3), "locked": True}
    # A partial already booked by ratio, legacy trades and full/no-partial policies keep the ratio.
    assert candle_partial_sizing(conn, "acct", _row(partial_time_ms=5), .5) is None
    assert candle_partial_sizing(conn, "acct", _row(exit_policy_version=None), .5) is None
    assert candle_partial_sizing(conn, "acct", _row(), 1.0) is None
    assert candle_partial_sizing(conn, "acct", _row(), 0.0) is None
    # No portfolio position yet.
    assert candle_partial_sizing(conn, "other", _row(), .5) is None
    assert candle_partial_sizing(conn, "acct", _row(fill_time_ms=None), .5) is None


def _replay(step):
    plan = plan_fixture()
    plan["exchange_rules_json"] = json.dumps({"quantity_step": step, "price_tick": .01,
                                              "min_notional": 5., "source": "test"})
    policy = {k: plan[k] for k in ("require_retest_confirmation", "entry_expiry_bars",
              "confirmation_max_bars", "partial_tp_r", "partial_tp_fraction",
              "break_even_trigger_r", "time_stop_bars", "time_stop_min_mfe_r")}
    return replay_execution(plan, bars_fixture(), policy, ExecutionScenario(),
                            now_ms=REPLAY_START + 4 * REPLAY_INTERVAL)


def test_replay_skips_a_partial_that_cannot_be_split(monkeypatch):
    on = _replay(.5)  # about one step of 0.5: cannot be split
    assert on["partial_sizing"]["reason"] == "partial_below_minimum_no_partial"
    assert on["partial_sizing"]["applied_fraction"] == 0.0
    assert on["partial_time_ms"] is None
    assert on["partial_remainder_version"] == "partial-remainder-v1"
    monkeypatch.setattr("learning.execution.replay.remainder_costs_enabled", lambda: False)
    off = _replay(.5)
    assert off["partial_time_ms"] is not None
    assert "partial_sizing" not in off
    # The whole position reached the target instead of half at the partial level.
    assert on["utility_r"] > off["utility_r"]


def test_replay_with_a_fine_step_stays_close_to_the_ratio(monkeypatch):
    on = _replay(.001)
    sized = on["partial_sizing"]
    assert sized["applied_fraction"] == pytest.approx(.5, abs=.002)
    assert sized["entry_quantity"] == pytest.approx(sized["exit_quantity"] + sized["remaining_quantity"])
    monkeypatch.setattr("learning.execution.replay.remainder_costs_enabled", lambda: False)
    off = _replay(.001)
    assert on["utility_r"] == pytest.approx(off["utility_r"], rel=1e-2)


def _candle_run(monkeypatch, sizing):
    import test_learning_pipeline as fixtures
    from types import SimpleNamespace

    fx = fixtures.PaperTradeTrackerTests()
    fx.setUp()
    try:
        tracker = fx.tracker
        score = fx._score("BTC/USDT:USDT", "LONG")
        trade_id = tracker.register_setups(exchange="binance", setups=[score],
            ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=fx.start_ms, atr_primary=1)},
            strategy_version="strategy")["new_setups"][0]["paper_trade_id"]
        with tracker.store._connect() as conn:
            conn.execute("""UPDATE paper_trades SET exit_policy_version=?, partial_tp_r=.8,
                            partial_tp_fraction=.5 WHERE paper_trade_id=?""",
                         (PARTIAL_EXIT_POLICY_VERSION, trade_id))
        if sizing is not None:
            monkeypatch.setattr(_candle_evaluation, "candle_partial_sizing",
                                lambda conn, account, trade, configured: dict(sizing))
        rows = [[99.5, 101, 99, 100.5, 10], [100.5, 105, 100, 104.5, 10]] + [[104, 105, 103, 104, 10]] * 18
        tracker.sync_active_bars(exchange="binance", universe={
            "BTC/USDT": SimpleNamespace(ohlcv={"1h": fixtures._frame(fx.start_ms, rows)})})
        tracker.update_active()
        with tracker.store._connect() as conn:
            trade = dict(conn.execute("SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone())
            event = conn.execute("""SELECT metadata_json FROM paper_trade_events
                                    WHERE paper_trade_id=? AND event_type='PARTIAL_TP'""", (trade_id,)).fetchone()
        return trade, (json.loads(event[0]) if event and event[0] else None)
    finally:
        fx.tearDown()


def test_candle_engine_books_the_rounded_partial_and_locks_it(monkeypatch):
    sized = {"applied_fraction": 1 / 3, "entry_quantity": .3, "exit_quantity": .1,
             "remaining_quantity": .2, "reason": "rounded_down_to_step", "locked": False}
    baseline, _ = _candle_run(monkeypatch, None)  # configured 50%, before the sizing patch
    trade, event = _candle_run(monkeypatch, sized)
    assert trade["status"] == baseline["status"]
    assert trade["partial_time_ms"] is not None
    assert trade["partial_fraction_applied"] == pytest.approx(1 / 3)
    assert (trade["entry_quantity"], trade["partial_exit_quantity"], trade["remaining_quantity"]) == \
        pytest.approx((.3, .1, .2))
    assert trade["partial_rounding_reason"] == "rounded_down_to_step"
    assert event["exit_quantity"] == pytest.approx(.1) and event["version"] == "partial-remainder-v1"
    # A third closes at 0.8 R and two thirds reach the 1.4 R target.
    assert baseline["gross_r"] == pytest.approx(.5 * .8 + .5 * 1.4)
    assert trade["gross_r"] == pytest.approx(.8 / 3 + 1.4 * 2 / 3)
