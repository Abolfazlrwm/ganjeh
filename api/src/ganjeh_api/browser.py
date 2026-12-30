"""Search and user-confirmed snippets for the browser side panel."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ganjeh_api.clients import Archive
from ganjeh_core.answer import sources_for
from ganjeh_core.db.models import ItemKind, ItemStatus
from ganjeh_core.db.session import transaction
from ganjeh_core.jalali import format_jalali
from ganjeh_core.processing.tagging import rule_tags
from ganjeh_core.search.chunking import index_text
from ganjeh_core.text import normalize, snippet


class Clip(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=10000)

    def address(self) -> str:
        try:
            address = urlsplit(self.url)
        except ValueError:
            raise HTTPException(422) from None
        if (
            address.scheme not in {"http", "https"}
            or not address.hostname
            or address.username is not None
            or address.query
            or address.fragment
            or any(c.isspace() for c in self.url)
        ):
            raise HTTPException(422)
        return self.url


class Query(BaseModel):
    query: str = Field(min_length=1, max_length=500)


def browser_router(archive: Archive) -> APIRouter:
    router = APIRouter(prefix="/v1/browser")

    @router.post("/check")
    async def check(request: Request) -> Response:
        await archive.authorize(request, "browser")
        return Response(status_code=204)

    @router.post("/clip")
    async def save(request: Request, clip: Clip) -> dict[str, str]:
        user = await archive.authorize(request, "browser")
        url = clip.address()
        limit = archive.settings.daily_quota_items
        if (
            limit is not None
            and not (await archive.limiter.daily(f"u{user.id}:save", limit)).allowed
        ):
            raise HTTPException(429)
        body = normalize(clip.body)
        title = normalize(clip.title) or None
        content = index_text(title=title, body=body, url=url)
        tags = rule_tags(ItemKind.LINK, content, url)
        index = await archive.index()
        async with transaction(archive.sessions) as session:
            item_id = await archive.store.create_item(
                session,
                user,
                kind=ItemKind.LINK,
                source="browser",
                title=title,
                body=body,
                url=url,
                status=ItemStatus.READY,
            )
            await archive.store.set_tags(session, user, item_id, tags)
            await index.index_item(session, user, item_id, content)
        return {"id": str(item_id)}

    @router.post("/search")
    async def search(request: Request, query: Query) -> list[dict[str, str]]:
        user = await archive.authorize(request, "browser")
        if not query.query.strip():
            raise HTTPException(422)
        index = await archive.index()
        async with archive.sessions() as session:
            sources = await sources_for(session, user, index, archive.store, query.query.strip())
        return [
            {
                "id": str(s.item_id),
                "date": format_jalali(s.created_at),
                "title": s.label,
                "text": snippet(s.text, 250),
            }
            for s in sources
        ]

    return router
