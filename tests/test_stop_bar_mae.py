"""Adverse excursion ends at the simulated fill, not the rest of the stop bar."""
from types import SimpleNamespace

import pytest

from learning.tracking.trade_lifecycle import simulate_retest_plan


def _run(side, *, arm, stop_open, wick):
    direction = 1 if side == "LONG" else -1
    plan = dict(side=side, entry_low=99, entry_high=101, planned_entry=100,
                stop_loss=100-direction, take_profit_1=100+3*direction)
    policy = SimpleNamespace(require_retest_confirmation=True, entry_expiry_bars=1,
                             confirmation_max_bars=1, partial_tp_r=.8,
                             partial_tp_fraction=.5, break_even_trigger_r=1 if arm else 2,
                             time_stop_bars=8, time_stop_min_mfe_r=0)

    def bar(t, opening, best, worst, close):
        prices = [100+direction*x for x in (opening, best, worst, close)]
        return dict(event_time_ms=t*60000, open=prices[0], high=max(prices),
                    low=min(prices), close=prices[-1])

    bars = [bar(0, -.5, .1, -.5, 0), bar(1, 0, 1.1, -.25, .9),
            bar(2, stop_open, .9, -wick, -2), bar(3, -2, 3, -30, 1)]
    return simulate_retest_plan(plan, bars, interval_ms=60000, policy=policy)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("arm, wick, expected_mae, expected_r", [
    (True, 5.21, .25, .4),   # keep earlier drawdown; stop was at entry
    (False, 6.4, 1., -.1),   # original stop was still active
])
def test_mae_ends_at_the_actual_stop_fill(side, arm, wick, expected_mae, expected_r):
    result = _run(side, arm=arm, stop_open=.6, wick=wick)
    assert result["plan_status"] == ("BREAKEVEN_AFTER_PARTIAL" if arm else "SL_AFTER_PARTIAL")
    assert result["outcome_time_ms"] == 120000
    assert result["plan_r_multiple"] == pytest.approx(expected_r)
    assert result["mae_r"] == pytest.approx(expected_mae)
    assert result["mae_pct"] == pytest.approx(-expected_mae)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_mae_keeps_a_real_gap_beyond_stop(side):
    result = _run(side, arm=False, stop_open=-2, wick=6.4)
    assert result["plan_r_multiple"] == pytest.approx(-.6)
    assert result["mae_r"] == pytest.approx(2.)
    assert result["mae_pct"] == pytest.approx(-2.)
