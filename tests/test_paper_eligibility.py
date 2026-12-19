"""PAPER entry quality, decision clocks and paired replay. No live data required."""
import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from config import LEARNING, PAPER_PORTFOLIO
from learning.evaluation.entry_periods import compare
from learning.execution import rr_guard
from learning.paper_trade_tracker import PaperTradeTracker
from learning.research.rr_factorial import factorial
from learning.research.rr_guard_replay import replay
from scanner import scalp_refresh
from learning.store import LearningStore
from scoring import setup_finalizer
from scoring.entry_direction import entry_rank
from tests.contract_rules import for_contract, known_rule
from tests.test_entry_quality import ADAPTIVE, FIXED, NOW, SYMBOL, frame, signal
from tests.test_rr_guard import RR_POLICY, _plan, _score
from tests.test_rr_guard_replay import START, _database

EXIT_ONLY = replace(ADAPTIVE, policy_version="rr-adaptive-exit-v1")
IV = 900_000


def tracker_at(tmp_path, policy=RR_POLICY, **config):
    return PaperTradeTracker(LearningStore(str(tmp_path / "paper.db")), policy=policy,
                             portfolio_config=replace(PAPER_PORTFOLIO, **config))


def test_policy_warning_only_for_incompatible_fixed_partial():
    assert "1.15R" in FIXED.partial_warning(1.5)
    assert not FIXED.partial_warning(2.)
    assert not replace(FIXED, min_net_risk_reward=0.).partial_warning(1.5)
    for policy in (RR_POLICY, EXIT_ONLY, ADAPTIVE):
        policy.validate()
        assert not policy.partial_warning(1.5)
    with pytest.raises(ValueError):
        replace(EXIT_ONLY, partial_tp_fraction=1).validate()
    for invalid in (-.001, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            replace(FIXED, wave_min_zone_atr=invalid).validate()


@pytest.mark.parametrize("d", (1, -1))
def test_narrow_clipped_zone_has_its_own_first_decision(tmp_path, monkeypatch, d):
    side = "LONG" if d > 0 else "SHORT"
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", RR_POLICY)
    plan = _plan(100., 100-2*d, 100+2.5*d, .15, side)
    score = setup_finalizer.finalize_setup_score(_score(plan), None)
    assert not score.actionable and plan.rr_zone_clipped
    assert 0 < plan.entry_high-plan.entry_low < .1
    assert plan.net_rr1_worst_fill >= 1.2-1e-9
    assert score.setup_rejection_reasons == ["zone_too_narrow"]
    assert (plan.stop_loss, plan.take_profit_1) == (100-2*d, 100+2.5*d)
    paper = tracker_at(tmp_path)
    monkeypatch.setattr("learning.tracking.setup_registration._now_ms", lambda: NOW+1)
    args = dict(exchange="binance", setups=[], rr_candidates=[score], strategy_version="test",
                timeframe="15m", ta_by_symbol={score.symbol: Obj(as_of_ms=NOW)})
    with closing(paper.store):
        assert paper.register_setups(**args)["rr_capture"]["rejected_width"] == 1
        assert paper.register_setups(**args)["rr_capture"]["repeated"] == 1
        with paper.store._connect() as db:
            stats = compare(db, NOW, LEARNING, RR_POLICY, 12)
            assert stats["after"] == {}
            decisions = stats["first_decisions"]["after"]["WAVE"]
            assert decisions["outcomes"] == {"rejected_width": 1}
            assert decisions["reasons"] == {"zone_too_narrow": 1}
            snap = json.loads(db.execute("SELECT snapshot_json FROM paper_rr_opportunities").fetchone()[0])
            assert snap["atr"] == 1 and snap["min_zone_atr"] == .1 and not snap["guard_ok"]
        bars = pd.DataFrame([[99.5, 101., 99., 100.5, 10.]] * 48,
                            index=pd.to_datetime([NOW+i*IV for i in range(48)], unit="ms", utc=True),
                            columns=["open", "high", "low", "close", "volume"])
        paper.store.append_bars("binance", score.symbol, "15m", bars)
        with paper.store._connect() as db:
            group, = factorial(db, None, None)["cohorts"].values()
            for key in ("C", "D"):
                assert group["arms"][key]["outcomes"] == {"REFUSED_WIDTH": 1}
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", replace(RR_POLICY, wave_min_zone_atr=0.))
    assert setup_finalizer.apply_rr_guard(_plan(100., 100-2*d, 100+2.5*d, .15, side))


def test_width_boundary_uses_full_width_at_quote_scale():
    for scale in (1., 1e-8, 1e5):
        assert not rr_guard.wave_width_rejection(100*scale, 100.1*scale, scale, .1)
        assert rr_guard.wave_width_rejection(100*scale, 100.099*scale, scale, .1) == "zone_too_narrow"
    assert rr_guard.wave_width_rejection(1, 2, 0., .1) == "invalid_zone_atr"
    assert rr_guard.wave_width_rejection(1, 2, None, .1) == "invalid_zone_atr"
    assert not rr_guard.wave_width_rejection(1, 2, None, 0.)


@pytest.mark.parametrize("d", (1, -1))
def test_exit_only_locks_trigger_without_direction_ranking(tmp_path, monkeypatch, d):
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", EXIT_ONLY)
    plan = _plan(100, 100-2*d, 100+3*d, .15, "LONG" if d > 0 else "SHORT")
    score = setup_finalizer.finalize_setup_score(_score(plan), None)
    assert score.actionable and plan.effective_partial_r > .8
    score.entry_price_bias = d
    assert entry_rank(score, use_bias=True) == entry_rank(score, use_bias=False)
    paper = tracker_at(tmp_path, EXIT_ONLY)
    with closing(paper.store):
        paper.register_setups(exchange="binance", setups=[score], strategy_version="trial",
                              ta_by_symbol={score.symbol: Obj(as_of_ms=NOW)})
        with paper.store._connect() as db:
            trade = db.execute("SELECT * FROM paper_trades").fetchone()
            restored = paper._policy_for_trade(trade)
            assert restored.partial_tp_r == plan.effective_partial_r
            assert restored.policy_version == "rr-adaptive-exit-v1"


def test_partial_factorial_uses_captured_gate_and_separates_configs(tmp_path, monkeypatch):
    monkeypatch.setattr("learning.tracking.setup_registration._now_ms", lambda: NOW+1)
    paper = tracker_at(tmp_path, FIXED)
    with closing(paper.store):
        for policy in (FIXED, RR_POLICY):
            monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", policy)
            paper.policy = policy
            score = setup_finalizer.finalize_setup_score(_score(_plan(100, 98, 103, .15)), None)
            assert score.actionable == (policy == RR_POLICY)
            paper.register_setups(exchange="binance", setups=[], timeframe="15m", strategy_version="study",
                                  rr_candidates=[score], ta_by_symbol={score.symbol: Obj(as_of_ms=NOW)})
        with paper.store._connect() as db:
            # Older snapshots have no width field. Both periods still need complete candles.
            db.execute("""UPDATE paper_rr_opportunities SET snapshot_json=json_remove(snapshot_json, '$.min_zone_atr')
                          WHERE policy_version='confirmed-partial-v1'""")
            db.execute("""UPDATE paper_rr_opportunities SET snapshot_json=json_set(snapshot_json,
                          '$.decision_spread_bps', 2.0) WHERE policy_version='confirmed-partial-v1'""")
            early = factorial(db, None, None)
            assert early["skipped"] == {"incomplete_bars": 2}
            diagnostics = {g["config"]["policy_version"]: g["counts"] for g in early["gate_diagnostics"].values()}
            assert diagnostics[FIXED.policy_version] == dict(observed=1, compared=1, **{
                "fixed.net_rr_worst_fill": 1, "adaptive.eligible": 1, "full.eligible": 1})
            assert diagnostics[RR_POLICY.policy_version] == {"observed": 1, "missing_cost": 1}
        bars = pd.DataFrame([[99.5, 101., 99., 100.5, 10.]] * 48,
                            index=pd.to_datetime([NOW+i*IV for i in range(48)], unit="ms", utc=True),
                            columns=["open", "high", "low", "close", "volume"])
        paper.store.append_bars("binance", score.symbol, "15m", bars)
        with paper.store._connect() as db:
            report = factorial(db, None, None)
            assert report["status"] == "descriptive_only" and len(report["cohorts"]) == 2
            cohorts = {g["config"]["policy_version"]: g for g in report["cohorts"].values()}
            for policy, refused in [(FIXED, 1), (RR_POLICY, 0)]:
                group = cohorts[policy.policy_version]
                assert [group["arms"][k]["refused"] for k in "ABCD"] == [0, 0, refused, refused]
                assert {v["signals"] for v in group["arms"].values()} == {1}
                assert group["config"]["min_zone_atr"] == (.1 if policy == RR_POLICY else 0)
            db.execute("DROP TABLE bars")
            compact = replay(db, learning=LEARNING, lifecycle=FIXED, min_net_rr=1.2)
            assert compact["factorial"]["skipped"] == {"missing_bars": 2}
            assert compact["factorial"]["gate_diagnostics"] == early["gate_diagnostics"]
            db.execute("UPDATE paper_rr_opportunities SET signal_decided_at_ms=signal_time_ms-1")
            assert factorial(db, None, None)["skipped"] == {"invalid_clock": 2}


def test_readonly_floor_comparison_keeps_denominator_and_original_arm(tmp_path):
    with closing(sqlite3.connect(_database(tmp_path))) as conn:
        for key in ("entry_touch_time_ms", "fill_time_ms", "status", "net_r", "atr_at_signal",
                    "decision_snapshot_version", "decision_spread_bps", "decision_funding_cost_pct"):
            conn.execute(f"ALTER TABLE paper_trades ADD COLUMN {key}")
        conn.execute("""UPDATE paper_trades SET strategy_type='WAVE', decision_snapshot_version=1,
                     decision_spread_bps=2., decision_funding_cost_pct=0., atr_at_signal=3 WHERE paper_trade_id='A'""")
        conn.execute("""UPDATE paper_trades SET strategy_type='WAVE', decision_snapshot_version=1,
                     decision_spread_bps=2., decision_funding_cost_pct=0. WHERE paper_trade_id='B'""")
        conn.commit()
        conn.execute("PRAGMA query_only=ON")
        data = compare(conn, START, LEARNING, RR_POLICY, 12)["after"]["WAVE"]["comparison"]
        floor = data["width_comparison"]
        assert data["replay"]["adaptive"]["signals"] == 2
        assert floor["missing_atr"] == 1
        assert floor["without_floor"]["adaptive"]["fills"] == 1
        assert floor["with_floor"]["adaptive"]["fills"] == 0
        assert floor["with_floor"]["adaptive"]["signals"] == 1
        assert floor["with_floor"]["adaptive"]["outcomes"] == {"REFUSED_WIDTH": 1}
        assert floor["with_floor"]["adaptive"]["net_r_per_signal"] == 0


def register(paper, d, *, s=None, **fields):
    s = s or signal(d, wide=True)
    limits = dict(contract_size=1, price_tick=.01, min_quantity=.001, quantity_step=.001, min_notional=5.)
    rules = for_contract(known_rule(**{**limits, **fields}), SYMBOL)
    return paper.register_scalp_setups(exchange="binance", scalp_signals=[s], now_ms=NOW,
                                       universe={SYMBOL: Obj(execution_rules=rules, max_leverage=20, ohlcv={})},
                                       ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)})


