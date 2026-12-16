from datetime import datetime, timezone

import pytest

from learning.wave.risk import HOUR, DirectionWindow, WindowConfig


def test_six_short_losses_in_one_hour_replayed_separately():
    t = int(datetime(2026, 12, 15, 12, 15, tzinfo=timezone.utc).timestamp() * 1000)
    counts = []
    for gate in (None, "rolling_block", "cooldown_block"):
        window = DirectionWindow()
        for i in range(6):
            now = t + i * HOUR // 5
            decision = window.inspect("SHORT", now - 1, 100, 1)
            if gate and decision[gate]:
                continue
            window.fill(i, "SHORT", now - 1, 1)
            window.close(i, now, -1.0, "TIME_STOP" if i == 5 else "SL")
        counts.append(len(window.seen))
        assert not window.inspect("LONG", t + HOUR, 100, 1)["rolling_block"]
        if gate is None:
            info = window.inspect("SHORT", t + HOUR, 100, 1)
            assert info["lost_usdt"] == 6 and info["stops"] == 5
            assert window.inspect("SHORT", t + HOUR + 1, 100, 1)["lost_usdt"] == 5
    assert counts == [6, 3, 3]


def test_no_lookahead_double_charge_or_cross_side_cooldown():
    w = DirectionWindow(WindowConfig(stop_count=1))
    w.fill("a", "LONG", 10, 2.5)
    assert w.inspect("LONG", 10, 100, 1)["rolling_block"]
    w.reduce("a", 20, 0.5)
    assert not w.inspect("LONG", 20, 100, 1)["rolling_block"]
    w.close("a", 30, -1, "SL")
    w.close("a", 30, -1, "SL")
    w.close("unfunded", 31, -5, "SL")
    assert w.inspect("LONG", 31, 100, 1)["lost_usdt"] == 1
    assert not w.inspect("SHORT", 31, 100, 1)["cooldown_block"]
    assert w.inspect("LONG", 30 + 2 * HOUR - 1, 100, 1)["cooldown_block"]
    assert not w.inspect("LONG", 30 + 2 * HOUR, 100, 1)["cooldown_block"]
    with pytest.raises(ValueError):
        w.inspect("LONG", 30, 100, 1)
    with pytest.raises(ValueError):
        WindowConfig(cap_pct=float("nan"))
