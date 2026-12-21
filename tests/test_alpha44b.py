import json
from types import SimpleNamespace as NS

import pytest

from learning.paper_lab.books import run_books
from learning.paper_lab.opportunities import (
    ABSENT,
    DAY,
    Event,
    Opportunities,
    delta,
    event,
)
from learning.wave.snapshot import snapshot
from tests.test_paper_lab import END, NOW, POLICY, STRATEGY, database, journal


def test_repeated_intent_keeps_timestamps_and_empty_utc_days():
    ob = Opportunities()
    start = DAY
    key = "never-print-id"
    attempts = {(start, key), (start + 1, key)}
    observed = NS(
        registered={key: (start + 2, "UNKNOWN")},
        attempts=attempts,
        blocked=[(start, key, {}), (start + 1, key, {})],
        unusable=set(),
    )
    decisions = {(t, k, "blocked_active") for t, k in attempts} | {
        (start + 2, key, "registered")
    }
    case = NS(key=key, row={"signal_decided_at_ms": start + 2})
    ob.begin(decisions, observed, [case], {}, [1, 2])
    ob.books = {"A": {(start + 2, key): Event(True)}, "K9": {(start, key): Event(True)}}
    result = ob.compare("K9", "A")
    totals = result["totals"]
    assert totals["opportunities"] == totals["comparable"] == 3
    assert totals["changed_action"] == 2 and totals["unknown_class"] == 1
    assert result["daily"][1]["opportunities"] == 0 and key not in json.dumps(result)


def test_unknown_not_imputed_and_unmatched_registration_stays():
    ob = Opportunities()
    ob.begin(
        {(1, "missing", "registered")},
        NS(registered={}, attempts=set(), blocked=[], unusable=set()),
        [],
        {},
        [0],
    )
    ob.books = {"A": {}, "K2": {}}
    totals = ob.compare("K2", "A")["totals"]
    assert (
        totals["opportunities"] == totals["unverified"] == 1
        and totals["comparable"] == 0
    )
    assert delta(Event(unknown=True), ABSENT) == {"unverified": 1}


@pytest.mark.parametrize(
    "reason,metric",
    [
        ("off_tick", "off_tick"),
        ("cost_above_0.20R", "cost_limit"),
        ("tradfi", "tradfi"),
    ],
)
def test_filter_changes_do_not_claim_exits(reason, metric):
    base = Event(True, (10, 100), 0.5, (12,), (20, 97, "SL"))
    result = delta(base, event({"plan_status": "SKIP", "reason": reason}, None))
    assert result[metric] == result["lost_funding"] == result["changed_action"] == 1
    assert not result["changed_exit"]


def test_partial_management_exit_and_capital_are_independent():
    base = Event(True, (10, 100), 0.5, (12,), (20, 97, "SL"))
    changed = Event(True, (10, 100), 0.5, (14,), (22, 102, "TP1"))
    result = delta(base, changed)
    assert (
        result["changed_management"]
        == result["changed_exit"]
        == result["changed_action"]
        == 1
    )
    assert result["changed_fill"] == result["resized"] == 0


def test_all_pairs_are_blinded_on_disposable_database(tmp_path):
    path = database(tmp_path)
    obs = journal(tmp_path, path)
    obs.unusable.clear()
    ob = Opportunities()
    with snapshot(path) as store:
        run_books(store, obs, STRATEGY, POLICY, NOW, END, opportunities=ob)
    pairs = ob.report()
    assert len(pairs) == 6
    assert pairs["K9_vs_K9_0"]["totals"]["changed_action"] == 0
    assert pairs["K2_vs_A"]["totals"]["opportunities"] == 1
    assert not any(
        x in json.dumps(pairs)
        for x in ("pnl", "price", "gross", "net_usdt", "TP1", "SL")
    )
