"""A touch fill cannot use its own bar's earlier high, and a gap through the stop fills at the open."""
from types import SimpleNamespace

import pytest

from learning.tracking.trade_lifecycle import simulate_retest_plan

STEP = 900_000
PLAN = {"side": "LONG", "entry_low": 99.0, "entry_high": 101.0, "planned_entry": 100.0,
        "stop_loss": 98.0, "take_profit_1": 104.0}


def policy(**extra):
    base = dict(require_retest_confirmation=False, entry_expiry_bars=10, confirmation_max_bars=1,
                partial_tp_r=0.0, partial_tp_fraction=0.0, break_even_trigger_r=0.0,
                time_stop_bars=100, time_stop_min_mfe_r=0.0)
    return SimpleNamespace(**{**base, **extra})


def bar(i, o, h, l, c):
    return {"event_time_ms": i * STEP, "open": o, "high": h, "low": l, "close": c}


def run(bars, plan=PLAN, **kw):
    return simulate_retest_plan(plan, bars, interval_ms=STEP, policy=policy(**kw))


def test_fill_bar_high_before_the_fill_is_not_a_win():
    # Opens 102, spikes to 105, then falls to the 100 limit and closes 100.5.
    bars = [bar(0, 102, 105, 99.5, 100.5), bar(1, 100.5, 101, 99.8, 100.2)] + \
           [bar(i, 100.2, 100.6, 99.9, 100.2) for i in range(2, 6)]
    result = run(bars)
    assert result["plan_status"] != "TP1"
    assert result["mfe_r"] < 1.0


def test_fill_bar_close_beyond_target_is_a_win():
    # Close above target can only be reached after the fill.
    result = run([bar(0, 100.5, 104.8, 99.8, 104.5)])
    assert result["plan_status"] == "TP1"


def test_later_bars_still_use_their_high():
    bars = [bar(0, 102, 102, 99.5, 100.5), bar(1, 100.5, 104.2, 100.1, 103.0)]
    assert run(bars)["plan_status"] == "TP1"


def test_fill_bar_stop_touch_still_counts():
    result = run([bar(0, 102, 105, 97.5, 99.0)])
    assert result["plan_status"] in {"SL", "SL_CONSERVATIVE"}
    assert result["plan_r_multiple"] == pytest.approx(-1.0)


def test_gap_through_stop_fills_at_open():
    bars = [bar(0, 100.5, 100.8, 99.9, 100.3), bar(1, 97.0, 97.5, 96.5, 97.2)]
    result = run(bars)
    assert result["plan_status"] == "SL"
    assert result["exit_price"] == pytest.approx(97.0)
    assert result["plan_r_multiple"] == pytest.approx(-1.5)


def test_short_mirror_gap_and_fill_bar():
    short = {**PLAN, "side": "SHORT", "stop_loss": 102.0, "take_profit_1": 96.0}
    spike = [bar(0, 98, 100.5, 95.0, 99.5)] + [bar(i, 99.5, 99.8, 99.2, 99.5) for i in range(1, 4)]
    assert run(spike, plan=short)["plan_status"] != "TP1"
    gap = [bar(0, 99.5, 100.2, 99.4, 99.8), bar(1, 103.0, 103.5, 102.5, 103.2)]
    result = run(gap, plan=short)
    assert result["exit_price"] == pytest.approx(103.0)
    assert result["plan_r_multiple"] == pytest.approx(-1.5)


def test_partial_on_fill_bar_needs_the_close():
    bars = [bar(0, 102, 103.5, 99.5, 100.5)] + [bar(i, 100.5, 100.8, 99.9, 100.4) for i in range(1, 4)]
    result = run(bars, partial_tp_r=1.0, partial_tp_fraction=0.5)
    assert result.get("partial_time_ms") is None


def test_event_backtester_gap_stop_fills_at_open():
    import pandas as pd
    from learning.backtest import CostModel, EventDrivenBacktester

    index = pd.date_range("2026-01-01", periods=4, freq="1h", tz="UTC")
    frame = pd.DataFrame({"open": [100, 100, 95, 95], "high": [100.5, 100.5, 95.5, 95.5],
                          "low": [99.5, 99.5, 94.5, 94.5], "close": [100, 100, 95, 95],
                          "atr": [1.0] * 4, "probability": [0.9, 0.5, 0.5, 0.5]}, index=index)
    bt = EventDrivenBacktester(cost_model=CostModel(0, 0, 0), stop_atr=1.5, take_profit_r=2,
                               horizon_bars=3)
    trade = bt.run(frame)["trades"].iloc[0]
    assert trade["outcome"] == "SL"
    assert trade["gross_return_pct"] == pytest.approx(-5.0)
