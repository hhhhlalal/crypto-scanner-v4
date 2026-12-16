"""rr-guard-v1: a plan is admitted only when its worst fill still clears the
minimum net reward:risk, and the default exits book no profit below it.

Net reward:risk here is the ratio the paper account realizes: a full stop costs
the risk budget (stop distance plus round-trip costs), a target exit pays the
target distance minus those costs, so net = (target_r - cost_r) / (1 + cost_r).
"""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

from config import LEARNING, TRADE_LIFECYCLE
from learning.execution import rr_guard
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_position
from scoring import setup_finalizer
from scoring.models import ScoreResult, TradePlan
from scoring.setup_finalizer import finalize_setup_score
from tests.contract_rules import for_contract, known_rule

ROOT = Path(__file__).resolve().parents[1]
MIN_RR = 1.2
# The shipped defaults; conftest runs the older fixtures on the previous policy.
RR_POLICY = replace(TRADE_LIFECYCLE, policy_version="rr-guard-v1", partial_tp_r=0.0,
                    partial_tp_fraction=1.0, min_net_risk_reward=MIN_RR)
COST = rr_guard.cost_fraction(
    fee_bps_per_side=LEARNING.fee_bps_per_side,
    slippage_bps_per_side=LEARNING.slippage_bps_per_side,
)


@pytest.fixture(autouse=True)
def rr_guard_policy(monkeypatch):
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", RR_POLICY)


def test_defaults_are_rr_guard_in_a_clean_environment():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("PLAN_") and key not in {"MIN_NET_RR", "MIN_QUALIFIED_RR"}}
    env["SCANNER_SKIP_DOTENV"] = "1"
    code = ("from config import TRADE_LIFECYCLE as t; "
            "print(t.policy_version, t.partial_tp_r, t.partial_tp_fraction, t.min_net_risk_reward)")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["rr-guard-v1", "0.0", "1.0", "1.2"]


def test_minimum_zero_restores_the_previous_gross_gate(monkeypatch):
    monkeypatch.setattr(setup_finalizer, "TRADE_LIFECYCLE", replace(RR_POLICY, min_net_risk_reward=0.0))
    # Gross 1.05R passed the previous grade A check and fails grade B's 1.2.
    score = finalize_setup_score(_score(_plan(100.0, 98.0, 102.1, 0.02)), None)
    assert score.actionable and score.setup_grade == "A"
    assert not score.trade_plan.rr_zone_clipped


def _plan(entry, stop, tp1, half, side="LONG"):
    sign = 1 if side == "LONG" else -1
    risk = abs(entry - stop)
    return TradePlan(
        side=side, entry=entry, stop_loss=stop, take_profit_1=tp1,
        take_profit_2=entry + sign * 3 * risk, risk_reward_1=abs(tp1 - entry) / risk,
        risk_reward_2=3.0, atr=1.0, entry_low=entry - half, entry_high=entry + half,
        entry_score=80.0, current_price=entry + sign * 1.0, entry_status="WAIT_RETEST",
    )


def _score(plan):
    bull = plan.side == "LONG"
    return ScoreResult(
        symbol="TEST/USDT", trend_score=80 if bull else 20, volume_score=80 if bull else 20,
        derivatives_score=50, sentiment_score=50, total_score=80 if bull else 20,
        ml_probability=None, verdict="STRONG_BULLISH" if bull else "STRONG_BEARISH",
        trade_plan=plan, confluence_ratio=0.9,
        volume_direction="BULLISH" if bull else "BEARISH",
        volume_alignment_ratio=1.0, relative_volume=2.0,
    )


def test_grade_a_needs_the_same_minimum_as_grade_b():
    # Gross 1.05R at the zone centre passed the old grade A check (>= 1.0).
    score = finalize_setup_score(_score(_plan(100.0, 98.0, 102.1, 0.02)), None)
    assert not score.actionable
    assert "net_rr_worst_fill" in score.setup_rejection_reasons


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_costs_count_against_reward_and_risk(side):
    # 0.2% stop, 1.5R gross: round-trip costs of about 0.14% leave ~0.47R net.
    d = 1 if side == "LONG" else -1
    score = finalize_setup_score(_score(_plan(100.0, 100 - 0.2 * d, 100 + 0.3 * d, 0.01, side)), None)
    assert not score.actionable
    assert score.trade_plan.net_rr1_worst_fill < MIN_RR


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_zone_narrows_to_fills_that_clear_the_minimum(side):
    d = 1 if side == "LONG" else -1
    plan = _plan(100.0, 100 - 2.0 * d, 100 + 2.5 * d, 0.3, side)
    worst = 100 + 0.3 * d
    assert rr_guard.net_rr(side, worst, plan.stop_loss, plan.take_profit_1, COST) < MIN_RR
    score = finalize_setup_score(_score(plan), None)
    plan = score.trade_plan
    assert score.actionable and plan.rr_zone_clipped
    edge = plan.entry_high if side == "LONG" else plan.entry_low
    assert rr_guard.net_rr(side, edge, plan.stop_loss, plan.take_profit_1, COST) == pytest.approx(MIN_RR)
    assert plan.net_rr1_worst_fill >= MIN_RR - 1e-9
    assert plan.entry_low < plan.entry_high and plan.entry_low <= plan.entry <= plan.entry_high


