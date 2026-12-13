from dataclasses import replace
import pytest
from tests import test_r2b_partial_fee as f


@pytest.mark.parametrize("flag", ["ledger_fee_at_partial", "ledger_fee_per_fill"])
def test_restart_with_changed_fee_policy(tmp_path, flag):
    tr, symbol, plan = f._book(tmp_path)
    f._partial(tr, symbol, plan)
    assert [x["leg"] for x in f._fees(tr)] == ["fill:partial"]
    tr = f._tracker(tmp_path, .5)
    tr.portfolio.config = replace(tr.portfolio.config, **{flag: False})
    f._close(tr, symbol, plan)
    assert tr.portfolio.sync()["ledger"]["ok"]
    _, position = f._trade(tr)
    with tr.store._connect() as c:
        end = c.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0]
    rows = [x for x in f._fees(tr) if x["leg"] == "fill:partial"]
    assert sum(row["amount_usdt"] for row in f._ledger(tr)) == pytest.approx(end - 100, abs=1e-6)
    assert end == pytest.approx(100 + position["net_pnl_usdt"], abs=1e-6)
    assert end == pytest.approx(100.062712779, abs=1e-6)
    assert len(rows) == 1 and rows[0]["occurred_at_ms"] == f.NOW + 4 * f.H


@pytest.mark.parametrize("initial,final", [(True, True), (False, False), (False, True)])
def test_fee_controls_and_reenable(tmp_path, initial, final):
    tr, symbol, plan = f._book(tmp_path, config={"ledger_fee_at_partial": initial})
    f._partial(tr, symbol, plan)
    assert len(f._fees(tr)) == int(initial)
    tr = f._tracker(tmp_path, .5)
    tr.portfolio.config = replace(tr.portfolio.config, ledger_fee_at_partial=final)
    f._close(tr, symbol, plan)
    assert tr.portfolio.sync()["ledger"]["ok"]
    entries = [row for row in f._fees(tr) if row["leg"] == "fill:partial"]
    assert len(entries) == 1
    assert entries[0]["occurred_at_ms"] == f.NOW + (4 if final else 20) * f.H
    if not initial and final:
        assert entries[0]["known_at_ms"] == f.NOW + 20 * f.H
    _, pos = f._trade(tr)
    assert sum(row["amount_usdt"] for row in f._ledger(tr)) == pytest.approx(pos["net_pnl_usdt"], abs=1e-6)


def test_partial_observation_uses_replay_clock(tmp_path, monkeypatch):
    tr, symbol, plan = f._book(tmp_path)
    monkeypatch.setattr("learning._portfolio_reporting._now_ms", lambda: f.NOW + 15 * f.H)
    f._partial(tr, symbol, plan)
    assert [row["known_at_ms"] for row in f._fees(tr)] == [f.NOW + 4 * f.H]
    assert f._state(tr, f.NOW + 5*f.H)[0]["open_exit_cost_reserve_usdt"] == pytest.approx(.018)
