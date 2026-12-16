"""R5: a scalp signal is funded only when its required 1m candle had closed by the
decision and was the newest closed one at the data cutoff the scanner fetched it
at; research tracking is kept apart from capital.

The 1m RSI-2 candle confirms the entry (the ripple screen) and gives its price.
Before R5 the decision clock counted from the newer of the 1m and 5m closes, so
a fresh 5m candle hid a 1m candle that had not closed yet, or was stale, and the
signal was funded anyway.
"""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

import scanner.core as scanner_core
from config.execution import ExecutionConfig
from learning.tracking import signal_clock
from learning.portfolio.capital_eligibility import RESEARCH_ONLY_STATUS, capital_eligibility
from tests.test_a2_hybrid_scalp_registration import OTHER, _scanner
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import NOW, RULES, _quote, _trade, _tracker
from tests.test_p07b_decision_funnel import SYMBOL, _scalp, _swing

M1, M5 = 60_000, 300_000


GRACE = 2_000


def _signal(closes, cutoff=None):
    plan = Obj(side="LONG", entry=100., entry_low=99.9375, entry_high=100.025, stop_loss=99.8,
               take_profit=100.24, take_profit_2=100.384, risk_reward=1.2, basis="synthetic")
    sig = Obj(symbol=SYMBOL, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)
    if closes is not None:
        sig.candle_close_ms = closes
    if cutoff is not None:
        sig.data_as_of_ms = cutoff
    return sig


def _register(tracker, closes, decided=NOW, cutoff=None):
    universe = {SYMBOL: Obj(execution_rules=for_contract(RULES, SYMBOL), max_leverage=20, ohlcv={})}
    return tracker.register_scalp_setups(exchange="binance", scalp_signals=[_signal(closes, cutoff)],
                                         universe=universe, ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)},
                                         now_ms=decided)


