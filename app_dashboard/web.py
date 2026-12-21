"""aiohttp routes for the local Crypto Scanner training dashboard."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aiohttp import web

from app_dashboard.service import DashboardService


STATIC_DIR = Path(__file__).resolve().parent / "static"
DASHBOARD_SERVICE_KEY = web.AppKey("dashboard_service", DashboardService)


def _bounded_int(request: web.Request, name: str, default: int) -> int:
    raw = request.query.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(
            text=f"Tham số {name} phải là số nguyên",
            content_type="text/plain",
        ) from exc
    return max(1, min(500, value))


@web.middleware
async def _error_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except ValueError as exc:
        return web.Response(status=400, text=str(exc), content_type="text/plain")
    except Exception:  # noqa: BLE001 - API boundary must hide internals
        return web.Response(
            status=500,
            text="Không thể đọc snapshot dashboard lúc này",
            content_type="text/plain",
        )


@web.middleware
async def _security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
    response = await handler(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
        "style-src 'self'; script-src 'self'; object-src 'none'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'none'"
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@web.middleware
async def _sealed_period(request: web.Request, handler: Any) -> web.StreamResponse:
    from learning.paper_lab.registry import protected

    if (request.path.startswith("/api/") and
            request.path not in ("/api/v1/health", "/api/ml/health") and
            await asyncio.to_thread(protected)):
        return web.json_response({"mode": "quality_only", "reason": "protected_period"},
                                 status=423, headers={"Cache-Control": "no-store"})
    return await handler(request)


def register_dashboard_routes(
    app: web.Application,
    service: DashboardService,
    *,
    include_root_index: bool = True,
    include_ml_index: bool = True,
) -> None:
    """Đăng ký các route của ML Training Dashboard vào aiohttp Application."""
    app.middlewares.append(_sealed_period)
    app[DASHBOARD_SERVICE_KEY] = service

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def ml_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def research_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "research.html", headers={"Cache-Control": "no-cache"})

    async def research_api(request: web.Request) -> web.Response:
        payload = await asyncio.to_thread(request.app[DASHBOARD_SERVICE_KEY].research_summary)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def portfolio_research_api(request: web.Request) -> web.Response:
        from app_dashboard.research_portfolio import read_portfolio_summary
        filters = {key: request.query.get(key, '')[:128] for key in ('method', 'regime', 'version', 'stage')}
        payload = await asyncio.to_thread(read_portfolio_summary, filters=filters,
                                          limit=_bounded_int(request, 'limit', 100))
        return web.json_response(payload)

    async def research_manifest(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "research.webmanifest",
            headers={"Content-Type": "application/manifest+json", "Cache-Control": "no-cache"})

    async def research_worker(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "research-sw.js",
            headers={"Content-Type": "application/javascript", "Cache-Control": "no-cache",
                     "Service-Worker-Allowed": "/research"})

    async def health(request: web.Request) -> web.Response:
        payload = await asyncio.to_thread(request.app[DASHBOARD_SERVICE_KEY].health)
        return web.json_response(payload)

    async def dashboard(request: web.Request) -> web.Response:
        waiting = _bounded_int(request, "waiting_limit", 100)
        positions = _bounded_int(request, "position_limit", 100)
        history = _bounded_int(request, "history_limit", 50)
        force = request.query.get("fresh", "0").lower() in {"1", "true", "yes"}
        payload = await asyncio.to_thread(
            request.app[DASHBOARD_SERVICE_KEY].dashboard,
            waiting_limit=waiting,
            position_limit=positions,
            history_limit=history,
            force=force,
        )
        return web.json_response(payload)

    async def live_board(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(request.app[DASHBOARD_SERVICE_KEY].live_board))

    async def market_chart(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(
            request.app[DASHBOARD_SERVICE_KEY].market_chart, request.query.get("trade_id", "")))

    async def market_benchmark(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(request.app[DASHBOARD_SERVICE_KEY].market_benchmark))

    async def trade_events(request: web.Request) -> web.Response:
        trade_id = request.match_info["paper_trade_id"]
        events = await asyncio.to_thread(
            request.app[DASHBOARD_SERVICE_KEY].trade_events, trade_id
        )
        return web.json_response({"paper_trade_id": trade_id, "events": events})

    async def account_history(request: web.Request) -> web.Response:
        limit = _bounded_int(request, "limit", 50)
        rows = await asyncio.to_thread(
            request.app[DASHBOARD_SERVICE_KEY].account_history, limit
        )
        return web.json_response({"count": len(rows), "trades": rows})

    async def training_jobs(request: web.Request) -> web.Response:
        force = request.query.get("fresh", "0").lower() in {"1", "true", "yes"}
        payload = await asyncio.to_thread(
            request.app[DASHBOARD_SERVICE_KEY].automation_summary,
            force=force,
        )
        return web.json_response(payload)

    if include_root_index:
        app.router.add_get("/", index)
    if include_ml_index:
        app.router.add_get("/ml", ml_index)
        app.router.add_get("/ml/", ml_index)

    app.router.add_get("/research", research_index)
    app.router.add_get("/research/", research_index)
    app.router.add_get("/api/v1/research", research_api)
    app.router.add_get("/api/v1/portfolio-research", portfolio_research_api)
    app.router.add_get("/research.webmanifest", research_manifest)
    app.router.add_get("/research-sw.js", research_worker)

    # Core API v1 routes
    app.router.add_get("/api/v1/health", health)
    app.router.add_get("/api/v1/dashboard", dashboard)
    app.router.add_get("/api/v1/live-board", live_board)
    app.router.add_get("/api/v1/market-chart", market_chart)
    app.router.add_get("/api/v1/market-benchmark", market_benchmark)
    app.router.add_get("/api/v1/account/history", account_history)
    app.router.add_get("/api/v1/training/jobs", training_jobs)
    app.router.add_get("/api/v1/trades/{paper_trade_id}/events", trade_events)

    # Aliases under /api/ml/*
    app.router.add_get("/api/ml/health", health)
    app.router.add_get("/api/ml/dashboard", dashboard)
    app.router.add_get("/api/ml/live-board", live_board)
    app.router.add_get("/api/ml/market-chart", market_chart)
    app.router.add_get("/api/ml/market-benchmark", market_benchmark)
    app.router.add_get("/api/ml/account/history", account_history)
    app.router.add_get("/api/ml/training/jobs", training_jobs)
    app.router.add_get("/api/ml/trades/{paper_trade_id}/events", trade_events)

    # Static assets
    app.router.add_static("/assets/", STATIC_DIR, show_index=False, append_version=True)


def create_web_app(service: DashboardService) -> web.Application:
    app = web.Application(middlewares=[_security_headers, _error_middleware])
    register_dashboard_routes(app, service, include_root_index=True, include_ml_index=True)
    return app

