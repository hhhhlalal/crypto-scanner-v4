"""Independent simulation controls for disagreements before/after reconciliation."""
from itertools import permutations

import pytest

from learning.portfolio import account_ledger as ledger
from learning.portfolio import funding_settlement
from tests import a2_money_audit as audit
from tests import test_p9_portfolio_replay as p
from tests import test_r2a_decision_time_ledger as r


def _feed(order, mark=150., lag=0):
    feed = audit.funding_feed("coverage")
    a = dict(feed[3], source="venue-A")
    b = dict(a, source="venue-B", mark_price=mark, received_ms=a["received_ms"] + lag)
    items = {"a": a, "b": b, "c": feed[4]}
    return feed[:3] + [items[key] for key in order] + [dict(feed[-1], received_ms=b["received_ms"])]


def _assert_pending(report):
    for scenario in [report, *report["stress"]]:
        for branch in scenario["branches"].values():
            row, = branch["ledger"]
            assert branch["metrics"]["net_pnl_usdt"] == pytest.approx(row["net_pnl_usdt"], abs=1e-9)
            assert branch["money_reconciliation"]["ok"]
            assert "funding_source_conflict" in branch["coverage"]["blocking_reasons"]
            assert "runtime_funding_is_context_estimate" in branch["coverage"]["blocking_reasons"]
            assert branch["funding_diagnostics"]["conflicted_trade_ids"] == [row["paper_trade_id"]]
            assert not branch["coverage"]["eligible_for_economic_evidence"]


def test_simultaneous_publications_are_order_independent(tmp_path):
    control = None
    for order in permutations("abc"):
        report = p.replay(tmp_path, _feed(order), name="".join(order))
        _assert_pending(report)
        assert "funding_source_conflict" in report["coverage"]["blocking_reasons"]
        actual = [report["paired_blocks"], report["branch_comparison"]]
        for branch in report["branches"].values():
            assert not branch["ledger"][0]["adjusted_after_close"]
            actual.extend([branch["metrics"], branch["equity_curve"]])
        if control is None:
            control = actual
        assert control == actual


def test_later_disagreement_blocks_the_report_and_reverts_cash(tmp_path):
    report = p.replay(tmp_path, _feed("acb", lag=1))
    _assert_pending(report)
    for branch in report["branches"].values():
        assert branch["equity_curve"][-1]["realized_balance_usdt"] == pytest.approx(101.6299922, abs=1e-6)


@pytest.mark.parametrize("mark", [101., 101.01])
def test_agreement_does_not_reverse_valid_cash(tmp_path, mark):
    report = p.replay(tmp_path, _feed("acb", mark=mark, lag=1))
    for branch in report["branches"].values():
        assert branch["metrics"]["net_pnl_usdt"] == pytest.approx(1.5414152)
        assert branch["coverage"]["blocking_reasons"] == ["synthetic_source"]


@pytest.mark.parametrize("conflict", ["mark_price", "funding_rate", "funding_interval_hours"])
def test_late_dispute_restores_nonzero_estimate_once_across_restart(tmp_path, conflict):
    tr, symbol, tid = r._closed(tmp_path, mark=...)
    at = r.RECONCILED
    batch = [dict(funding_time_ms=r.NOW + h*r.H, funding_rate=.001, mark_price=101.,
                  funding_interval_hours=8.) for h in (2, 10, 18, 26)]
    tr.store.append_funding_rates("binance", symbol, batch, source="A", replay_received_ms=at)
    assert tr.portfolio.sync(observe_at_ms=at)["funding_settlements"]["reconciled_positions"] == 1
    bad = dict(batch[1])
    bad[conflict] *= 2
    for name in ("OTHER/USDT", symbol):
        tr.store.append_funding_rates("binance", name, [bad], source="B", replay_received_ms=at+1)
    # Replaying an earlier step of a preloaded store cannot see the disagreement.
    assert tr.portfolio.sync(observe_at_ms=at)["ledger"]["ok"]
    for step in (1, 2):
        tr = r._tracker(tmp_path, 0.0)
        result = tr.portfolio.sync(observe_at_ms=at+step)
        assert result["ledger"]["ok"]
        assert result["funding_settlements"]["restored_estimates"] == int(step == 1)
        with tr.store._connect() as conn:
            account = tr.portfolio.account_id
            for cutoff, expected in ((at, r.ADJUSTED), (at+step, r.KNOWN_AT_CLOSE)):
                outcome, = ledger.trade_outcomes(conn, account, as_of_ms=cutoff, known_by_ms=cutoff)
                assert outcome["net_usdt"] == pytest.approx(expected, abs=1e-6)
                summary = funding_settlement.summary(conn, account, known_by_ms=cutoff)
                assert summary["estimated_positions"] == int(cutoff > at)
                assert summary["settled_trade_ids"] == ([tid] if cutoff == at else [])
            assert conn.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0] == pytest.approx(
                100 + r.KNOWN_AT_CLOSE, rel=0, abs=1e-6)
            assert conn.execute("SELECT COUNT(*) FROM paper_portfolio_events WHERE event_type='FUNDING_DISPUTED'").fetchone()[0] == 1
            evidence = ledger.trade_evidence(conn, account, as_of_ms=at+step, known_by_ms=at+step)
            estimate, = [row for row in evidence if row["kind"] == "FUNDING" and row["leg"] == "estimate"]
            assert estimate["status"] == "estimated"
            assert estimate["pending_reason"] == "funding_source_conflict"


@pytest.mark.parametrize("same_batch", [True, False])
def test_in_batch_conflict_and_visibility_before_first_sync(tmp_path, same_batch):
    tr, symbol, tid = r._closed(tmp_path, mark=...)
    at = r.RECONCILED
    batch = [dict(funding_time_ms=r.NOW + h*r.H, funding_rate=.001, mark_price=101.,
                  funding_interval_hours=8.) for h in (2, 10, 18, 26)]
    bad = dict(batch[1], mark_price=150.)
    if same_batch:
        batch.append(bad)
    tr.store.append_funding_rates("binance", symbol, batch, source="A", replay_received_ms=at)
    if not same_batch:
        tr.store.append_funding_rates("binance", symbol, [bad], source="B", replay_received_ms=at+1)
    first = tr.portfolio.sync(observe_at_ms=at)["funding_settlements"]
    assert first["reconciled_positions"] == int(not same_batch)
    later = tr.portfolio.sync(observe_at_ms=at+1)["funding_settlements"]
    assert later["restored_estimates"] == int(not same_batch)
    with tr.store._connect() as conn:
        summary = funding_settlement.summary(conn, tr.portfolio.account_id)
        assert summary["conflicted_trade_ids"] == [tid]
        assert summary["settled_positions"] == 0
