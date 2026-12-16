"""Cross-component invariants for PAPER release and forward diagnostics."""
import asyncio
import hashlib
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from ai.models import TradeAction, TradeContext
from ai.safety_validator import MaxCorrelatedExposureRule
from ai.scanner_review import candidate_board, portfolio_context
from learning.wave.entry import cohort_choices
from learning.wave.health import record_interval
from ops.paper_snapshot import read_snapshot
from scanner.core import ScannerCore


def test_cache_recomputes_repaired_history(monkeypatch):
    frame = pd.DataFrame({"close": [10., 11.]}, index=pd.date_range("2026-01-01", periods=2))
    universe = {"BTC": NS(ohlcv={"15m": frame}, is_valid=True)}
    scanner = NS(_ta_cache={}, _executor=None)
    calls = []

    def analyze(sym, frames):
        calls.append(sym)
        return frames["15m"].close.sum()

    monkeypatch.setattr("scanner.core.analyze_symbol", analyze)

    async def run():
        for expected in (21., 21., 23.):
            if expected == 23.:
                frame.iloc[0, 0] = 12.
            assert (await ScannerCore._compute_ta_pool(scanner, universe))["BTC"] == expected
    asyncio.run(run())
    assert len(calls) == 2


def test_one_symbol_does_not_prove_whole_interval():
    store = NS(_connect=lambda: pytest.fail("unexpected coverage insert"))
    record_interval(store, "x", "s", "p", 900000, {"accepted": True},
                    {"A": NS(quality_reports={"15m": NS(valid=True)}),
                     "B": NS(quality_reports={})}, "15m", {})


def test_candidate_cluster_is_stop_risk_and_not_gross_notional():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE paper_portfolio_positions(paper_trade_id,account_id,allocation_status)")
        conn.executemany("INSERT INTO paper_portfolio_positions VALUES (?,'a','OPEN')", [("a",), ("b",)])
        conn.commit()

        @contextmanager
        def connect():
            with conn:
                yield conn

        gate = dict(enabled=True, insufficient_symbols=[], cluster_members=["X SHORT", "A SHORT"])
        portfolio = NS(account_id="a", store=NS(_connect=connect),
                       _correlation_gate=lambda *_: gate)
        board = dict(portfolio=dict(positions_by_trade_id={
            "a": dict(symbol="A", side="SHORT", total_risk_at_stop_usdt=1),
            "b": dict(symbol="B", side="LONG", total_risk_at_stop_usdt=2)},
            open_positions=2, equity_usdt=100, risk_equity_usdt=100, open_risk_pct=3,
            total_exposure_pct=155, current_drawdown_pct=-1, free_balance_usdt=80))
        observed = candidate_board(board, portfolio, [("X", "SHORT")], "x", 123)
        risk = observed["candidate_stop_risks"][("X", "SHORT")]
        assert risk == 1 and portfolio_context(board)["correlated_stop_risk_pct"] == 3
        ctx = TradeContext(symbol="X", timeframe="15m", current_price=100,
                           correlated_stop_risk_pct=risk, total_exposure_pct=155)
        rule = MaxCorrelatedExposureRule()
        decision = NS(action=TradeAction.ENTER_SHORT.value)
        assert not rule.evaluate(decision, ctx).violated
        for risk in (3., float("nan"), -1., True):
            ctx.correlated_stop_risk_pct = risk
            assert rule.evaluate(decision, ctx).violated
        gate["insufficient_symbols"] = ["B"]
        assert not candidate_board(board, portfolio, [("X", "SHORT")], "x", 123)["candidate_stop_risks"]


def test_transition_challenger_is_independent_and_snapshot_does_not_write(tmp_path):
    from tests.test_wave_lab import database, report
    db = database(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE paper_trades SET setup_grade='B', market_regime='TRANSITION'")
        conn.commit()
    before = hashlib.sha256(db.read_bytes()).digest()
    result = report(db, variants=["skip_b", "skip_b_transition"])["variants"]
    for name in ("skip_b", "skip_b_transition"):
        assert result[name]["paired_setups"] == 1
        assert result[name]["baseline_book"]["funded"] == 1
        assert result[name]["book"]["funded"] == 0
    assert cohort_choices("B", "TREND_DOWN") == {"skip_b": False, "skip_b_transition": True}
    assert cohort_choices("B", None)["skip_b_transition"] is None
    assert cohort_choices("A", "TRANSITION")["skip_b_transition"]
    snap = read_snapshot(db, "default-usdt")
    assert snap["mode"] == "PAPER"
    assert snap["shadow_accepted_setups_not_fills"]["enrolled"] == 1
    assert hashlib.sha256(db.read_bytes()).digest() == before