def quote(paper, seq, *, quantity=1., mid=100., delay=None):
    stamp = NOW + (seq if delay is None else delay)
    return paper.update_with_live_prices({SYMBOL: dict(bid=mid-.01, ask=mid+.01, bid_qty=quantity,
                                                       ask_qty=quantity, event_ms=stamp, update_id=seq,
                                                       source="book_ws")}, now_ms=stamp)


@pytest.mark.parametrize("d", (1, -1))
def test_scalp_intersection_recentres_on_a_single_legal_tick(tmp_path, d):
    paper = tracker_at(tmp_path)
    s = signal(d, wide=True)
    s.entry_evidence.update(original=(99.85, 100.15, 100.), feasible=True)
    s.trade_plan.entry_low, s.trade_plan.entry_high = (99.941, 99.959) if d == 1 else (100.041, 100.059)
    with closing(paper.store):
        result = register(paper, d, s=s)
        expected = 100 - d*.05
        assert result["new_setups"][0]["entry"] == expected
        with paper.store._connect() as db:
            row = db.execute("SELECT * FROM paper_trades").fetchone()
            assert row["entry_low"] == row["planned_entry"] == row["entry_high"] == expected
            assert row["current_price_at_signal"] == 100.
            snap = json.loads(db.execute("SELECT snapshot_json FROM paper_rr_opportunities").fetchone()[0])
            assert snap["after_guard"] == [expected]*3
            assert db.execute("SELECT price FROM paper_trade_events").fetchone()[0] == expected
            group = compare(db, NOW, LEARNING, RR_POLICY, 12)["after"]["SCALP"]
            assert group["centres_by_snapshot"] == {"2": {"checked": 1, "outside": 0}}
            assert group["price_grid"] == dict(executable=1, no_executable_tick=0, unknown_tick=0)
            # An old off-grid zone is still visible. Audit must not rewrite it.
            db.execute("UPDATE paper_trades SET entry_low=99.941, entry_high=99.949")
            assert compare(db, NOW, LEARNING, RR_POLICY, 12)["after"]["SCALP"]["price_grid"]["no_executable_tick"] == 1
            db.execute("UPDATE paper_trades SET exchange_rules_json='{}'")
            assert compare(db, NOW, LEARNING, RR_POLICY, 12)["after"]["SCALP"]["price_grid"]["unknown_tick"] == 1


