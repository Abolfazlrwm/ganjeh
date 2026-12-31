from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from alembic.script import ScriptDirectory
from fastapi import FastAPI, HTTPException, Request, Response
from sqlalchemy.engine import make_url
from starlette.background import BackgroundTask

from ganjeh_bot.adapters import BotApiError
from ganjeh_core.config import Settings
from ganjeh_core.db.migrate import MIGRATIONS, upgrade
from ganjeh_core.logs import setup_logging
from ganjeh_worker import pilot_search
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.pilot import accept, drain


@asynccontextmanager
async def lifespan(host: FastAPI) -> AsyncIterator[None]:
    setup_logging("WARNING")
    if os.getenv("VERCEL_ENV") == "preview" and os.getenv("GANJEH_PILOT_PROBE") == "1":
        host.state.model_ready = pilot_search.bundled() and await pilot_search.probe()
    yield


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
logger = logging.getLogger(__name__)
ACTIVE = "ganjeh:pilot:deployment"
RECENT_TICK = "ganjeh:pilot:clock"
SCHEMA = ScriptDirectory(str(MIGRATIONS)).get_current_head()
REGISTRATION = (
    "VERCEL_PROJECT_ID",
    "VERCEL_PROJECT_PRODUCTION_URL",
    "DATABASE_URL_UNPOOLED",
    "REDIS_URL",
    "GANJEH_MASTER_KEY",
    "GANJEH_PILOT_USERNAME",
    "GANJEH_PILOT_INVITE",
    "GANJEH_TELEGRAM_TOKEN",
    "GANJEH_TELEGRAM_API_BASE",
    "GANJEH_TELEGRAM_WEBHOOK_SECRET",
    "GANJEH_BALE_TOKEN",
    "GANJEH_BALE_API_BASE",
    "QSTASH_URL",
    "QSTASH_TOKEN",
    "CRON_SECRET",
)


def registration_tag() -> bytes:
    # Bind the approval to what the operator verified, not to a disposable build ID.
    key = os.environ["GANJEH_PILOT_CONTROL"]
    if len(key) < 32:
        raise HTTPException(503)
    config = {name: os.getenv(name) for name in REGISTRATION}
    data = json.dumps([SCHEMA, config], sort_keys=True).encode()
    return hmac.digest(key.encode(), data, "sha256")


def settings() -> Settings:
    db = make_url(os.environ["DATABASE_URL_UNPOOLED"])
    redis_url = os.environ["REDIS_URL"]
    if db.drivername not in {"postgres", "postgresql"} or not redis_url.startswith("rediss://"):
        raise RuntimeError("Invalid storage configuration")
    # asyncpg accepts ssl, not libpq's sslmode and channel_binding arguments.
    if roots := ssl.get_default_verify_paths().cafile:
        os.environ.setdefault("PGSSLROOTCERT", roots)
    db = db.set(drivername="postgresql+asyncpg", query={"ssl": "verify-full"})
    return Settings(
        database_url=db.render_as_string(hide_password=False),
        redis_url=redis_url,
        embedding_provider="none",
        hybrid_fallback_min_cosine=pilot_search.FALLBACK_FLOOR if pilot_search.bundled() else None,
        llm_provider="none",
        client_access=False,
        web_access=False,
        browser_access=False,
        stt_base_url=None,
        ocr_base_url=None,
        max_file_mb=5,
        daily_quota_items=50,
        daily_quota_links=5,
        daily_quota_asks=20,
    )


def production_url(request: Request) -> str:
    host = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "")
    if not re.fullmatch(r"[a-z0-9-]+\.vercel\.app", host) or request.url.hostname != host:
        raise HTTPException(409, "Use the production domain")
    return f"https://{host}"


