"""Wave Lab API: explicit paper mutations and serialized scanner access."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from agent_wave_tracker import WaveTrackerAgent, normalize_symbol, parse_symbols_input
from app_version import APP_VERSION
from live_prices import LivePriceService, get_latest_live_prices
from utils.logger import get_logger

log = get_logger("agent_web.server")
STATIC_DIR = Path(__file__).resolve().parent / "static"
AGENT_KEY = web.AppKey("agent", WaveTrackerAgent)
LOCK_KEY = web.AppKey("operation_lock", asyncio.Lock)
LIVE_TASK_KEY = web.AppKey("live_service_task", asyncio.Task)


def response(payload, status=200):
    return web.json_response(payload, status=status, dumps=lambda value: json.dumps(value, allow_nan=False))


@web.middleware
async def operation_guard(request, handler):
    if not request.path.startswith("/api/"):
        return await handler(request)
    # Các endpoint đọc giá live / cấu hình không bị chặn bởi mutation lock
    if request.path in ("/api/live_prices", "/api/focus_symbols") and request.method == "GET":
        return await handler(request)
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin != f"{request.scheme}://{request.host}":
            return response({"status": "error", "message": "Cross-origin mutation denied"}, 403)
        if request.path != "/api/learn" and request.content_type != "application/json":
            return response({"status": "error", "message": "Expected application/json"}, 415)
    lock = request.app[LOCK_KEY]
    if lock.locked():
        return response({"status": "busy", "message": "Another operation is running; retry after it completes"}, 409)
    async with lock:
        try:
            return await handler(request)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return response({"status": "error", "message": str(exc)}, 400)
        except web.HTTPException:
            raise
        except Exception:
            log.exception("Wave Lab operation failed")
            return response({"status": "error", "message": "Operation failed; inspect server logs"}, 500)


async def object_body(request):
    value = await request.json()
    if not isinstance(value, dict):
        raise ValueError("JSON body must be an object")
    return value


def symbols_from(data, default_symbols=None):
    raw = data.get("symbols")
    if raw is None:
        return list(default_symbols) if default_symbols else ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    if isinstance(raw, str):
        symbols = parse_symbols_input(raw)
    elif isinstance(raw, list) and all(isinstance(s, str) for s in raw):
        symbols = list(dict.fromkeys(normalize_symbol(s) for s in raw))
    else:
        raise ValueError("symbols must be text or a list of symbols")
    if not 1 <= len(symbols) <= 50:
        raise ValueError("Provide between 1 and 50 symbols")
    return symbols


def create_agent_app(agent, *, start_live_prices: bool = True):
    app = web.Application(middlewares=[operation_guard], client_max_size=65536)
    app[AGENT_KEY] = agent
    app[LOCK_KEY] = asyncio.Lock()
    stop_event = asyncio.Event()
    live_service = LivePriceService(
        store=agent.store,
        collector=agent.scanner.collector,
        focus_symbols=agent.get_focus_symbols(),
    )
    for method, path, handler in (
        ("GET", "/", handle_index), ("GET", "/api/status", handle_status),
        ("POST", "/api/scan", handle_scan), ("POST", "/api/trade", handle_trade),
        ("GET", "/api/pnl", handle_pnl), ("GET", "/api/errors", handle_errors),
        ("POST", "/api/learn", handle_learn), ("POST", "/api/capital", handle_capital),
        ("GET", "/api/live_prices", handle_live_prices),
        ("GET", "/api/focus_symbols", handle_get_focus_symbols),
        ("POST", "/api/focus_symbols", handle_post_focus_symbols),
    ):
        app.router.add_route(method, path, handler)
    app.router.add_static("/static/", STATIC_DIR)

    async def start_background(app):
        if start_live_prices:
            app[LIVE_TASK_KEY] = asyncio.create_task(live_service.run(stop_event))

    async def cleanup(app):
        stop_event.set()
        task = app.get(LIVE_TASK_KEY)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await app[AGENT_KEY].close()

    app.on_startup.append(start_background)
    app.on_cleanup.append(cleanup)
    return app


async def handle_index(request):
    return web.Response(text=(STATIC_DIR / "index.html").read_text(encoding="utf-8"), content_type="text/html")


async def handle_status(request):
    agent = request.app[AGENT_KEY]
    return response({"status": "ok", "version": APP_VERSION, "capital": agent.capital,
                     "account_id": agent.portfolio.account_id, "database": agent.db_path})


async def scan(request, execute):
    agent = request.app[AGENT_KEY]
    data = await object_body(request)
    symbols = symbols_from(data, default_symbols=agent.get_focus_symbols())
    # Capital changes require their own explicit endpoint, never a scan side effect.
    if "capital" in data:
        raise ValueError("Use /api/capital to configure an unused account before scanning")
    cycle, results = await agent.scan_waves(symbols, execute=execute)
    payload = {"status": "success", "capital": agent.capital, "symbols_scanned": cycle.symbols_scanned,
               "execution_requested": execute, "wave_results" if execute else "results": results}
    if execute:
        payload.update(await asyncio.to_thread(account_view, agent))
        payload["learning_summary"] = cycle.learning_summary
    return response(payload)


async def handle_scan(request):
    return await scan(request, False)


async def handle_trade(request):
    return await scan(request, True)


def account_view(agent):
    board = agent.tracker.active_board(universe=agent.scanner.last_universe or None)
    return {"portfolio": board.get("portfolio") or agent.portfolio.snapshot(), "board": board}


async def handle_pnl(request):
    agent = request.app[AGENT_KEY]
    return response({"status": "success", "capital": agent.capital,
                     **await asyncio.to_thread(account_view, agent)})


async def handle_errors(request):
    agent = request.app[AGENT_KEY]
    limit = int(request.query.get("limit", 20))
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    trades = await asyncio.to_thread(agent.analyze_trade_errors, limit)
    return response({"status": "success", "count": len(trades), "trades": trades})


async def handle_learn(request):
    result = await request.app[AGENT_KEY].run_feedback_learning()
    return response({"status": "success", "learning": result})


async def handle_capital(request):
    data = await object_body(request)
    if "capital" not in data:
        raise ValueError("capital is required")
    agent = request.app[AGENT_KEY]
    await agent.initialize_capital(data["capital"])
    return response({"status": "success", "capital": agent.capital})


async def handle_live_prices(request):
    agent = request.app[AGENT_KEY]
    prices = await asyncio.to_thread(get_latest_live_prices, agent.store)
    matching = None
    if prices:
        matching = await asyncio.to_thread(agent.update_with_live_prices, prices)
    return response({
        "status": "success",
        "prices": prices,
        "matching": matching,
        "focus_symbols": agent.get_focus_symbols(),
    })


async def handle_get_focus_symbols(request):
    agent = request.app[AGENT_KEY]
    return response({
        "status": "success",
        "symbols": agent.get_focus_symbols(),
    })


async def handle_post_focus_symbols(request):
    agent = request.app[AGENT_KEY]
    data = await object_body(request)
    raw = data.get("symbols")
    if not raw:
        raise ValueError("symbols is required")
    if isinstance(raw, str):
        symbols = parse_symbols_input(raw)
    elif isinstance(raw, list) and all(isinstance(s, str) for s in raw):
        symbols = [normalize_symbol(s) for s in raw]
    else:
        raise ValueError("symbols must be text or a list of symbols")
    updated = await asyncio.to_thread(agent.set_focus_symbols, symbols)
    return response({"status": "success", "symbols": updated})
