import pytest

from learning.wave.optimizer.regime import (
    Evidence,
    History,
    Minimum,
    candidates,
    eligible,
    regime,
)
from learning.wave.metrics import DAY
from tests.test_optimizer_entry import T, tape


def test_routing_only_uses_frozen_data():
    for side, trend in (("LONG", "TREND_UP"), ("SHORT", "TREND_DOWN")):
        row = tape(side).row
        assert regime(row) == "unknown" and not candidates(row, True)
        row.update(trend_regime=trend, volatility_regime="NORMAL_VOL")
        assert (
            regime(row) == "aligned"
            and len(candidates(row, False)) == 3
            and len(candidates(row, True)) == 36
        )
        row["trend_regime"] = "RANGE"
        assert regime(row) == "range"
        row["side"] = "SHORT" if side == "LONG" else "LONG"
        assert regime(row) == "counter" and all(p.stop == "sweep" for p in candidates(row, False))
        row["volatility_regime"] = "HIGH_VOL"
        assert regime(row) == "volatile" and all(eligible(p, "volatile") for p in candidates(row, False))


def test_stats_censoring_and_rejections():
    e = Evidence()
    for status, r in [("TP1", 2.0), ("SL", -1.0), ("SKIP", 0.0), ("UNKNOWN", 0.0)]:
        e.add(
            {
                "plan_status": status,
                "net_r": r,
                "decision_ms": T,
                "fill_time_ms": T if r else None,
                "barriers": {"2.0": "tp" if r > 0 else "censored"} if r else {},
            }
        )
    z = e.report()
    assert z["setups"] == 3 and z["p_fill"] == pytest.approx(2 / 3)
    assert z["barriers"]["2.0"]["p_tp_before_sl"] == 0.5
    assert z["expected_r_per_setup"] == pytest.approx(1 / 3) and z["penalized_r"] is None


def test_expanding_no_same_day_peek_or_small_sample_winner():
    hist = History(Minimum(4, 3, 3, 4, 3, 3))
    row = dict(
        tape().row,
        trend_regime="TREND_UP",
        volatility_regime="NORMAL_VOL",
        signal_decided_at_ms=T + 31 * DAY,
    )
    plans = candidates(row, False)
    assert hist.choose(row, plans)[0] is None
    for i in range(20):
        fill = {
            "decision_ms": T + i * DAY,
            "fill_time_ms": T + i * DAY + 1,
            "plan_status": "TP1",
            "net_r": 1.0,
            "actual_entry_price": 100.0,
            "mae_r": 0.6,
            "stop": 99.0,
        }
        outcomes = {plans[0].key: fill, plans[1].key: dict(fill, net_r=30 if i == 0 else -0.1)}
        if i == 0:
            outcomes[plans[2].key] = dict(fill, net_r=500)
        hist.learn(row, dict(fill, net_r=0.5), outcomes, T + i * DAY + 2)
    assert hist.choose(row, plans)[0] == plans[0]
    assert 0.59 <= hist.buffer(row) <= 0.65
    row["signal_decided_at_ms"] = hist.latest
    with pytest.raises(ValueError):
        hist.choose(row, plans)

@pytest.mark.parametrize("candidate", [0.15, 0.30, 0.31])
def test_positive_absolute_result_alone_cannot_beat_e0(candidate):
    hist = History()
    row = dict(tape().row, trend_regime="TREND_UP", volatility_regime="NORMAL_VOL",
               signal_decided_at_ms=T + 301 * DAY)
    plan = candidates(row, False)[0]
    for i in range(300):
        base = dict(decision_ms=T + i * DAY, fill_time_ms=T + i * DAY + 1, plan_status="TP1", net_r=0.30)
        hist.learn(row, base, {plan.key: dict(base, net_r=candidate)}, T + i * DAY + 2)
    chosen, forecast = hist.choose(row, [plan])
    if candidate > 0.30:
        assert chosen == plan and forecast["penalized_delta_r"] == pytest.approx(0.01)
    else:
        assert chosen is None and forecast["reason"] == "no_supported_edge"
