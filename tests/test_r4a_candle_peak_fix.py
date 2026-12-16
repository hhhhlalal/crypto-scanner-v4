"""R4a follow-up: the candle step records the equity peak, and a failed step-end peak
write neither hides a committed step nor loses the peak.

Agent 2's checks are in tests/test_r4a_review_candle_path.py; these add the
read-independence of the candle path, recovery of a failed write, and the controls.
"""
from tests.contract_rules import for_contract, known_rule
import json
import pathlib
import sqlite3
import sys
import types
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import test_learning_pipeline as fixtures  # noqa: E402
from learning.portfolio import equity as _portfolio_equity  # noqa: E402
from learning.portfolio.equity import equity_state, observe_equity  # noqa: E402
from learning.portfolio.risk_gates import circuit_breaker_gate  # noqa: E402
from tests.test_p05_partial_quantity import _quote, _register, _tracker  # noqa: E402

H = 3_600_000
ROWS = [[99.5, 101, 99, 100.5, 10], [100.5, 101.5, 100.4, 101.2, 10],
        [101.2, 103.6, 101.0, 103.5, 10], [103.5, 103.6, 102.0, 102.2, 10],
        [102.2, 102.3, 98.5, 98.6, 10]]
PEAK_CYCLE = 3  # close 103.5: the mark-to-market high


def _locked(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


def _candle_run(*, show_board=False, fail_cycle=None, rows=ROWS):
    """Scanner cycle as in learning/pipeline.py; returns peaks, breaker gate and step results."""
    fx = fixtures.PaperTradeTrackerTests()
    fx.setUp()
    try:
        tr = fx.tracker
        tr.config.horizon_bars = 20
        score = fx._score("BTC/USDT:USDT", "LONG")
        trade_id = tr.register_setups(
            exchange="binance", setups=[score],
            ta_by_symbol={score.symbol: types.SimpleNamespace(
                as_of_ms=fx.start_ms, atr_primary=1, last_close=100.5)},
            strategy_version="strategy", timeframe="1h",
            universe={score.symbol: types.SimpleNamespace(symbol=score.symbol, max_leverage=20)},
        )["new_setups"][0]["paper_trade_id"]
        tr.portfolio.snapshot()
        with tr.store._connect() as conn:
            rules = known_rule(contract_size=1, quantity_step=.001, min_quantity=.001,
                         price_tick=.01, source="fixture")
            conn.execute("UPDATE paper_trades SET exchange_rules_json=?, "
                         "ask_depth_notional_at_signal=1e6 WHERE paper_trade_id=?",
                         (json.dumps(for_contract(rules, score.symbol)), trade_id))
            conn.execute("UPDATE paper_accounts SET started_at_ms=?", (fx.start_ms - H,))
        steps = []
        now = fx.start_ms
        for k in range(1, len(rows) + 1):
            now = fx.start_ms + (k + 1) * H
            tr.sync_active_bars(exchange="binance", universe={"BTC/USDT": types.SimpleNamespace(
                ohlcv={"1h": fixtures._frame(fx.start_ms, rows[:k])})})
            fail = patch("learning.portfolio.equity.record_equity_peak", _locked) \
                if k == fail_cycle else nullcontext()
            with fail:
                steps.append(tr.update_active(now_ms=now))
            if show_board:
                tr.active_board(now_ms=now)
        with tr.store._connect() as conn:
            peaks = [(r[0] - fx.start_ms, round(r[1], 9)) for r in conn.execute(
                "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms")]
            tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                          max_equity_drawdown_pct=1.0)
            state = equity_state(tr.portfolio, conn, now, prefer_live=True)
            gate = circuit_breaker_gate(tr.portfolio, conn, now, state, record=False)
        return peaks, gate, steps, len(_portfolio_equity.pending_equity_peaks(tr.portfolio))
    finally:
        fx.tearDown()


def test_candle_path_peaks_do_not_depend_on_reading_the_board():
    unread = _candle_run(show_board=False)
    read = _candle_run(show_board=True)
    assert unread[0] == read[0]
    assert unread[1]["allowed"] == read[1]["allowed"] is False


