from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ganjeh_api.app import create_app
from ganjeh_core.access import exchange, issue, owner, revoke
from ganjeh_core.crypto import MasterKey
from ganjeh_core.db.models import ChunkTerm
from ganjeh_core.db.session import transaction
from ganjeh_core.jalali import gregorian_to_jalali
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
        web_access=True,
        browser_access=True,
        daily_quota_items=1,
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
                session,
                user,
                kind="text",
                source="telegram",
                body=text,
                status="ready",
                created_at=datetime(2026, 12, 8, 21, 0, tzinfo=UTC),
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


async def test_login_can_only_be_exchanged_once(archives: Any) -> None:
    _, redis, ids = archives
    login = await issue(redis, ids[0], "login", ttl=30)
    sessions = await asyncio.gather(exchange(redis, login), exchange(redis, login))
    assert sessions.count(None) == 1
    grant = next(s for s in sessions if s)
    assert await owner(redis, grant, "web") == ids[0]
    assert await owner(redis, grant, "mcp") is None
    await revoke(redis, ids[0])
    assert await owner(redis, grant, "web") is None


async def web_login(client: httpx.AsyncClient, redis: Redis, uid: int) -> None:
    login = await issue(redis, uid, "login", ttl=60)
    headers = {"Authorization": f"Bearer {login}"}
    client.headers["origin"] = "https://test.invalid"
    response = await client.post("/v1/session", headers=headers)
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert (await client.post("/v1/session", headers=headers)).status_code == 401


async def test_web_session_and_assets(archives: Any) -> None:
    client, redis, ids = archives
    home = await client.get("/app/")
    assert home.status_code == 200
    assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
    for name in ("manifest.webmanifest", "icon.svg", "archive.css", "archive.js", "sw.js"):
        assert (await client.get(f"/app/{name}")).status_code == 200
    assert (await client.post("/v1/items", json={})).status_code == 403
    await web_login(client, redis, ids[0])
    old_session = client.cookies.get("__Host-ganjeh")
    assert old_session
    await web_login(client, redis, ids[0])
    assert await owner(redis, old_session, "web") is None
    assert (await client.post("/v1/logout")).status_code == 204
    assert (await client.post("/v1/items", json={})).status_code == 401


async def test_web_filters_and_edits_are_scoped_and_reindexed(
    archives: Any, sessions: async_sessionmaker[AsyncSession]
) -> None:
    client, redis, ids = archives
    await web_login(client, redis, ids[1])
    foreign = (await client.post("/v1/items", json={})).json()["items"][0]["id"]
    await web_login(client, redis, ids[0])
    assert (await client.post("/v1/item", json={"id": foreign})).status_code == 404
    current = await client.post("/v1/items", json={})
    assert current.headers["cache-control"] == "no-store"
    assert "هنر" not in current.text
    card = current.json()["items"][0]
    item = (await client.post("/v1/item", json={"id": card["id"]})).json()
    edit = {"id": item["id"], "body": "سفر شیراز", "tags": ["سفر"], "revision": item["revision"]}
    assert (await client.post("/v1/edit", json={**edit, "id": foreign})).status_code == 404
    assert (await client.post("/v1/delete", json={**edit, "id": foreign})).status_code == 404

    async def terms() -> set[int]:
        async with sessions() as session:
            rows = await session.scalars(select(ChunkTerm.term).where(ChunkTerm.user_id == ids[0]))
        return set(rows)

    old = await terms()
    assert (await client.post("/v1/edit", json=edit)).status_code == 204
    new_terms = await terms()
    assert old and new_terms and old.isdisjoint(new_terms)
    assert (await client.post("/v1/edit", json=edit)).status_code == 409
    assert (await client.post("/v1/delete", json=edit)).status_code == 409
    tehran_day = gregorian_to_jalali(datetime(2026, 12, 9, tzinfo=UTC).date())
    day = "/".join(map(str, tehran_day))
    assert (await client.post("/v1/items", json={"day": "۱۴۰۵/۱۳/۰۱"})).status_code == 422
    for query in ["", "شیراز"]:
        filters = {"query": query, "tag": "#سفر", "day": day}
        results = await client.post("/v1/items", json=filters)
        assert [r["label"] for r in results.json()["items"]] == ["سفر شیراز"]
        other = await client.post("/v1/items", json={**filters, "day": "۱۴۰۴/۰۱/۰۱"})
        assert other.json()["items"] == []
    new = (await client.post("/v1/item", json={"id": item["id"]})).json()
    assert new["tags"] == ["سفر"]
    assert (await client.post("/v1/delete", json=new)).status_code == 204
    assert not await terms()
    assert (await client.post("/v1/items", json={"query": "شیراز"})).json()["items"] == []


async def test_browser_save_and_search_use_a_separate_grant(archives: Any) -> None:
    client, redis, ids = archives
    key = await issue(redis, ids[0], "browser", ttl=30)
    client.headers["authorization"] = f"Bearer {key}"
    client.headers["origin"] = "https://test.invalid"
    assert (await client.post("/mcp", json={})).status_code == 401
    assert (await client.post("/v1/browser/check")).status_code == 403
    client.headers["origin"] = "chrome-extension://" + "a" * 32
    assert (await client.post("/v1/browser/check")).status_code == 204
    url = "https://example.org/reading"
    for address in [url + "?ref=mail", url + "#section", "file:///note"]:
        response = await client.post("/v1/browser/clip", json={"url": address})
        assert response.status_code == 422
    data = {"url": url, "title": "فهرست کتاب", "body": "داستان کوتاه اردیبهشت"}
    response = await client.post("/v1/browser/clip", json=data)
    assert response.status_code == 200
    item_id = response.json()["id"]
    assert (await client.post("/v1/browser/clip", json=data)).status_code == 429
    results = await client.post("/v1/browser/search", json={"query": "داستان کوتاه"})
    assert results.headers["cache-control"] == "no-store"
    assert results.json()[0]["id"] == item_id
    assert "اردیبهشت" in results.json()[0]["text"]
    assert "هنر" not in results.text
    await revoke(redis, ids[0])
    assert (await client.post("/v1/browser/check")).status_code == 401
    await web_login(client, redis, ids[1])
    assert (await client.post("/v1/item", json={"id": item_id})).status_code == 404
    await web_login(client, redis, ids[0])
    saved = await client.post("/v1/item", json={"id": item_id})
    assert saved.json()["url"] == url
    assert saved.json()["body"] == data["body"]
