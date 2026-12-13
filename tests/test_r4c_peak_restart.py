"""R4c: the equity peak and the risk decision survive a failed peak write followed by a restart.

Test from appendix A of docs/reviews/agent-trao-doi.md (13/12/2026), unchanged apart from
importing the fixture module rather than the class, so pytest does not collect it twice.
"""
from tests.contract_rules import for_contract, known_rule
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["SCANNER_SKIP_DOTENV"] = "1"

# Imported as a module so pytest does not collect the fixture class a second time here.
from tests import test_learning_pipeline as pipeline
from learning._portfolio_equity import equity_state
from learning._portfolio_risk_gates import circuit_breaker_gate
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from config import LEARNING

H = 3_600_000
ROWS = [
    [99.5, 101, 99, 100.5, 10],
    [100.5, 101.5, 100.4, 101.2, 10],
    [101.2, 103.6, 101.0, 103.5, 10],
    [103.5, 103.6, 98.5, 98.6, 10],
]


def run_part(db, part, fail):
    fx = pipeline.PaperTradeTrackerTests()
    fx.setUp()
    try:
        fx.tracker_config.horizon_bars = 20
        tr = PaperTradeTracker(LearningStore(str(db)), fx.tracker_config, fx.policy, LEARNING)
        if part != "resume":
            score = fx._score("BTC/USDT:USDT", "LONG")
            tr.register_setups(
                exchange="binance", setups=[score],
                ta_by_symbol={score.symbol: SimpleNamespace(
                    as_of_ms=fx.start_ms, atr_primary=1, last_close=100.5)},
                strategy_version="strategy", timeframe="1h",
                universe={score.symbol: SimpleNamespace(symbol=score.symbol, max_leverage=20)})
            tr.portfolio.snapshot()
            rules = known_rule(contract_size=1, quantity_step=.001, min_quantity=.001,
                         price_tick=.01, source="fixture")
            with tr.store._connect() as conn:
                conn.execute("UPDATE paper_trades SET exchange_rules_json=?, "
                             "ask_depth_notional_at_signal=1e6",
                             (json.dumps(for_contract(rules, score.symbol)),))
                conn.execute("UPDATE paper_accounts SET started_at_ms=?", (fx.start_ms - H,))
        times = {"all": [1, 2, 3, 4], "start": [1, 2, 3], "resume": [4]}
        for k in times[part]:
            now = fx.start_ms + (k + 1) * H
            tr.sync_active_bars(exchange="binance", universe={
                "BTC/USDT": SimpleNamespace(ohlcv={"1h": pipeline._frame(fx.start_ms, ROWS[:k])})})
            injection = patch("learning._portfolio_equity.record_equity_peak",
                              side_effect=sqlite3.OperationalError("database is locked"))
            with (injection if fail and k == 3 else nullcontext()) as injected:
                result = tr.update_active(now_ms=now)
            if fail and k == 3:
                assert injected.called, "Check the injection point"
                assert result["evaluated"] == 1 and "transitions" in result
        if part == "start":
            return
        with tr.store._connect() as conn:
            tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                          max_equity_drawdown_pct=1.0)
            state = equity_state(tr.portfolio, conn, now, prefer_live=True)
            gate = circuit_breaker_gate(tr.portfolio, conn, now, state, record=False)
            peaks = [tuple(row) for row in conn.execute(
                "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms")]
            return [peaks, gate["drawdown_pct"], gate["allowed"], gate["reasons"]]
    finally:
        fx.tearDown()


def test_restart_with_peak_write_failure(tmp_path):
    def child(db, part, fail):
        script = (
            "import json, runpy, sys\n"
            "run = runpy.run_path(sys.argv[1])['run_part']\n"
            "print(json.dumps(run(sys.argv[2], sys.argv[3], sys.argv[4]=='True')))"
        )
        process = subprocess.run(
            [sys.executable, "-c", script, str(Path(__file__).resolve()), str(db), part, str(fail)],
            check=True, text=True, stdout=subprocess.PIPE)
        return json.loads(process.stdout.strip().splitlines()[-1])

    def probe(name, fail, restart):
        db = tmp_path / (name + ".db")
        if restart:
            child(db, "start", fail)
            return child(db, "resume", False)
        return child(db, "all", fail)

    normal = probe("normal", False, False)
    assert normal[2] is False and "DRAWDOWN_LIMIT" in normal[3]
    assert probe("retry", True, False) == normal
    assert probe("restart", False, True) == normal
    recovered = probe("combined", True, True)
    assert recovered == normal, (normal, recovered)