def test_scalp_intersection_rejects_empty_price_grid(tmp_path):
    paper = tracker_at(tmp_path)
    s = signal(1, wide=True)
    s.entry_evidence.update(original=(99.85, 100.15, 100.), feasible=True)
    s.trade_plan.entry_low, s.trade_plan.entry_high = 99.941, 99.949
    with closing(paper.store):
        result = register(paper, 1, s=s)
        assert result["registered"] == result["rejected_rr"] == 0
        assert result["rejected_exchange_rules"] == 1
        with paper.store._connect() as db:
            assert db.execute("SELECT reason FROM paper_rr_opportunities").fetchone()[0] == "no_executable_tick"


@pytest.mark.parametrize("d", (1, -1))
@pytest.mark.parametrize("limits,reason", [
    (dict(min_notional=500), "below_min_notional"),
    (dict(min_quantity=2), "below_min_quantity"),
    (dict(quantity_step=1, contract_size=10), "quantity_rounds_to_zero"),
    (dict(max_quantity=.001), "below_min_notional"),
])
def test_exchange_preflight_preserves_refusals_without_reserving_money(tmp_path, d, limits, reason):
    paper = tracker_at(tmp_path)
    with closing(paper.store):
        result = register(paper, d, **limits)
        assert result["registered"] == 0 and result["rejected_exchange_rules"] == 1
        with paper.store._connect() as db:
            for table in ("paper_trades", "paper_portfolio_positions", "paper_trade_events"):
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
            for table in ("paper_signal_decisions", "paper_rr_opportunities"):
                assert tuple(db.execute(f"SELECT outcome,reason FROM {table}").fetchone()) == (
                    "rejected_exchange_rules", reason)
            data = compare(db, NOW, LEARNING, RR_POLICY, 12)
            assert data["first_decisions"]["after"]["SCALP"]["reasons"] == {reason: 1}


