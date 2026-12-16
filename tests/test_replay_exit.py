import pytest

from learning.research.replay_policy import structure_plan
from tests.test_candle_context import bars
from tests.test_p9_portfolio_replay import quote, replay
from tests.test_replay_policy import narrow


@pytest.mark.parametrize("side,stop", [("LONG", 98.8), ("SHORT", 101.2)])
def test_structural_stop_keeps_targets_and_sizes_inside_budget(tmp_path, side, stop):
    event = {**narrow(side), "history": bars()}
    changed = structure_plan(event)
    assert changed["stop_loss"] == pytest.approx(stop)
    assert changed["take_profit"] == event["plan"]["take_profit"]
    assert structure_plan(narrow(side)) is None
    events = [event, quote(100., 5), quote(stop, 20)]
    a, b = replay(tmp_path, events, candidate={"stop_rule": "structure"})["branches"].values()
    assert b["metrics"]["funded_fills"] == 1
    assert b["metrics"]["risk_peak_usdt"] <= 1.
    assert b["metrics"]["turnover_usdt"] < a["metrics"]["turnover_usdt"]
    assert b["virtual_outcomes"][0]["gross_r"] == pytest.approx(-1.)


def test_net_loss_flag_and_entire_exit_are_independent(tmp_path):
    events = [narrow(), quote(100., 1), quote(100.24, 2), quote(100., 3)]
    a, b = replay(tmp_path, events, candidate={"exit_rule": "full_tp1"})["branches"].values()
    assert a["metrics"]["partial_at_entry_net_losses"] == 1
    assert b["metrics"]["partial_at_entry_net_losses"] == 0
    assert b["virtual_outcomes"][0]["partial_time_ms"] is None
    assert b["metrics"]["net_pnl_usdt"] > 0


def test_time_stop_if_no_progress(tmp_path):
    events = [narrow(), quote(100., 1), quote(100.01, 300_001)]
    a, b = replay(tmp_path, events, candidate={"exit_rule": "stall_5m"})["branches"].values()
    assert a["metrics"]["open_positions"] == 1
    assert b["virtual_outcomes"][0]["status"] == "TIME_STOP"


@pytest.mark.parametrize("side,direction", [("LONG", 1), ("SHORT", -1)])
def test_trail_cannot_relax_or_use_same_tick(tmp_path, side, direction):
    events = [narrow(side), quote(100., 1)]
    events += [quote(100. + direction*d, i) for i, d in enumerate([.24, .35, .27, .14], 2)]
    a, b = replay(tmp_path, events, candidate={"exit_rule": "trail_after_tp1"})["branches"].values()
    assert a["metrics"]["open_positions"] == 1
    assert b["virtual_outcomes"][0]["status"] == "SL_AFTER_PARTIAL"
    assert b["virtual_outcomes"][0]["exit_price"] == pytest.approx(100. + direction*.14)
    assert b["metrics"]["closed_positions"] == 1
