"""The WAVE entry gate and its reported ratio must reflect the payout at TP."""
from dataclasses import replace

import pytest

from config import LEARNING, TRADE_LIFECYCLE
from learning.execution import rr_guard
from scoring import setup_finalizer
from tests.test_rr_guard import _plan, _score


@pytest.fixture
def partial(monkeypatch):
    policy = replace(TRADE_LIFECYCLE, policy_version="confirmed-partial-v1",
                     partial_tp_r=.8, partial_tp_fraction=.5, min_net_risk_reward=1.2)
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", policy)
    return policy


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_full_target_passes_but_weighted_exit_fails(partial, side, d):
    plan = _plan(100, 100-2*d, 100+3*d, .02, side)
    assert rr_guard.net_rr(side, 100+.02*d, plan.stop_loss, plan.take_profit_1, .0014) > 1.2
    score = setup_finalizer.finalize_setup_score(_score(plan), None)
    assert not score.actionable and "net_rr_worst_fill" in score.setup_rejection_reasons
    assert 0 < plan.net_rr1_worst_fill < 1.2


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_clip_prices_recomputes_midpoint_and_net_payout(partial, side, d):
    plan = _plan(100, 100-2*d, 100+4*d, .4, side)
    plan.funding_cost_pct = .01
    plan.current_price = 100+.39*d
    costs = replace(LEARNING, fee_bps_per_side=5, slippage_bps_per_side=2)
    assert setup_finalizer.apply_rr_guard(plan, spread_bps=6, learning=costs)
    assert plan.rr_zone_clipped and plan.entry_status == "WAIT_RETEST"
    assert plan.entry == pytest.approx((plan.entry_low + plan.entry_high)/2)
    assert plan.risk_reward_1 == pytest.approx(abs((plan.take_profit_1-plan.entry)/(plan.stop_loss-plan.entry)))
    assert plan.net_rr1_worst_fill == pytest.approx(1.2)
    edge = plan.entry_high if d > 0 else plan.entry_low
    for price in (plan.entry_low, plan.entry, plan.entry_high, edge + .001*d):
        risk = abs(price-plan.stop_loss)
        reward = .4*risk + .5*abs(price-plan.take_profit_1)
        cost = price*.0017
        ratio = (reward-cost)/(risk+cost)
        assert (ratio >= 1.2-1e-9) == (price != edge + .001*d)
    assert plan.cost_r_worst_fill == pytest.approx(edge*.0017/abs(edge-plan.stop_loss))


def test_near_stop_can_be_the_worse_edge_when_most_size_exits_early():
    policy = dict(partial_r=1.5, partial_fraction=1.0)
    low, high = rr_guard.clip_zone("LONG", 98.01, 101, 98, 104, .0014, 1.2, **policy)
    assert 98.01 < low < high < 101
    for edge in (low, high):
        assert rr_guard.net_rr("LONG", edge, 98, 104, .0014, **policy) == pytest.approx(1.2)
    assert rr_guard.net_rr("LONG", 100, 98, 102, .0014, **policy) == pytest.approx(
        rr_guard.net_rr("LONG", 100, 98, 102, .0014))


def test_disabled_gate_and_no_partial_keep_legacy_semantics(partial):
    plan = _plan(100, 98, 103, .02)
    assert setup_finalizer.apply_rr_guard(plan, min_rr=0)
    assert not plan.rr_zone_clipped
    for kwargs in (dict(partial_r=0.0, partial_fraction=1.0), dict(partial_r=.8, partial_fraction=0.0)):
        args = ("LONG", 99.7, 100.3, 98, 102.5, .0014, 1.2)
        assert rr_guard.clip_zone(*args, **kwargs) == rr_guard.clip_zone(*args)


@pytest.mark.parametrize("fraction", [float("nan"), 1.5, -.1])
def test_invalid_partial_ratio_cannot_pass(fraction):
    assert rr_guard.clip_zone("SHORT", 99, 101, 102, 95, .0014, 1.2,
                              partial_r=.8, partial_fraction=fraction) is None
