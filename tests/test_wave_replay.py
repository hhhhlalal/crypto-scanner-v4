import json
from types import SimpleNamespace as NS

import pytest

from learning.store import LearningStore
from learning.wave.entry import Limits
from learning.wave.replay import Case, replay
from tests.test_wave_parity import IV, T, fixture


def sample(store, side="LONG", symbol="TEST/USDT", start=T, wins=True):
    lab, _ = fixture(store, side, symbol=symbol, start=start, wins=wins)
    with store._connect() as c:
        row = dict(c.execute("SELECT * FROM paper_trades WHERE symbol=?", (symbol,)).fetchone())
        bars = [
            dict(x) for x in c.execute("SELECT * FROM bars WHERE symbol=? ORDER BY event_time_ms", (symbol,))
        ]
    row["take_profit_2"] = 103 if side == "LONG" else 97
    row["wave_context_json"] = json.dumps({"atr": 0.3, "timeframe": "15m", "cutoff": start})
    return NS(store=store, cost_model=lab.cost), Case(row, bars, IV)


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_same_entries_trailing_gap_and_net_be(tmp_path, side, d):
    tracker, case = sample(LearningStore(str(tmp_path / "paper.db")), side)
    e0, e1 = (replay(tracker, case, v) for v in ("E0", "E1"))
    assert e0["gross_r"] == pytest.approx(1.1)
    assert e1["gross_r"] == pytest.approx(1.4)
    assert e1["partial_time_ms"] is None
    for i, (o, hi, lo, close) in enumerate([(0, 1.6, -0.1, 1.55), (1.3, 1.4, -0.5, 0.2)], 1):
        low, high = sorted((100 + hi * d, 100 + lo * d))
        case.bars[i].update(open=100 + o * d, high=high, low=low, close=100 + close * d)
    struct = replay(tracker, case, "E1_struct")
    assert struct["net_r"] == pytest.approx(0.0)
    trail = replay(tracker, case, "E2")
    assert trail["fill_time_ms"] == struct["fill_time_ms"] == e0["fill_time_ms"]
    assert trail["outcome_time_ms"] == T + 2 * IV
    assert trail["gross_r"] == pytest.approx(0.25 + 0.75 * 1.0)
    case.bars[2]["open"] = 100 - 0.1 * d
    assert replay(tracker, case, "E2")["gross_r"] == pytest.approx(0.25 - 0.075)


def test_time_stop_expiry_invalidations_and_recheck(tmp_path):
    tracker, case = sample(LearningStore(str(tmp_path / "paper.db")))
    for bar in case.bars[1:]:
        bar.update(open=100.0, high=100.1, low=99.8, close=99.9)
    assert replay(tracker, case, "E3")["known_at_ms"] == T + 5 * IV
    case.bars[4].update(open=99.9, close=100.1)
    case.bars[0].update(open=99.9, low=98.7, close=98.9)
    assert replay(tracker, case, "expiry4")["fill_time_ms"] is None
    assert replay(tracker, case, "expiry8")["fill_time_ms"] == T + 5 * IV
    assert replay(tracker, case, "invalidate")["reason"] == "structure_broken"
    assert replay(tracker, case, "rr", Limits(net_rr=0.9))["reason"] == "fill_rr"
    assert replay(tracker, case, "cost")["reason"] == "plan_cost"
    case.row["wave_context_json"] = None
    assert replay(tracker, case, "E2")["plan_status"] == "UNKNOWN"
    assert replay(tracker, case, "atr")["plan_status"] == "UNKNOWN"
