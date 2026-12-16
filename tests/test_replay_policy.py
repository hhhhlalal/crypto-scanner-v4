"""Run through the real isolated ledger, not just the rule predicates."""
import pytest

from learning.backtest import CostModel
from learning.research.replay_policy import exit_scenarios
from tests.test_p9_portfolio_replay import STAMP, contract, quote, replay, setup


def narrow(side="LONG"):
    row = setup()
    sign = 1 if side == "LONG" else -1
    row["plan"].update(side=side, stop_loss=100-sign*.2, entry_low=99.99, entry_high=100.01,
                       take_profit=100+sign*.24, take_profit_2=100+sign*.384, risk_reward=1.2)
    return row


def test_roundtrip_costs_and_one_hour_funding():
    row = dict(side="LONG", stop_loss=99.8, take_profit_1=100.24, take_profit_2=100.384,
               partial_tp_fraction=.5, exit_policy_version="partial-exit-v1",
               funding_interval_hours=8, funding_rate=0., funding_rate_mean=None,
               next_funding_time_ms=STAMP+300_000)
    result = exit_scenarios(row, 100., STAMP, CostModel())
    assert result == pytest.approx(dict(stop=-1.69930, target=.858908, partial_then_entry=-.10042))
    row["funding_rate"] = .0001
    assert exit_scenarios(row, 100., STAMP, CostModel())["target"] == pytest.approx(.858908-.05)


@pytest.mark.parametrize("side,first", [("LONG", 100.24), ("SHORT", 99.76)])
def test_cost_policy_filters_only_its_own_ledger(tmp_path, side, first):
    events = [narrow(side), quote(100, 50), quote(first, 100), quote(100, 200), quote(103, 3_600_000)]
    result = replay(tmp_path, events, candidate={"cost_filter": "partial_then_entry"})
    a, b = result["branches"].values()
    assert a["metrics"]["net_pnl_usdt"] < 0
    assert b["metrics"]["funded_fills"] == 0
    assert b["rejections"]["nonpositive_partial_then_entry"] == 2
    assert b["coverage"]["unmatured_virtual_outcomes"] == 0
    assert b["virtual_outcomes"][0]["status"] == "NO_FILL_EXPIRED"


def test_order_delay_does_not_reuse_a_pre_activation_quote(tmp_path):
    events = [narrow(), quote(100., 50), quote(100.1, 300), quote(100.4, 600)]
    locked = contract(events)
    locked["stress"].update(order_latency_ms=250, latency_ms=250)
    result = replay(tmp_path, events, locked=locked)
    assert result["branches"]["baseline"]["metrics"]["funded_fills"] == 1
    for scenario in result["stress"]:
        for branch in scenario["branches"].values():
            assert branch["metrics"]["funded_fills"] == 0
            assert branch["rejections"]["order_not_effective"] == 1
            assert branch["virtual_outcomes"][0]["fill_eligible_at_ms"] == STAMP + 250
    with pytest.raises(ValueError):
        replay(tmp_path, events, name="bad", locked=dict(locked, order_latency_ms=-1))
    with pytest.raises(ValueError):
        replay(tmp_path, events, name="bad-policy", candidate={"cost_filter": True})
