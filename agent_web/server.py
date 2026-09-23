"""
agent_web.server
================
Aiohttp web server providing REST API and static UI for Wave Tracker Agent.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

from aiohttp import web

from agent_wave_tracker import WaveTrackerAgent, normalize_symbol, parse_symbols_input
from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO
from utils.logger import get_logger

log = get_logger("agent_web.server")
STATIC_DIR = Path(__file__).resolve().parent / "static"

try:
    AGENT_KEY = web.AppKey("agent", WaveTrackerAgent)
except (AttributeError, TypeError):
    AGENT_KEY = "agent"


def create_agent_app(agent: WaveTrackerAgent) -> web.Application:
    app = web.Application()
    app[AGENT_KEY] = agent

    # API Routes
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/status", handle_status)
    app.router.add_post("/api/scan", handle_scan)
    app.router.add_post("/api/trade", handle_trade)
    app.router.add_get("/api/pnl", handle_pnl)
    app.router.add_get("/api/errors", handle_errors)
    app.router.add_post("/api/learn", handle_learn)
    app.router.add_post("/api/capital", handle_capital)

    # Static assets
    if STATIC_DIR.exists():
        app.router.add_static("/static/", path=str(STATIC_DIR), name="static")

    return app


async def handle_index(request: web.Request) -> web.Response:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return web.Response(text="index.html not found", status=404)
    content = index_file.read_text(encoding="utf-8")
    return web.Response(text=content, content_type="text/html", charset="utf-8")


async def handle_status(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    return web.json_response({
        "status": "ok",
        "version": APP_VERSION,
        "capital": agent.capital,
        "account_id": agent.portfolio.account_id,
        "database": agent.db_path,
    })


async def handle_scan(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        data = await request.json()
    except Exception:
        data = {}

    raw_symbols = data.get("symbols")
    if isinstance(raw_symbols, list):
        symbols = [normalize_symbol(str(s)) for s in raw_symbols if str(s).strip()]
    elif isinstance(raw_symbols, str):
        symbols = parse_symbols_input(raw_symbols)
    else:
        symbols = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]

    capital = data.get("capital")
    if capital is not None:
        try:
            await agent.initialize_capital(float(capital))
        except Exception as exc:
            log.warning(f"Không cập nhật được vốn: {exc}")

    try:
        _, wave_results = await agent.scan_waves(symbols)
        return web.json_response({
            "status": "success",
            "capital": agent.capital,
            "symbols_scanned": len(symbols),
            "results": wave_results,
        })
    except Exception as exc:
        log.exception(f"Lỗi scan_waves: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)


async def handle_trade(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        data = await request.json()
    except Exception:
        data = {}

    raw_symbols = data.get("symbols")
    if isinstance(raw_symbols, list):
        symbols = [normalize_symbol(str(s)) for s in raw_symbols if str(s).strip()]
    elif isinstance(raw_symbols, str):
        symbols = parse_symbols_input(raw_symbols)
    else:
        symbols = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]

    capital = data.get("capital")
    if capital is not None:
        try:
            await agent.initialize_capital(float(capital))
        except Exception as exc:
            log.warning(f"Không cập nhật được vốn: {exc}")

    try:
        cycle, wave_results = await agent.scan_waves(symbols)
        agent.portfolio.sync()
        snapshot = agent.portfolio.snapshot()
        board = agent.tracker.active_board(universe=agent.scanner.last_universe or None)

        return web.json_response({
            "status": "success",
            "capital": agent.capital,
            "symbols_scanned": len(symbols),
            "wave_results": wave_results,
            "portfolio": snapshot,
            "board": board,
        })
    except Exception as exc:
        log.exception(f"Lỗi handle_trade: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)


async def handle_pnl(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        agent.portfolio.sync()
        snapshot = agent.portfolio.snapshot()
        board = agent.tracker.active_board(universe=agent.scanner.last_universe or None)
        return web.json_response({
            "status": "success",
            "capital": agent.capital,
            "portfolio": snapshot,
            "board": board,
        })
    except Exception as exc:
        log.exception(f"Lỗi handle_pnl: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)


async def handle_errors(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        limit = int(request.query.get("limit", 20))
        analyses = agent.analyze_trade_errors(limit=limit)
        return web.json_response({
            "status": "success",
            "count": len(analyses),
            "trades": analyses,
        })
    except Exception as exc:
        log.exception(f"Lỗi handle_errors: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)


async def handle_learn(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        result = await agent.run_feedback_learning()
        return web.json_response({
            "status": "success",
            "learning": result,
        })
    except Exception as exc:
        log.exception(f"Lỗi handle_learn: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)


async def handle_capital(request: web.Request) -> web.Response:
    agent: WaveTrackerAgent = request.app[AGENT_KEY]
    try:
        data = await request.json()
        new_cap = float(data.get("capital", 100.0))
        await agent.initialize_capital(new_cap)
        return web.json_response({
            "status": "success",
            "capital": agent.capital,
            "message": f"Đã cập nhật vốn kiểm thử: {agent.capital:g} USDT",
        })
    except Exception as exc:
        log.exception(f"Lỗi handle_capital: {exc}")
        return web.json_response({"status": "error", "message": str(exc)}, status=500)
