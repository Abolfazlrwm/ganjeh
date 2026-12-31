from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    assert client.get("/healthz").json() == {"service": "ganjeh"}


def test_only_new_updates_start_a_drain(monkeypatch) -> None:
    @asynccontextmanager
    async def active():
        yield SimpleNamespace(adapters={"telegram": object()})

    client = TestClient(host.app)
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
