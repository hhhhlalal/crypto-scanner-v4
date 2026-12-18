"""Net target vs initial stop and the separate realized payoff distribution."""

import json
from types import SimpleNamespace as Obj

import pytest

from learning._book_walk_entry import BOOK_WALK_MODEL
from learning.paper_vps_audit import audit_snapshot
from learning.partial_exit import PARTIAL_EXIT_POLICY_VERSION
from learning.reward_risk_shadow import evaluate, payoff, report
from tests.test_p05_partial_quantity import _quote, _register, _tracker, _trade
from tests.test_paper_side_mirror import (
    DerivativesSignal,
    MultiFactorScorer,
    _trend,
    finalize_setup_score,
)

COSTS = dict(fee_bps=5.0, slip_bps=2.0, funding_bps_8h=1.0, round_wave=True)
ZERO = {**COSTS, "fee_bps": 0.0, "slip_bps": 0.0, "funding_bps_8h": 0.0}


def wave(d=1, **overrides):
    row = dict(
        paper_trade_id="x",
        symbol="TEST/USDT",
        strategy_type="WAVE",
        setup_grade="A",
        side="LONG" if d == 1 else "SHORT",
        planned_entry=100.0,
        stop_loss=100.0 - d,
        take_profit_1=100.0 + 1.5 * d,
        take_profit_2=100.0 + 3 * d,
        partial_tp_r=0.8,
        partial_tp_fraction=0.5,
        exit_policy_version=PARTIAL_EXIT_POLICY_VERSION,
        decision_spread_bps=1.0,
        decision_funding_cost_pct=0.0,
        funding_rate=0.0,
        tracking_horizon_bars=48,
        timeframe="15m",
        status="WAIT_ENTRY",
    )
    return {**row, **overrides}


def scalp(d=1, **overrides):
    return wave(
        d,
        **dict(
            dict(
                strategy_type="SCALP",
                execution_model="bid-ask-single-entry-v1",
                take_profit_1=100.0 + 1.2 * d,
                take_profit_2=100.0 + 1.92 * d,
                timeframe="5m",
            ),
            **overrides,
        ),
    )


@pytest.mark.parametrize("d", [1, -1])
def test_existing_grade_a_accepts_1_1_but_shadow_will_not(d):
    ta = _trend(d)
    score = MultiFactorScorer(ml_predictor=Obj(is_ready=False)).score_symbol(
        ta.symbol, ta, DerivativesSignal(), 50.0, current_price=100 + 3 * d
    )
    p = score.trade_plan
    p.take_profit_1 = p.entry + d * abs(p.entry - p.stop_loss) * 1.1
    p.risk_reward_1 = 1.1
    result = finalize_setup_score(score, None, Obj(buy_pressure_pct=50 + 30 * d))
    assert result.actionable and result.setup_grade == "A"
    row = wave(d, planned_entry=p.entry, stop_loss=p.stop_loss, take_profit_1=p.take_profit_1)
    assert evaluate(row, ZERO)["verdict"] == "below_floor"
    assert result.actionable and result.setup_grade == "A"


@pytest.mark.parametrize("d", [1, -1])
def test_wave_effective_target_is_tp1_weighted_with_partial_not_tp2(d):
    result = evaluate(wave(d), COSTS)
    assert result["target_r"] == pytest.approx(1.5)
    assert result["gross_reward_r"] == pytest.approx(1.15)
    assert result["reward_net_r"] == pytest.approx(1.01)
    assert result["stop_loss_net_r"] == pytest.approx(1.14)
    assert result["net_rr"] == pytest.approx(1.01 / 1.14)
    assert result["verdict"] == "below_floor"
    assert result["reason"] == "partial"
    assert result["minimum_target_r"] == pytest.approx(2.216)
    assert evaluate(wave(d, take_profit_1=100 + 2.216 * d), COSTS)["verdict"] == "meets_floor"


@pytest.mark.parametrize("d", [1, -1])
def test_reprice_confirmation_keeps_initial_stop_and_loses_edge(d):
    row = wave(d, take_profit_1=100 + 2.3 * d, actual_entry_price=100 + 0.15 * d, fill_time_ms=200)
    sample = report([row], {}, COSTS)
    assert sample["plan_counts"] == {"meets_floor": 1}
    assert sample["at_fill_counts"] == {"below_floor": 1}
    assert sample["orders"][0]["lost_on_price"] is True
    assert sample["tracker_net_r"]["observations"] == 0
    assert row["status"] == "WAIT_ENTRY"


