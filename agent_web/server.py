"""Wave Lab API: explicit paper mutations and serialized scanner access."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from agent_wave_tracker import WaveTrackerAgent, normalize_symbol, parse_symbols_input
from app_dashboard.service import DashboardService
from app_dashboard.web import register_dashboard_routes
from app_version import APP_VERSION
from config import SCALP, TRAINING_APP
from live_prices import LivePriceService, get_latest_live_prices
from scalp_execution import ScalpExecutionService
from utils.logger import get_logger

log = get_logger("agent_web.server")
STATIC_DIR = Path(__file__).resolve().parent / "static"
AGENT_KEY = web.AppKey("agent", WaveTrackerAgent)
LOCK_KEY = web.AppKey("operation_lock", asyncio.Lock)
LIVE_TASK_KEY = web.AppKey("live_service_task", asyncio.Task)
EXECUTION_TASK_KEY = web.AppKey("execution_task", asyncio.Task)
DERIVATIVE_TASK_KEY = web.AppKey("derivative_task", asyncio.Task)
AUTO_SCALP_TASK_KEY = web.AppKey("auto_scalp_task", asyncio.Task)
AUTO_SCALP_STATE_KEY = web.AppKey("auto_scalp_state", dict)


def response(payload, status=200):
    return web.json_response(payload, status=status, dumps=lambda value: json.dumps(value, allow_nan=False))


@web.middleware
async def operation_guard(request, handler):
    if not request.path.startswith("/api/"):
        return await handler(request)
    # Các endpoint đọc giá live / cấu hình / trạng thái scalp / ML dashboard không bị chặn bởi mutation lock
    if request.method == "GET" and (
        request.path in ("/api/live_prices", "/api/focus_symbols", "/api/scalp_status", "/api/market_observations")
        or request.path.startswith(("/api/v1/", "/api/ml/"))
    ):
        return await handler(request)
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin != f"{request.scheme}://{request.host}":
            return response({"status": "error", "message": "Cross-origin mutation denied"}, 403)
        if request.path != "/api/learn" and request.content_type != "application/json":
            return response({"status": "error", "message": "Expected application/json"}, 415)
        # Cho phép toggle auto-scalp không bị block bởi lock scan dài
        if request.path == "/api/auto_scalp/toggle":
            return await handler(request)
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


def create_agent_app(
    agent,
    *,
    dashboard_service: DashboardService | None = None,
    start_live_prices: bool = True,
    start_auto_scalp: bool = True,
):
    app = web.Application(middlewares=[operation_guard], client_max_size=65536)
    app[AGENT_KEY] = agent
    app[LOCK_KEY] = asyncio.Lock()
    app[AUTO_SCALP_STATE_KEY] = {
        "running": False,
        "interval": getattr(SCALP, "auto_scalp_interval_seconds", 15),
        "last_run": None,
        "last_summary": None,
        "cycles_completed": 0,
        "last_error": None,
    }
    stop_event = asyncio.Event()
    live_service = LivePriceService(
        store=agent.store,
        collector=agent.scanner.collector,
        focus_symbols=agent.get_focus_symbols(),
    )
    for method, path, handler in (
        ("GET", "/", handle_index), ("GET", "/api/status", handle_status),
        ("POST", "/api/scan", handle_scan), ("POST", "/api/trade", handle_trade),
        ("POST", "/api/scan_scalp", handle_scan_scalp),
        ("GET", "/api/scalp_status", handle_scalp_status),
        ("GET", "/api/market_observations", handle_market_observations),
        ("POST", "/api/auto_scalp/toggle", handle_auto_scalp_toggle),
        ("GET", "/api/pnl", handle_pnl), ("GET", "/api/errors", handle_errors),
        ("POST", "/api/learn", handle_learn), ("POST", "/api/capital", handle_capital),
        ("GET", "/api/live_prices", handle_live_prices),
        ("GET", "/api/focus_symbols", handle_get_focus_symbols),
        ("POST", "/api/focus_symbols", handle_post_focus_symbols),
    ):
        app.router.add_route(method, path, handler)
    app.router.add_static("/static/", STATIC_DIR)

    # Gộp ML Training Dashboard routes (/ml, /api/v1/*, /api/ml/*, /assets/*)
    if dashboard_service is None:
        dashboard_service = DashboardService(
            agent.db_path,
            cache_seconds=TRAINING_APP.cache_seconds,
            refresh_seconds=TRAINING_APP.refresh_seconds,
        )
    register_dashboard_routes(
        app,
        dashboard_service,
        include_root_index=False,
        include_ml_index=True,
    )


    async def start_background(app):
        if start_live_prices:
            from derivative_observer import DerivativeObserver
            app[DERIVATIVE_TASK_KEY] = asyncio.create_task(DerivativeObserver(
                agent.store, agent.scanner.collector, agent.get_focus_symbols).run(stop_event))
            app[LIVE_TASK_KEY] = asyncio.create_task(live_service.run(stop_event))
            app[EXECUTION_TASK_KEY] = asyncio.create_task(ScalpExecutionService(
                agent.store, agent.scanner.collector, tracker=agent.tracker,
                focus_symbols=agent.get_focus_symbols()).run(stop_event))
        if start_auto_scalp:
            app[AUTO_SCALP_TASK_KEY] = asyncio.create_task(auto_scalp_worker(app, stop_event))

    async def cleanup(app):
        stop_event.set()
        for key in (DERIVATIVE_TASK_KEY, LIVE_TASK_KEY, AUTO_SCALP_TASK_KEY, EXECUTION_TASK_KEY):
            task = app.get(key)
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
               "execution_requested": execute, "wave_results" if execute else "results": results,
               "rejection_funnel": getattr(cycle, "rejection_funnel", {}),
               "crowd_hypotheses": getattr(cycle, "crowd_hypotheses", {})}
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


async def handle_scan_scalp(request):
    agent = request.app[AGENT_KEY]
    data = await object_body(request)
    symbols = symbols_from(data, default_symbols=agent.get_focus_symbols())
    execute = bool(data.get("execute", False))
    results = await agent.scan_scalp(symbols, execute=execute)
    payload = {
        "status": "success",
        "symbols_scanned": symbols,
        "execution_requested": execute,
        "scalp_results": results,
    }
    if execute:
        payload.update(await asyncio.to_thread(account_view, agent))
    return response(payload)


async def handle_market_observations(request):
    from learning.market_observations import read_observations
    result = await asyncio.to_thread(read_observations, request.app[AGENT_KEY].store)
    return response({'status': 'success', **result})


async def handle_scalp_status(request):
    agent = request.app[AGENT_KEY]
    state = request.app.get(AUTO_SCALP_STATE_KEY, {})
    board = await asyncio.to_thread(agent.tracker.active_board)
    open_positions = board.get("positions", [])
    scalp_trades = [t for t in open_positions if t.get("strategy_type") == "SCALP"]
    def read_metrics():
        with agent.store._connect() as conn:
            row = conn.execute("SELECT value, updated_at_ms FROM learning_metadata WHERE key='scalp_execution_metrics'").fetchone()
            return {**json.loads(row[0]), 'recorded_at_ms': row[1]} if row else {}
    metrics = await asyncio.to_thread(read_metrics)
    return response({
        "status": "success",
        "execution_metrics": metrics,
        "auto_scalp": state,
        "scalp_open_positions": scalp_trades,
        "all_open_positions_count": len(open_positions),
        "focus_symbols": agent.get_focus_symbols(),
    })


async def handle_auto_scalp_toggle(request):
    state = request.app.get(AUTO_SCALP_STATE_KEY)
    if state is None:
        raise ValueError("Auto-scalp state not initialized")
    data = await object_body(request)
    enabled = data.get("enabled")
    if enabled is None:
        enabled = not state.get("running", False)
    state["running"] = bool(enabled)
    if "interval" in data and isinstance(data["interval"], (int, float)):
        state["interval"] = max(5, int(data["interval"]))
    return response({
        "status": "success",
        "running": state["running"],
        "interval": state.get("interval", 15),
    })


async def auto_scalp_worker(app: web.Application, stop_event: asyncio.Event):
    log.info("Auto-scalp worker started")
    agent = app[AGENT_KEY]
    state = app[AUTO_SCALP_STATE_KEY]
    while not stop_event.is_set():
        if not state.get("running"):
            try:
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                break
            continue

        lock = app[LOCK_KEY]
        if lock.locked():
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            continue

        try:
            async with lock:
                symbols = agent.get_focus_symbols()
                summary = await agent.run_auto_scalp_cycle(symbols)
                state["last_run"] = summary.get("timestamp")
                state["last_summary"] = summary
                state["cycles_completed"] = state.get("cycles_completed", 0) + 1
                state["last_error"] = None
        except asyncio.CancelledError:
            break
        except Exception as exc:
            log.exception("Auto-scalp cycle encountered an error: %s", exc)
            state["last_error"] = str(exc)

        interval = state.get("interval", 15)
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            break
    log.info("Auto-scalp worker stopped")
