"""R2a reads in the economic branches (Agent 1).

Ca 2 of the 13/12 handoff: a position closed at hour 20 with +0.087493 USDT known at the
close; funding settlements published at hour 27 turn it into -0.023708. The branch check
in ``opportunity_accounting.reconcile_branch`` compared the close-time ``net_pnl_usdt``
with every row ever booked for the trade, so a correct ledger read as a money mismatch
(-0.111200139 USDT) and blocked the economic report. The check must stay independent per
trade: what was known at the close against the position, and the settled total against
``account_ledger.trade_outcomes``.
"""
from pathlib import Path

import pytest

from learning.portfolio import account_ledger
from learning.research import economic_portfolio, opportunity_accounting as oa
from tests import test_r2a_decision_time_ledger as r

LATE = r.ADJUSTED - r.KNOWN_AT_CLOSE  # -0.111201 from funding published after the close


def _ca2(tmp_path: Path, *, reconcile: bool = True):
    tracker, _, _ = r._closed(tmp_path)
    if reconcile:
        assert r._reconcile(tracker)["reconciled_positions"] == 1
    with tracker.store._connect() as conn:
        positions = [dict(row) for row in conn.execute("SELECT * FROM paper_portfolio_positions")]
    return tracker, positions


def test_late_funding_is_an_adjustment_not_a_branch_money_mismatch(tmp_path):
    tracker, positions = _ca2(tmp_path)
    with tracker.store._connect() as conn:
        money = oa.reconcile_branch(conn, tracker.portfolio.account_id, positions)
    assert money["ok"], money
    assert money["closed_positions_mismatched"] == []
    assert money["closed_net_pnl_usdt"] == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)
    assert money["settled_net_pnl_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    [adjusted] = money["adjusted_after_close"]
    assert adjusted["known_at_close_usdt"] == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)
    assert adjusted["settled_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert adjusted["adjustment_usdt"] == pytest.approx(LATE, abs=r.TOL)


def test_before_the_late_funding_nothing_is_adjusted(tmp_path):
    tracker, positions = _ca2(tmp_path, reconcile=False)
    with tracker.store._connect() as conn:
        money = oa.reconcile_branch(conn, tracker.portfolio.account_id, positions)
    assert money["ok"] and money["adjusted_after_close"] == []
    assert money["settled_net_pnl_usdt"] == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)


@pytest.mark.parametrize("field,delta", [("net_pnl_usdt", 0.01), ("net_pnl_usdt", LATE)])
def test_a_position_that_disagrees_with_its_close_rows_is_still_caught(tmp_path, field, delta):
    # The settled figure must not hide a wrong close: a position carrying the adjusted
    # number as if it were known at the close is a mismatch too.
    tracker, positions = _ca2(tmp_path)
    positions[0][field] = float(positions[0][field]) + delta
    with tracker.store._connect() as conn:
        money = oa.reconcile_branch(conn, tracker.portfolio.account_id, positions)
    assert not money["ok"]
    [bad] = money["closed_positions_mismatched"]
    assert bad["difference_usdt"] == pytest.approx(-delta, abs=r.TOL)


def test_a_money_row_outside_the_trading_kinds_is_caught(tmp_path):
    # Independent sum of every row against trade_outcomes: money hidden in a kind that
    # trade_outcomes does not count shows up as a mismatch instead of passing silently.
    tracker, positions = _ca2(tmp_path)
    trade_id = positions[0]["paper_trade_id"]
    with tracker.store._connect() as conn:
        account_ledger.record(conn, account_id=tracker.portfolio.account_id, kind="RELEASE",
                              leg="probe", occurred_at_ms=r.NOW + 20 * r.H, source="test",
                              paper_trade_id=trade_id, amount_usdt=0.5)
        money = oa.reconcile_branch(conn, tracker.portfolio.account_id, positions)
    assert not money["ok"]
    assert any(item.get("reason") == "ledger_rows_outside_trade_outcomes"
               for item in money["closed_positions_mismatched"])


def test_settled_reports_use_the_adjusted_result_and_keep_the_close_figure(tmp_path):
    tracker, positions = _ca2(tmp_path)
    trade_id = positions[0]["paper_trade_id"]
    ledger, _ = economic_portfolio._ledger(tracker, {}, {trade_id: r.NOW}, {})
    ledger[0]["signal_time_ms"] = ledger[0]["signal_time_ms"] or r.NOW
    with tracker.store._connect() as conn:
        rows = economic_portfolio._settled_results(conn, tracker.portfolio.account_id, ledger)
    [row] = rows
    assert row["net_pnl_usdt"] == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)
    assert row["settled_net_pnl_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert row["adjusted_after_close"] is True
    metrics = economic_portfolio._metrics(rows, [], [], [], 100.0)
    # A trade that was a win when decided and a loss once settled counts as a loss.
    assert metrics["net_pnl_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert metrics["profit_factor"] == 0.0 and metrics["expectancy_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert metrics["closed_net_pnl_known_at_close_usdt"] == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)


def test_branch_comparison_reads_settled_results(tmp_path):
    tracker, positions = _ca2(tmp_path)
    with tracker.store._connect() as conn:
        rows = economic_portfolio._settled_results(conn, tracker.portfolio.account_id, positions)
    opportunity = {"opportunities": [{"opportunity_id": "o1", "paper_trade_id": rows[0]["paper_trade_id"],
                                      "state": "funded_closed"}]}
    empty = {"opportunities": []}
    result = oa.compare({"opportunity_accounting": empty, "ledger": []},
                        {"opportunity_accounting": opportunity, "ledger": rows}, as_of_ms=r.RECONCILED)
    assert result["candidate_closed_net_pnl_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert result["difference_usdt"] == pytest.approx(r.ADJUSTED, abs=r.TOL)
    assert result["check_usdt"] == pytest.approx(0.0, abs=1e-12)


def test_trade_outcomes_is_the_interface_used(tmp_path):
    tracker, positions = _ca2(tmp_path)
    with tracker.store._connect() as conn:
        [outcome] = account_ledger.trade_outcomes(conn, tracker.portfolio.account_id, as_of_ms=2**62)
        rows = economic_portfolio._settled_results(conn, tracker.portfolio.account_id, positions)
    assert rows[0]["settled_net_pnl_usdt"] == pytest.approx(outcome["net_usdt"], abs=1e-12)
