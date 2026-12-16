"""Regressions for connecting intent, virtual fill and account without mixing clocks."""

import json
from unittest.mock import patch

import pytest

from learning.evaluation.paper_vps_audit import audit_snapshot
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import RULES, _quote, _register, _trade
from tests.test_paper_swing_clock import (
    GRACE,
    IV,
    NOW,
    SYMBOL,
    Obj,
    _swing,
    _tracker,
    bars,
)


def scan(tracker, cutoff, decision, close=NOW, feature=NOW):
    score = _swing()
    score.liquidity = Obj(ask_notional=1e6, bid_notional=1e6, spread_bps=1.0)
    bundle = Obj(as_of_ms=cutoff, execution_rules=for_contract(RULES, SYMBOL), max_leverage=20)
    ta = Obj(as_of_ms=feature, per_tf={"15m": Obj(event_time_ms=close - IV)})
    with patch("learning.tracking.setup_registration._now_ms", return_value=decision):
        return tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={SYMBOL: ta},
            universe={SYMBOL: bundle},
            timeframe="15m",
            strategy_version="swing-v1",
        )


@pytest.mark.parametrize(
    "cutoff,delay,bar_status,skip",
    [
        (GRACE, 706_000, "current", 0),
        (GRACE, IV + GRACE, "advanced_during_scan", 1),
        (IV + GRACE, IV + 61_000, "behind_at_cutoff", 1),
    ],
)
def test_aged_wave_is_fundable_but_shadow_distinguishes_why(tmp_path, cutoff, delay, bar_status, skip):
    tracker = _tracker(tmp_path, 0.5)
    first = scan(tracker, NOW + cutoff, NOW + delay)
    assert first["registered_bar_status"] == {bar_status: 1}
    assert scan(tracker, NOW + cutoff, NOW + delay + 10)["duplicate"] == 1
    bars(tracker, 4)
    before = _trade(tracker)
    assert before[1]["allocation_status"] == "OPEN"
    report = audit_snapshot(tmp_path / "paper.db")
    assert report["shadow_only"] and report["decisions"]["total"] == 2
    assert report["decisions"]["raw_age_denominator"] == 2
    assert report["decisions"]["clock"] == {"stale": 2}
    assert report["clock_groups"] == [
        dict(
            strategy="WAVE",
            raw="stale",
            evidence=bar_status,
            setups=1,
            filled=1,
            funded=1,
            would_skip=skip,
        )
    ]
    assert report["anomalies"]["early_fills"] == []
    assert report["anomalies"]["early_touches"] == []
    assert _trade(tracker) == before
    json.dumps(report, allow_nan=False)


def test_legacy_null_clock_does_not_become_current(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    scan(tracker, NOW + GRACE, NOW + 706_000)
    bars(tracker, 4)
    with tracker.store._connect() as conn:
        conn.execute("UPDATE paper_signal_decisions SET swing_bar_status=NULL")
        conn.execute("UPDATE paper_trades SET fill_time_ms=?, entry_touch_time_ms=?", (NOW, NOW))
    summary = audit_snapshot(tmp_path / "paper.db")
    (group,) = summary["clock_groups"]
    assert group["evidence"] == "unknown_legacy" and group["would_skip"] == 0
    assert len(summary["anomalies"]["early_fills"]) == len(summary["anomalies"]["early_touches"]) == 1


def test_stale_scalp_virtual_fill_without_capital(tmp_path):
    from tests.test_p07b_decision_funnel import _scalp

    tracker = _tracker(tmp_path, 0.5)
    signal = _scalp()
    signal.candle_close_ms = {"1m": NOW - 360_000, "5m": NOW}
    signal.data_as_of_ms = NOW
    tracker.register_scalp_setups(
        exchange="binance",
        scalp_signals=[signal],
        ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)},
        now_ms=NOW,
        universe={SYMBOL: Obj(execution_rules=for_contract(RULES, SYMBOL), max_leverage=20, ohlcv={})},
    )
    _quote(tracker, SYMBOL, 100.0, 1, 1)
    report = audit_snapshot(tmp_path / "paper.db")
    (group,) = report["clock_groups"]
    assert group["evidence"] == "stale_1m_candle" and group["filled"] == 1
    assert group["funded"] == 0 and group["would_skip"] == 1
    assert report["decisions"]["fine_scalp"] == {"fresh": 1}


