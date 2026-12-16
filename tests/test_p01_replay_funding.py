"""P0.1 (Agent 1): funding settled after a close inside an economic replay.

Agent 2's review of #148 (docs/reviews/review-pr148-r2a.md): BTC enters at second 1 and
closes at hour 4. The settlements of hours 2 and 10 arrive at hour 10. The settled
result is 1.5414152 USDT, not the close figure 1.6299922. On main the replay only
reconciled funding when another trade filled, used the machine clock as the receipt
time, and reconcile_branch accepted a report whose settled figure had been edited.

Fixtures come from Agent 2's audit (tests/a2_money_audit.py), used as is.
"""
import copy
import math

import pytest

from learning.research import opportunity_accounting as oa
from learning.store import LearningStore
from tests import a2_money_audit as audit
from tests import test_p9_portfolio_replay as p
from tests import test_r2a_decision_time_ledger as r

H = 3_600_000
SETTLED = 1.5414152
AT_CLOSE = 1.6299922


def _btc(branch):
    row, = [x for x in branch["ledger"] if x["symbol"].split("/")[0] == "BTC"]
    return row


@pytest.mark.parametrize("tail", ["coverage", "quote"])
def test_funding_known_after_the_close_is_settled_without_another_fill(tmp_path, tail):
    report = audit.run_feed(tmp_path, tail)
    for name, branch in report["branches"].items():
        row = _btc(branch)
        assert row["net_pnl_usdt"] == pytest.approx(AT_CLOSE, abs=1e-6)
        assert row["settled_net_pnl_usdt"] == pytest.approx(SETTLED, abs=1e-6)
        assert row["adjusted_after_close"] is True
        assert branch["metrics"]["net_pnl_usdt"] == pytest.approx(SETTLED, abs=1e-6)
        assert branch["metrics"]["closed_net_pnl_known_at_close_usdt"] == pytest.approx(AT_CLOSE, abs=1e-6)
        assert sum(b[name + "_pnl_usdt"] for b in report["paired_blocks"]) == pytest.approx(SETTLED, abs=1e-6)
        assert report["branch_comparison"][name + "_closed_net_pnl_usdt"] == pytest.approx(SETTLED, abs=1e-6)
        assert branch["money_reconciliation"]["ok"]
        assert "runtime_funding_is_context_estimate" not in branch["coverage"]["blocking_reasons"]


def test_the_report_does_not_depend_on_the_machine_clock(tmp_path):
    at_10 = audit.run_feed(tmp_path / "a", "other_fill", 10)
    at_40 = audit.run_feed(tmp_path / "b", "other_fill", 40)
    for name in ("baseline", "candidate"):
        assert at_10["branches"][name]["metrics"] == at_40["branches"][name]["metrics"]
        assert at_10["branches"][name]["ledger"] == at_40["branches"][name]["ledger"]
        assert _btc(at_40["branches"][name])["settled_net_pnl_usdt"] == pytest.approx(SETTLED, abs=1e-6)
    assert at_10["paired_blocks"] == at_40["paired_blocks"]
    assert at_10["branch_comparison"] == at_40["branch_comparison"]


def test_funding_is_stored_as_received_in_the_feed(tmp_path):
    events = audit.funding_feed("coverage")
    funding = [e for e in events if e["kind"] == "funding"]
    audit.run_feed(tmp_path, "coverage", 40)  # the machine clock reads hour 40
    databases = sorted((tmp_path / "coverage-40").rglob("ledger.db"))
    assert len(databases) == 6  # base and two cost stresses, two branches each
    for path in databases:
        with LearningStore(str(path))._connect() as conn:
            stored = conn.execute("SELECT funding_time_ms, ingested_at_ms FROM funding_rates ORDER BY 1").fetchall()
        assert [tuple(x) for x in stored] == [(e["funding_time_ms"], e["received_ms"]) for e in funding]


def test_a_repeated_funding_event_settles_once(tmp_path):
    events = audit.funding_feed("coverage")
    events = events[:-1] + [copy.deepcopy(e) for e in events if e["kind"] == "funding"] + events[-1:]
    events.sort(key=lambda e: e["received_ms"])
    locked = p.contract(events)
    locked["as_of_ms"] = p.STAMP + 12 * H
    report = p.replay(tmp_path, events, locked=locked)
    for branch in report["branches"].values():
        assert _btc(branch)["settled_net_pnl_usdt"] == pytest.approx(SETTLED, abs=1e-6)
        assert branch["money_reconciliation"]["ok"]


def test_a_settlement_without_mark_keeps_the_estimate(tmp_path):
    events = audit.funding_feed("coverage")
    for event in events:
        if event["kind"] == "funding" and event["funding_time_ms"] == p.STAMP + 2 * H:
            event["mark_price"] = None
    locked = p.contract(events)
    locked["as_of_ms"] = p.STAMP + 12 * H
    report = p.replay(tmp_path, events, locked=locked)
    for branch in report["branches"].values():
        row = _btc(branch)
        assert row["settled_net_pnl_usdt"] == pytest.approx(AT_CLOSE, abs=1e-6)
        assert row["adjusted_after_close"] is False
        assert "runtime_funding_is_context_estimate" in branch["coverage"]["blocking_reasons"]


def _closed_rows(tmp_path):
    tracker, _, _ = r._closed(tmp_path)
    tracker.portfolio.sync(observe_at_ms=r.RECONCILED)
    with tracker.store._connect() as conn:
        rows = [dict(x) for x in conn.execute("SELECT * FROM paper_portfolio_positions")]
    return tracker, rows


@pytest.mark.parametrize("value", [r.ADJUSTED + 0.01, r.ADJUSTED - 0.01, r.ADJUSTED + 2e-6,
                                   math.nan, math.inf, -math.inf, "x"])
def test_an_edited_settled_figure_is_caught_even_when_the_account_matches(tmp_path, value):
    tracker, rows = _closed_rows(tmp_path)
    rows[0]["settled_net_pnl_usdt"] = value
    with tracker.store._connect() as conn:
        result = oa.reconcile_branch(conn, tracker.portfolio.account_id, rows)
    assert result["account"]["ok"] and not result["ok"]
    assert [m["reason"] for m in result["closed_positions_mismatched"]] == ["settled_differs_from_ledger"]


def test_the_settled_figure_within_tolerance_and_old_reports_pass(tmp_path):
    tracker, rows = _closed_rows(tmp_path)
    with tracker.store._connect() as conn:
        account = tracker.portfolio.account_id
        assert oa.reconcile_branch(conn, account, rows)["ok"]  # no settled column: older report
        rows[0]["settled_net_pnl_usdt"] = r.ADJUSTED + 5e-7
        assert oa.reconcile_branch(conn, account, rows)["ok"]
        rows[0]["settled_net_pnl_usdt"] = None
        assert oa.reconcile_branch(conn, account, rows)["ok"]
