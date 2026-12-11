"""
tests/test_agent_wave_tracker.py
================================
Unit & integration tests for agent_wave_tracker.py
"""

from __future__ import annotations

import os
import asyncio
import sqlite3
import pytest
from unittest.mock import MagicMock, patch

from agent_wave_tracker import (
    WaveTrackerAgent,
    normalize_symbol,
    parse_symbols_input,
)


@pytest.fixture
def agent(tmp_path):
    instance = WaveTrackerAgent(capital=100, database_path=str(tmp_path / "agent.db"))
    yield instance
    asyncio.run(instance.close())


def test_normalize_symbol():
    assert normalize_symbol("BTC") == "BTC/USDT"
    assert normalize_symbol("eth") == "ETH/USDT"
    assert normalize_symbol("SOLUSDT") == "SOL/USDT"
    assert normalize_symbol("BTC/USDT") == "BTC/USDT"
    assert normalize_symbol("BTC/USDT:USDT") == "BTC/USDT:USDT"


def test_parse_symbols_input():
    parsed = parse_symbols_input("btc, eth, sol/usdt; bnbusdt")
    assert parsed == ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"]


def test_calculate_position_sizing(agent):
    # Entry: 100, Stop Loss: 95 -> 5% stop distance
    # Risk 1% of 100 = 1.0 USDT
    # Notional = 1.0 / 0.05 = 20.0 USDT
    # Quantity = 20.0 / 100 = 0.2
    # Leverage = 20.0 / 100 = 0.2 -> clamped to 1.0x
    # Margin = 20.0 USDT
    sizing = agent.calculate_position_sizing(entry=100.0, stop_loss=95.0, risk_pct=0.01)

    assert sizing["capital_usdt"] == 100.0
    assert sizing["risk_usdt"] <= 1.0
    assert sizing["estimated_cost_usdt"] > 0
    # Margin is capped by the paper account's per-trade margin setting.
    from config import PAPER_PORTFOLIO
    assert sizing["margin_required_usdt"] <= 100.0 * PAPER_PORTFOLIO.max_margin_per_trade_pct / 100.0 + 1e-9
    assert sizing["quantity"] * 100 == pytest.approx(sizing["notional_usdt"])
    assert sizing["preview_only"]


def test_calculate_position_sizing_invalid_geometry(agent):
    sizing = agent.calculate_position_sizing(entry=100.0, stop_loss=100.0)
    assert "error" in sizing

    sizing_negative = agent.calculate_position_sizing(entry=-50.0, stop_loss=40.0)
    assert "error" in sizing_negative


def test_initialize_capital(tmp_path):
    import asyncio
    db_file = str(tmp_path / "test_learning.db")
    agent = WaveTrackerAgent(capital=500.0, database_path=db_file)

    async def _run():
        agent.portfolio.initialize()
        await agent.initialize_capital(350.0)

        assert agent.capital == 350.0
        with agent.store._connect() as conn:
            row = conn.execute(
                "SELECT initial_balance_usdt, realized_balance_usdt FROM paper_accounts WHERE account_id=?",
                (agent.portfolio.account_id,),
            ).fetchone()
            assert row is not None
            assert row[0] == 350.0
            assert row[1] == 350.0

        await agent.close()

    asyncio.run(_run())


def test_analyze_trade_errors_diagnostics(tmp_path):
    db_file = str(tmp_path / "test_learning.db")
    agent = WaveTrackerAgent(capital=200.0, database_path=db_file)
    agent.portfolio.initialize()

    # Populate a mock closed trade with MFE/MAE
    with agent.store._connect() as conn:
        conn.execute("""
            INSERT INTO paper_trades(
                paper_trade_id, exchange, symbol, timeframe, signal_time_ms,
                strategy_version, policy_version, tracking_horizon_bars,
                require_retest_confirmation, entry_expiry_bars, confirmation_max_bars,
                partial_tp_r, partial_tp_fraction, break_even_trigger_r,
                time_stop_bars, time_stop_min_mfe_r, side, entry_low, entry_high,
                planned_entry, actual_entry_price, stop_loss, take_profit_1,
                status, exit_price, exit_time_ms, mfe_pct, mae_pct, mfe_r, mae_r,
                net_r, holding_bars, created_at_ms, updated_at_ms
            ) VALUES (
                'test_trade_1', 'binance', 'BTC/USDT', '1h', 1700000000000,
                'v1', 'p1', 24, 1, 6, 2, 1.0, 0.5, 1.0, 24, 0.5,
                'LONG', 60000, 60500, 60250, 60250, 59000, 62500,
                'SL', 58950, 1700003600000, 3.5, 2.2, 1.2, 1.1,
                -1.0, 4, 1700000000000, 1700003600000
            )
        """)

    analyses = agent.analyze_trade_errors(limit=5)
    assert len(analyses) == 1
    analysis = analyses[0]
    assert analysis["symbol"] == "BTC/USDT"
    assert analysis["status"] == "SL"
    assert "Không đủ bằng chứng" in analysis["diagnosis"]
    assert "NET LOSS" in analysis["verdict"]
    with pytest.raises(ValueError, match="history"):
        agent.portfolio.configure_initial_capital(300)
    with agent.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET status='TP1', net_r=-0.01")
    assert "NET LOSS" in agent.analyze_trade_errors()[0]["verdict"]
    asyncio.run(agent.close())


