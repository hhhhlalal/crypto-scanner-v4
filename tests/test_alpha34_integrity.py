"""Independent, synthetic PAPER regressions. No exchange or source database."""
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace as Obj

import pytest

from config import LEARNING
from learning.evaluation.rr_audit import audit
from learning.paper_trade_tracker import PaperTradeTracker
from learning.research.rr_guard_replay import replay
from learning.store import LearningStore
from learning.wave_lab import run
from tests.test_p05_partial_quantity import _trade, _quote
from tests.test_rr_guard import RR_POLICY, _plan, _score
from tests.test_rr_guard_replay import _database
from tests.test_vps_snapshot import scan, bars, NOW, GRACE, IV


def paper(tmp_path):
    return PaperTradeTracker(LearningStore(str(tmp_path / "paper.db")), policy=RR_POLICY)


def wave(tmp_path):
    return run(tmp_path / "paper.db", strategy="swing-v1", policy=RR_POLICY.policy_version,
               variants=["E0"], as_of_ms=NOW + 100 * IV)


def test_closed_only_and_cash_triangle(tmp_path):
    tracker = paper(tmp_path)
    with closing(tracker.store):
        scan(tracker, NOW + GRACE, NOW + 5000)
        bars(tracker, 4)
        with tracker.store._connect() as db:
            report = audit(db, min_net_rr=1.2)
            assert report["groups"]["all"]["trades"] == 0
            assert report["unresolved_fills"] == {"OPEN": 1}
        bars(tracker, 60)
    result = wave(tmp_path)
    assert not result["parity"]["discrepancies"]
    assert result["coverage"]["source_ledger"]["closed_checked"] == 1
    assert result["parity"]["cash"]["matched"] == 1
    with closing(sqlite3.connect(tmp_path / "paper.db")) as db, db:
        db.execute("UPDATE paper_portfolio_positions SET net_pnl_usdt=net_pnl_usdt+7")
    result = wave(tmp_path)
    assert result["coverage"]["source_ledger"]["status"] == "unverified"
    assert result["coverage"]["source_ledger"]["position_differences"] == 1
    assert result["parity"]["cash"]["pnl_differences"] == 1
    assert (result["parity"]["cash"]["examples"][0]["paper_trade_id"]
            == result["coverage"]["source_ledger"]["examples"][0]["paper_trade_id"])
    assert {"source_ledger", "cash_parity"} <= set(result["blockers"])


def test_exit_fields_are_part_of_parity(tmp_path):
    tracker = paper(tmp_path)
    with closing(tracker.store):
        scan(tracker, NOW + GRACE, NOW + 5000)
        bars(tracker, 60)
        with tracker.store._connect() as db:
            db.execute("UPDATE paper_trades SET exit_time_ms=exit_time_ms+1,exit_price=exit_price+2,gross_r=gross_r+0.5")
    assert wave(tmp_path)["parity"]["discrepancies"] == {"exit_price": 1, "exit_time_ms": 1, "gross_r": 1}


def rerun(db):
    return replay(db, learning=LEARNING, lifecycle=RR_POLICY, min_net_rr=1.2)


def test_decision_is_independent_of_terminal_funding_and_spread(tmp_path):
    with closing(sqlite3.connect(_database(tmp_path))) as db:
        db.execute("DELETE FROM paper_trades WHERE paper_trade_id='B'")
        for column in ("funding_cost_pct", "spread_bps_at_signal", "decision_funding_cost_pct",
                       "decision_spread_bps", "decision_snapshot_version"):
            db.execute(f"ALTER TABLE paper_trades ADD COLUMN {column}")
        db.execute("UPDATE paper_trades SET decision_snapshot_version=1,decision_spread_bps=1,decision_funding_cost_pct=0")
        first = rerun(db)
        assert first["all"]["rr_guard"]["fills"] == 1
        db.execute("UPDATE paper_trades SET funding_cost_pct=0.25,spread_bps_at_signal=120")
        assert first == rerun(db)
        db.execute("UPDATE paper_trades SET decision_funding_cost_pct=0.25")
        assert rerun(db)["all"]["rr_guard"]["refused"] == 1


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_scalp_keeps_valid_centre_and_never_uses_candle_tp(tmp_path, side, d):
    tracker = paper(tmp_path)
    plan = Obj(side=side, entry=100., entry_low=99.8, entry_high=100.2, stop_loss=100-d,
               take_profit=100+1.35*d, take_profit_2=100+4*d, risk_reward=1.35, basis="synthetic")
    symbol = "AAA/USDT:USDT"
    with closing(tracker.store):
        result = tracker.register_scalp_setups(
            exchange="binance", now_ms=NOW,
            scalp_signals=[Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)],
            ta_by_symbol={symbol: Obj(as_of_ms=NOW)})
        assert result["registered"] == 1
        row, _ = _trade(tracker)
        assert row["entry_low"] <= row["planned_entry"] <= row["entry_high"]
        assert row["planned_entry"] == pytest.approx((row["entry_low"]+row["entry_high"])/2)
        _quote(tracker, symbol, 100-.11*d, 1, d)
        _quote(tracker, symbol, plan.take_profit, 301, d)
        trade, _ = _trade(tracker)
        assert trade["status"] == "TP1" and trade["gross_r"] > 1.5
        with tracker.store._connect() as db:
            report = rerun(db)
            assert report["skipped"]["quote_execution"] == 1
            assert report["all"]["registered"]["signals"] == 0
            assert report["quote_execution"]["closed"] == 1