def _log(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT outcome, reason FROM paper_signal_decisions ORDER BY signal_decided_at_ms")]


def _funded(tmp_path, closes, cutoff=NOW, **config):
    tracker = _tracker(tmp_path, .5)
    if config:
        tracker.portfolio.config = replace(tracker.portfolio.config, **config)
    out = _register(tracker, closes, cutoff=cutoff)
    _quote(tracker, SYMBOL, 100., 1, 1)
    trade, pos = _trade(tracker)
    return tracker, out, trade, pos


@pytest.mark.parametrize("closes,cutoff,reason", [
    # closes 60 s after the decision, though the 5m candle is valid
    ({"1m": NOW + M1, "5m": NOW}, NOW, "1m_candle_not_closed"),
    # a newer 1m candle had closed by the fetch cutoff
    ({"1m": NOW - M1 - GRACE - 1, "5m": NOW}, NOW, "stale_1m_candle"),
    # no cutoff recorded, and the decision is 5 minutes after the 1m close
    ({"1m": NOW - M5, "5m": NOW}, None, "stale_1m_candle"),
    # 5m valid, 1m frame empty
    ({"5m": NOW}, NOW, "missing_1m_candle"),
])
def test_a_bad_1m_candle_is_tracked_for_research_but_never_funded(tmp_path, closes, cutoff, reason):
    tracker, out, trade, pos = _funded(tmp_path, closes, cutoff)
    assert out["registered"] == 1                 # research keeps the signal
    assert trade["status"] == "OPEN"              # the tracker follows it
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert reason in pos["execution_reason"].split(",")
    assert pos["notional_usdt"] is None
    # The decision log says, at decision time, why capital will be refused.
    assert _log(tracker) == [{"outcome": "registered", "reason": f"capital_blocked:{reason}"}]


@pytest.mark.parametrize("closes,cutoff", [
    ({"1m": NOW, "5m": NOW}, NOW),
    # the newest closed 1m candle may close up to 60 s plus grace before the cutoff
    ({"1m": NOW - M1 - GRACE, "5m": NOW - M5}, NOW),
    # a slow full scan: fetched 150 s before registering, newest 1m then 30 s old
    ({"1m": NOW - 180_000, "5m": NOW - M5}, NOW - 150_000),
    # no cutoff recorded and 90 s of latency: not refused for latency it never measured
    ({"1m": NOW - 90_000, "5m": NOW - M5}, None),
])
def test_a_closed_newest_1m_candle_is_funded(tmp_path, closes, cutoff):
    tracker, out, _, pos = _funded(tmp_path, closes, cutoff)
    assert out["registered"] == 1 and pos["allocation_status"] == "OPEN"
    assert _log(tracker) == [{"outcome": "registered", "reason": None}]


def test_signal_without_fine_closes_keeps_the_old_rule(tmp_path):
    # Shapes from before scalp-clock-v2 carry no candle closes at all; the scanner
    # always sets them, so this is only legacy and test input.
    tracker, _, _, pos = _funded(tmp_path, None)
    assert pos["allocation_status"] == "OPEN"
    assert _log(tracker) == [{"outcome": "registered", "reason": None}]


def test_rollback_funds_as_before(tmp_path):
    _, _, _, pos = _funded(tmp_path, {"1m": NOW + M1, "5m": NOW}, require_closed_1m_for_capital=False)
    assert pos["allocation_status"] == "OPEN"


def test_eligibility_is_pure_and_names_the_clock():
    row = {"strategy_type": "SCALP", "side": "LONG", "symbol": SYMBOL, "exchange": "binance",
           "signal_decided_at_ms": NOW, "fine_1m_close_ms": NOW + M1, "fine_5m_close_ms": NOW,
           "exchange_rules_json": json.dumps(for_contract(RULES, SYMBOL)), "ask_depth_notional_at_signal": 1e5}
    config = Obj(require_rules_and_depth_for_capital=True, require_closed_1m_for_capital=True)
    result = capital_eligibility(config, row)
    assert not result["eligible"] and result["reasons"] == ["1m_candle_not_closed"]
    assert result["fine_1m_age_ms"] == -M1
    assert capital_eligibility(config, {**row, "strategy_type": "SWING"})["eligible"]


def test_same_intent_120_seconds_later_opens_nothing_twice(tmp_path):
    tracker, _, _, pos = _funded(tmp_path, {"1m": NOW + M1, "5m": NOW})
    # Two minutes on, the scanner hands over the same intent with a closed 1m candle.
    again = _register(tracker, {"1m": NOW + 2 * M1, "5m": NOW}, decided=NOW + 2 * M1)
    assert again["registered"] == 0 and again["duplicate"] == 1
    with tracker.store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions").fetchone()[0] == 1
    assert _trade(tracker)[1]["allocation_status"] == RESEARCH_ONLY_STATUS
    assert _log(tracker)[-1] == {"outcome": "duplicate", "reason": "same_intent"}


def _run(monkeypatch, scanner):
    monkeypatch.setattr(scanner_core, "EXECUTION", ExecutionConfig(trading_mode="HYBRID"))
    monkeypatch.setattr(scanner_core, "KRONOS_FEATURES",
                        replace(scanner_core.KRONOS_FEATURES, enabled=False))
    return asyncio.run(scanner.run_cycle([]))


def _decisions(tracker):
    with tracker.store._connect() as conn:
        return {(r["symbol"], r["strategy_type"], r["outcome"], r["reason"]) for r in conn.execute(
            "SELECT * FROM paper_signal_decisions")}


def _trades(tracker):
    with tracker.store._connect() as conn:
        return sorted((r["symbol"], r["strategy_type"]) for r in conn.execute(
            "SELECT symbol, strategy_type FROM paper_trades"))


def test_swing_failure_mid_hybrid_cycle_holds_the_scalp_on_that_coin_and_retries(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, .5)
    swing = _swing()
    scanner = _scanner(tracker, [_scalp(SYMBOL), _scalp(OTHER, "SHORT")], swing=swing)
    scanner._finalize_trade_setups = AsyncMock(return_value=[swing])
    working = scanner.learning.record_cycle

    def broken(**kwargs):
        raise RuntimeError("database is locked")

    scanner.learning.record_cycle = broken
    result = _run(monkeypatch, scanner)
    # The swing setup on SYMBOL was not registered; its scalp must not take the
    # coin's slot ahead of it. The other coin is unaffected.
    assert _trades(tracker) == [(OTHER, "SCALP")]
    assert (SYMBOL, "SCALP", "not_registered", "swing_cycle_failed_same_symbol") in _decisions(tracker)
    assert result.learning_summary["scalp_registration"]["held_for_swing"] == [SYMBOL]

    scanner.learning.record_cycle = working          # the next cycle retries
    _run(monkeypatch, scanner)
    # The swing (stored as WAVE) gets the coin; the scalp there is held by the limit.
    assert _trades(tracker) == [(SYMBOL, "WAVE"), (OTHER, "SCALP")]
    decisions = _decisions(tracker)
    assert (SYMBOL, "SCALP", "blocked_active", "max_active_per_symbol") in decisions
    assert (OTHER, "SCALP", "duplicate", "same_intent") in decisions


def test_a_failed_cycle_with_no_swing_on_the_coin_registers_the_scalp(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, .5)
    scanner = _scanner(tracker, [_scalp(OTHER, "SHORT")])

    def broken(**kwargs):
        raise RuntimeError("database is locked")

    scanner.learning.record_cycle = broken
    _run(monkeypatch, scanner)
    assert _trades(tracker) == [(OTHER, "SCALP")]


def test_capital_clock_helper():
    clock = signal_clock.capital_clock
    assert clock(None, None, NOW) == (None, None)
    assert clock(NOW, NOW, NOW, NOW) == (0, None)
    assert clock(NOW - M1 - GRACE - 1, NOW, NOW, NOW) == (M1 + GRACE + 1, "stale_1m_candle")
    assert clock(NOW - M1, NOW, NOW + M1, NOW) == (2 * M1, None)      # scan latency only
    assert clock(NOW, NOW, NOW + M1, NOW - 1) == (M1, "1m_candle_not_closed")
    assert clock(None, NOW, NOW) == (None, "missing_1m_candle")
    assert clock(NOW, NOW, None) == (None, "missing_decision_clock")


def test_the_scan_cutoff_is_stored_with_the_trade(tmp_path):
    tracker, _, trade, _ = _funded(tmp_path, {"1m": NOW, "5m": NOW}, NOW - 5_000)
    assert trade["fine_data_cutoff_ms"] == NOW - 5_000
    with tracker.store._connect() as conn:
        assert conn.execute("SELECT fine_data_cutoff_ms FROM paper_signal_decisions"
                            ).fetchone()[0] == NOW - 5_000
