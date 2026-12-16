"""Independent controls for the P0 audit. Run the candidate audit separately too."""
import json

import pytest

from learning.portfolio import account_ledger
from learning.research import opportunity_accounting as oa
from tests import a2_money_audit as audit
from tests import test_r2a_decision_time_ledger as r
from tests import test_r2b_partial_fee as f


def test_no_rate_cannot_be_certified(tmp_path):
    report = audit.run_feed(tmp_path, "no_rates")
    for branch in report["branches"].values():
        assert branch["money_reconciliation"]["ok"]
        assert "runtime_funding_is_context_estimate" in branch["coverage"]["blocking_reasons"]
        assert branch["metrics"]["net_pnl_usdt"] == pytest.approx(1.6299922, abs=1e-6, rel=0)
    assert report["branch_comparison"]["difference_usdt"] == 0


def test_trade_reconciliation_checks_position_even_when_account_matches(tmp_path):
    tracker, _, _ = r._closed(tmp_path)
    with tracker.store._connect() as conn:
        acc = tracker.portfolio.account_id
        row = dict(conn.execute("SELECT * FROM paper_portfolio_positions").fetchone())
        assert oa.reconcile_branch(conn, acc, [row])["ok"]
        row["net_pnl_usdt"] += .01
        result = oa.reconcile_branch(conn, acc, [row])
    assert result["account"]["ok"] and not result["ok"]
    assert result["closed_positions_mismatched"][0]["difference_usdt"] == pytest.approx(-.01)


def test_funding_sign_cutoff_and_replay_idempotence(tmp_path):
    tracker, _, tid = r._closed(tmp_path)
    for count in (1, 0):
        result = tracker.portfolio.sync(observe_at_ms=r.RECONCILED)
        assert result["funding_settlements"]["reconciled_positions"] == count
    rows = [row for row in r._rows(tracker) if row["paper_trade_id"] == tid]
    payments = [row for row in rows if row["leg"].startswith("settlement:")]
    assert len(payments) == 3
    assert {row["known_at_ms"] for row in payments} == {r.RECONCILED}
    expected = .1536 - .01603072 - .02 - .0200768 - 3 * .4 * 101 * .001
    assert sum(row["amount_usdt"] for row in rows) == pytest.approx(expected, abs=1e-6, rel=0)
    with tracker.store._connect() as conn:
        for t, amount in ((r.DECISION, .087492618888889), (r.RECONCILED, expected)):
            outcomes = account_ledger.trade_outcomes(conn, tracker.portfolio.account_id,
                                                      as_of_ms=t, known_by_ms=t)
            assert [row["net_usdt"] for row in outcomes] == pytest.approx([amount], abs=1e-6, rel=0)


@pytest.mark.parametrize("release", [True, False])
def test_margin_integral_from_individual_cash_reservations(tmp_path, release):
    tracker, symbol, plan = f._book(tmp_path, config={"release_margin_on_partial": release})
    f._partial(tracker, symbol, plan)
    tracker.portfolio.sync(observe_at_ms=f.NOW + 5 * f.H)
    f._close(tracker, symbol, plan)
    tracker.portfolio.sync(observe_at_ms=f.NOW + 20 * f.H)
    rows = [r for r in f._ledger(tracker) if r["kind"] in ("RESERVE", "RELEASE")]
    assert len({row["entry_id"] for row in rows}) == len(rows) == (3 if release else 2)
    reserve, *releases = rows
    assert reserve["kind"] == "RESERVE" and reserve["occurred_at_ms"] == f.NOW + 1000
    assert all(row["kind"] == "RELEASE" for row in releases)
    amounts = [json.loads(row["metadata_json"])["released_margin_usdt"] for row in releases]
    assert amounts == pytest.approx([1.1, 1.1] if release else [2.2])
    # Count each released tranche from the entry until it returns, clipped at cutoff.
    for h, expected in [(0, 0.), (5, 9.899388889 if release else 10.999388889),
                        (25, 26.399388889 if release else 43.999388889)]:
        cutoff = f.NOW + h * f.H
        hours = sum(q * max(0, min(cutoff, row["occurred_at_ms"]) - reserve["occurred_at_ms"]) / f.H
                    for q, row in zip(amounts, releases))
        assert hours == pytest.approx(expected, abs=1e-6, rel=0)
