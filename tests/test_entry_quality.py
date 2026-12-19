"""Regression coverage for round trip R:R, guarded entry, quote clocks and frozen WAVE exits."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from config import LEARNING
from learning.evaluation.entry_periods import compare
from learning.execution import rr_guard, scalp_prices
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_retest_plan
from scanner import price_action, scalp_engine, scalp_refresh
from scanner.scalp_engine import ScalpRSISnapshot, ScalpSignal, ScalpTradePlan, prepare_scalp
from scoring import setup_finalizer
from tests.test_rr_guard import COST, RR_POLICY, _plan, _score

ADAPTIVE = replace(RR_POLICY, policy_version="rr-adaptive-v1", partial_tp_r=.8, partial_tp_fraction=.5)
FIXED = replace(ADAPTIVE, policy_version="confirmed-partial-v1")
NOW = 1_900_000_000_000 // 3_600_000 * 3_600_000
SYMBOL = "BTC/USDT"


def frame(minutes, count=24):
    index = pd.date_range(end=pd.Timestamp(NOW, unit="ms", tz="UTC"), periods=count+1,
                          freq=f"{minutes}min")[:-1]
    return pd.DataFrame(dict(open=100., high=100.25, low=99.75, close=100., volume=10.), index=index)


def signal(d, *, wide=False, trial=False):
    side = "LONG" if d == 1 else "SHORT"
    low, high = sorted([100 - .125*d, 100 + .05*d])
    stop, first, second = (2., 3., 4.) if wide else (.4, .48, .768)
    plan = ScalpTradePlan(side, 100., 100 - stop*d, 100 + first*d, 1.2, entry_low=low,
                          entry_high=high, take_profit_2=100 + second*d, atr=.5)
    return ScalpSignal(SYMBOL, "BULLISH" if d == 1 else "BEARISH", ScalpRSISnapshot(),
                       wave_screens_confirmed=["5m"], ripple_confirmed=True, trade_plan=plan,
                       entry_evidence={"version": "scalp-entry-v2", "allow_reclaim": trial, "impulse": .4},
                       data_as_of_ms=NOW, candle_close_ms={"1m": NOW, "5m": NOW})


@pytest.mark.parametrize("d", [1, -1])
def test_bounded_target_requires_confirmed_recovery_and_pivot(d):
    df = frame(5)
    df.loc[df.index[-5], "high" if d == 1 else "low"] = 100 + d
    df.loc[df.index[-1], "low" if d == 1 else "high"] = 100 - d*.35
    bundle = Obj(execution_rules={"price_tick": .001})
    s = signal(d, trial=True)
    plan = s.trade_plan
    assert rr_guard.clip_zone(plan.side, plan.entry_low, plan.entry_high, plan.stop_loss,
                              plan.take_profit, COST, 1.2) is None
    stop = plan.stop_loss
    prepare_scalp(s, df, bundle, NOW, policy=RR_POLICY)
    assert s.entry_evidence["feasible"] and not s.entry_evidence["base_feasible"]
    assert plan.net_rr_worst >= 1.2 - 1e-9 and stop == plan.stop_loss
    assert 0 < d * (plan.take_profit - 100) < d * (plan.take_profit_2 - 100) < 1
    for mode in ("gap", "future", "stale", "no_pivot", "weak", "disabled", "no_volume"):
        bad = signal(d, trial=mode != "disabled")
        sample = df.copy()
        if mode == "gap":
            sample = sample.drop(sample.index[-4])
        if mode == "no_pivot":
            sample.loc[sample.index[-5], "high" if d == 1 else "low"] = 100 + d*.25
        if mode == "weak":
            bad.entry_evidence["impulse"] = -.2
        if mode == "no_volume":
            sample.loc[sample.index[-1], "volume"] = 0
        if mode == "future":
            sample.index += pd.Timedelta(minutes=5)
        prepare_scalp(bad, sample, bundle, NOW + (300_000 if mode == "stale" else 0), policy=RR_POLICY)
        assert bad.entry_evidence["feasible"] is False
        assert scalp_engine.scalp_priority(s) > scalp_engine.scalp_priority(bad)


@pytest.mark.parametrize("d", [1, -1])
def test_recovery_needs_volume_and_closed_pressure(d):
    sample = frame(1)
    sample.loc[sample.index[-1], "close"] = 100 + d*.22
    side = "LONG" if d == 1 else "SHORT"
    strength, reversal = price_action.impulse(sample, side)
    assert strength > 0 and reversal
    rsi = ScalpRSISnapshot(previous_1m=50-45*d, rsi_1m=50-25*d)
    assert scalp_engine._reclaimed(side, rsi, reversal, False)
    sample.loc[sample.index[-1], "volume"] = 1
    assert not price_action.impulse(sample, side)[1]
    assert not scalp_engine._reclaimed(side, rsi, False, False)


@pytest.mark.parametrize("d", [1, -1])
def test_subcent_prices_and_funding_cannot_manufacture_room(d):
    s = signal(d, wide=True)
    for field in ("entry", "entry_low", "entry_high", "stop_loss", "take_profit", "take_profit_2", "atr"):
        setattr(s.trade_plan, field, getattr(s.trade_plan, field)*1e-8)
    prepare_scalp(s, None, Obj(execution_rules={"price_tick": 1e-10}), NOW, policy=RR_POLICY)
    assert s.entry_evidence["feasible"]
    assert s.trade_plan.entry_low <= s.trade_plan.entry <= s.trade_plan.entry_high
    for rate, expected in [(.001*d, .1), (-.001*d, 0.)]:
        metadata = dict(funding_rate=rate, next_funding_time_ms=NOW+10_000, funding_interval_hours=8)
        assert scalp_prices.funding_budget(LEARNING, s.trade_plan.side, metadata, NOW) == pytest.approx(expected)


@pytest.mark.parametrize("d", [1, -1])
def test_later_partial_is_frozen_and_clears_both_edges(tmp_path, monkeypatch, d):
    side = "LONG" if d == 1 else "SHORT"
    ADAPTIVE.validate()
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", FIXED)
    assert not setup_finalizer.apply_rr_guard(_plan(100, 100-2*d, 100+3*d, .15, side))
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", ADAPTIVE)
    score = setup_finalizer.finalize_setup_score(_score(_plan(100, 100-2*d, 100+3*d, .15, side)), None)
    plan = score.trade_plan
    assert score.actionable and plan.effective_partial_r > .8
    assert plan.stop_loss == 100-2*d and plan.take_profit_1 == 100+3*d
    for entry in (plan.entry_low, plan.entry_high, plan.entry):
        assert rr_guard.net_rr(side, entry, plan.stop_loss, plan.take_profit_1, COST,
                               partial_r=plan.effective_partial_r, partial_fraction=.5) >= 1.2-1e-9
    tracker = PaperTradeTracker(LearningStore(str(tmp_path / "trials.db")), policy=ADAPTIVE)
    result = tracker.register_setups(exchange="binance", setups=[score], strategy_version="test",
                                    ta_by_symbol={score.symbol: Obj(as_of_ms=NOW, atr_primary=1.)})
    assert result["registered"] == 1
    with tracker.store._connect() as conn:
        row = conn.execute("SELECT * FROM paper_trades").fetchone()
        assert row["partial_tp_r"] == plan.effective_partial_r
        assert row["partial_tp_fraction"] == .5
        assert row["policy_version"] == ADAPTIVE.policy_version
        assert tracker._policy_for_trade(row).partial_tp_r == plan.effective_partial_r
    assert not setup_finalizer.apply_rr_guard(_plan(100, 100-.2*d, 100+.3*d, .01, side))


@pytest.mark.parametrize("d", [1, -1])
def test_wave_better_half_needs_second_closed_rejection(d):
    def bar(index, opened, high, low, close):
        return dict(event_time_ms=index*900_000, open=100+d*opened, close=100+d*close,
                    high=max(100+d*high, 100+d*low), low=min(100+d*high, 100+d*low))
    row = dict(strategy_type="WAVE", side="LONG" if d == 1 else "SHORT",
               stop_loss=100-2*d, take_profit_1=100+3*d, planned_entry=100., entry_low=99.8, entry_high=100.2)
    bars = [bar(0, .1, .3, -.25, -.17), bar(1, -.14, -.05, -.3, -.09), bar(2, .2, 4., .1, 3.)]
    def path(policy, **extra):
        return simulate_retest_plan({**row, **extra}, bars, interval_ms=900_000, policy=policy)
    assert path(ADAPTIVE)["fill_time_ms"] == 1_800_000
    assert path(FIXED)["fill_time_ms"] is None
    assert path(replace(ADAPTIVE, policy_version="rr-adaptive-exit-v1"))["fill_time_ms"] is None
    assert path(ADAPTIVE, fill_eligible_at_ms=1)["fill_time_ms"] is None
    bars[1] = bar(1, -.14, .4, -.3, -.09)
    assert path(ADAPTIVE)["fill_time_ms"] is None


def register(store, s):
    tracker = PaperTradeTracker(store, policy=RR_POLICY)
    result = tracker.register_scalp_setups(exchange="binance", now_ms=NOW, scalp_signals=[s],
                                           ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)})
    return tracker, result


@pytest.mark.parametrize("d", [1, -1])
@pytest.mark.parametrize("move,reason", [(3.1, "target_before_fill"), (-2.1, "stop_before_fill")])
def test_stale_setup_never_reenters(tmp_path, d, move, reason):
    store = LearningStore(str(tmp_path / "paper.db"))
    s = signal(d, wide=True)
    prepare_scalp(s, None, None, NOW, policy=RR_POLICY)
    tracker, result = register(store, s)
    assert result["registered"] == 1
    def tick(mid, seq):
        return tracker.update_with_live_prices({SYMBOL: {
            "bid": mid-.01, "ask": mid+.01, "bid_qty": 100., "ask_qty": 100.,
            "event_ms": NOW+seq, "update_id": seq, "source": "book_ws"}}, now_ms=NOW+seq)
    assert tick(100+move*d, 1)["entry_blocks"][0]["reason"] == reason
    assert tick(100, 2)["filled"] == 0
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM paper_trades").fetchone()
        assert row["status"] == "NO_FILL_EXPIRED"
        report = compare(conn, NOW, LEARNING, RR_POLICY, 12)
        assert report["after"]["SCALP"]["registered"] == 1
        assert report["before"] == {}


def test_registration_rechecks_budget_and_does_not_trust_preview(tmp_path):
    s = signal(1)
    s.entry_evidence.update(feasible=True, minimum=0.)
    store = LearningStore(str(tmp_path / "paper.db"))
    _, result = register(store, s)
    assert result["registered"] == 0 and result["rejected_rr"] == 1
    with store._connect() as conn:
        payload = json.loads(conn.execute("SELECT snapshot_json FROM paper_rr_opportunities").fetchone()[0])
        assert payload["entry_evidence"]["minimum"] == 1.2


def test_refresh_recomputes_without_mutating_wave(monkeypatch):
    old = signal(1, wide=True)
    old.data_as_of_ms = NOW-360_000
    old.candle_close_ms["1m"] -= 360_000
    result = Obj(per_tf={"1h": Obj(event_time_ms=NOW-3_600_000)}, as_of_ms=NOW-900_000)
    bundle = Obj(ohlcv={"1h": frame(60)})
    collector = Obj(get_server_time_ms=AsyncMock(return_value=NOW+5000),
                    fetch_fine_timeframes=AsyncMock(return_value={f"{m}m": frame(m) for m in [1, 5, 15]}))
    monkeypatch.setattr(scalp_refresh, "evaluate_scalp_signal", lambda *a: signal(1, wide=True))
    def refresh():
        return asyncio.run(scalp_refresh.refresh_shortlist(collector, [old], {SYMBOL: result}, {SYMBOL: bundle}))
    signals, ta, bundles, counts = refresh()
    assert counts["reconfirmed"] == 1 and signals[0].data_as_of_ms == NOW+5000
    assert ta[SYMBOL].as_of_ms == NOW and result.as_of_ms == NOW-900_000
    assert "1m" in bundles[SYMBOL].ohlcv and "1m" not in bundle.ohlcv
    assert old.candle_close_ms["1m"] == NOW-360_000
    monkeypatch.setattr(scalp_refresh, "evaluate_scalp_signal", lambda *a: None)
    assert refresh()[3]["lost_confirmation"] == 1
    collector.fetch_fine_timeframes.return_value = {"1m": frame(1)}
    assert refresh()[3]["missing_closed_bar"] == 1


@pytest.mark.parametrize("d", [1, -1])
def test_real_spread_rechecks_the_price_limit_before_a_quote_fill(tmp_path, d):
    store = LearningStore(str(tmp_path / "paper.db"))
    s = signal(d, wide=True)
    s.trade_plan.take_profit = 100 + d*2.72
    prepare_scalp(s, None, None, NOW, policy=RR_POLICY)
    tracker, result = register(store, s)
    assert result["registered"] == 1
    def tick(spread, seq):
        price = 100 - d*.002
        quote = {"bid": price - (spread if d == 1 else 0), "ask": price + (spread if d == -1 else 0),
                 "bid_qty": 100., "ask_qty": 100., "event_ms": NOW+seq, "update_id": seq, "source": "book_ws"}
        return tracker.update_with_live_prices({SYMBOL: quote}, now_ms=NOW+seq)
    assert tick(.08, 1)["entry_blocks"][0]["reason"] == "net_rr_at_quote"
    assert tick(.01, 2)["filled"] == 1


@pytest.mark.parametrize("d", [1, -1])
def test_book_walk_stops_at_approved_edge(tmp_path, monkeypatch, d):
    from learning.tracking import live_matching
    from tests.test_book_walk_entry import LADDER
    store = LearningStore(str(tmp_path / "paper.db"))
    s = signal(d, wide=True)
    prepare_scalp(s, None, None, NOW, policy=RR_POLICY)
    tracker, result = register(store, s)
    assert result["registered"] == 1
    with store._connect() as conn:
        conn.execute("UPDATE paper_trades SET depth_ladder_json=?, order_book_observed_at_ms=?",
                     (json.dumps(LADDER), NOW))
    captured = []
    original = live_matching.walkable_depth_notional
    def observe(*args):
        captured.append(args[-1])
        return original(*args)
    monkeypatch.setattr(live_matching, "walkable_depth_notional", observe)
    quote = dict(bid=99.99, ask=100.01, bid_qty=.001, ask_qty=.001,
                 event_ms=NOW+1, update_id=1, source="book_ws")
    assert tracker.update_with_live_prices({SYMBOL: quote}, now_ms=NOW+1)["filled"] == 1
    assert captured[0] == pytest.approx(.04 / (100+d*.01) * 10_000)
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM paper_trades").fetchone()
        assert row["entry_low"] <= row["actual_entry_price"] <= row["entry_high"]


def test_split_replay_uses_complete_paired_candles_and_never_modifies_db(tmp_path):
    import sqlite3
    from tests.test_rr_guard_replay import START, _database
    path = _database(tmp_path)
    with sqlite3.connect(path) as conn:
        for key in ("entry_touch_time_ms", "fill_time_ms", "status", "net_r",
                    "decision_snapshot_version", "decision_spread_bps", "decision_funding_cost_pct"):
            conn.execute(f"ALTER TABLE paper_trades ADD COLUMN {key}")
        conn.execute("""UPDATE paper_trades SET strategy_type='WAVE', decision_snapshot_version=1,
                     decision_spread_bps=2., decision_funding_cost_pct=0.""")
        conn.commit()
        conn.execute("PRAGMA query_only=ON")
        report = compare(conn, START+86_400_000, LEARNING, RR_POLICY, 12)
        first = report["before"]["WAVE"]["comparison"]
        assert first["replay_status"] == "paired"
        assert first["eligible_zones"]["fixed"] == 0
        assert first["replay"]["adaptive"]["fills"] == 1
        assert first["replay"]["adaptive_exit_only"]["fills"] == 1
        assert report["after"]["WAVE"]["comparison"]["replay"]["adaptive"]["refused"] == 1
        conn.execute("PRAGMA query_only=OFF")
        conn.execute("CREATE TABLE funding_rates(funding_rate)")
        conn.execute("CREATE TABLE contract_lifecycle(symbol)")
        conn.execute("PRAGMA query_only=ON")
        summary = compare(conn, START+86_400_000, LEARNING, RR_POLICY, 12)["before"]["WAVE"]["comparison"]
        assert summary["replay_status"] == "missing_funding_schedule"
        assert summary["replay"] is None
        assert summary["fills_before_settlement"]["adaptive"] == 1


@pytest.mark.parametrize("d", [1, -1])
def test_wave_bias_is_signed_symmetric_and_abstains_on_stale_data(d):
    from market.technical import TimeframeSignal
    from scoring.entry_direction import entry_rank, price_bias
    def tf(name, minutes, direction):
        return TimeframeSignal(timeframe=name, event_time_ms=NOW-minutes*60_000, close=100+4*direction,
                               ema20=100+3*direction, ema50=100+direction, ema200=100,
                               votes={"rsi": direction}, macd_hist=direction, rsi=50+direction*25,
                               roc=direction, donchian_breakout=direction)
    ta = Obj(as_of_ms=NOW, per_tf={"15m": tf("15m", 15, d), "1h": tf("1h", 60, d)})
    bias = price_bias(ta)
    assert 0 < d*bias <= 1
    assert ta.per_tf["1h"].votes == {"rsi": d}
    ta.per_tf["1h"] = tf("1h", 60, -d)
    assert price_bias(ta) == 0.
    ta.per_tf["1h"].event_time_ms -= 3_600_000
    assert price_bias(ta) is None
    ta.per_tf["1h"].event_time_ms = NOW
    assert price_bias(ta) is None
    plan = _plan(100., 100-2*d, 100+3*d, .1, "LONG" if d == 1 else "SHORT")
    score = _score(plan)
    score.entry_price_bias, score.setup_score = bias, 75.1
    opposing = replace(score, entry_price_bias=-bias, setup_score=75.8)
    assert entry_rank(opposing) > entry_rank(score)
    plan.effective_partial_r = 1.4
    assert entry_rank(opposing, use_bias=False) > entry_rank(score, use_bias=False)
    assert entry_rank(opposing, use_bias=True) < entry_rank(score, use_bias=True)
    assert entry_rank(replace(opposing, setup_score=76.1), use_bias=True) > entry_rank(score, use_bias=True)
