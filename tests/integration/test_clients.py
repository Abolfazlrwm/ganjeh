from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ganjeh_api.app import create_app
from ganjeh_core.access import issue, revoke
from ganjeh_core.crypto import MasterKey
from ganjeh_core.db.session import transaction
from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store
from tests.integration.test_api import make_settings


@pytest.fixture
async def archives(
    sessions: async_sessionmaker[AsyncSession], database_url: str, redis_url: str
) -> AsyncIterator[tuple[httpx.AsyncClient, Redis, list[int]]]:
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    settings = make_settings(
        database_url,
        redis_url,
        client_access=True,
        public_url="https://test.invalid",
        embedding_provider="hash",
    )
    store = Store(MasterKey(settings.require_master_key()))
    search = PgSearch(HashEmbedding())
    ids = []
    async with transaction(sessions) as session:
        for uid, text in [(11, "کتاب تاریخ"), (22, "کتاب هنر")]:
            user = await store.get_or_create_user(session, "telegram", uid, uid)
            item = await store.create_item(
                session, user, kind="text", source="telegram", body=text, status="ready"
            )
            await search.index_item(session, user, item, text)
            ids.append(user.id)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test.invalid"
        ) as client,
    ):
        yield client, redis, ids
    await redis.aclose()


async def test_mcp_is_read_only_and_bound_to_its_archive(archives: Any) -> None:
    client, redis, ids = archives
    payload = {"jsonrpc": "2.0", "id": 7, "method": "initialize"}
    assert (await client.post("/mcp", json=payload)).status_code == 401
    credential = await issue(redis, ids[0], "mcp", ttl=20)
    client.headers["authorization"] = f"Bearer {credential}"
    result = await client.post("/mcp", json=payload)
    assert result.json()["result"]["protocolVersion"] == "2025-06-18"
    assert result.headers["cache-control"] == "no-store"
    assert (await client.get("/mcp")).status_code == 405
    notice = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (await client.post("/mcp", json=notice)).status_code == 202
    payload["method"] = "tools/list"
    response = await client.post("/mcp", json=payload)
    assert [t["name"] for t in response.json()["result"]["tools"]] == ["search", "ask"]
    payload["method"] = "tools/call"
    for name in ("search", "ask"):
        payload["params"] = {"name": name, "arguments": {"query": "کتاب"}}
        response = await client.post("/mcp", json=payload)
        answer = response.json()["result"]["content"][0]["text"]
        assert "تاریخ" in answer
        assert "هنر" not in answer
    payload["params"] = {"name": "delete", "arguments": {"query": "کتاب"}}
    assert (await client.post("/mcp", json=payload)).json()["error"]["code"] == -32602
    await revoke(redis, ids[0])
    assert (await client.post("/mcp", json=payload)).status_code == 401