def test_never_creates_db_and_no_account_mixing(tmp_path):
    db = tmp_path / "paper.db"
    with pytest.raises(FileNotFoundError):
        audit_snapshot(db)
    assert not db.exists()
    tracker = _tracker(tmp_path, 0.5)
    with tracker.store._connect() as conn:
        for column in ("swing_close_ms", "swing_bar_status", "swing_timeframe", "swing_cutoff_ms"):
            conn.execute("ALTER TABLE paper_signal_decisions DROP COLUMN " + column)
    report = audit_snapshot(db)
    assert report["clock_groups"] == [] and report["decisions"]["total"] == 0
    with pytest.raises(ValueError, match="account"):
        audit_snapshot(db, account="not-known")


def test_sizing_floor_uses_exact_adapter_and_never_force_fills():
    import dataclasses

    from config import LEARNING, PAPER_PORTFOLIO
    from learning.evaluation.paper_vps_audit import isolated_floor

    config = dataclasses.replace(
        PAPER_PORTFOLIO,
        risk_per_trade_pct=1.0,
        max_margin_per_trade_pct=2.2,
        max_depth_participation_pct=1.0,
        leverage_overrides={},
        liquidation_guard_enabled=True,
        maintenance_margin_rate_pct=1.0,
        liquidation_buffer_bps=10.0,
    )
    costs = dataclasses.replace(
        LEARNING, fee_bps_per_side=4.0, slippage_bps_per_side=2.0, funding_bps_per_8h=1.0
    )
    rules = for_contract(dict(RULES, min_notional=50.0, quantity_step=0.03, min_quantity=0.03), SYMBOL)
    trade = dict(
        symbol=SYMBOL,
        side="SHORT",
        exchange="binance",
        strategy_type="WAVE",
        execution_model=None,
        actual_entry_price=100.0,
        stop_loss=101.0,
        signal_decided_at_ms=NOW,
        max_leverage_at_signal=20.0,
        bid_depth_notional_at_signal=5100.0,
        spread_bps_at_signal=0.0,
        timeframe="1h",
        tracking_horizon_bars=8,
        exchange_rules_json=json.dumps(rules),
    )
    result = isolated_floor(trade, config, costs)
    assert result["minimum_usdt"] == 115.91
    assert result["min_notional_usdt"] == pytest.approx(51.0)
    assert (
        isolated_floor(dict(trade, bid_depth_notional_at_signal=5099.0), config, costs)["status"]
        == "depth_cap"
    )
    trade["exchange_rules_json"] = json.dumps(dict(rules, max_quantity=0.5))
    assert isolated_floor(trade, config, costs)["status"] == "exchange_cap"
    trade["exchange_rules_json"] = json.dumps(dict(rules, received_ms=NOW + 1))
    assert isolated_floor(trade, config, costs)["status"] == "unknown"
    trade["exchange_rules_json"] = json.dumps(dict(rules, symbol="BAD/USDT"))
    assert isolated_floor(trade, config, costs)["status"] == "unknown"


def test_snapshot_keeps_virtual_and_account_money_separate(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, sign, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100.0, 1, sign)
    _quote(tracker, symbol, plan.stop_loss, 2, sign)
    trade, position = _trade(tracker)
    assert position["allocation_status"] == "CLOSED"
    report = audit_snapshot(tmp_path / "paper.db", sizing=True)
    assert report["portfolio"]["reconciliation"]["ok"]
    part = report["tracker_by_allocation"]["CLOSED"]
    assert part["net_r"] == pytest.approx(trade["net_r"])
    assert part["position_net_usdt"] == pytest.approx(position["net_pnl_usdt"])
    assert report["portfolio"]["sized_orders"] == 1
    assert report["portfolio"]["requested_fill_ratio"] == pytest.approx(
        position["execution_fill_fraction"]
    )
    (stop,) = report["scenario"]["stops"]
    assert stop["funded_net_budget_r"] == pytest.approx(
        position["net_pnl_usdt"] / position["risk_budget_usdt"]
    )
    assert report["scenario"]["floors"][0]["minimum_usdt"] > 0
    assert report["annotations"]["SCALP"]["no_prediction"] == 1
    assert report["loss_clusters"]["LONG"]["funded"]["count"] == 1
    assert _trade(tracker) == (trade, position)