def _bars(*rows):
    return [dict(event_time_ms=index * 900_000, open=o, high=h, low=l, close=c)
            for index, (o, h, l, c) in enumerate(rows)]


def test_default_exit_policy_books_no_profit_below_the_minimum():
    # Fill at 100, stop 98, TP 103 (1.5R). Price reaches 1.1R, then returns to the fill.
    result = simulate_position(
        _bars((100, 100.2, 99.9, 100), (100.5, 102.2, 100.5, 102), (101, 101, 99, 99.5)),
        side="LONG", stop=98.0, target=103.0, actual_entry=100.0, fill_index=0,
        fill_time_ms=0, first_touch_time_ms=0, confirmation_time_ms=0, policy=RR_POLICY,
    )
    assert result["partial_time_ms"] is None
    assert result["plan_r_multiple"] <= 0.0


def test_default_exit_policy_takes_the_whole_position_at_the_target():
    result = simulate_position(
        _bars((100, 100.2, 99.9, 100), (100.5, 103.5, 100.5, 103.2)),
        side="LONG", stop=98.0, target=103.0, actual_entry=100.0, fill_index=0,
        fill_time_ms=0, first_touch_time_ms=0, confirmation_time_ms=0, policy=RR_POLICY,
    )
    assert result["plan_status"] == "TP1"
    assert result["plan_r_multiple"] == pytest.approx(1.5)


def test_rr_guard_policy_refuses_partials_below_the_minimum():
    with pytest.raises(ValueError, match="PLAN_PARTIAL_TP"):
        replace(RR_POLICY, partial_tp_r=0.8, partial_tp_fraction=0.5).validate()
    RR_POLICY.validate()
    replace(RR_POLICY, policy_version="confirmed-partial-v1",
            partial_tp_r=0.8, partial_tp_fraction=0.5).validate()


NOW = 1_900_000_000_000 // 900000 * 900000
RULES = known_rule(contract_size=1, quantity_step=.1, min_quantity=.1, price_tick=.001, min_notional=5.)


def _register_scalp(tmp_path, stop, tp1, policy):
    db = LearningStore(str(tmp_path / f"scalp-{stop}-{tp1}.db"))
    tracker = PaperTradeTracker(db, policy=policy)
    plan = Obj(side="LONG", entry=100., entry_low=99.9375, entry_high=100.025, stop_loss=stop,
               take_profit=tp1, take_profit_2=tp1 + (tp1 - 100), risk_reward=1.2, basis="synthetic")
    symbol = "AAA/USDT:USDT"
    return tracker.register_scalp_setups(
        exchange="binance", now_ms=NOW,
        scalp_signals=[Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)],
        universe={symbol: Obj(execution_rules=for_contract(RULES, symbol), max_leverage=20, ohlcv={})},
        ta_by_symbol={symbol: Obj(as_of_ms=NOW)})


def test_scalp_registration_refuses_cost_dominated_plans(tmp_path):
    # Stop 0.2% away: costs alone are ~0.7R, so 1.2R gross nets ~0.3R.
    result = _register_scalp(tmp_path, 99.8, 100.24, RR_POLICY)
    assert result["registered"] == 0 and result["rejected_rr"] == 1


def test_scalp_registration_admits_plans_that_clear_the_minimum(tmp_path):
    result = _register_scalp(tmp_path, 98.0, 103.0, RR_POLICY)
    assert result["registered"] == 1 and result["rejected_rr"] == 0


def test_minimum_zero_switches_the_scalp_gate_off(tmp_path):
    result = _register_scalp(tmp_path, 99.8, 100.24, replace(RR_POLICY, min_net_risk_reward=0.0))
    assert result["registered"] == 1


def test_entry_limit_solves_the_net_ratio_exactly():
    for side, stop, target in (("LONG", 98.0, 103.0), ("SHORT", 102.0, 97.0)):
        limit = rr_guard.entry_limit(side, stop, target, COST, MIN_RR)
        assert rr_guard.net_rr(side, limit, stop, target, COST) == pytest.approx(MIN_RR)