@pytest.mark.parametrize("d", (1, -1))
def test_wait_for_depth_then_fund_once_within_risk(tmp_path, d):
    paper = tracker_at(tmp_path)
    with closing(paper.store):
        assert register(paper, d)["capital_pending_quote"] == 1
        assert quote(paper, 1, quantity=None)["filled"] == 0
        assert quote(paper, 2)["entry_blocks"][0]["reason"] == "below_min_notional"
        assert quote(paper, 2, quantity=500.)["rejected_quotes"] == 1
        with paper.store._connect() as db:
            row = db.execute("SELECT status, fill_time_ms, entry_touch_time_ms FROM paper_trades").fetchone()
            assert tuple(row) == ("WAIT_ENTRY", None, None)
            assert not db.execute("SELECT 1 FROM paper_portfolio_positions").fetchone()
            assert db.execute("SELECT COUNT(*) FROM paper_trade_events WHERE event_type='ENTRY_DEPTH_WAIT'").fetchone()[0] == 1
        assert quote(paper, 3, quantity=500.)["filled"] == 1
        with paper.store._connect() as db:
            positions = db.execute("SELECT * FROM paper_portfolio_positions").fetchall()
            assert len(positions) == 1 and positions[0]["allocation_status"] == "OPEN"
            assert 0 < positions[0]["actual_risk_usdt"] <= 1.
            stats = compare(db, NOW, LEARNING, RR_POLICY, 12)["after"]["SCALP"]
            assert stats["depth_wait"] == dict(intents=1, filled=1, funded=1, expired=0)


