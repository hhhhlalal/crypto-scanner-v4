"""Independent review checks for R4a (PR #121), written by Agent 2.

1. Candle path: in the scanner cycle (learning/pipeline.py: sync_active_bars ->
   update_active -> active_board) a real mark-to-market gain must still record an
   equity peak, so the drawdown breaker blocks a later entry. Before #121 the
   cycle's active_board -> snapshot wrote the peak; after #121 nothing on the
   candle path records it. Expected to FAIL on main 117ccb0 until the candle step
   records the peak at its own clock.
2. Live path: a failure of the new step-end peak write must not hide a step that
   already committed. Expected to FAIL on main 117ccb0.
"""
from tests.contract_rules import for_contract, known_rule
import json
import pathlib
import sqlite3
import sys
import types
from dataclasses import replace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import test_learning_pipeline as fixtures  # noqa: E402
from learning._portfolio_equity import equity_state  # noqa: E402
from learning._portfolio_risk_gates import circuit_breaker_gate  # noqa: E402
from tests.test_p05_partial_quantity import _quote, _register, _tracker  # noqa: E402

H = 3_600_000
# fill, climb to 103.5 (TP1 104 never touched), fall to 98.6 (stop 98 never touched)
ROWS = [[99.5, 101, 99, 100.5, 10], [100.5, 101.5, 100.4, 101.2, 10],
        [101.2, 103.6, 101.0, 103.5, 10], [103.5, 103.6, 102.0, 102.2, 10],
        [102.2, 102.3, 98.5, 98.6, 10]]


def _scanner_cycles(fx, show_board):
    tr = fx.tracker
    tr.config.horizon_bars = 20
    score = fx._score("BTC/USDT:USDT", "LONG")
    trade_id = tr.register_setups(
        exchange="binance", setups=[score],
        ta_by_symbol={score.symbol: types.SimpleNamespace(as_of_ms=fx.start_ms, atr_primary=1, last_close=100.5)},
        strategy_version="strategy", timeframe="1h",
        universe={score.symbol: types.SimpleNamespace(symbol=score.symbol, max_leverage=20)},
    )["new_setups"][0]["paper_trade_id"]
    tr.portfolio.snapshot()  # creates the account row
    with tr.store._connect() as conn:
        rules = known_rule(contract_size=1, quantity_step=.001, min_quantity=.001, price_tick=.01)
        conn.execute("UPDATE paper_trades SET exchange_rules_json=?, ask_depth_notional_at_signal=1e6 "
                     "WHERE paper_trade_id=?", (json.dumps(for_contract(rules, score.symbol)), trade_id))
        conn.execute("UPDATE paper_accounts SET started_at_ms=?", (fx.start_ms - H,))
    now = fx.start_ms
    for k in range(1, len(ROWS) + 1):
        now = fx.start_ms + (k + 1) * H
        tr.sync_active_bars(exchange="binance", universe={
            "BTC/USDT": types.SimpleNamespace(ohlcv={"1h": fixtures._frame(fx.start_ms, ROWS[:k])})})
        tr.update_active(now_ms=now)
        if show_board:
            tr.active_board(now_ms=now)
    return tr, now


@pytest.mark.parametrize("show_board", [False, True])
def test_candle_path_records_the_mark_to_market_peak(show_board):
    fx = fixtures.PaperTradeTrackerTests()
    fx.setUp()
    try:
        tr, now = _scanner_cycles(fx, show_board)
        with tr.store._connect() as conn:
            assert conn.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()[0] == "OPEN"
            peak = conn.execute("SELECT MAX(equity_usdt) FROM paper_equity_peaks").fetchone()[0]
            tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                          max_equity_drawdown_pct=1.0)
            state = equity_state(tr.portfolio, conn, now, prefer_live=True)
            gate = circuit_breaker_gate(tr.portfolio, conn, now, state, record=False)
        # equity peaked at ~101.071 (close 103.5) and is ~99.233 now: 1.82% below the peak
        assert peak == pytest.approx(101.0712953125, abs=1e-6), peak
        assert gate["allowed"] is False and "DRAWDOWN_LIMIT" in gate["reasons"], gate
    finally:
        fx.tearDown()


def test_failed_step_end_peak_write_does_not_hide_a_committed_step(tmp_path):
    tr = _tracker(tmp_path, .5)
    sym, direction, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, direction)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    with patch("learning._portfolio_equity.record_equity_peak", locked):
        _quote(tr, sym, plan.take_profit, 2, direction)   # main: raises after PARTIAL_TP committed
    with tr.store._connect() as conn:
        assert conn.execute("SELECT status FROM paper_trades").fetchone()[0] == "PARTIAL_OPEN"