def test_policy_ratio_counts_a_partial_below_the_target():
    # 50% at 0.8R and 50% at 1.5R averages 1.15R before costs.
    assert rr_guard.policy_net_rr(1.5, 0.0, partial_r=0.8, partial_fraction=0.5) == pytest.approx(1.15)
    assert rr_guard.policy_net_rr(1.5, 0.1) == pytest.approx(1.4 / 1.1)


def test_exit_lab_selects_only_candidates_that_keep_the_target():
    from learning.labs.exit_policy import ExitPolicyLab, min_rr_compliant

    candidates = ExitPolicyLab(store=None, lifecycle=RR_POLICY).candidates()
    compliant = {c.name for c in candidates if min_rr_compliant(c)}
    assert compliant == {"rr_full_target_no_be", "rr_full_target_late_be", "rr_full_target_patient"}
    # The older candidates book half the position below the target.
    assert {"balanced_protect", "early_protect", "patient_runner"} <= {c.name for c in candidates} - compliant


def _audit_db(tmp_path, rows):
    import sqlite3

    path = tmp_path / "audit.db"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE paper_trades (paper_trade_id TEXT, strategy_type TEXT,
        policy_version TEXT, side TEXT, status TEXT, planned_entry REAL, entry_low REAL,
        entry_high REAL, stop_loss REAL, take_profit_1 REAL, actual_entry_price REAL,
        gross_r REAL, cost_r REAL, net_r REAL, partial_time_ms INTEGER, fill_time_ms INTEGER,
        exit_time_ms INTEGER)""")
    conn.executemany("INSERT INTO paper_trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.execute("CREATE TABLE paper_portfolio_positions (account_id TEXT, paper_trade_id TEXT, "
                 "allocation_status TEXT, net_pnl_usdt REAL, closed_at_ms INTEGER)")
    conn.executemany("INSERT INTO paper_portfolio_positions VALUES ('a',?,?,?,1)",
                     [("t1", "CLOSED", 0.4), ("t2", "BLOCKED_STRESS_LOSS", None), ("t3", "CLOSED", 1.3),
                      ("x", "CLOSED", -1.1)])
    conn.commit()
    conn.close()
    return path


def test_rr_audit_shows_where_reward_leaks(tmp_path):
    import sqlite3
    from learning.evaluation.rr_audit import audit

    # Old policy: 50% at 0.8R then break-even; plan 1.5R at the centre, filled higher.
    rows = [
        ("t1", "SWING", "confirmed-partial-v1", "LONG", "BREAKEVEN_AFTER_PARTIAL", 100, 99.8, 100.2,
         98, 103, 100.2, 0.4, 0.07, 0.33, 1, 1, 2),
        ("t2", "SWING", "confirmed-partial-v1", "LONG", "SL", 100, 99.8, 100.2,
         98, 103, 100.0, -1.0, 0.07, -1.07, None, 1, 2),
        ("t3", "SWING", "confirmed-partial-v1", "LONG", "TP1", 100, 99.8, 100.2,
         98, 103, 100.2, 1.11, 0.07, 1.04, 1, 1, 2),
    ]
    with sqlite3.connect(_audit_db(tmp_path, rows)) as conn:
        report = audit(conn, min_net_rr=1.2)
    swing = report["groups"]["strategy_type"]["SWING"]
    assert swing["wins"] == 2 and swing["losses"] == 1
    assert swing["wins_below_min_net_rr"] == 2
    assert swing["payoff_ratio"] == pytest.approx(((0.33 + 1.04) / 2) / 1.07)
    chain = swing["target_exits"]
    assert chain["plan_rr_center"] == pytest.approx(1.5)
    assert chain["target_r_at_fill"] == pytest.approx(2.8 / 2.2)
    assert chain["gross_r"] == pytest.approx(1.11) and chain["net_r"] == pytest.approx(1.04)
    assert report["account"]["payoff_ratio"] == pytest.approx(((0.4 + 1.3) / 2) / 1.1)
    allocation = report["groups"]["allocation_status"]
    assert allocation["CLOSED"]["trades"] == 2 and allocation["BLOCKED_STRESS_LOSS"]["losses"] == 1


def test_rr_audit_command_reads_without_writing(tmp_path):
    path = _audit_db(tmp_path, [])
    before = path.stat().st_mtime_ns
    result = subprocess.run(
        [sys.executable, "learning_cli.py", "rr-audit", "--db", str(path)],
        cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", timeout=120,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert '"rr-audit-v1"' in result.stdout
    assert path.stat().st_mtime_ns == before