def authorize(request: Request, variable: str) -> None:
    expected = os.getenv(variable, "")
    auth = request.headers.get("authorization", "")
    if len(expected) < 32 or not hmac.compare_digest(auth.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(401)


@asynccontextmanager
async def worker(*, active: bool = True) -> AsyncIterator[WorkerContext]:
    if os.getenv("VERCEL_ENV") != "production":
        raise HTTPException(503)
    w = None
    try:
        if len(os.environ["GANJEH_PILOT_INVITE"]) < 16:
            raise HTTPException(503)
        w = WorkerContext.from_settings(settings())
        if active and not hmac.compare_digest(await w.redis.get(ACTIVE) or b"", registration_tag()):
            raise HTTPException(503, "Inactive deployment")
        if pilot_search.bundled():
            w.search = pilot_search.PilotSearch.from_settings(w.settings, None)
        yield w
    except HTTPException:
        raise
    except BotApiError as exc:
        raise HTTPException(502, f"{exc.method} failed") from None
    except Exception as exc:
        logger.error("pilot operation failed (%s)", type(exc).__name__)
        raise HTTPException(503) from None
    finally:
        if w is not None:
            await w.aclose()


async def verify_bots(w: WorkerContext, url: str) -> None:
    name = os.environ["GANJEH_PILOT_USERNAME"].casefold()
    for platform, adapter in w.adapters.items():
        account = await adapter.call("getMe")
        if not name or account.get("username", "").casefold() != name:
            raise HTTPException(409, f"Wrong {platform} account")
        hook = await adapter.call("getWebhookInfo")
        current = hook["url"]
        if current and (platform != "telegram" or current != url + adapter.webhook_path()):
            raise HTTPException(409, f"Existing {platform} webhook")


async def schedule(url: str) -> None:
    endpoint = os.environ["QSTASH_URL"].rstrip("/")
    if not re.fullmatch(r"https://qstash(?:-[a-z0-9-]+)?\.upstash\.io", endpoint):
        raise HTTPException(503, "Invalid clock URL")
    headers = {
        "Authorization": "Bearer " + os.environ["QSTASH_TOKEN"],
        "Upstash-Forward-Authorization": "Bearer " + os.environ["CRON_SECRET"],
        "Upstash-Cron": "*/2 * * * *",
        "Upstash-Schedule-Id": os.environ["VERCEL_PROJECT_ID"] + "-inbox",
        "Upstash-Retries": "0",
        "Upstash-Redact-Fields": "header[Authorization]",
    }
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"{endpoint}/v2/schedules/{url}/internal/tick", headers=headers
        )
        if not response.is_success:
            raise HTTPException(502, "Clock setup failed")


@app.get("/healthz")
async def health() -> dict[str, str]:
    if os.getenv("VERCEL_ENV") == "preview" and os.getenv("GANJEH_PILOT_PROBE") == "1":
        ready = getattr(app.state, "model_ready", False)
        return {"service": "ganjeh", "model": "ready" if ready else "unavailable"}
    return {"service": "ganjeh"}


@app.get("/internal/status")
async def status(request: Request, response: Response) -> dict[str, bool]:
    authorize(request, "GANJEH_PILOT_CONTROL")
    production_url(request)
    response.headers["Cache-Control"] = "no-store"
    async with worker() as w:
        checks = {
            "telegram": "telegram" in w.adapters,
            "bale": "bale" in w.adapters,
            "recent_tick": await w.redis.get(RECENT_TICK) == registration_tag(),
        }
        if pilot_search.bundled():
            checks["semantic"] = await pilot_search.probe()
        return checks


@app.post("/internal/activate")
async def activate(request: Request) -> dict[str, bool]:
    authorize(request, "GANJEH_PILOT_CONTROL")
    url = production_url(request)
    async with worker(active=False) as w:
        await verify_bots(w, url)
        await asyncio.to_thread(upgrade, w.settings.database_url)
        await w.queue.ensure_group()
        if w.adapters:
            if len(os.getenv("CRON_SECRET", "")) < 32:
                raise HTTPException(503, "Missing clock authorization")
            await schedule(url)
        if telegram := w.adapters.get("telegram"):
            if len(os.getenv("GANJEH_TELEGRAM_WEBHOOK_SECRET", "")) < 32:
                raise HTTPException(503, "Missing Telegram authorization")
            await telegram.set_webhook(url)
            info = await telegram.call("getWebhookInfo")
            if info["url"] != url + telegram.webhook_path():
                raise HTTPException(502, "Webhook registration failed")
        await w.redis.set(ACTIVE, registration_tag())
        return {"telegram": telegram is not None, "bale": "bale" in w.adapters}


async def finish() -> None:
    try:
        async with worker() as w:
            await drain(w, os.environ["GANJEH_PILOT_INVITE"])
    except HTTPException as exc:
        logger.warning("pilot needs scheduled recovery (%s)", exc.status_code)


@app.post("/webhook/telegram")
async def telegram(request: Request) -> Response:
    secret = os.getenv("GANJEH_TELEGRAM_WEBHOOK_SECRET", "")
    supplied = request.headers.get("x-telegram-bot-api-secret-token", "")
    if len(secret) < 32 or not hmac.compare_digest(secret.encode(), supplied.encode()):
        raise HTTPException(401)
    production_url(request)
    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(400) from None
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        raise HTTPException(400)
    async with worker() as w:
        adapter = w.adapters.get("telegram")
        if adapter is None:
            raise HTTPException(503)
        queued = await accept(w, adapter, update, os.environ["GANJEH_PILOT_INVITE"])
    return Response(status_code=204, background=BackgroundTask(finish) if queued else None)


@app.post("/internal/tick")
async def tick(request: Request) -> Response:
    authorize(request, "CRON_SECRET")
    production_url(request)
    if os.getenv("GANJEH_BALE_TOKEN") or os.getenv("GANJEH_TELEGRAM_TOKEN"):
        async with worker() as w:
            if not await drain(w, os.environ["GANJEH_PILOT_INVITE"], scheduled=True):
                return Response(status_code=202)
            await w.redis.set(RECENT_TICK, registration_tag(), ex=360)
    return Response(status_code=204)
