"""P1.3b: dừng giữa chừng rồi chạy lại, phát lại trùng, gap qua mọi SL và báo cáo rủi ro mở."""

from pathlib import Path

import pytest

from learning.portfolio import account_ledger
from learning.portfolio.risk_exposure import exposure
from tests.test_p11c_replay_acceptance import STEPS, _register, _run, _state, _step, _tracker


def _account(tracker):
    with tracker.store._connect() as conn:
        account = tuple(conn.execute(
            "SELECT initial_balance_usdt, realized_balance_usdt FROM paper_accounts").fetchone())
        peaks = [tuple(r) for r in conn.execute(
            "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms")]
        breaker = [tuple(r) for r in conn.execute(
            "SELECT * FROM paper_circuit_breaker_audit ORDER BY rowid")]
        reconciled = account_ledger.reconcile(conn, tracker.portfolio.account_id)
    return account, peaks, breaker, reconciled["ok"]


@pytest.mark.parametrize("k", range(1, len(STEPS)))
def test_restart_mid_run_gives_the_same_book_as_a_continuous_run(tmp_path, k):
    continuous = _run(tmp_path / "continuous")
    first = _tracker(tmp_path / "restart")
    _register(first)
    for index in range(k):
        _step(first, index)
    del first                                    # tiến trình dừng giữa các giao dịch
    second = _tracker(tmp_path / "restart")      # tiến trình mới, cùng cơ sở dữ liệu
    for index in range(k, len(STEPS)):
        _step(second, index)
    second.portfolio.sync()
    assert _state(second) == _state(continuous)
    assert _account(second) == _account(continuous)


def test_replaying_the_same_quotes_and_setups_twice_changes_nothing(tmp_path):
    once = _run(tmp_path / "once")
    twice = _tracker(tmp_path / "twice")
    _register(twice)
    for index in range(len(STEPS)):
        _step(twice, index)
        _register(twice)                         # cùng tín hiệu gửi lại
        _step(twice, index)                      # cùng update_id gửi lại
    twice.portfolio.sync()
    assert _state(twice) == _state(once)
    assert _account(twice) == _account(once)


def test_every_stop_gapping_at_once_keeps_the_ledger_and_the_cap(tmp_path, monkeypatch):
    import tests.test_p11c_replay_acceptance as live
    gap = [STEPS[0], {"AAA/USDT:USDT": 99.50, "BBB/USDT:USDT": 100.50, "CCC/USDT:USDT": 99.50}]
    monkeypatch.setattr(live, "STEPS", gap)
    tracker = _tracker(tmp_path)
    _register(tracker)
    _step(tracker, 0)
    with tracker.store._connect() as conn:
        before = exposure(tracker.portfolio, conn, conn.execute(
            "SELECT MAX(opened_at_ms) FROM paper_portfolio_positions").fetchone()[0], gap_bps=0.0)
    _step(tracker, 1)
    tracker.portfolio.sync()
    with tracker.store._connect() as conn:
        statuses = {r[0] for r in conn.execute("SELECT status FROM paper_trades")}
        open_left = conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions "
                                 "WHERE allocation_status='OPEN'").fetchone()[0]
        net = conn.execute("SELECT SUM(net_pnl_usdt) FROM paper_portfolio_positions").fetchone()[0]
        initial = conn.execute("SELECT initial_balance_usdt FROM paper_accounts").fetchone()[0]
        reconciled = account_ledger.reconcile(conn, tracker.portfolio.account_id)
        ledger_net = account_ledger.balance(conn, tracker.portfolio.account_id, initial) - initial
    assert statuses == {"SL"} and open_left == 0
    assert reconciled["ok"]
    assert ledger_net == pytest.approx(net, abs=1e-6)
    # Lỗ thật lớn hơn rủi ro tại SL vì giá vượt SL; báo cáo lỗ đuôi gap 0 chỉ là sàn dưới.
    assert -net > before["tail_loss_all_stops_gapped_usdt"] > 0


def test_exposure_report_reads_the_open_book(tmp_path):
    tracker = _tracker(tmp_path)
    _register(tracker)
    _step(tracker, 0)
    with tracker.store._connect() as conn:
        as_of = conn.execute("SELECT MAX(opened_at_ms) FROM paper_portfolio_positions").fetchone()[0]
        report = exposure(tracker.portfolio, conn, as_of, gap_bps=50.0)
        flat = exposure(tracker.portfolio, conn, as_of, gap_bps=0.0)
    assert report["version"] == "risk-exposure-v2"   # R4b: tách ký quỹ giữ và danh nghĩa mở
    assert report["open_positions"] == 3
    assert report["sides"]["LONG"]["positions"] == 2 and report["sides"]["SHORT"]["positions"] == 1
    assert 0 < report["margin_ratio"] < 1
    assert 1 / 3 - 1e-9 <= report["largest_risk_share"] <= 1
    assert all(p["stop_before_liquidation"] for p in report["positions"])
    assert report["tail_loss_all_stops_gapped_usdt"] > flat["tail_loss_all_stops_gapped_usdt"] > 0
    assert report["positions_same_side_as_btc"] is None     # không có BTC mở
    assert report["sector_grouping"] == "not_captured"


def test_exposure_after_a_partial_counts_only_what_is_left(tmp_path):
    tracker = _tracker(tmp_path)
    _register(tracker)
    _step(tracker, 0)
    _step(tracker, 1)                            # CCC chốt một nửa
    tracker.portfolio.sync()
    with tracker.store._connect() as conn:
        as_of = conn.execute("SELECT MAX(event_time_ms) FROM paper_trade_events").fetchone()[0]
        report = exposure(tracker.portfolio, conn, as_of)
        full_qty = conn.execute("SELECT quantity FROM paper_portfolio_positions p JOIN paper_trades t "
                                "USING(paper_trade_id) WHERE t.symbol='CCC/USDT:USDT'").fetchone()[0]
    ccc = next(p for p in report["positions"] if p["symbol"] == "CCC/USDT:USDT")
    assert ccc["remaining_quantity"] == pytest.approx(full_qty * 0.5, rel=1e-6)


def test_exposure_on_an_empty_book(tmp_path):
    tracker = _tracker(tmp_path)
    with tracker.store._connect() as conn:
        tracker.portfolio.sync()
        report = exposure(tracker.portfolio, conn, 0)
    assert report["open_positions"] == 0 and report["tail_loss_all_stops_gapped_usdt"] == 0.0
    assert report["largest_risk_share"] is None
