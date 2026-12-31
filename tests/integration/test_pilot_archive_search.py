from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import select

from ganjeh_core.config import Settings
from ganjeh_core.db.models import Chunk
from ganjeh_core.db.session import transaction
from ganjeh_core.search.pg import PgSearch
from ganjeh_worker import pilot_search
from ganjeh_worker.handlers import search_reply


async def test_semantic_search_reads_only_the_current_archive(sessions, store, monkeypatch):
    plain = PgSearch(None)
    settings = Settings(
        embedding_provider="none", hybrid_fallback_min_cosine=pilot_search.FALLBACK_FLOOR
    )
    search = pilot_search.PilotSearch.from_settings(settings, None)
    recipe = "خرید آرد برای کیک"
    ticket = "پرواز تهران به شیراز با شماره ۴۸۲۱"
    query = "بلیط هواپیما"
    model = Mock()
    model.embed_query.return_value = [0.0, 1.0]
    model.embed_documents.side_effect = lambda texts: [
        [0.0, 1.0] if text == ticket else [1.0, 0.0] for text in texts
    ]
    monkeypatch.setattr(pilot_search, "model", lambda: model)

    async with transaction(sessions) as db:
        owner = await store.get_or_create_user(db, "telegram", 17, 17)
        other = await store.get_or_create_user(db, "bale", 17, 17)

        async def save(backend, user, body, source):
            item = await store.create_item(db, user, kind="text", source=source, body=body)
            await backend.index_item(db, user, item, body)
            return item

        await save(plain, other, "یادداشت حساب دیگر", "bale")
        first = await save(plain, owner, recipe, "telegram")
        last = await save(search, owner, ticket, "telegram")
        await store.set_tags(db, owner, first, ["خرید"])
        assert await db.scalar(select(Chunk.id).where(Chunk.embedding.is_not(None))) is None
        assert not await plain.search(db, owner, query)
        assert not await search.search(db, owner, query, tag="خرید")
        assert not await search.search(db, owner, "4822")
        (exact,) = await search.search(db, owner, "4821")
        assert exact.item_id == last and exact.match == "keyword"
        model.embed_documents.assert_not_called()

        hits = await search.search(db, owner, query)
        assert [(h.item_id, h.match) for h in hits] == [(last, "vector")]
        chunks = await search.chunk_texts(db, owner, [hits[0].chunk_id])
        assert chunks[hits[0].chunk_id] == ticket
        model.embed_documents.assert_called_once_with([recipe, ticket])

        for name, cap in (("MAX_CHUNKS", 1), ("MAX_CHARS", len(recipe))):
            with monkeypatch.context() as limit:
                limit.setattr(pilot_search, name, cap)
                assert not await search.search(db, owner, query)
                assert (await search.search(db, owner, "شیراز"))[0].item_id == last
        model.embed_documents.assert_called_once()

    worker = SimpleNamespace(store=store, sessions=sessions, search=search)
    assert (await search_reply(worker, owner, query)).startswith(
        "پیشنهادهای نزدیک به «بلیط هواپیما»"
    )
    assert (await search_reply(worker, owner, "۴۸۲۱")).startswith("نتایج")
    model.embed_query.return_value = [1.0, 1.0]
    assert (await search_reply(worker, owner, query)).startswith("چیزی پیدا نکردم")
    assert (await search_reply(worker, owner, "آرد")).startswith("نتایج")

    async with transaction(sessions) as db:
        assert await store.delete_item(db, owner, last)
        found = await search.search(db, owner, "آرد")
        assert [h.item_id for h in found] == [first]
        model.embed_documents.assert_called_with([recipe])
        model.embed_query.side_effect = RuntimeError
        assert await search.search(db, owner, "آرد") == await plain.search(db, owner, "آرد")
