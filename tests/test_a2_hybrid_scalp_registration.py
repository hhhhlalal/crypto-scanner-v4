"""hybrid-scalp-registration-v1: HYBRID registers scanner scalp signals in paper_trades.

Before this version the scanner registered scalp signals only in SCALP_ONLY; in
HYBRID they were computed, shown and logged as ``not_registered`` (P0.7, #96).
``HYBRID_REGISTER_SCALP=false`` keeps that old behaviour for rollback.
"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock


import scanner.core as scanner_core
from config.execution import ExecutionConfig
from tests.test_p05_partial_quantity import NOW, RULES, _tracker
from tests.test_p07b_decision_funnel import SYMBOL, _rows, _scalp, _swing

OTHER = "CCC/USDT:USDT"
CUT = "DDD/USDT:USDT"


def _scanner(tracker, signals, ranked_out=(), swing=None):
    """A scanner whose data sources are stubs; registration and the DB are real."""
    universe = {s: Obj(execution_rules=RULES, max_leverage=20, ohlcv={})
                for s in (SYMBOL, OTHER, CUT)}
    ta = {s: Obj(as_of_ms=NOW, per_tf={}) for s in universe}

    def record_cycle(**kwargs):
        registration = {}
        if swing is not None:
            registration = tracker.register_setups(
                exchange="binance", setups=[swing], ta_by_symbol=ta, strategy_version="swing-v1")
        return {"paper_tracker": {"registration": registration}}

    scanner = scanner_core.ScannerCore.__new__(scanner_core.ScannerCore)
    scanner.collector = Obj(get_server_time_ms=AsyncMock(return_value=NOW), clock_skew_ms=0,
                            fetch_universe=AsyncMock(return_value=universe))
    scanner.sentiment = Obj(bulk_sentiment=AsyncMock(return_value={}),
                            market_news_digest=lambda: None)
    scanner.market_data = Obj(bulk_market_data=AsyncMock(return_value={}))
    scanner._compute_ta_pool = AsyncMock(return_value=ta)
    scanner._finalize_trade_setups = AsyncMock(return_value=[])
    scanner._build_movers = lambda universe, ta: ([], [])
    scanner._audit_new_paper_fills = AsyncMock(return_value={"audited": 0})
    scanner._schedule_router_shadow = lambda *a, **k: None

    async def scalp_pass(ta_by_symbol, universe, as_of_ms=None):
        scanner.last_scalp_ranked_out = list(ranked_out)
        return list(signals)

    scanner._run_scalp_pass = scalp_pass
    scanner.learning = Obj(store=tracker.store, paper_tracker=tracker, paper_recovery=None,
                           record_cycle=record_cycle)
    return scanner


def _run(monkeypatch, scanner, **execution):
    monkeypatch.setattr(scanner_core, "EXECUTION", ExecutionConfig(**execution))
    monkeypatch.setattr(scanner_core, "KRONOS_FEATURES",
                        replace(scanner_core.KRONOS_FEATURES, enabled=False))
    return asyncio.run(scanner.run_cycle([]))


def _scalp_trades(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT symbol, side, status FROM paper_trades WHERE strategy_type='SCALP' ORDER BY symbol")]


def test_hybrid_registers_scalp_signals_in_paper_trades(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    scanner = _scanner(tracker, [_scalp(OTHER, "SHORT")], ranked_out=[(2, 2, _scalp(CUT))])
    result = _run(monkeypatch, scanner, trading_mode="HYBRID")
    assert _scalp_trades(tracker) == [{"symbol": OTHER, "side": "SHORT", "status": "WAIT_ENTRY"}]
    registration = result.learning_summary["scalp_registration"]
    assert registration["registered"] == 1 and registration["ranked_out"] == 1
    assert [e["symbol"] for e in result.paper_events] == [OTHER]
    outcomes = {(r["symbol"], r["outcome"]) for r in _rows(tracker)}
    assert outcomes == {(OTHER, "registered"), (CUT, "ranked_out")}
    hybrid = {r["trading_mode"] for r in _rows(tracker)}
    assert hybrid == {"HYBRID"}


def test_swing_keeps_priority_on_the_same_coin(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    scanner = _scanner(tracker, [_scalp(SYMBOL), _scalp(OTHER, "SHORT")], swing=_swing())
    result = _run(monkeypatch, scanner, trading_mode="HYBRID")
    # The swing setup was registered first in this cycle; the scalp on the
    # same coin hits the per-coin limit and says so, the other coin registers.
    assert [t["symbol"] for t in _scalp_trades(tracker)] == [OTHER]
    blocked = [r for r in _rows(tracker) if r["outcome"] == "blocked_active"]
    assert [(r["symbol"], r["strategy_type"], r["reason"]) for r in blocked] == [
        (SYMBOL, "SCALP", "max_active_per_symbol")]
    assert result.learning_summary["scalp_registration"]["blocked_active"] == 1


def test_replaying_the_same_cycle_does_not_register_twice(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    for _ in range(2):
        _run(monkeypatch, _scanner(tracker, [_scalp(OTHER, "SHORT")]), trading_mode="HYBRID")
    assert len(_scalp_trades(tracker)) == 1
    assert sorted(r["outcome"] for r in _rows(tracker)) == ["duplicate", "registered"]


def test_rollback_flag_keeps_the_old_not_registered_log(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    scanner = _scanner(tracker, [_scalp(OTHER, "SHORT")], ranked_out=[(2, 2, _scalp(CUT))])
    result = _run(monkeypatch, scanner, trading_mode="HYBRID", hybrid_registers_scalp=False)
    assert _scalp_trades(tracker) == []
    assert "scalp_registration" not in result.learning_summary
    outcomes = {(r["symbol"], r["outcome"], r["reason"]) for r in _rows(tracker)}
    assert outcomes == {(OTHER, "not_registered", "scalp_not_registered_in_hybrid"),
                        (CUT, "ranked_out", "cut_before_registration")}


def test_swing_only_neither_scans_nor_registers_scalp(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    scanner = _scanner(tracker, [_scalp(OTHER, "SHORT")])
    result = _run(monkeypatch, scanner, trading_mode="SWING_ONLY")
    assert result.scalp_signals == [] and _scalp_trades(tracker) == []
    assert _rows(tracker) == []


def test_registration_error_does_not_stop_the_scan(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, 0.5)
    scanner = _scanner(tracker, [_scalp(OTHER, "SHORT")])

    def broken(**kwargs):
        raise RuntimeError("db locked")

    monkeypatch.setattr(tracker, "register_scalp_setups", broken)
    result = _run(monkeypatch, scanner, trading_mode="HYBRID")
    assert result.learning_summary["scalp_registration"] == {"status": "error", "error": "db locked"}
    assert [s.symbol for s in result.scalp_signals] == [OTHER]


def test_registration_is_on_by_default():
    assert ExecutionConfig(trading_mode="HYBRID").hybrid_registers_scalp is True