def test_outcomes_cannot_improve_a_forecast_and_missing_inputs_do_not_pass():
    row = wave(decision_funding_cost_pct=0.04, decision_spread_bps=8.0)
    a = evaluate(row, COSTS)
    assert a["stop_loss_net_r"] == pytest.approx(1.22)
    mutant = dict(
        row,
        cost_r=-3.0,
        funding_cost_pct=-3.0,
        partial_fraction_applied=0.0,
        exit_price=200.0,
        net_r=70.0,
        active_stop=100.0,
        actual_entry_price=99.9,
        partial_realized_r=6.0,
        spread_bps_at_signal=50.0,
        entry_fill_model=BOOK_WALK_MODEL,
    )
    assert evaluate(mutant, COSTS) == a
    assert evaluate(wave(decision_funding_cost_pct=-2.0), COSTS) == evaluate(wave(), COSTS)
    for overrides in (
        dict(decision_spread_bps=None),
        dict(stop_loss=100.0),
        dict(take_profit_1=98.0),
        dict(partial_tp_fraction=float("nan")),
        dict(planned_entry=None),
    ):
        assert evaluate(wave(**overrides), COSTS)["verdict"] == "unknown"
    assert evaluate(wave(funding_rate=None), COSTS)["funding_basis"] == "fallback"


@pytest.mark.parametrize("d", [1, -1])
def test_scalp_split_and_book_walk_are_not_counted_twice(d):
    row = scalp(
        d,
        actual_entry_price=100.0,
        fill_time_ms=1,
        decision_spread_bps=200.0,
        entry_fill_model=BOOK_WALK_MODEL,
    )
    assert evaluate(row, ZERO)["gross_reward_r"] == pytest.approx(1.56)
    assert evaluate(row, COSTS)["stop_loss_net_r"] == pytest.approx(1 + 0.07 + row["stop_loss"] * 0.0007)
    m = evaluate(row, COSTS, at_fill=True)
    assert m["stop_loss_net_r"] == pytest.approx(1 + 0.05 + row["stop_loss"] * 0.0007)
    assert m["reward_net_r"] == pytest.approx(1.56 - 0.05 - (100 + d * 1.56) * 0.0007)
    assert evaluate(dict(row, partial_tp_fraction=0.0), ZERO)["gross_reward_r"] == pytest.approx(1.92)
    assert evaluate(dict(row, partial_tp_fraction=1.0), ZERO)["verdict"] == "meets_floor"


def test_single_step_position_cannot_split_and_uses_correct_engine_rule():
    position = dict(
        filled_contracts=1.0,
        execution_json=json.dumps(dict(rules=dict(quantity_step=1.0, min_quantity=1.0))),
    )

    def at_fill(row):
        return evaluate(
            dict(row, fill_time_ms=8, actual_entry_price=100.0), ZERO, at_fill=True, position=position
        )

    assert at_fill(wave())["gross_reward_r"] == pytest.approx(1.5)
    assert at_fill(scalp())["gross_reward_r"] == pytest.approx(1.2)
    assert evaluate(wave(), ZERO, position=position)["gross_reward_r"] == pytest.approx(1.15)
    assert evaluate(wave(partial_tp_fraction=1.0), ZERO)["minimum_target_r"] is None


def test_realized_win_loss_ratio_is_not_profit_factor_or_target_rr():
    x = payoff([2.0, 1.0, -1.0, 0.0, None])
    assert x["observations"] == 4 and x["missing"] == 1 and x["flat"] == 1
    assert x["payoff_ratio"] == pytest.approx(1.5)
    assert x["profit_factor"] == 3.0
    assert x["mean_net"] == 0.5
    assert payoff([1.0, -2.0])["payoff_ratio"] == 0.5
    for sample in ([], [0.0], [1.0], [-2.0]):
        assert payoff(sample)["payoff_ratio"] is None


def test_shadow_cohorts_reconcile_signs_and_keep_real_money_separate():
    def closed(key, target, net, status):
        return wave(
            paper_trade_id=key,
            fill_time_ms=1,
            actual_entry_price=100.0,
            exit_time_ms=2,
            status=status,
            net_r=net,
            take_profit_1=target,
        )

    rows = [
        closed("a", 102.5, 0.15, "BREAKEVEN_AFTER_PARTIAL"),
        closed("b", 101.5, -1.2, "SL"),
        closed("c", 102.5, 1.35, "TP1"),
        closed("d", 102.5, None, "TP1"),
    ]
    pos = {
        "c": dict(allocation_status="CLOSED", net_pnl_usdt=0.2),
        "a": dict(allocation_status="CLOSED", net_pnl_usdt=-0.1),
        "b": dict(allocation_status="BLOCKED_CORRELATION", net_pnl_usdt=0.0),
    }
    x = report(rows, pos, COSTS)
    assert x["tracker_net_r"]["payoff_ratio"] == pytest.approx(0.75 / 1.2)
    assert x["tracker_net_r"]["missing"] == 1
    assert x["funded_net_usdt"]["payoff_ratio"] == pytest.approx(2.0)
    assert x["closed_by_fill_verdict"]["below_floor"]["total_net"] == -1.2
    assert x["closed_by_fill_verdict"]["meets_floor"]["wins"] == 2


