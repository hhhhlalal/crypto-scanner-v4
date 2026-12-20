"""Small synthetic copies of the offline E1/D1/H1/C1 export contracts."""

from types import SimpleNamespace

import pandas as pd
import pytest

from learning.evaluation.paper_export_audit import (
    paired_contrast,
    registration_counts,
    settlement_report,
    simulate_confirmed_close,
)
from learning.execution.replay import POLICY_DEFAULTS
from learning.tracking.trade_lifecycle import simulate_retest_plan


def replay_rows():
    rows = []
    for i in range(5):
        for branch in ("N_nogate",) if i == 4 else ("N_nogate", "A", "B"):
            filled = i == 0 and branch == "B"
            rows.append(
                {
                    "xid": str(i),
                    "branch": branch,
                    "gate_ok": i != 4,
                    "signal_ms": 900000 * i,
                    "filled": filled,
                    "net_r": 1.5 if filled else None,
                    "status": "TP1" if filled else "NO_FILL_EXPIRED",
                }
            )
    return pd.DataFrame(rows)


def test_denominator_includes_unfilled_and_shared_gate_rejections():
    rows = replay_rows()
    result = paired_contrast(rows, "B", "A")
    assert result["n"] == 5 and result["n_gate"] == 4
    assert result["r_per_opportunity"] == pytest.approx(0.3)
    assert result["r_per_passing"] == pytest.approx(0.375)
    assert result["ci90_day"] is None
    with pytest.raises(ValueError, match="duplicate"):
        paired_contrast(pd.concat([rows, rows.iloc[:1]]), "B", "A")


@pytest.mark.parametrize("status", ["OPEN", "WAIT_ENTRY", "DATA_GAP", "UNKNOWN"])
def test_missing_pending_and_invalid_returns_are_never_zero(status):
    rows = replay_rows()
    rows.loc[(rows.branch == "B") & (rows.xid == "1"), "status"] = status
    rows = rows[~((rows.xid == "2") & (rows.branch == "A"))]
    rows.loc[(rows.branch == "B") & (rows.xid == "0"), "net_r"] = None
    result = paired_contrast(rows, "B", "A")
    assert result["n"] == 2 and set(result["unresolved_ids"]) == {"0", "1", "2"}
    assert result["r_per_opportunity"] is None


def test_open_cost_does_not_count_as_closed_and_missing_funding_is_unknown():
    tracker = pd.DataFrame(
        {
            "xid": list("abcd"),
            "status": ["OPEN", "TP1", "TIME_STOP", "TP1"],
            "exit_time_ms": [None, 10, 20, None],
        }
    )
    ledger = pd.DataFrame(
        {
            "xid": list("abcd"),
            "period": ["A36"] * 4,
            "signal_ms": [1] * 4,
            "exit_ms": [None, 10, 20, None],
            "net_r": [-0.3, 1.25, -0.25, 1],
            "has_exante": [True] * 4,
            "funded": [True, True, False, False],
            "net_pnl_usdt": [None, 0.5, None, None],
            "cost_centre": [0.1, 0.2, 0.3, 0.2],
            "cost_near_sl_edge": [0.1] * 4,
            "cost_far_edge": [0.3] * 4,
        }
    )
    result = settlement_report(tracker, ledger)
    assert result["periods"]["A36"] == {
        "filled": 4,
        "closed": 2,
        "open": 1,
        "unresolved": 1,
        "net_r": 1,
        "funded_closed": 1,
        "net_pnl_usdt": 0.5,
    }
    assert result["k2"]["closed_exante"] == 2
    assert result["k2"]["at_0_20"]["cost_centre"]["kept"] == 1
    ledger.loc[1, "net_pnl_usdt"] = None
    assert settlement_report(tracker, ledger)["periods"]["A36"]["net_pnl_usdt"] is None
    with pytest.raises(ValueError):
        settlement_report(tracker, ledger.iloc[:-1])


def test_later_registration_is_not_counted_as_first_selection():
    rows = pd.DataFrame(
        {
            "xid": ["x", "y", "z"],
            "in_trade_decision": [1, 1, 0],
            "in_opp_registered": [1, 0, 0],
        }
    )
    assert registration_counts(rows) == {"registered": 2, "first": 1, "later": 1}


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_confirmed_close_matches_engine_in_both_directions(side, d):
    interval = 900_000
    bars = [
        {
            "event_time_ms": interval,
            "open": 100 - 0.1 * d,
            "high": 100.2,
            "low": 99.8,
            "close": 100,
        },
        {
            "event_time_ms": 2 * interval,
            "open": 100,
            "high": 102.2,
            "low": 97.8,
            "close": 100,
        },
    ]
    policy = SimpleNamespace(**POLICY_DEFAULTS)
    plan = {
        "side": side,
        "entry_low": 99.8,
        "entry_high": 100.2,
        "planned_entry": 100,
        "stop_loss": 100 - d,
        "take_profit_1": 100 + 2 * d,
    }
    expected = simulate_retest_plan(plan, bars, interval_ms=interval, policy=policy)
    actual = simulate_confirmed_close(
        bars,
        side=side,
        stop=100 - d,
        target=100 + 2 * d,
        policy=policy,
        fill_index=0,
        interval_ms=interval,
        first_touch_time_ms=interval,
    )
    assert actual["fill_time_ms"] == actual["confirmation_time_ms"] == 2 * interval
    assert actual == expected