def test_candle_path_positive_and_negative_control():
    peaks, gate, steps, _ = _candle_run()
    # positive: the MTM high at close 103.5 is recorded at the step clock, the breaker blocks
    assert max(v for _, v in peaks) == pytest.approx(101.0712953125, abs=1e-6)
    assert (PEAK_CYCLE + 1) * H in [t for t, _ in peaks]
    assert gate["allowed"] is False and "DRAWDOWN_LIMIT" in gate["reasons"]
    assert steps[PEAK_CYCLE - 1]["equity_peak"]["recorded"] is True
    # negative: price never rises above the fill, so no peak above the start balance
    flat = [[99.5, 101, 99, 100.5, 10], [100.5, 100.6, 99.8, 100.0, 10],
            [100.0, 100.2, 99.5, 99.6, 10]]
    peaks, gate, _, _ = _candle_run(rows=flat)
    assert peaks == [] and gate["allowed"] is True


def test_failed_candle_peak_write_is_retried_at_its_own_clock():
    clean = _candle_run()
    peaks, gate, steps, pending = _candle_run(fail_cycle=PEAK_CYCLE)
    failed = steps[PEAK_CYCLE - 1]
    assert failed["equity_peak"]["reason"] == "write_failed"
    assert failed["evaluated"] == 1 and "transitions" in failed
    assert steps[PEAK_CYCLE]["equity_peak"]["flushed"] == 1
    assert pending == 0
    assert peaks == clean[0]
    assert gate["allowed"] is False and "DRAWDOWN_LIMIT" in gate["reasons"]


class _Audit:
    def __init__(self):
        self.results = []

    def before_match(self, conn, trades, quotes, now, allow_entries):
        return allow_entries

    def after_match(self, result):
        self.results.append(result)


def _peaks(tr):
    with tr.store._connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms")]


def _live_run(tmp_path, *, fail_step=None):
    tr = _tracker(tmp_path, .5)
    tr.execution_audit = audit = _Audit()
    sym, d, plan = _register(tr, "LONG")
    for step, price in ((1, 100.0), (2, plan.take_profit), (3, plan.take_profit)):
        fail = patch("learning.portfolio.equity.record_equity_peak", _locked) \
            if step == fail_step else nullcontext()
        with fail:
            _quote(tr, sym, price, step, d)
    return tr, audit


def test_failed_live_peak_write_keeps_the_step_result_and_recovers(tmp_path):
    clean, _ = _live_run(tmp_path / "clean")
    tr, audit = _live_run(tmp_path / "failed", fail_step=2)
    failed = audit.results[1]
    assert failed["equity_peak"]["reason"] == "write_failed"
    assert [t["event_type"] for t in failed["transitions"]] == ["PARTIAL_TP"]
    assert audit.results[2]["equity_peak"]["flushed"] == 1
    assert _portfolio_equity.pending_equity_peaks(tr.portfolio) == []
    assert _peaks(tr) == _peaks(clean) and _peaks(clean)


def test_pending_peak_is_written_before_the_next_entry_decision(tmp_path):
    tr = _tracker(tmp_path, .5)
    sym, d, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, d)
    with patch("learning.portfolio.equity.record_equity_peak", _locked):
        _quote(tr, sym, plan.take_profit, 2, d)
    missed = _portfolio_equity.pending_equity_peaks(tr.portfolio)[0]["as_of_ms"]
    assert missed not in [t for t, _ in _peaks(tr)]
    # entry_data_gate / allocate observe equity inside the step's write transaction
    with tr.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        observe_equity(tr.portfolio, conn, missed + 500, prefer_live=True)
        assert missed in [t for t, _ in conn.execute(
            "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks")]
    # kept until a step-end write commits it, since the caller's transaction may roll back
    assert len(_portfolio_equity.pending_equity_peaks(tr.portfolio)) == 1


def test_non_database_errors_still_raise(tmp_path):
    tr = _tracker(tmp_path, .5)
    sym, d, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, d)

    def bug(*args, **kwargs):
        raise KeyError("equity_usdt")

    with patch("learning.portfolio.equity.record_equity_peak", bug), pytest.raises(KeyError):
        _quote(tr, sym, plan.take_profit, 2, d)