def test_audit_on_sqlite_uses_both_entry_receipts_without_changing_tracker(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    s, d, p = _register(tracker, "LONG")
    _quote(tracker, s, 100.0, 1, d)
    before = _trade(tracker)
    a = audit_snapshot(tmp_path / "paper.db", rr=True)["reward_risk"]
    assert a["shadow_only"] and a["minimum_net_rr"] == 1.2
    assert a["at_fill_counts"] == {"below_floor": 1}
    assert _trade(tracker) == before
    _quote(tracker, s, p.stop_loss, 2, d)
    b = audit_snapshot(tmp_path / "paper.db", sizing=True)["reward_risk"]
    assert b["orders"][0]["at_fill"] == a["orders"][0]["at_fill"]
    assert b["tracker_net_r"]["losses"] == b["funded_net_usdt"]["losses"] == 1
    json.dumps(b, allow_nan=False)


def test_active_board_reports_price_at_fill_not_mark_then_realized_payoff(tmp_path):
    from learning.paper_dashboard import format_paper_board_lines

    tracker = _tracker(tmp_path, 0.5)
    symbol, sign, plan = _register(tracker, "LONG")
    waiting = tracker.active_board()
    assert waiting["waiting"][0]["reward_risk_shadow"]["stage"] == "plan"
    assert "R:R ròng" in " ".join(format_paper_board_lines(waiting))
    _quote(tracker, symbol, 100.0, 1, sign)
    row = _trade(tracker)
    opened = tracker.active_board(lightweight=True)
    rr = opened["long_positions"][0]["reward_risk_shadow"]
    assert rr["stage"] == "fill" and rr["verdict"] == "below_floor"
    assert "lúc khớp" in " ".join(format_paper_board_lines(opened))
    assert _trade(tracker) == row
    _quote(tracker, symbol, 100.05, 2, sign)
    assert tracker.active_board()["long_positions"][0]["reward_risk_shadow"] == rr
    _quote(tracker, symbol, plan.stop_loss, 3, sign)
    realized = tracker.status()["realized_payoff_net_r"]
    assert realized["losses"] == 1 and realized["payoff_ratio"] is None


@pytest.mark.parametrize("d", [1, -1])
@pytest.mark.parametrize("win", [True, False])
def test_projection_matches_candle_lifecycle_with_no_gap_or_funding(monkeypatch, d, win):
    from learning import _candle_evaluation as engine
    from learning.backtest import CostModel
    from learning.trade_lifecycle import simulate_retest_plan

    monkeypatch.setattr(engine, "realized_funding_sum", lambda *_: 0.0)
    row = wave(
        d,
        entry_low=99.5,
        entry_high=100.5,
        spread_bps_at_signal=1.0,
        funding_rate_mean=0.0,
        funding_interval_hours=8,
        next_funding_time_ms=None,
    )
    policy = Obj(
        require_retest_confirmation=True,
        entry_expiry_bars=2,
        confirmation_max_bars=1,
        partial_tp_r=0.8,
        partial_tp_fraction=0.5,
        break_even_trigger_r=1.0,
        time_stop_bars=12,
        time_stop_min_mfe_r=0.3,
    )

    def bar(time, opening, closing):
        return dict(
            event_time_ms=time,
            open=opening,
            close=closing,
            low=min(opening, closing),
            high=max(opening, closing),
        )

    end = row["take_profit_1"] if win else row["stop_loss"]
    path = [bar(0, 100 - 0.1 * d, 100.0), bar(900_000, 100.0, end)]
    forecast = evaluate(row, COSTS)
    actual = simulate_retest_plan(row, path, interval_ms=900_000, policy=policy)
    actual["partial_fraction_used"] = 0.5
    settled = engine.cost_r(Obj(cost_model=CostModel(5.0, 2.0, 0.0)), row, actual, path, 900_000)
    assert actual["plan_status"] == ("TP1" if win else "SL")
    assert settled["net_r"] == pytest.approx(
        forecast["reward_net_r"] if win else -forecast["stop_loss_net_r"]
    )
