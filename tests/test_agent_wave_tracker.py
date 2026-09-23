"""
tests/test_agent_wave_tracker.py
================================
Unit & integration tests for agent_wave_tracker.py
"""

from __future__ import annotations

import os
import sqlite3
import pytest
from unittest.mock import MagicMock, patch

from agent_wave_tracker import (
    WaveTrackerAgent,
    normalize_symbol,
    parse_symbols_input,
)


def test_normalize_symbol():
    assert normalize_symbol("BTC") == "BTC/USDT"
    assert normalize_symbol("eth") == "ETH/USDT"
    assert normalize_symbol("SOLUSDT") == "SOL/USDT"
    assert normalize_symbol("BTC/USDT") == "BTC/USDT"
    assert normalize_symbol("BTC/USDT:USDT") == "BTC/USDT:USDT"


def test_parse_symbols_input():
    parsed = parse_symbols_input("btc, eth, sol/usdt; bnbusdt")
    assert parsed == ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"]


def test_calculate_position_sizing():
    agent = WaveTrackerAgent(capital=100.0)
    # Entry: 100, Stop Loss: 95 -> 5% stop distance
    # Risk 1% of 100 = 1.0 USDT
    # Notional = 1.0 / 0.05 = 20.0 USDT
    # Quantity = 20.0 / 100 = 0.2
    # Leverage = 20.0 / 100 = 0.2 -> clamped to 1.0x
    # Margin = 20.0 USDT
    sizing = agent.calculate_position_sizing(entry=100.0, stop_loss=95.0, risk_pct=0.01)

    assert sizing["capital_usdt"] == 100.0
    assert sizing["risk_usdt"] == 1.0
    assert sizing["stop_distance_pct"] == 5.0
    assert sizing["notional_usdt"] == 20.0
    assert sizing["quantity"] == 0.2
    assert sizing["recommended_leverage"] == 1.0
    assert sizing["margin_required_usdt"] == 20.0
    assert not sizing["capped_by_max_leverage"]


def test_calculate_position_sizing_invalid_geometry():
    agent = WaveTrackerAgent(capital=100.0)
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
    # Since mfe_r was 1.2 >= 0.8, it should diagnose trailing failure
    assert "TRAILING" in analysis["diagnosis"].upper() or "SL" in analysis["diagnosis"].upper()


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


