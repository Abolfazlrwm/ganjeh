from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from deploy.vercel import app as host
from ganjeh_bot.adapters import BaleAdapter, TelegramAdapter

ORIGIN = "https://example-pilot.vercel.app"
TELEGRAM_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def test_unauthorized_requests_do_not_open_storage(monkeypatch) -> None:
    client = TestClient(host.app)
    for variable in ("CRON_SECRET", "GANJEH_PILOT_CONTROL", "GANJEH_TELEGRAM_WEBHOOK_SECRET"):
        monkeypatch.delenv(variable, raising=False)
    for path in ("/webhook/telegram", "/internal/activate", "/internal/tick"):
        assert client.post(path).status_code == 401
    assert client.post("/webhook/bale/private").status_code == 404
    assert client.get("/internal/status").status_code == 401
    assert client.get("/healthz").json() == {"service": "ganjeh"}


def test_preview_can_rank_a_sample_without_storage_or_bot_credentials(monkeypatch):
    probe = AsyncMock(return_value=True)
    connect = Mock(side_effect=AssertionError("Preview opened storage"))
    monkeypatch.setattr(host, "setup_logging", Mock())
    monkeypatch.setenv("GANJEH_PILOT_PROBE", "1")
    monkeypatch.setattr(host.pilot_search, "probe", probe)
    monkeypatch.setattr(host.pilot_search, "bundled", lambda: True)
    monkeypatch.setattr(host.WorkerContext, "from_settings", connect)
    monkeypatch.setenv("VERCEL_ENV", "preview")
    with TestClient(host.app) as client:
        for _ in range(2):
            assert client.get("/healthz").json()["model"] == "ready"
    monkeypatch.setenv("VERCEL_ENV", "production")
    with TestClient(host.app) as client:
        assert client.get("/healthz").json() == {"service": "ganjeh"}
    probe.assert_awaited_once()
    connect.assert_not_called()


def test_only_new_updates_start_a_drain(monkeypatch) -> None:
    @asynccontextmanager
    async def active():
        yield SimpleNamespace(adapters={"telegram": object()})

    client = TestClient(host.app, base_url=ORIGIN)
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "example-pilot.vercel.app")
    monkeypatch.setenv("GANJEH_TELEGRAM_WEBHOOK_SECRET", "a" * 32)
    monkeypatch.setenv("GANJEH_PILOT_INVITE", "test-invite")
    monkeypatch.setattr(host, "worker", active)
    monkeypatch.setattr(host, "accept", AsyncMock(side_effect=[True, False]))
    finish = AsyncMock()
    monkeypatch.setattr(host, "finish", finish)
    path = "/webhook/telegram"
    headers = {TELEGRAM_HEADER: "a" * 32}
    assert client.post(path, headers=headers, content=b"{").status_code == 400
    assert client.post(path, headers=headers, json={}).status_code == 400
    for _ in range(2):
        assert client.post(path, headers=headers, json={"update_id": 1}).status_code == 204
    finish.assert_awaited_once()


def test_storage_uses_validated_tls_and_no_model(monkeypatch) -> None:
    db = "postgresql://app:p%25ss@db.example/pilot?sslmode=require&channel_binding=require"
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", db)
    monkeypatch.setenv("REDIS_URL", "redis://cache.example")
    with pytest.raises(RuntimeError, match="storage"):
        host.settings()
    monkeypatch.setenv("REDIS_URL", "rediss://cache.example")
    config = host.settings()
    url = make_url(config.database_url)
    assert url.password == "p%ss"
    assert url.query == {"ssl": "verify-full"}
    assert url.drivername == "postgresql+asyncpg"
    assert config.embedding_provider == config.llm_provider == "none"


async def test_never_overwrite_a_foreign_webhook(monkeypatch) -> None:
    monkeypatch.setenv("GANJEH_PILOT_USERNAME", "testpilot")
    tg = TelegramAdapter("test")
    bale = BaleAdapter("test")
    adapters = SimpleNamespace(adapters={"telegram": tg, "bale": bale})
    account = {"username": "TestPilot"}
    here = {"url": ORIGIN + tg.webhook_path()}
    try:
        tg.call = AsyncMock(side_effect=[account, here, account, here, account, here])
        bale.call = AsyncMock(
            side_effect=[
                {"username": "unexpected"},
                account,
                {"url": "https://another.example"},
                account,
                {"url": ""},
            ]
        )
        with pytest.raises(HTTPException, match="Wrong bale"):
            await host.verify_bots(adapters, ORIGIN)
        with pytest.raises(HTTPException, match="Existing bale"):
            await host.verify_bots(adapters, ORIGIN)
        await host.verify_bots(adapters, ORIGIN)
        assert all(call.args[0] != "setWebhook" for call in tg.call.await_args_list)
    finally:
        await tg.aclose()
        await bale.aclose()