@pytest.mark.parametrize("mid,delay", [(97., 3), (104., 3), (100., 3_600_000)])
def test_depth_wait_does_not_extend_or_revive_invalidated_plan(tmp_path, mid, delay):
    paper = tracker_at(tmp_path)
    with closing(paper.store):
        assert register(paper, 1)["registered"] == 1
        assert quote(paper, 1)["filled"] == 0
        assert quote(paper, 2, mid=mid, delay=delay, quantity=300.)["filled"] == 0
        with paper.store._connect() as db:
            assert db.execute("SELECT status FROM paper_trades").fetchone()[0] == "NO_FILL_EXPIRED"
            assert not db.execute("SELECT 1 FROM paper_portfolio_positions").fetchone()


def test_future_rule_never_proves_impossibility(tmp_path):
    paper = tracker_at(tmp_path)
    with closing(paper.store):
        result = register(paper, 1, min_notional=500., received_ms=NOW+1)
        assert result["capital_unverified"] == result["registered"] == 1
        assert quote(paper, 1, quantity=300.)["filled"] == 1
        with paper.store._connect() as db:
            row = db.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()
            assert row[0] == "RESEARCH_ONLY_MISSING_INPUTS"


def test_preflight_opt_out_preserves_legacy_match(tmp_path):
    paper = tracker_at(tmp_path, scalp_capital_preflight=False)
    with closing(paper.store):
        assert register(paper, 1, min_notional=500.)["registered"] == 1
        assert quote(paper, 1)["filled"] == 1
        with paper.store._connect() as db:
            assert db.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()[0] == "REJECTED_EXCHANGE_RULES"


def test_refresh_when_data_cutoff_is_recent_but_1m_was_already_stale(monkeypatch):
    old = signal(1, wide=True)
    old.data_as_of_ms = NOW+5000
    old.candle_close_ms["1m"] = NOW-60_000
    result = Obj(per_tf={"1h": Obj(event_time_ms=NOW-3_600_000)}, as_of_ms=NOW)
    bundle = Obj(ohlcv={"1h": frame(60)})
    collector = Obj(get_server_time_ms=AsyncMock(return_value=NOW+7000),
                    fetch_fine_timeframes=AsyncMock(return_value={f"{m}m": frame(m) for m in [1, 5, 15]}))
    monkeypatch.setattr(scalp_refresh, "evaluate_scalp_signal", lambda *a: signal(1, wide=True))
    signals, _, _, counts = asyncio.run(
        scalp_refresh.refresh_shortlist(collector, [old], {SYMBOL: result}, {SYMBOL: bundle}))
    assert counts["reconfirmed"] == 1
    assert signals[0].candle_close_ms["1m"] == NOW
    assert old.candle_close_ms["1m"] == NOW-60_000
    collector.fetch_fine_timeframes.assert_awaited_once()


def test_invalid_grid_never_results_in_a_paper_fill(tmp_path):
    paper = tracker_at(tmp_path)
    with closing(paper.store):
        result = register(paper, 1, price_tick=-.01)
        assert result["registered"] == 0 and result["invalid"] == 1
        with paper.store._connect() as db:
            assert db.execute("SELECT reason FROM paper_signal_decisions").fetchone()[0] == "invalid_price_tick"
