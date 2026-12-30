"""Same-origin archive operations for the installed web app."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ganjeh_api.clients import COOKIE, Archive
from ganjeh_core.access import SESSION_TTL, exchange
from ganjeh_core.db.models import ItemKind, ItemStatus
from ganjeh_core.db.session import transaction
from ganjeh_core.jalali import format_jalali, jalali_to_gregorian
from ganjeh_core.search.chunking import index_text
from ganjeh_core.store import ItemView
from ganjeh_core.text import to_ascii_digits

ASSETS = Path(__file__).with_name("webapp")
PAGE = 20


class Browse(BaseModel):
    query: str = Field(default="", max_length=500)
    tag: str = Field(default="", max_length=64)
    day: str = Field(default="", max_length=10)
    offset: int = Field(default=0, ge=0, le=1_000_000)

    def date_filter(self) -> date | None:
        if not self.day.strip():
            return None
        try:
            year, month, day = map(int, to_ascii_digits(self.day).split("/"))
            if not 1300 <= year <= 1500:
                raise ValueError
            return jalali_to_gregorian(year, month, day)
        except ValueError:
            raise HTTPException(422, "Invalid Jalali date") from None


class Selected(BaseModel):
    id: int = Field(gt=0, le=2**63 - 1)


class Change(Selected):
    revision: str = Field(min_length=64, max_length=64)


class Edit(Change):
    body: str | None = Field(default=None, max_length=20000)
    tags: list[str] = Field(max_length=12)


def _revision(item: ItemView) -> str:
    data = json.dumps(
        [item.id, item.status, item.title, item.body, item.url, item.summary, item.tags]
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _card(item: ItemView) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "kind": item.kind,
        "label": item.label(),
        "date": format_jalali(item.created_at),
        "tags": item.tags,
    }


def _editable(item: ItemView) -> bool:
    return item.kind == ItemKind.TEXT and len(item.body or "") <= 20000


def _session_routes(archive: Archive) -> APIRouter:
    router = APIRouter()

    @router.post("/session")
    async def login(request: Request) -> Response:
        archive.check_origin(request)
        scheme, _, grant = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise HTTPException(401)
        session = await exchange(archive.redis, grant)
        if session is None:
            raise HTTPException(401)
        response = Response(status_code=204)
        response.set_cookie(
            COOKIE, session, max_age=SESSION_TTL, httponly=True, secure=True, samesite="strict"
        )
        return response

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        user = await archive.authorize(request, "web")
        await archive.redis.delete(f"ganjeh:grant:{user.id}:web")
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return response

    return router


def web_router(archive: Archive) -> APIRouter:
    router = APIRouter(prefix="/v1")
    router.include_router(_session_routes(archive))

    @router.post("/items")
    async def browse(request: Request, filters: Browse) -> dict[str, Any]:
        user = await archive.authorize(request, "web")
        day = filters.date_filter()
        tag = filters.tag.strip() or None
        query = filters.query.strip()
        async with archive.sessions() as session:
            if query:
                index = await archive.index()
                hits = await index.search(session, user, query, tag=tag, day=day, limit=PAGE)
                ids = [hit.item_id for hit in hits]
                by_id = await archive.store.get_items(session, user, ids)
                items = [by_id[i] for i in ids if i in by_id]
            else:
                items = await archive.store.recent_items(
                    session, user, PAGE + 1, tag=tag, day=day, offset=filters.offset
                )
        return {"items": [_card(item) for item in items[:PAGE]], "more": len(items) > PAGE}

    @router.post("/item")
    async def read(request: Request, selected: Selected) -> dict[str, Any]:
        user = await archive.authorize(request, "web")
        async with archive.sessions() as session:
            item = await archive.store.get_item(session, user, selected.id)
        if item is None:
            raise HTTPException(404)
        return {
            **_card(item),
            "body": item.body or "",
            "url": item.url,
            "revision": _revision(item),
            "ready": item.status == ItemStatus.READY,
            "editable": _editable(item),
        }

    @router.post("/edit")
    async def edit(request: Request, change: Edit) -> Response:
        user = await archive.authorize(request, "web")
        if any(len(tag) > 64 for tag in change.tags):
            raise HTTPException(422)
        async with transaction(archive.sessions) as session:
            item = await archive.store.get_item(session, user, change.id, lock=True)
            if item is None:
                raise HTTPException(404)
            if item.status != ItemStatus.READY or change.revision != _revision(item):
                raise HTTPException(409)
            if change.body is not None and change.body != item.body:
                if not _editable(item) or not change.body.strip():
                    raise HTTPException(422)
                body = change.body.strip()
                await archive.store.update_item(session, user, item.id, body=body, summary=None)
                index = await archive.index()
                await index.index_item(
                    session, user, item.id, index_text(title=item.title, body=body, url=item.url)
                )
            await archive.store.set_tags(session, user, item.id, change.tags)
        return Response(status_code=204)

    @router.post("/delete")
    async def remove(request: Request, change: Change) -> Response:
        user = await archive.authorize(request, "web")
        async with transaction(archive.sessions) as session:
            item = await archive.store.get_item(session, user, change.id, lock=True)
            if item is None:
                raise HTTPException(404)
            if change.revision != _revision(item) or item.status == ItemStatus.PENDING:
                raise HTTPException(409)
            await archive.store.delete_item(session, user, item.id)
        return Response(status_code=204)

    return router