@pytest.mark.parametrize("rate", [0.001, -0.001])
def test_realized_settlement_after_partial_only_charges_remainder(tmp_path, rate):
    from tests.test_rr_guard_replay import START, STEP

    with closing(sqlite3.connect(_database(tmp_path))) as db:
        db.execute("DELETE FROM paper_trades WHERE paper_trade_id='B'")
        db.execute("CREATE TABLE funding_rates(exchange, symbol, funding_time_ms, funding_rate)")
        db.execute("INSERT INTO funding_rates VALUES('binance','AAA/USDT',?,?)",
                   (START + 3 * STEP + STEP // 2, rate))
        result = rerun(db)
        assert result["factorial"]["status"] == "no_pre_guard_data"
        arms = result["all"]
        assert arms["registered"]["funding"] == {"measured": 1}
        assert arms["registered"]["funding_pct_sum"] == pytest.approx(50 * rate)
        assert arms["rr_guard"]["funding_pct_sum"] == pytest.approx(100 * rate)
        # Future settlement data can change net PnL but not the entry decision.
        db.execute("UPDATE funding_rates SET funding_time_ms=funding_time_ms+100000000")
        gap = rerun(db)
        assert gap["skipped"]["funding_gap_or_conflict"] == 1
        assert gap["all"]["paired"]["signals"] == 0


def test_pre_guard_capture_and_factorial_on_all_candidates(monkeypatch, tmp_path):
    from scoring.setup_finalizer import finalize_setup_score
    import pandas as pd

    monkeypatch.setattr("scoring.setup_finalizer.TRADE_LIFECYCLE", RR_POLICY)
    monkeypatch.setattr("learning.tracking.setup_registration._now_ms", lambda: NOW + 5_000)
    tracker = paper(tmp_path)
    rejected = finalize_setup_score(_score(_plan(100, 98, 102.1, .02)), None)
    selected = finalize_setup_score(_score(_plan(100, 98, 102.5, .30)), None)
    selected.symbol = "SECOND/USDT"
    assert not rejected.actionable and selected.actionable
    scores = [rejected, selected]
    opts = dict(exchange="binance", setups=[selected], rr_candidates=scores, strategy_version="swing-v1",
                timeframe="15m", ta_by_symbol={s.symbol: Obj(as_of_ms=NOW) for s in scores})
    with closing(tracker.store):
        first = tracker.register_setups(**opts)
        assert first["registered"] == 1 and first["rr_capture"]["captured"] == 2
        rejected.rr_snapshot["stop_loss"] = 90.0
        assert tracker.register_setups(**opts)["rr_capture"]["repeated"] == 2
        with tracker.store._connect() as db:
            rows = {r["symbol"]: dict(r) for r in db.execute("SELECT * FROM paper_rr_opportunities")}
            assert rows[rejected.symbol]["outcome"] == "rejected_rr"
            assert json.loads(rows[rejected.symbol]["snapshot_json"])["stop_loss"] == 98
            assert rows[selected.symbol]["intent_id"] == first["new_setups"][0]["paper_trade_id"]
            clipped = json.loads(rows[selected.symbol]["snapshot_json"])
            assert clipped["original"] != clipped["after_guard"]
            assert rerun(db)["factorial"]["skipped"]["incomplete_bars"] == 2
        frame = pd.DataFrame([[99.5, 101., 99., 100.5, 10.]] * 48,
                             index=pd.to_datetime([NOW+i*IV for i in range(48)], unit="ms", utc=True),
                             columns=["open", "high", "low", "close", "volume"])
        for score in scores:
            tracker.store.append_bars("binance", score.symbol, "15m", frame)
        with tracker.store._connect() as db:
            report = rerun(db)["factorial"]
            assert report["observed"] == 2 and report["registration"] == {"registered": 1, "rejected_rr": 1}
            assert report["wave_trade_status"] == {"not_registered": 1, "WAIT_ENTRY": 1}
            assert report["wave_allocation"] == {"no_position": 2}
            assert report["missing"]["best_bid"] == 2
            group, = report["cohorts"].values()
            assert {v["signals"] for v in group["arms"].values()} == {2}
            assert [group["arms"][k]["refused"] for k in "ABCD"] == [0, 0, 1, 1]
            assert group["effects"]["combined"]["ci95"] is None
            assert group["effects"]["gate_full"]["signals"] == 2


def test_lock_snapshot_before_nonempty_holdout(tmp_path):
    from learning.trade_optimizer import run as optimize

    tracker = paper(tmp_path)
    path = tmp_path / "paper.db"
    with closing(tracker.store):
        for i in (0, 96):
            t = NOW + i * IV
            scan(tracker, t + GRACE, t + 5000, close=t, feature=t)
            bars(tracker, i + 60)
    opts = dict(strategy="swing-v1", policy=RR_POLICY.policy_version, as_of_ms=NOW + 200 * IV)
    lab = run(path, variants=["E0"], **opts)
    with pytest.raises(ValueError, match="expect-split"):
        run(path, **opts, variants=["E0"], holdout=True)
    held = run(path, **opts, variants=["E0"], holdout=True, expect_split=lab["split"]["sha256"])
    assert held["mode"] == "holdout" and held["split"]["reserved"] == 1
    development = optimize(path, **opts)
    split = development["split"]
    assert split["development"] == split["reserved"] == 1
    assert "development_only" in development["evidence"]["reasons"]
    with pytest.raises(ValueError, match="expect-split"):
        optimize(path, **opts, holdout=True)
    opts.update(holdout=True, expect_split=split["sha256"])
    test = optimize(path, **opts)
    assert test["split"]["locked"] and test["evidence"]["status"] == "inconclusive"
    with pytest.raises(ValueError, match="Split mismatch"):
        optimize(path, **opts, daily_cost_usdt=0.01)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE paper_trades SET gross_r=gross_r+0.01")
    with pytest.raises(ValueError, match="Split mismatch"):
        optimize(path, **opts)


@pytest.mark.parametrize("latency,filled", [(0, 1), (50, 0)])
def test_quote_replay_respects_latency_and_full_exit(tmp_path, latency, filled):
    from learning.scalp_replay import forward_report, replay_events

    tracker = paper(tmp_path)
    shared = dict(symbol="BTC/USDT")
    events = [
        dict(shared, kind="setup", received_ms=NOW, confirmed=True,
             plan=dict(side="LONG", entry=100, entry_low=99.9, entry_high=100.1, stop_loss=99,
                       take_profit=102, take_profit_2=104, risk_reward=2, basis="replay")),
        dict(shared, kind="quote", event_ms=NOW+2, received_ms=NOW+2, bid=100., ask=100.01),
        dict(shared, kind="quote", event_ms=NOW+301, received_ms=NOW+301, bid=102., ask=102.01),
    ]
    with closing(tracker.store):
        counts = replay_events(tracker, events, order_latency_ms=latency, exit_rule="full_tp1")
        assert counts["filled"] == counts["exited"] == filled
        assert forward_report(tracker.store)["closed"] == filled
        with tracker.store._connect() as db:
            trade = db.execute("SELECT * FROM paper_trades").fetchone()
            assert trade["take_profit_2"] is None and trade["fill_eligible_at_ms"] == NOW + latency
            snap = json.loads(db.execute("SELECT snapshot_json FROM paper_rr_opportunities").fetchone()[0])
            assert snap["order_latency_ms"] == latency and snap["exit_rule"] == "full_tp1"


def test_late_cash_adjustment_does_not_hide_bad_original_components(tmp_path):
    from learning.portfolio import account_ledger
    from learning.wave.cash import original_ledgers

    tracker = paper(tmp_path)
    with closing(tracker.store):
        scan(tracker, NOW + GRACE, NOW + 5000)
        bars(tracker, 60)
        with tracker.store._connect() as db:
            key, at = db.execute("SELECT paper_trade_id, known_at_ms FROM paper_account_ledger "
                                 "WHERE kind='SETTLE'").fetchone()
            account_ledger.record(db, account_id=tracker.portfolio.account_id, paper_trade_id=key,
                                  occurred_at_ms=at, known_at_ms=at+50, source="test", kind="ADJUSTMENT",
                                  amount_usdt=0.5, leg="late")
            ledger = original_ledgers(db)
            assert ledger["adjusted_differences"] == 1 and not ledger["position_differences"]
            db.execute("UPDATE paper_portfolio_positions SET gross_pnl_usdt=gross_pnl_usdt+0.5,"
                       "cost_usdt=cost_usdt+0.5")
            assert original_ledgers(db)["component_differences"] == 1