async def test_clock_has_no_bot_credentials_or_payload(monkeypatch, respx_mock) -> None:
    clock = "https://qstash.upstash.io"
    monkeypatch.setenv("QSTASH_URL", clock)
    monkeypatch.setenv("QSTASH_TOKEN", "scheduler-test")
    monkeypatch.setenv("CRON_SECRET", "b" * 32)
    monkeypatch.setenv("VERCEL_PROJECT_ID", "demo")
    route = respx_mock.post(f"{clock}/v2/schedules/{ORIGIN}/internal/tick").mock(
        return_value=httpx.Response(201, json={"scheduleId": "demo-inbox"})
    )
    await host.schedule(ORIGIN)
    request = route.calls.last.request
    assert request.headers["Upstash-Schedule-Id"] == "demo-inbox"
    assert request.headers["Upstash-Cron"] == "*/2 * * * *"
    assert request.headers["Upstash-Retries"] == "0"
    assert request.headers["Upstash-Redact-Fields"] == "header[Authorization]"
    assert request.content == b""
    assert "b" * 32 not in str(request.url)


CONTROL = {"Authorization": "Bearer " + "c" * 32}
CLOCK = {"Authorization": "Bearer " + "s" * 32}


@pytest.fixture
def registered(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("VERCEL_DEPLOYMENT_ID", "original")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "example-pilot.vercel.app")
    monkeypatch.setenv("GANJEH_PILOT_CONTROL", "c" * 32)
    monkeypatch.setenv("GANJEH_PILOT_INVITE", "i" * 20)
    monkeypatch.setenv("GANJEH_TELEGRAM_TOKEN", "test")
    monkeypatch.setenv("CRON_SECRET", "s" * 32)
    cache = {host.ACTIVE: host.registration_tag()}
    redis = SimpleNamespace(get=AsyncMock(side_effect=cache.get), set=AsyncMock())
    worker = SimpleNamespace(redis=redis, adapters={"telegram": object()}, aclose=AsyncMock())
    monkeypatch.setattr(host, "settings", Mock())
    monkeypatch.setattr(host.WorkerContext, "from_settings", Mock(return_value=worker))
    return cache, redis


def test_redeploy_keeps_a_verified_registration_but_not_an_old_hostname(registered, monkeypatch):
    cache, _ = registered
    monkeypatch.setenv("VERCEL_DEPLOYMENT_ID", "replacement")
    cache[host.RECENT_TICK] = cache[host.ACTIVE]
    client = TestClient(host.app, base_url=ORIGIN)
    status = client.get("/internal/status", headers=CONTROL)
    assert status.headers["cache-control"] == "no-store"
    assert status.json() == {"telegram": True, "bale": False, "recent_tick": True}
    old = TestClient(host.app, base_url="https://old-build.vercel.app")
    assert old.get("/internal/status", headers=CONTROL).status_code == 409
    assert old.post("/internal/tick", headers=CLOCK).status_code == 409
    monkeypatch.setenv("VERCEL_ENV", "preview")
    assert client.get("/internal/status", headers=CONTROL).status_code == 503


@pytest.mark.parametrize(
    "setting",
    [
        "GANJEH_TELEGRAM_TOKEN",
        "GANJEH_BALE_TOKEN",
        "GANJEH_MASTER_KEY",
        "DATABASE_URL_UNPOOLED",
        "CRON_SECRET",
    ],
)
def test_changed_configuration_needs_fresh_approval(setting, registered, monkeypatch):
    monkeypatch.setenv(setting, "changed")
    client = TestClient(host.app, base_url=ORIGIN)
    assert client.get("/internal/status", headers=CONTROL).status_code == 503


def test_unapproved_database_revision_stays_inactive(registered, monkeypatch):
    client = TestClient(host.app, base_url=ORIGIN)
    monkeypatch.setattr(host, "SCHEMA", "next")
    assert client.post("/internal/tick", headers=CLOCK).status_code == 503
    registered[0].clear()
    assert client.get("/internal/status", headers=CONTROL).status_code == 503


def test_no_heartbeat_until_a_poll_finishes(registered, monkeypatch):
    _, redis = registered
    client = TestClient(host.app, base_url=ORIGIN)
    monkeypatch.setattr(host, "drain", AsyncMock(side_effect=[False, TimeoutError(), True]))
    assert client.get("/internal/status", headers=CONTROL).json()["recent_tick"] is False
    assert client.post("/internal/tick", headers=CLOCK).status_code == 202
    assert client.post("/internal/tick", headers=CLOCK).status_code == 503
    redis.set.assert_not_awaited()
    assert client.post("/internal/tick", headers=CLOCK).status_code == 204
    redis.set.assert_awaited_once_with(host.RECENT_TICK, host.registration_tag(), ex=360)