def test_cli_help_and_version():
    import subprocess
    import sys

    # Test --help
    res = subprocess.run(
        [sys.executable, "agent_wave_tracker.py", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert res.returncode == 0
    assert "--symbols" in res.stdout
    assert "--capital" in res.stdout
    assert "--scan" in res.stdout
    assert "--report-pnl" in res.stdout
    assert "--analyze-errors" in res.stdout
    assert "--learn" in res.stdout




def test_selected_database_is_shared_by_all_writers(agent):
    assert agent.scanner.learning.store is agent.store
    assert agent.scanner.learning.config.database_path == agent.db_path
    assert agent.tracker is agent.scanner.learning.paper_tracker
    assert agent.portfolio is agent.tracker.portfolio
    assert agent.feedback_engine.store is agent.store


def test_capital_never_erases_realized_pnl(agent):
    with agent.store._connect() as conn:
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=73 WHERE account_id=?", (agent.portfolio.account_id,))
    # Reusing the same starting capital on restart preserves losses.
    asyncio.run(agent.initialize_capital(100))
    with pytest.raises(ValueError, match="history"):
        asyncio.run(agent.initialize_capital(200))
    with agent.store._connect() as conn:
        account = agent.portfolio._account(conn)
        assert account["initial_balance_usdt"] == 100
        assert account["realized_balance_usdt"] == 73
    assert agent.capital == 100


@pytest.mark.parametrize("capital", [0, -1, float("nan"), float("inf"), True])
def test_invalid_capital_does_not_mutate_account(agent, capital):
    with pytest.raises(ValueError):
        asyncio.run(agent.initialize_capital(capital))
    assert agent.capital == 100
    assert agent.portfolio.snapshot()["initial_balance_usdt"] == 100


@pytest.mark.parametrize("kwargs", [{"entry": float("nan")}, {"risk_pct": 2}, {"max_leverage": 0.5}])
def test_sizing_rejects_invalid_parameters(agent, kwargs):
    args = {"entry": 100, "stop_loss": 95, **kwargs}
    assert "error" in agent.calculate_position_sizing(**args)


def test_scan_excludes_rejected_plan_and_requires_explicit_execution(agent):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    rejected = SimpleNamespace(symbol="BTC/USDT", trade_plan=object(), actionable=False)
    cycle = SimpleNamespace(scores={"BTC/USDT": rejected}, trade_setups=[])
    agent.scanner.run_cycle = AsyncMock(return_value=cycle)
    async def run():
        _, rows = await agent.scan_waves(["BTC", "BTC"])
        assert len(rows) == 1 and rows[0]["has_setup"] is False
        agent.scanner.run_cycle.assert_awaited_with(symbols=["BTC/USDT"], record_learning=False)
        await agent.scan_waves(["BTC"], execute=True)
        agent.scanner.run_cycle.assert_awaited_with(symbols=["BTC/USDT"], record_learning=True)
    asyncio.run(run())


def test_real_scanner_preview_skips_all_recording(agent):
    from unittest.mock import AsyncMock
    core = agent.scanner
    core.collector.get_server_time_ms = AsyncMock(return_value=1700000000000)
    core.collector.fetch_universe = AsyncMock(return_value={})
    core.sentiment.bulk_sentiment = AsyncMock(return_value={})
    core.market_data.bulk_market_data = AsyncMock(return_value={})
    core._compute_ta_pool = AsyncMock(return_value={})
    core._run_scalp_pass = AsyncMock(return_value=[])
    core.learning.record_cycle = MagicMock(side_effect=AssertionError("preview wrote data"))
    core.learning.paper_recovery.run = AsyncMock(side_effect=AssertionError("preview ran recovery"))
    asyncio.run(core.run_cycle(symbols=["BTC/USDT"], record_learning=False))
    core.learning.record_cycle.assert_not_called()
    core.learning.paper_recovery.run.assert_not_awaited()


def test_custom_database_learning_does_not_publish_shared_models(agent):
    from unittest.mock import AsyncMock
    agent.feedback_engine.resolve = MagicMock(return_value={"resolved": 0})
    agent.scanner.run_learning_maintenance = AsyncMock()
    result = asyncio.run(agent.run_feedback_learning())
    assert result["maintenance"]["status"] == "disabled"
    agent.scanner.run_learning_maintenance.assert_not_awaited()
