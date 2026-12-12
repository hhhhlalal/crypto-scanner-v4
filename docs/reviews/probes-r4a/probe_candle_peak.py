"""Probe: candle path (pipeline.collect_cycle) - is the MTM equity peak still recorded?

Each cycle mimics learning/pipeline.py: sync_active_bars -> update_active -> active_board.
Run from a checkout root: python probe_candle_peak.py
"""
import sys, types
from dataclasses import replace
sys.path.insert(0, "tests"); sys.path.insert(0, ".")
import test_learning_pipeline as fx_mod
from learning._portfolio_equity import equity_state
from learning._portfolio_risk_gates import circuit_breaker_gate

H = 3_600_000
fx = fx_mod.PaperTradeTrackerTests(); fx.setUp()
try:
    fx.tracker.config.horizon_bars = 20
    tr = fx.tracker
    score = fx._score("BTC/USDT:USDT", "LONG")
    tid = tr.register_setups(exchange="binance", setups=[score],
        ta_by_symbol={score.symbol: types.SimpleNamespace(as_of_ms=fx.start_ms, atr_primary=1, last_close=100.5)},
        strategy_version="strategy", timeframe="1h",
        universe={score.symbol: types.SimpleNamespace(symbol=score.symbol, max_leverage=20)})["new_setups"][0]["paper_trade_id"]
    import json
    with tr.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET exchange_rules_json=?, ask_depth_notional_at_signal=1e6 WHERE paper_trade_id=?",
                     (json.dumps(dict(contract_size=1, quantity_step=.001, min_quantity=.001, price_tick=.01, source='fixture')), tid))
        tr.portfolio.snapshot()  # make sure the account row exists
        conn.execute("UPDATE paper_accounts SET started_at_ms=?", (fx.start_ms - H,))
    # fill, climb to 103.5 (TP1=104 never touched), fall back to 98.6 (stop 98 never touched)
    rows = [[99.5, 101, 99, 100.5, 10], [100.5, 101.5, 100.4, 101.2, 10],
            [101.2, 103.6, 101.0, 103.5, 10], [103.5, 103.6, 102.0, 102.2, 10],
            [102.2, 102.3, 98.5, 98.6, 10]]
    for k in range(1, len(rows) + 1):
        now = fx.start_ms + (k + 1) * H
        tr.sync_active_bars(exchange="binance", universe={
            "BTC/USDT": types.SimpleNamespace(ohlcv={"1h": fx_mod._frame(fx.start_ms, rows[:k])})})
        tr.update_active(now_ms=now)
        import os
        if not os.environ.get("NO_BOARD"): tr.active_board(now_ms=now)  # what the scanner cycle shows every cycle
        if os.environ.get("NO_BOARD") or os.environ.get("NO_DIAG"):
            continue
        with tr.store._connect() as conn:
            st = equity_state(tr.portfolio, conn, now, prefer_live=True)
            rec = conn.execute("SELECT MAX(equity_usdt) FROM paper_equity_peaks").fetchone()[0]
            alloc = [tuple(r) for r in conn.execute("SELECT allocation_status, actual_risk_usdt, opened_at_ms-'+str(fx.start_ms)+', closed_at_ms FROM paper_portfolio_positions")]
            tstat = conn.execute("SELECT status FROM paper_trades").fetchone()[0]
        print("   marks", [(m["mark_price"], m["mark_source"]) for m in st["marks"]], st["missing_marks"])
        print(f"cycle {k}: trade={tstat} alloc={alloc} equity={st['equity_usdt']:.4f} recorded_peak={rec}")
    with tr.store._connect() as conn:
        status = conn.execute("SELECT status FROM paper_trades WHERE paper_trade_id=?", (tid,)).fetchone()[0]
        peaks = [tuple(r) for r in conn.execute("SELECT observed_at_ms-?, equity_usdt FROM paper_equity_peaks", (fx.start_ms,))]
        tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True, max_equity_drawdown_pct=1.0)
        st = equity_state(tr.portfolio, conn, now, prefer_live=True)
        try:
            gate = circuit_breaker_gate(tr.portfolio, conn, now, st, record=False)
        except TypeError:   # base commit has no record= flag
            conn.execute("SAVEPOINT g"); gate = circuit_breaker_gate(tr.portfolio, conn, now, st); conn.execute("ROLLBACK TO g")
    print("trade status:", status)
    print("peaks rows:", peaks)
    print(f"breaker (drawdown limit 1%) at last cycle: allowed={gate['allowed']} "
          f"drawdown_pct={gate.get('drawdown_pct')} reasons={gate.get('reasons')}")
finally:
    fx.tearDown()
