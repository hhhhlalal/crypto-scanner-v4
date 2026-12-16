from types import SimpleNamespace as NS

import pytest

from learning.backtest import CostModel
from learning.wave.optimizer.targets import Plan, barriers, evaluate
from learning.store import LearningStore
from learning.wave.entry import Limits
from tests.test_optimizer_entry import BAR, T, tape


@pytest.fixture
def tracker(tmp_path):
    return NS(store=LearningStore(str(tmp_path / "label.db")), cost_model=CostModel(1, 1, 0))


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
@pytest.mark.parametrize("kind,distance", [("near", 2.49), ("fixed", 2), ("structure", 2), ("runner", 3)])
def test_tp_stop_mirror_and_costs(tracker, side, d, kind, distance):
    c = tape(side)
    plan = Plan(0, "original", kind)
    good, bad = ("high", "low") if d == 1 else ("low", "high")
    c.bars[2][good] = 100 + 3.5 * d
    p = evaluate(tracker, c, plan)
    assert p["target"] == pytest.approx(100 + distance * d)
    assert p["fill_time_ms"] == T + 2 * BAR and p["plan_status"] == "TP1"
    assert p["gross_r"] > p["net_r"] > 0 and p["partial_time_ms"] is None
    assert set(p["barriers"].values()) == {"tp"}
    c.bars[2][bad] = 100 - 2 * d
    q = evaluate(tracker, c, plan)
    assert q["plan_status"] == "SL_CONSERVATIVE" and q["net_r"] < -1.0
    assert set(q["barriers"].values()) == {"sl"}
    assert p["price_limit"] == q["price_limit"] and p["actual_entry_price"] == q["actual_entry_price"]


def test_recheck_and_missing(tracker):
    c = tape()
    plan = Plan(0, "original", "fixed")
    c.bars[2]["open"] = 100.25
    p = evaluate(tracker, c, plan)
    assert p["reason"] == "fill_rr_or_cost" and p["price_limit"] < 100.25
    c.bars[2]["open"] = 100.4
    assert evaluate(tracker, c, plan)["reason"] == "outside_entry"
    assert evaluate(tracker, c, plan, limits=Limits(max_cost_r=0.01))["reason"] == "plan_rr_or_cost"
    c.bars[2]["open"] = 100.0
    assert set(barriers(c, 2, 100, 99).values()) == {"censored"}
    c.bars[2].update(open=101.5, high=102.0, low=98)
    assert barriers(c, 2, 100, 99)["1.5"] == "tp" and barriers(c, 2, 100, 99)["2.0"] == "sl"
    c.row["wave_context_json"] = None
    assert evaluate(tracker, c, plan)["plan_status"] == "UNKNOWN"


def test_cancel_no_reentry_and_actual_funding(tracker):
    c = tape()
    plan = Plan(0, "original", "fixed")
    c.bars[1].update(low=98, close=98)
    assert evaluate(tracker, c, plan)["reason"] == "broken_before_fill"
    c = tape()
    c.row.update(next_funding_time_ms=T + 2 * BAR + 1, funding_rate=0.01, funding_rate_mean=0.01)
    assert evaluate(tracker, c, plan)["reason"] == "plan_rr_or_cost"


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_open_exit_precedes_both_wicks_and_later_funding(tracker, side, d):
    c = tape(side)
    c.row["_research_horizon_ms"] = T + 12 * BAR
    plan = Plan(0, "original", "fixed")
    with tracker.store._connect() as conn:
        conn.execute(
            "INSERT INTO funding_rates VALUES (?,?,?,?,?,?)",
            ("binance", c.row["symbol"], T + 3 * BAR + 100, 0.05, None, T + 3 * BAR + 100),
        )
    c.bars[3].update(open=100 + 2.5 * d, high=103.0, low=97.0)
    p = evaluate(tracker, c, plan)
    assert p["plan_status"] == "TP1" and p["known_at_ms"] == T + 3 * BAR
    assert p["realized_funding_rate_sum_long"] == 0.0
    c.bars[3].update(open=100 - 2 * d)
    q = evaluate(tracker, c, plan)
    assert q["gross_r"] < -1.0 and q["known_at_ms"] == T + 3 * BAR
    assert q["realized_funding_rate_sum_long"] == 0.0


def test_invalid_snapshot_and_tight_stop_fail_closed(tracker):
    import json

    c = tape()
    plan = Plan(0, "original", "fixed")
    assert evaluate(tracker, c, plan, limits=Limits(min_stop_atr=3.0))["reason"] == "plan_stop_too_tight"
    context = json.loads(c.row["wave_context_json"])
    context["optimizer"]["pivots"] = ["bad"]
    c.row["wave_context_json"] = json.dumps(context)
    assert evaluate(tracker, c, plan)["plan_status"] == "UNKNOWN"
