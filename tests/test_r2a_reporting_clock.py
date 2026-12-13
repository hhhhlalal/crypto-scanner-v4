from dataclasses import replace
import pytest
from tests import test_r2a_decision_time_ledger as r
from learning._portfolio_equity import equity_state
from learning._portfolio_reporting import snapshot
from learning._portfolio_risk_gates import circuit_breaker_gate


def test_late_funding_is_not_a_win_and_does_not_rewrite_the_past(tmp_path):
    tr, _, _ = r._closed(tmp_path)
    p = tr.portfolio
    p.config = replace(p.config, circuit_breakers_enabled=True, max_equity_drawdown_pct=0.1)
    with tr.store._connect() as c:
        before = equity_state(p, c, r.DECISION, prefer_live=True)
        prior = circuit_breaker_gate(p, c, r.DECISION, before, record=False)
    assert r._reconcile(tr)["reconciled_positions"] == 1
    now = r.RECONCILED + r.H
    with tr.store._connect() as c:
        past = equity_state(p, c, r.DECISION, prefer_live=True)
        assert prior["allowed"] and prior == circuit_breaker_gate(p, c, r.DECISION, past, record=False)
        current = equity_state(p, c, now, prefer_live=True)
        gate = circuit_breaker_gate(p, c, now, current, record=False)
    report = snapshot(p, now_ms=now)
    got = (past["realized_balance_usdt"], current["realized_balance_usdt"],
           report["winning_positions"], report["losing_positions"], gate["consecutive_losses"])
    assert before["realized_balance_usdt"] == pytest.approx(100.087493, abs=1e-6)
    assert got == pytest.approx((100.087493, 99.976292, 0, 1, 1), abs=1e-6)


def test_replay_sync_uses_observation_time_with_no_new_trades(tmp_path, monkeypatch):
    tr, _, _ = r._closed(tmp_path)
    monkeypatch.setattr("learning._portfolio_reporting._now_ms", lambda: r.NOW + 40*r.H)
    # The coverage proof at +26 h cannot be used at +21 h.
    early = tr.portfolio.sync(observe_at_ms=r.DECISION)
    assert early["funding_settlements"]["reconciled_positions"] == 0
    before = snapshot(tr.portfolio, now_ms=r.DECISION)
    assert tr.portfolio.sync(observe_at_ms=r.RECONCILED)["funding_settlements"]["reconciled_positions"] == 1
    late = [e for e in r._rows(tr) if e["leg"].startswith("settlement:") or e["reverses_entry_id"]]
    assert len(late) == 4 and {e["known_at_ms"] for e in late} == {r.RECONCILED}
    restarted = r._tracker(tmp_path, 0.0)
    assert restarted.portfolio.sync(observe_at_ms=r.RECONCILED)["funding_settlements"]["reconciled_positions"] == 0
    historical = snapshot(restarted.portfolio, now_ms=r.DECISION)
    for key in ("winning_positions", "losing_positions", "closed_positions", "realized_balance_usdt",
                "peak_balance_usdt", "funding"):
        assert historical[key] == before[key], key
    assert historical["funding"]["estimated_positions"] == 1
    assert snapshot(restarted.portfolio)["losing_positions"] == 1


def test_later_mark_not_used_before_receipt(tmp_path):
    tr, symbol, _ = r._closed(tmp_path, mark=None)
    r._publish(tr, symbol, mark=101., source="later")
    with tr.store._connect() as c:
        c.execute("UPDATE funding_mark_supplements SET known_at_ms=?", (r.RECONCILED+r.H,))
    for step, count in [(0, 0), (1, 1), (2, 0)]:
        result = tr.portfolio.sync(observe_at_ms=r.RECONCILED + step*r.H)
        assert result["funding_settlements"]["reconciled_positions"] == count


def test_day_boundary_and_known_loss_are_separate(tmp_path):
    tr, _, _ = r._closed(tmp_path)
    assert r._reconcile(tr)["reconciled_positions"] == 1
    p = tr.portfolio
    p.config = replace(p.config, circuit_breakers_enabled=True)
    tomorrow = (r.RECONCILED // (24*r.H) + 1) * 24*r.H
    with tr.store._connect() as c:
        eq = equity_state(p, c, tomorrow, prefer_live=True)
        gate = circuit_breaker_gate(p, c, tomorrow, eq, record=False)
    assert gate["daily_realized_pnl_usdt"] == 0
    assert gate["consecutive_losses"] == 1


def test_event_evidence_uses_only_visible_reversals_and_preserves_tracker_labels(tmp_path):
    tr, _, tid = r._closed(tmp_path)
    account, _ = r._account(tr)
    label = tr.store.load_paper_trade_outcomes().iloc[0]
    assert label.outcome_source == "paper_tracker" and label.observed_net_r > 0
    r._reconcile(tr)
    assert tr.store.load_paper_trade_outcomes().iloc[0].observed_net_r == label.observed_net_r
    with tr.store._connect() as conn:
        past = r.L.trade_evidence(conn, account, as_of_ms=r.DECISION, known_by_ms=r.DECISION)
        final = r.L.trade_evidence(conn, account, as_of_ms=r.DECISION)
        assert not r.L.trade_evidence(conn, "other", as_of_ms=r.RECONCILED)
    assert {e["paper_trade_id"] for e in final} == {tid}
    assert {e["account_id"] for e in final} == {account}
    assert len({e["entry_id"] for e in final}) == len(final)
    estimate, = [e for e in past if e["leg"] == "estimate"]
    assert (estimate["status"], estimate["pending_reason"]) == ("estimated", "awaiting_funding_reconciliation")
    assert [e["status"] for e in final if e["entry_id"] == estimate["entry_id"]] == ["reversed"]
    assert [e["reverses_entry_id"] for e in final if e["kind"] == "ADJUSTMENT"] == [estimate["entry_id"]]
    assert sum(e["amount_usdt"] for e in past) == pytest.approx(r.KNOWN_AT_CLOSE, abs=r.TOL)
    assert sum(e["amount_usdt"] for e in final) == pytest.approx(r.ADJUSTED, abs=r.TOL)
