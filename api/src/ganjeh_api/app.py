"""HTTP entrypoint: messenger webhooks plus liveness/readiness probes."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text

from ganjeh_api.browser import browser_router
from ganjeh_api.clients import Archive
from ganjeh_api.mcp import mcp_router
from ganjeh_api.web import ASSETS, web_router
from ganjeh_bot.ingest import build_adapters
from ganjeh_bot.webhook import build_router
from ganjeh_core import __version__
from ganjeh_core.config import Settings, get_settings
from ganjeh_core.db.session import make_engine
from ganjeh_core.queue import JobQueue

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    master_key = settings.require_master_key()
    redis = Redis.from_url(settings.redis_url)
    engine = make_engine(settings.database_url, pool_size=2, max_overflow=2)
    queue = JobQueue(redis, master_key)
    adapters = build_adapters(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            await queue.ensure_group()
        except RedisError:
            # Start anyway: /readyz reports the outage and the platforms retry webhooks.
            logger.warning("redis unavailable at startup")
        yield
        for adapter in adapters.values():
            await adapter.aclose()
        await redis.aclose()
        await engine.dispose()

    app = FastAPI(
        title="Ganjeh",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.include_router(build_router(adapters, queue))
    if settings.client_access or settings.web_access or settings.browser_access:
        archive = Archive(settings, redis, engine)
        if settings.client_access:
            app.include_router(mcp_router(archive))
        if settings.browser_access:
            app.include_router(browser_router(archive))
        if settings.web_access:
            app.include_router(web_router(archive))
            app.mount("/app", StaticFiles(directory=ASSETS, html=True))

        @app.middleware("http")
        async def privacy(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            response = await call_next(request)
            if request.url.path.startswith(("/v1/", "/app/", "/mcp")):
                response.headers["Cache-Control"] = "no-store"
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["Content-Security-Policy"] = (
                    "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                    "form-action 'none'; object-src 'none'"
                )
            return response

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "name": "ganjeh",
            "version": __version__,
            "platforms": sorted(adapters),
            "source": "https://github.com/Abolfazlrwm/ganjeh",
        }

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(response: Response) -> dict[str, str]:
        checks = {"database": "ok", "redis": "ok"}
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            checks["database"] = "down"
        try:
            await redis.ping()
        except Exception:
            checks["redis"] = "down"
        if "down" in checks.values():
            response.status_code = 503
        return checks

    return app
