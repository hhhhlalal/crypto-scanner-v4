"""Tracker R is a price-distance unit; the funded loss is a separate observation."""
import sqlite3
from types import SimpleNamespace

import pytest

from learning.tracking import candle_evaluation as _candle_evaluation
from learning.backtest import CostModel
from learning.risk_engine import RiskEngine


def _stop(monkeypatch, side, spread=0.):
    # No settlement in the synthetic window. Use the production candle cost writer.
    monkeypatch.setattr(_candle_evaluation, "realized_funding_sum", lambda *_: 0.)
    entry = 100.
    stop = 99. if side == "LONG" else 101.
    row = dict(symbol="TEST/USDT", side=side, stop_loss=stop, actual_entry_price=entry,
               exit_price=stop, execution_model=None, entry_fill_model=None,
               spread_bps_at_signal=spread, funding_rate=None, funding_rate_mean=None,
               funding_interval_hours=8, next_funding_time_ms=None, status="SL",
               tracking_horizon_bars=8, timeframe="1h")
    tracker = SimpleNamespace(cost_model=CostModel(5., 2., 0.))
    row.update(_candle_evaluation.cost_r(tracker, row, {
        "actual_entry_price": entry, "fill_time_ms": 1, "outcome_time_ms": 1,
        "plan_r_multiple": -1.}, [], 3_600_000))
    size = RiskEngine.calculate_trade_risk(
        symbol=row["symbol"], side=side, entry_price=entry, stop_loss=stop,
        account_snapshot={"realized_balance_usdt": 100.}, risk_per_trade_pct=1.,
        max_margin_per_trade_pct=2.2, max_leverage_allowed=60., fee_bps_per_side=5.,
        slippage_bps_per_side=2., spread_bps_at_signal=spread, execution_model=None,
        funding_bps_per_8h=0., exchange_rules={"quantity_step": 1e-8, "min_notional": 5.})
    assert size.status == "APPROVED"
    row.update(allocation_status="CLOSED", quantity=size.quantity, risk_budget_usdt=size.risk_budget_usdt,
               net_pnl_usdt=size.stop_risk_usdt*row["net_r"], estimated_costs_usdt=size.estimated_costs_usdt)
    return row


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_reproduce_tracker_r_versus_allocated_loss(monkeypatch, side):
    row = _stop(monkeypatch, side)
    assert row["cost_r"] == pytest.approx(.14)
    assert row["net_r"] == pytest.approx(-1.14)
    assert row["net_pnl_usdt"] == pytest.approx(-1., abs=.001)
    assert row["risk_budget_usdt"] == 1.
    # Sizing reserves (entry + stop) * 7 bps. Candle settlement
    # uses (2 * entry) * 7 bps. Small residual, not a 14% overshoot.
    if side == "LONG":
        assert row["net_pnl_usdt"] < -1.
    else:
        assert row["net_pnl_usdt"] > -1.


@pytest.mark.parametrize("side, spread", [("LONG", 0.), ("SHORT", 0.), ("LONG", 30.)])
def test_shadow_at_stop_uses_costs_and_never_increases_allocated_size(monkeypatch, side, spread):
    row = _stop(monkeypatch, side, spread)
    from learning.evaluation.stop_cost_audit import audit_stop
    report = audit_stop(row, fee_bps=5., slip_bps=2., funding_bps_8h=0.)
    assert report["cost_residual_r"] == pytest.approx(0.)
    assert report["funded_net_budget_r"] == pytest.approx(row["net_pnl_usdt"])
    assert 0. < report["shadow_size_ratio"] <= 1.
    assert report["shadow_stop_budget_r"] >= -1.-1e-10
    assert report["shadow_stop_budget_r"] == pytest.approx(row["net_pnl_usdt"]*report["shadow_size_ratio"])


def test_gap_or_actual_funding_cannot_affect_shadow_sizing(monkeypatch):
    from learning.evaluation.stop_cost_audit import audit_stop
    row = _stop(monkeypatch, "LONG")
    kwargs = dict(fee_bps=5., slip_bps=2., funding_bps_8h=1.)
    first = audit_stop(row, **kwargs)
    row.update(exit_price=98., funding_cost_pct=.1, net_pnl_usdt=-2., cost_r=.24)
    last = audit_stop(row, **kwargs)
    assert first["shadow_size_ratio"] == last["shadow_size_ratio"]
    assert last["beyond_stop_r"] == 1.
    assert last["funding_r"] == pytest.approx(.1)
    assert last["cost_residual_r"] == pytest.approx(0.)
    assert last["funded_net_budget_r"] == -2.


@pytest.mark.parametrize("model, entry_bps", [("touch", 7.), ("book-walk-v1", 5.)])
def test_bid_ask_spread_and_walked_entry_slippage_are_not_counted_twice(monkeypatch, model, entry_bps):
    from learning.evaluation.stop_cost_audit import audit_stop
    row = _stop(monkeypatch, "SHORT", spread=30.)
    row.update(execution_model="bid-ask-single-entry-v1", entry_fill_model=model,
               exit_price=102., funding_cost_pct=None, allocation_status="BLOCKED_CORRELATION")
    result = audit_stop(row, fee_bps=5., slip_bps=2., funding_bps_8h=0.)
    assert result["trading_r"] == pytest.approx((entry_bps * 100 + 7 * 102) / 10000)
    for field in ("cost_residual_r", "funding_r", "funded_net_budget_r", "shadow_size_ratio"):
        assert result[field] is None


def test_snapshot_reads_actual_schema_and_never_creates_a_missing_database(tmp_path):
    import test_learning_pipeline as fixtures
    from learning.evaluation.stop_cost_audit import audit_snapshot
    kwargs = dict(fee_bps=5., slip_bps=2., funding_bps_8h=1.)
    missing = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        list(audit_snapshot(missing, **kwargs))
    assert not missing.exists()

    fx = fixtures.PaperTradeTrackerTests()
    fx.setUp()
    try:
        score = fx._score("TEST/USDT:USDT", "LONG")
        fx.tracker.register_setups(exchange="binance", setups=[score],
            ta_by_symbol={score.symbol: SimpleNamespace(as_of_ms=fx.start_ms, atr_primary=1)},
            strategy_version="strategy")
        with fx.store._connect() as conn:
            conn.execute("""UPDATE paper_trades SET status='SL', actual_entry_price=100,
                         exit_price=98, gross_r=-1., cost_r=.07, net_r=-1.07, funding_cost_pct=0""")
            path = conn.execute("PRAGMA database_list").fetchone()[2]
        result, = audit_snapshot(path, symbols=["test"], **kwargs)
        assert result["cost_residual_r"] == pytest.approx(0.)
        assert result["funded_net_budget_r"] is None
        assert list(audit_snapshot(path, symbols=["other"], **kwargs)) == []
    finally:
        fx.tearDown()
