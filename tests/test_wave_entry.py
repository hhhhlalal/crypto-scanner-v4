from types import SimpleNamespace as NS

import pytest

from learning.backtest import CostModel
from learning.wave.entry import Limits, assessment, context, gates


@pytest.mark.parametrize("sign,side", [(1, "LONG"), (-1, "SHORT")])
@pytest.mark.parametrize("grade", ["A", "B"])
def test_recheck_at_confirmation_without_future_credit(sign, side, grade):
    row = {
        "side": side,
        "setup_grade": grade,
        "stop_loss": 100 - sign,
        "take_profit_1": 100 + 2 * sign,
        "decision_spread_bps": 11,
        "funding_rate": 0.0001 * sign,
        "next_funding_time_ms": 50000,
        "realized_funding_rate_sum_long": -1 * sign,
    }
    policy = NS(partial_tp_r=0.8, partial_tp_fraction=0.5)
    ctx = {
        "atr": 0.8,
        "ema20": 100,
        "vwap": 100,
        "btc": -sign,
        "eth": -sign,
        "breadth": 0.5 - 0.2 * sign,
        "breadth_n": 10,
    }
    before = assessment(row, 100, 1000, CostModel(), policy, ctx)
    after = assessment(row, 100 + 0.1 * sign, 900000, CostModel(), policy, ctx)
    assert before["cost_r"] == pytest.approx(0.22)
    assert before["net_policy_rr"] == pytest.approx(1.18 / 1.22)
    assert after["projected_funding_pct"] == 0
    tests = gates(before, row, ctx, Limits(net_rr=1.45))
    assert tests["rr"] and tests["atr"] and not tests["market"] and not tests["cost"]
    assert not gates(after, row, ctx, Limits(net_rr=1.45))["rr"]
    assert gates(before, row, {}, Limits())["market"] is None


def test_only_fresh_entry_timeframe_features():
    at = 1735689600000
    ta = NS(
        per_tf={
            "15m": NS(event_time_ms=at - 900000, atr=2, ema20=7, vwap=8),
            "1h": NS(event_time_ms=at - 3600000, roc=3, atr=99),
        }
    )
    future = NS(per_tf={"1h": NS(event_time_ms=at, roc=-10)})
    result = context(ta, {"BTC/USDT": ta, "ETH/USDT": future}, "15m", at)
    assert (result["atr"], result["btc"], result["eth"]) == (2, 3, None)
    assert "atr" not in context(ta, {}, "15m", at + 900000)
