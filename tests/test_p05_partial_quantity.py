"""P0.5: partial take-profit sized by fillable quantity (repro case C6)."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

from config import LEARNING, TRADE_LIFECYCLE
from learning.execution.partial_exit import (
    FULL_AT_TP1,
    FULL_AT_TP2,
    PARTIAL,
    PARTIAL_EXIT_POLICY_VERSION,
    exit_mode,
    plan_partial,
    stored_fraction,
)
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from tests.contract_rules import for_contract, known_rule

# v3 gate: the rule states its minimum notional, source and capture time (tests/contract_rules.py).
RULES = known_rule(contract_size=1, quantity_step=.1, min_quantity=.1, price_tick=.001)


def test_zero_fraction_is_stored_as_zero_and_only_missing_gets_default():
    assert stored_fraction(0) == 0.0
    assert stored_fraction(0.0) == 0.0
    assert stored_fraction(None) == 0.5
    assert stored_fraction(1) == 1.0


@pytest.mark.parametrize("fraction,has_tp2,mode", [
    (0.0, True, FULL_AT_TP2), (0.5, True, PARTIAL), (1.0, True, FULL_AT_TP1),
    (0.0, False, FULL_AT_TP1), (0.5, False, FULL_AT_TP1),
])
def test_three_exit_modes(fraction, has_tp2, mode):
    assert exit_mode(fraction, has_tp2, PARTIAL_EXIT_POLICY_VERSION) == mode


@pytest.mark.parametrize("fraction", [0.0, 1.0])
def test_legacy_trades_keep_old_full_exit_at_tp1(fraction):
    assert exit_mode(fraction, True, None) == FULL_AT_TP1
    assert exit_mode(0.5, True, None) == PARTIAL


@pytest.mark.parametrize("steps,exit_steps", [(1, None), (2, 1), (3, 1), (11, 5)])
def test_partial_rounds_down_to_step_and_conserves_quantity(steps, exit_steps):
    quantity = float(Decimal("0.1") * steps)
    sized = plan_partial(0.5, quantity, RULES)
    entry = Decimal(str(sized["entry_quantity"]))
    closed = Decimal(str(sized["exit_quantity"]))
    left = Decimal(str(sized["remaining_quantity"]))
    assert entry == closed + left
    assert closed > 0 and left >= 0
    assert (closed / Decimal("0.1")) % 1 == 0 and (left / Decimal("0.1")) % 1 == 0
    if exit_steps is None:
        # One step cannot be split: the locked policy exits everything at TP1.
        assert sized["mode"] == FULL_AT_TP1
        assert sized["reason"] == "partial_below_minimum_full_exit"
        assert left == 0
    else:
        assert sized["mode"] == PARTIAL
        assert closed == Decimal("0.1") * exit_steps
        assert sized["applied_fraction"] == pytest.approx(exit_steps / steps)


def test_reduce_exit_ignores_open_min_notional_but_keeps_min_quantity():
    rules = {**RULES, "min_notional": 1_000_000, "min_quantity": .2}
    assert plan_partial(0.5, 0.4, rules)["exit_quantity"] == pytest.approx(.2)
    assert plan_partial(0.5, 0.3, rules)["mode"] == FULL_AT_TP1  # 0.1 < min qty


def test_unknown_quantity_keeps_ratio_and_says_so():
    sized = plan_partial(0.5, None, RULES)
    assert sized["mode"] == PARTIAL
    assert sized["applied_fraction"] == 0.5
    assert sized["basis"] == "ratio_no_quantity"


NOW = 1_900_000_000_000 // 900000 * 900000


def _tracker(path, fraction):
    return PaperTradeTracker(
        LearningStore(str(Path(path) / "paper.db")),
        policy=replace(TRADE_LIFECYCLE, partial_tp_fraction=fraction),
        learning_config=replace(LEARNING, fee_bps_per_side=5., slippage_bps_per_side=2.,
                                funding_bps_per_8h=1.))


def _register(tracker, side, rules=RULES, depth=1000.):
    d = 1 if side == "LONG" else -1
    lo, hi = (99.9375, 100.025) if d == 1 else (99.975, 100.0625)
    plan = Obj(side=side, entry=100., entry_low=lo, entry_high=hi, stop_loss=100 - .2 * d,
               take_profit=100 + .24 * d, take_profit_2=100 + .384 * d, risk_reward=1.2,
               basis="synthetic")
    symbol = "AAA/USDT:USDT"
    sig = Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)
    universe = {symbol: Obj(execution_rules=for_contract(rules, symbol), max_leverage=20, ohlcv={})}
    tracker.register_scalp_setups(exchange="binance", scalp_signals=[sig], universe=universe,
                                  ta_by_symbol={symbol: Obj(as_of_ms=NOW)}, now_ms=NOW)
    return symbol, d, plan


def _quote(tracker, symbol, price, step, d, depth=1000.):
    stamp = NOW + step * 1000
    bid = price - .01 if (step == 1) == (d == 1) else price
    tracker.update_with_live_prices({symbol: dict(
        event_ms=stamp, received_ms=stamp, update_id=step, bid=round(bid, 6),
        ask=round(bid + .01, 6), bid_qty=depth, ask_qty=depth)}, now_ms=stamp)


def _trade(tracker):
    with tracker.store._connect() as conn:
        trade = dict(conn.execute("SELECT * FROM paper_trades").fetchone())
        pos = conn.execute("SELECT * FROM paper_portfolio_positions").fetchone()
    return trade, (dict(pos) if pos else None)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_fraction_zero_holds_everything_to_tp2(tmp_path, side):
    tracker = _tracker(tmp_path, 0.0)
    symbol, d, plan = _register(tracker, side)
    assert _trade(tracker)[0]["partial_tp_fraction"] == 0.0
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    assert _trade(tracker)[0]["status"] == "OPEN"
    _quote(tracker, symbol, plan.take_profit_2, 3, d)
    trade, _ = _trade(tracker)
    assert trade["status"] == "TP1" and trade["exit_target_level"] == 2
    assert trade["partial_time_ms"] is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_fraction_one_exits_everything_at_tp1(tmp_path, side):
    tracker = _tracker(tmp_path, 1.0)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    trade, _ = _trade(tracker)
    assert trade["status"] == "TP1" and trade["exit_target_level"] == 1
    assert trade["partial_time_ms"] is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_half_partial_is_sized_in_steps_and_survives_restart(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    trade, pos = _trade(tracker)
    assert trade["status"] == "PARTIAL_OPEN"
    filled = Decimal(str(pos["filled_contracts"]))
    closed = Decimal(str(trade["partial_exit_quantity"]))
    left = Decimal(str(trade["remaining_quantity"]))
    assert filled == closed + left and closed > 0 and left > 0
    assert (closed / Decimal("0.1")) % 1 == 0
    assert trade["partial_fraction_applied"] == pytest.approx(float(closed / filled))
    # A fresh tracker on the same database finishes the runner from stored state.
    restarted = _tracker(tmp_path, 0.5)
    _quote(restarted, symbol, plan.take_profit_2, 3, d)
    trade, pos = _trade(restarted)
    assert trade["status"] == "TP1" and trade["exit_target_level"] == 2
    f = trade["partial_fraction_applied"]
    r1 = d * (trade["partial_exit_price"] - trade["actual_entry_price"]) / .2
    r2 = d * (trade["exit_price"] - trade["actual_entry_price"]) / .2
    assert trade["gross_r"] == pytest.approx(f * r1 + (1 - f) * r2, rel=1e-6)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_gap_past_both_targets_reports_tp2(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit_2 + .05 * d, 2, d)
    trade, _ = _trade(tracker)
    assert trade["status"] == "TP1" and trade["exit_target_level"] == 2
    assert trade["partial_time_ms"] is None
    assert d * (trade["exit_price"] - plan.take_profit_2) > 0


def test_one_step_position_exits_fully_at_tp1(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    # The sizer fills about 0.44 contracts here, so a 0.4 step gives one step.
    symbol, d, plan = _register(tracker, "LONG", rules={**RULES, "quantity_step": .4, "min_quantity": .4})
    _quote(tracker, symbol, 100., 1, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "OPEN" and pos["filled_contracts"] == pytest.approx(.4)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    trade, _ = _trade(tracker)
    assert trade["status"] == "TP1" and trade["exit_target_level"] == 1
    assert trade["partial_rounding_reason"] == "partial_below_minimum_full_exit"
    assert trade["entry_quantity"] == pytest.approx(.4)


def test_no_portfolio_position_keeps_ratio_and_flags_missing_quantity(tmp_path):
    # Minimum notional 50 rejects the 44 USDT position, but the tracker still
    # follows the setup; its partial has no contract evidence and says so.
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, "LONG", rules={**RULES, "min_notional": 50})
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "REJECTED_EXCHANGE_RULES"
    assert trade["status"] == "PARTIAL_OPEN"
    assert trade["partial_fraction_applied"] == 0.5
    assert trade["partial_rounding_reason"] == "filled_quantity_unknown"
    assert trade["partial_exit_quantity"] is None
