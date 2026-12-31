from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ganjeh_core.config import Settings
from ganjeh_core.db.session import transaction
from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store

DOCS = [
    "رسید قسط وام مسکن بانک ملت برای آذر ماه پرداخت شد",
    "لیست خرید: نان، شیر، پنیر و گوجه برای صبحانه",
    "مقاله‌ای درباره‌ی یادگیری ماشین و شبکه‌های عصبی به زبان فارسی",
    "آدرس مطب دکتر دندانپزشک در خیابان چهارباغ اصفهان",
    "کتاب‌های پیشنهادی برای مطالعه در تعطیلات نوروز",
    "رمز وای‌فای کافه: ۸۸۷۷۶۶۵۵",
]


@pytest.fixture
def search() -> PgSearch:
    return PgSearch(HashEmbedding(64))


async def _seed(sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch):
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "telegram", 1, 1)
        ids = []
        for doc in DOCS:
            item_id = await store.create_item(s, ctx, kind="text", source="telegram", body=doc)
            await search.index_item(s, ctx, item_id, doc)
            ids.append(item_id)
    return ctx, ids


async def test_keyword_search_handles_persian_spelling_variants(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, ids = await _seed(sessions, store, search)
    async with sessions() as s:
        for query, expected in [
            ("قسط وام", ids[0]),
            ("كتابها نوروز", ids[4]),  # Arabic kaf, no ZWNJ
            ("رمز وای فای", ids[5]),
            ("ramz wifi", ids[5]),
            ("88776655", ids[5]),  # ASCII digits find Persian digits
            ("دندانپزشک اصفهان", ids[3]),
        ]:
            hits = await search.keyword(s, ctx, query)
            assert hits, query
            assert hits[0].item_id == expected, query


async def test_postgres_bm25_matches_reference_implementation(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, ids = await _seed(sessions, store, search)
    memory = MemoryIndex()
    for item_id, doc in zip(ids, DOCS, strict=True):
        memory.add(item_id, doc)
    async with sessions() as s:
        for query in [
            "قسط وام بانک",
            "خرید نان",
            "یادگیری ماشین فارسی",
            "کتاب برای مطالعه",
            "ramz wifi",
        ]:
            pg_hits = await search.keyword(s, ctx, query)
            mem_hits = memory.keyword(query)
            assert [h.item_id for h in pg_hits] == [h.item_id for h in mem_hits], query
            for a, b in zip(pg_hits, mem_hits, strict=True):
                assert a.score == pytest.approx(b.score, rel=1e-6)


async def test_hybrid_search_and_isolation(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, ids = await _seed(sessions, store, search)
    async with transaction(sessions) as s:
        intruder = await store.get_or_create_user(s, "telegram", 2, 2)
    async with sessions() as s:
        hits = await search.search(s, ctx, "وام مسکن")
        assert hits[0].item_id == ids[0]
        assert hits[0].match == "both"
        assert await search.search(s, intruder, "وام مسکن") == []
        texts = await search.chunk_texts(s, ctx, [hits[0].chunk_id])
        assert "وام" in texts[hits[0].chunk_id]
        assert await search.chunk_texts(s, intruder, [hits[0].chunk_id]) == {}


async def test_finglish_vector_query_matches_reference_implementation(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, ids = await _seed(sessions, store, search)
    memory = MemoryIndex(HashEmbedding(64))
    for item_id, doc in zip(ids, DOCS, strict=True):
        memory.add(item_id, doc)
    async with sessions() as s:
        for query in ["ramz wifi kafe", "ghest vam maskan", "ketab baraye motalee"]:
            pg_hits = await search.vector(s, ctx, query)
            mem_hits = memory.vector(query)
            assert [h.item_id for h in pg_hits] == [h.item_id for h in mem_hits], query
            for a, b in zip(pg_hits, mem_hits, strict=True):
                assert a.score == pytest.approx(b.score, rel=1e-6)
        assert (await search.vector(s, ctx, "ramz wifi kafe"))[0].item_id == ids[5]


async def test_exact_codes_survive_partial_matches_and_stay_inside_filters(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    from datetime import datetime, timedelta

    from ganjeh_core.jalali import TEHRAN

    when = datetime(2026, 12, 8, 15, tzinfo=TEHRAN)
    later = when + timedelta(days=1)
    embedder = HashEmbedding(32)
    pg = PgSearch(embedder, vector_weight=100, vector_margin=0.03)
    memory = MemoryIndex(embedder, vector_weight=100, vector_margin=0.03)
    exact = "رسید خرید لوازم نقاشی با شناسهٔ پستی XY-۰۰۴۲"
    async with transaction(sessions) as session:
        owner = await store.get_or_create_user(session, "telegram", 71, 71)
        other = await store.get_or_create_user(session, "bale", 71, 71)
        items = []
        # Same two terms, higher BM25 scores, wrong code. Cross a cursor batch.
        for body in ["پیگیری xy 0042"] * 53 + [exact]:
            item = await store.create_item(
                session, owner, kind="text", source="telegram", body=body, created_at=when
            )
            await pg.index_item(session, owner, item, body)
            memory.add(item, body)
            items.append(item)
        await store.set_tags(session, owner, items[-1], ["مرسوله"])
        await store.set_tags(session, owner, items[0], ["خرید"])
        foreign = await store.create_item(session, other, kind="text", source="bale", body=exact)
        await pg.index_item(session, other, foreign, exact)

    async with sessions() as session:
        code = "xy-٠٠٤٢"
        (only,) = await pg.search(session, owner, code, day=when.date(), tag="مرسوله")
        assert only.item_id == items[-1] and only.match == "keyword"
        assert await pg.search(session, owner, code, day=later.date()) == []
        assert await pg.search(session, owner, code, tag="خرید") == []
        assert await pg.search(session, owner, "xy-004") == []
        assert [hit.item_id for hit in await pg.search(session, other, code)] == [foreign]
        mixed = "پیگیری XY-0042"
        (first,) = await pg.keyword(session, owner, mixed, limit=1)
        assert first.exact and first.item_id == items[-1]
        for query in (code, mixed):
            found = await pg.search(session, owner, query, limit=5)
            assert found[0].item_id == items[-1]
            assert [h.item_id for h in found] == [h.item_id for h in memory.search(query, limit=5)]
            snippets = await pg.chunk_texts(session, owner, [found[0].chunk_id])
            assert snippets[found[0].chunk_id] == exact


async def test_hybrid_floor_only_filters_unmatched_queries(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    embedder = HashEmbedding(64)
    default = PgSearch.from_settings(Settings(hybrid_fallback_min_cosine=None), embedder)
    settings = Settings(hybrid_fallback_min_cosine=0.99)
    guarded = PgSearch.from_settings(settings, embedder)
    ctx, ids = await _seed(sessions, store, default)
    memory = MemoryIndex(
        embedder,
        settings.hybrid_vector_weight,
        settings.vector_margin,
        fallback_min_cosine=settings.hybrid_fallback_min_cosine,
    )
    for item_id, doc in zip(ids, DOCS, strict=True):
        memory.add(item_id, doc)

    query = "پادکست نجوم"
    async with sessions() as session:
        assert not await default.keyword(session, ctx, query)
        assert await default.search(session, ctx, query)
        assert await guarded.search(session, ctx, query) == memory.search(query) == []
        assert await guarded.search(session, ctx, query, mode="vector")
        assert memory.search(query, mode="vector")
        literal = "قسط وام"
        hits = await default.search(session, ctx, literal)
        assert hits == await guarded.search(session, ctx, literal)
        assert [hit.item_id for hit in hits] == [hit.item_id for hit in memory.search(literal)]


async def test_tag_filter_restricts_results(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, ids = await _seed(sessions, store, search)
    async with transaction(sessions) as s:
        await store.set_tags(s, ctx, ids[1], ["خرید"])
    async with sessions() as s:
        hits = await search.search(s, ctx, "برای", tag="خرید")
        assert [h.item_id for h in hits] == [ids[1]]


async def test_index_stores_no_plaintext_terms(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    await _seed(sessions, store, search)
    async with sessions() as s:
        raw = await s.execute(text("SELECT text_ct FROM chunks"))
        for (blob,) in raw:
            assert "وام".encode() not in bytes(blob)
        column_types = await s.execute(
            text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'chunk_terms' AND column_name = 'term'"
            )
        )
        assert column_types.scalar_one() == "bigint"


async def test_reindex_rebuilds_chunks(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    ctx, _ = await _seed(sessions, store, search)
    async with transaction(sessions) as s:
        assert await search.reindex_user(s, ctx) == len(DOCS)
    async with sessions() as s:
        assert (await search.keyword(s, ctx, "قسط"))[0].item_id


async def test_reindex_preserves_url_and_summary_with_an_empty_body(
    sessions: async_sessionmaker[AsyncSession], store: Store, search: PgSearch
) -> None:
    from ganjeh_core.db.models import ItemStatus
    from ganjeh_core.search.chunking import index_text

    title = "کارگاه"
    summary = "آموزش سفالگری"
    url = "https://example.org/pottery"
    async with transaction(sessions) as session:
        user = await store.get_or_create_user(session, "bale", 9, 9)
        item_id = await store.create_item(
            session,
            user,
            kind="link",
            source="bale",
            title=title,
            body="",
            url=url,
            status=ItemStatus.READY,
        )
        await store.update_item(session, user, item_id, summary=summary)
        await search.index_item(
            session, user, item_id, index_text(title=title, summary=summary, body="", url=url)
        )
    for rebuild in (False, True):
        async with transaction(sessions) as session:
            if rebuild:
                await search.reindex_user(session, user)
            for query in ("کارگاه", "سفالگری", "pottery"):
                (hit,) = await search.keyword(session, user, query)
                assert hit.item_id == item_id
                pieces = await search.chunk_texts(session, user, [hit.chunk_id])
                assert pieces[hit.chunk_id] == f"{title} {summary} {url}"
