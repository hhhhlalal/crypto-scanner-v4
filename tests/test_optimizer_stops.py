import pytest

from learning.tracking.helpers import _policy_for_trade
from learning.wave.optimizer.entry import find_trigger, zones
from learning.wave.optimizer.stops import StructureExit, after_exit, stop_level
from learning.tracking.trade_lifecycle import simulate_position
from tests.test_optimizer_entry import tape


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_stops_buffer_fee_and_mirror(side, d):
    c = tape(side)
    z = zones(c.row)[0]
    hit = find_trigger(c, z, "sweep")
    assert stop_level(c.row, z, "original", hit) == 100 - d
    assert stop_level(c.row, z, "sweep", hit) == pytest.approx(100 - 0.5 * d)
    assert stop_level(c.row, z, "sweep", hit, 0.6) == pytest.approx(100 - 0.7 * d)
    control = StructureExit(100, 0.01, protect=True, fee_distance=0.14)
    active = 100 - d
    for low in (0.2, -0.2, 0.4, 0.0, 0.5):
        bar = {"high": 100 + d * low, "low": 100 + d * low, "close": 100 + 0.8 * d}
        active, _ = control.step(bar, active, 100, d, False, 0.8)
    assert active == pytest.approx(100 + 0.14 * d)
    unchanged, _ = control.step(bar, active, 100, d, False, 0.8)
    assert unchanged == active


def test_early_exit_next_open_gap_and_later_recovery():
    c = tape()
    c.bars[3].update(open=100.0, low=99.4, close=99.5, volume=20.0)
    c.bars[4].update(open=98.5, low=98.5)
    policy = _policy_for_trade(c.row)
    path = simulate_position(
        c.bars,
        side="LONG",
        stop=99,
        target=102,
        actual_entry=100,
        fill_index=2,
        fill_time_ms=c.bars[2]["event_time_ms"],
        first_touch_time_ms=0,
        confirmation_time_ms=0,
        policy=policy,
        open_fill=True,
        management=StructureExit(99.7, 0.01, early=True),
    )
    assert path["exit_reason"] == "gap_through_stop" and path["plan_r_multiple"] == -1.5
    path["stop"] = 99
    c.bars[6]["high"] = 103
    assert after_exit(c, path, 102)["first"] == "recovered"
    c.bars[6]["low"] = 97
    assert after_exit(c, path, 102)["first"] == "continued"
    assert path["plan_r_multiple"] == -1.5
