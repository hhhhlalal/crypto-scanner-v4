"""P0.7 · decision-funnel-v1: swing, agent-wave and pre-cut scalp decisions are logged."""

import asyncio
import sqlite3
from dataclasses import replace
from types import SimpleNamespace as Obj

import pytest

from learning.tracking import signal_clock
from tests.test_p05_partial_quantity import NOW, RULES, _tracker

SYMBOL = "AAA/USDT:USDT"


def _scalp(symbol=SYMBOL, side="LONG"):
    d = 1 if side == "LONG" else -1
    plan = Obj(side=side, entry=100., entry_low=99.9375 if d == 1 else 99.975,
               entry_high=100.025 if d == 1 else 100.0625, stop_loss=100 - .2 * d,
               take_profit=100 + .24 * d, take_profit_2=100 + .384 * d, risk_reward=1.2,
               basis="synthetic")
    return Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan,
               wave_screens_confirmed=[])


def _swing(symbol=SYMBOL):
    plan = Obj(side="LONG", entry_low=99., entry_high=101., entry=100., stop_loss=98.,
               take_profit_1=104., take_profit_2=108., current_price=101.)
    return Obj(symbol=symbol, trade_plan=plan, ml_features={}, setup_score=75.,
               setup_grade="A", total_score=80., verdict="STRONG_BULLISH")


def _rows(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM paper_signal_decisions ORDER BY signal_rank, outcome")]


def _trades(tracker):
    with tracker.store._connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]


def test_old_decision_table_gets_the_new_columns():
    conn = sqlite3.connect(":memory:")
    conn.executescript(signal_clock.SCHEMA)
    signal_clock.ensure_schema(conn)
    signal_clock.ensure_schema(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_signal_decisions)")}
    assert {"strategy_type", "source", "signal_rank", "ranked_count"} <= columns


def test_every_swing_setup_gets_a_decision_row(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    ta = {SYMBOL: Obj(as_of_ms=NOW)}
    broken = Obj(symbol="BBB/USDT:USDT", trade_plan=None)
    first = tracker.register_setups(exchange="binance", setups=[_swing(), broken],
                                    ta_by_symbol=ta, strategy_version="swing-v1")
    again = tracker.register_setups(exchange="binance", setups=[_swing()],
                                    ta_by_symbol=ta, strategy_version="swing-v1")
    assert first["registered"] == 1 and first["invalid"] == 1 and again["duplicate"] == 1
    rows = _rows(tracker)
    assert {r["strategy_type"] for r in rows} == {"SWING"}
    outcomes = sorted((r["symbol"], r["outcome"], r["reason"]) for r in rows)
    assert outcomes == [
        ("AAA/USDT:USDT", "duplicate", "same_intent"),
        ("AAA/USDT:USDT", "registered", None),
        ("BBB/USDT:USDT", "invalid", "missing_plan_symbol_or_ta"),
    ]
    registered = next(r for r in rows if r["outcome"] == "registered")
    assert registered["feature_available_at_ms"] == NOW
    with tracker.store._connect() as conn:
        funnel = signal_clock.coverage(conn)["funnel"]
    (mode,) = funnel
    assert funnel[mode]["SWING"]["scanner"] == {"duplicate": 1, "invalid": 1, "registered": 1}


def test_signals_cut_before_registration_are_logged_with_their_rank(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    universe = {s: Obj(execution_rules=RULES, max_leverage=20, ohlcv={})
                for s in (SYMBOL, "CCC/USDT:USDT")}
    ta = {s: Obj(as_of_ms=NOW) for s in universe}
    out = tracker.register_scalp_setups(
        exchange="binance", scalp_signals=[_scalp()], universe=universe, ta_by_symbol=ta,
        now_ms=NOW, ranked_out=[(6, 7, _scalp("CCC/USDT:USDT", "SHORT"))])
    assert out["registered"] == 1 and out["ranked_out"] == 1
    assert _trades(tracker) == 1  # the ranked-out signal is not registered
    cut = next(r for r in _rows(tracker) if r["outcome"] == "ranked_out")
    assert (cut["symbol"], cut["side"], cut["signal_rank"], cut["ranked_count"]) == (
        "CCC/USDT:USDT", "SHORT", 6, 7)
    assert cut["reason"] == "rank_6_of_7_cut_before_registration"
    assert cut["paper_trade_id"] is None and cut["clock_status"] == "fresh"


def test_unregistered_scalp_signals_are_counted_not_dropped(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    ta = {SYMBOL: Obj(as_of_ms=NOW)}
    logged = tracker.log_scalp_decisions(
        exchange="binance", signals=[(1, 1, _scalp())], ta_by_symbol=ta,
        outcome="not_registered", reason="scalp_not_registered_in_hybrid", source="scanner",
        now_ms=NOW + 400_000)
    assert logged == 1 and _trades(tracker) == 0
    (row,) = _rows(tracker)
    assert row["outcome"] == "not_registered" and row["clock_status"] == "stale"
    # Logging the same decision again does not count it twice.
    tracker.log_scalp_decisions(
        exchange="binance", signals=[(1, 1, _scalp())], ta_by_symbol=ta,
        outcome="not_registered", reason="scalp_not_registered_in_hybrid", source="scanner",
        now_ms=NOW + 400_000)
    assert len(_rows(tracker)) == 1


def test_agent_wave_source_is_kept_apart_from_the_scanner(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    universe = {SYMBOL: Obj(execution_rules=RULES, max_leverage=20, ohlcv={})}
    tracker.register_scalp_setups(exchange="binance", scalp_signals=[_scalp()], universe=universe,
                                  ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)}, now_ms=NOW,
                                  source="agent_wave")
    with tracker.store._connect() as conn:
        funnel = signal_clock.coverage(conn)["funnel"]
    (mode,) = funnel
    assert funnel[mode] == {"SCALP": {"agent_wave": {"registered": 1}}}


def test_scalp_pass_keeps_the_signals_it_cuts(monkeypatch):
    import scanner.core as scanner_core

    monkeypatch.setattr(scanner_core, "SCALP", replace(scanner_core.SCALP, enabled=True,
                                                        top_signals_count=2))
    monkeypatch.setattr(scanner_core, "determine_tide", lambda ta: "UP")
    order = {"A": 3, "B": 1, "C": 2, "D": 0}

    def evaluate(symbol, ta, ohlcv):
        return Obj(symbol=symbol, ripple_confirmed=True,
                   wave_screens_confirmed=[0] * order[symbol])

    monkeypatch.setattr(scanner_core, "evaluate_scalp_signal", evaluate)

    async def fine(symbol, timeframes, as_of_ms=None):
        return {}

    scanner = scanner_core.ScannerCore.__new__(scanner_core.ScannerCore)
    scanner.collector = Obj(fetch_fine_timeframes=fine)
    ta = {s: Obj(per_tf={}) for s in order}
    kept = asyncio.run(scanner._run_scalp_pass(ta, {}))
    assert [s.symbol for s in kept] == ["A", "C"]
    assert [(rank, total, sig.symbol) for rank, total, sig in scanner.last_scalp_ranked_out] == [
        (3, 4, "B"), (4, 4, "D")]