def test_rolling_hour_does_not_merge_opposite_side_or_unfunded():
    from learning.evaluation.paper_vps_audit import loss_clusters

    # Six sequential exits, including both endpoints of the diagnostic hour.
    rows = [
        dict(
            paper_trade_id=str(i),
            symbol=f"C{i}",
            side="SHORT",
            exit_time_ms=NOW + i * 720_000,
            net_r=-1.0,
            fill_time_ms=NOW + i * 720_000 - 10,
        )
        for i in range(7)
    ]
    rows.append(dict(rows[1], side="LONG", paper_trade_id="other"))
    positions = {
        r["paper_trade_id"]: dict(
            allocation_status="CLOSED",
            net_pnl_usdt=-0.2,
            closed_at_ms=r["exit_time_ms"],
            opened_at_ms=r["fill_time_ms"],
        )
        for r in rows
    }
    positions["0"]["allocation_status"] = "BLOCKED_CORRELATION"
    positions["1"]["net_pnl_usdt"] = 0.01
    result = loss_clusters(rows, positions)
    assert result["SHORT"]["tracker"]["count"] == 6
    assert result["SHORT"]["funded"]["count"] == 5
    assert result["SHORT"]["funded"]["peak_concurrent_losses"] == 1
    assert result["LONG"]["tracker"]["count"] == 1


def test_weighted_fill_includes_zero_for_rejection_and_excludes_risk_blocks():
    from learning.evaluation.paper_vps_audit import size_metrics

    pos = [
        dict(
            allocation_status="CLOSED",
            execution_status="PARTIAL",
            requested_notional_usdt=100.0,
            notional_usdt=10.0,
        ),
        dict(
            allocation_status="OPEN",
            execution_status="FILLED",
            requested_notional_usdt=10.0,
            notional_usdt=10.0,
        ),
        dict(
            allocation_status="REJECTED_EXCHANGE_RULES",
            execution_status="REJECTED",
            requested_notional_usdt=50.0,
        ),
        dict(
            allocation_status="BLOCKED_CORRELATION", execution_status=None, requested_notional_usdt=100.0
        ),
    ]
    stats = size_metrics(pos)
    assert stats["requested_fill_ratio"] == pytest.approx(20 / 160)
    assert stats["funded_fill_ratio"] == pytest.approx(20 / 110)
    assert stats["sized_orders"] == 3


def test_old_partial_stays_unknown_and_anomalous_mae_is_identified(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    scan(tracker, NOW + GRACE, NOW + 706_000)
    with tracker.store._connect() as conn:
        conn.execute(
            """UPDATE paper_trades SET status='BREAKEVEN_AFTER_PARTIAL',
            fill_time_ms=?,partial_time_ms=?,mae_r=5.21,partial_realized_r=NULL,exit_price=100.,
            actual_entry_price=100.,exit_time_ms=?,economic_expected_net_r=0.""",
            (NOW + IV, NOW + 2 * IV, NOW + 3 * IV),
        )
    report = audit_snapshot(tmp_path / "paper.db")
    counts = report["annotations"]["WAVE"]
    assert counts["missing_partial_r"] == 1 and counts["no_prediction"] == 0
    assert report["anomalies"]["mae_beyond_stop_and_exit"] == [_trade(tracker)[0]["paper_trade_id"]]
    assert _trade(tracker)[0]["partial_realized_r"] is None


def test_gate_receipts_are_evaluated_against_the_recorded_cap_only(tmp_path):
    from tests.test_paper_correlation_window import _open_short

    tracker = _tracker(tmp_path, 0.5)
    rows = [_open_short(tracker, i) for i in range(1, 7)]
    report = audit_snapshot(tmp_path / "paper.db")["portfolio"]
    assert report["cluster_receipts"] == dict(checked=3, unknown=0, disabled=0, flagged_funded=[])
    assert report["risk_gate"] == dict(PASSED_EMPTY=1, FALLBACK_SAME_SIDE=2, BLOCKED_CORRELATION=3)
    assert report["sized_orders"] == 3
    # These are fabricated receipts only. Do not trust a status label over contradictory evidence.
    with tracker.store._connect() as conn:

        def replace(row, raw):
            conn.execute(
                "UPDATE paper_portfolio_positions SET correlation_cluster_json=? WHERE paper_trade_id=?",
                (raw, row["paper_trade_id"]),
            )

        replace(rows[0], "broken")
        replace(rows[1], json.dumps(dict(enabled=False)))
        gate = json.loads(rows[2]["correlation_cluster_json"])
        replace(rows[2], json.dumps(dict(gate, max_positions=2)))
    report = audit_snapshot(tmp_path / "paper.db")["portfolio"]
    assert report["cluster_receipts"] == dict(
        checked=1,
        unknown=1,
        disabled=1,
        flagged_funded=[dict(paper_trade_id=rows[2]["paper_trade_id"], size=3, cap=2)],
    )
