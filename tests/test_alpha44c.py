import json
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from learning.paper_lab.books import STRESS, ledger, stressed, tracker_for
from learning.paper_lab.competition import Allocation, AllocationLog, downstream
from learning.paper_lab.opportunities import ABSENT, DAY, Event, event
from learning.paper_lab.probe import probe
from learning.store import LearningStore
from learning.wave import book
from learning.wave.replay import replay
from learning.wave.snapshot import snapshot
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import RULES
from tests.test_paper_lab import END, NOW, POLICY, STRATEGY, database, journal
from tests.test_wave_replay import IV, T, sample


def test_same_price_and_clock_required_and_unknown_is_separate():
    entry = Event(True, (100, 500), 0.2)
    denied = Event(True, entry.fill)
    blocked = Allocation(("earlier",), "BLOCKED_CORRELATION")
    free = Allocation((), "OPEN")
    assert downstream(entry, ABSENT, free, None) == {}
    assert downstream(entry, replace(denied, fill=(101, 500)), free, blocked) == {}
    assert downstream(entry, denied, free, blocked)["competing_capital"] == 1
    assert downstream(entry, denied, blocked, blocked)["allocation_unattributed"] == 1
    assert (
        downstream(entry, denied, free, replace(blocked, reason="symbol_already_open"))[
            "occupied_symbol"
        ]
        == 1
    )
    assert (
        downstream(
            entry, denied, free, replace(blocked, reason="RESEARCH_ONLY_MISSING_INPUTS")
        )["allocation_unattributed"]
        == 1
    )


def test_disposable_sizing_distinguishes_second_order_competition(
    tmp_path, monkeypatch
):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker = tracker_for(store)
        cases = []
        for i, side in enumerate(("LONG", "SHORT")):
            _, c = sample(store, side, symbol=f"C{i}/USDT", wins=False)
            c.row.update(
                decision_bid_depth=1e6,
                decision_ask_depth=1e6,
                max_leverage_at_signal=20,
                exchange_rules_json=json.dumps(for_contract(RULES, c.row["symbol"])),
            )
            cases.append(c)
        monkeypatch.setattr(
            book,
            "PAPER_PORTFOLIO",
            replace(
                book.PAPER_PORTFOLIO,
                max_total_open_risk_pct=0.4,
                max_same_side_open_risk_pct=0.4,
            ),
        )
        second = cases[1]
        key = (second.row["signal_decided_at_ms"], second.key)

        def run(items):
            paths = {c.key: replay(tracker, c, "E0") for c in items}
            audit = AllocationLog()
            result = ledger(
                tracker, items, paths, "A", [T // DAY], 0, allocations=audit
            )
            return event(
                paths[second.key], result["settled_by_id"].get(second.key)
            ), audit.rows[key]

        denied, occupied = run(cases)
        allowed, free = run([second])
        assert downstream(denied, allowed, occupied, free) == {
            "same_fill": 1,
            "competing_capital": 1,
        }
        assert run(cases[::-1]) == (denied, occupied)


def test_capture_does_not_look_at_pending_exit():
    log = AllocationLog()
    case = NS(row={"signal_decided_at_ms": 100}, key="b")
    pending = {"a": ({"fill_time_ms": 50}, {"future": "secret"}, IV)}
    log.capture(case, pending, {"a": 0.1}, reason="blocked_equity")
    assert "secret" not in repr(log.rows)
    with pytest.raises(ValueError):
        log.capture(case, pending, {"a": 0.1})


def test_same_window_stress_and_blinding(tmp_path):
    db = database(tmp_path)
    before = db.read_bytes()
    obs = journal(tmp_path, db)
    obs.unusable.clear()
    source = {
        "strategy": STRATEGY,
        "policy": POLICY,
        "commit": "a" * 40,
        "settings": "s",
    }
    with snapshot(db) as store:
        report = probe(store, obs, source, NOW, END, "binance")
        with pytest.raises(ValueError):
            probe(store, obs, source, NOW + 1, END, "binance")
        for scenario in report["scenarios"].values():
            assert (
                len(scenario["pairs"]) == 6 and "different_source" in scenario["issues"]
            )
            assert all(
                p["totals"]["opportunities"] == 1 for p in scenario["pairs"].values()
            )
        assert not any(
            key in json.dumps(report, allow_nan=False)
            for key in (
                "pnl",
                "price",
                "gross",
                "net_usdt",
                "by_id",
                "risk_equity",
                "win_rate",
            )
        )
        base, hard = tracker_for(store).cost_model, tracker_for(store, True).cost_model
        assert hard.fee_bps_per_side == base.fee_bps_per_side + 1
        assert hard.slippage_bps_per_side == base.slippage_bps_per_side + 2
    assert before == db.read_bytes()
    from learning.wave.replay import Case

    c = Case(
        {"fill_eligible_at_ms": T, "decision_ask_depth": 40, "decision_bid_depth": 10},
        [],
        IV,
    )
    result = stressed(c)
    assert result.row == {
        "fill_eligible_at_ms": T + IV,
        "decision_ask_depth": 20,
        "decision_bid_depth": 5,
    }
    assert STRESS["delay_bars"] == 1 and c.row["fill_eligible_at_ms"] == T
