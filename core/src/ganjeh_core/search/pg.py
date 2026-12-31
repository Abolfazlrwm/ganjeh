"""Postgres backend: blind-index BM25 + exact per-user pgvector scan, fused with RRF.

Why not ``tsvector``? Content is encrypted, so Postgres never sees words;
the index stores keyed 64-bit term hashes instead (see ADR 0003). BM25 is
computed in SQL over those hashes with the same formula as
:mod:`ganjeh_core.search.memory`.

Why no HNSW index? Each query is scoped to one user's chunks (thousands, not
millions), where an exact scan is fast and, unlike filtered ANN, never misses
rows. It also lets the embedding model change dimension with a re-index.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date

from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, bindparam, delete, select, text
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_core.config import Settings
from ganjeh_core.db.models import Chunk, ChunkTerm, Item, ItemTag
from ganjeh_core.providers.embeddings import EmbeddingProvider
from ganjeh_core.search.chunking import chunk_text, index_text
from ganjeh_core.search.finglish import (
    keyword_query_terms,
    respell_for_vectors,
    respelling_terms,
)
from ganjeh_core.search.identifiers import identifier, is_lookup
from ganjeh_core.search.scoring import (
    K1,
    B,
    ChunkHit,
    SearchHit,
    SearchPage,
    rrf_fuse,
    within_margin,
)
from ganjeh_core.store import UserContext, day_window, normalize_tag
from ganjeh_core.text import term_frequencies

_BM25_SQL = text(
    """
    WITH stats AS (
        SELECT count(*)::float8 AS n, coalesce(avg(length), 1)::float8 AS avgdl
        FROM chunks WHERE user_id = :user_id
    ),
    q AS (SELECT DISTINCT unnest(:terms) AS term),
    df AS (
        SELECT ct.term, count(*)::float8 AS df
        FROM chunk_terms ct JOIN q ON q.term = ct.term
        WHERE ct.user_id = :user_id
        GROUP BY ct.term
    )
    SELECT c.id AS chunk_id, c.item_id,
           CASE WHEN CAST(:anchor AS bigint) IS NOT NULL THEN c.text_ct END AS candidate,
           sum(
             ln(1 + (s.n - df.df + 0.5) / (df.df + 0.5))
             * ct.tf * (CAST(:k1 AS float8) + 1)
             / (ct.tf + CAST(:k1 AS float8)
                * (1 - CAST(:b AS float8) + CAST(:b AS float8) * c.length / nullif(s.avgdl, 0)))
           ) AS score
    FROM chunk_terms ct
    JOIN df ON df.term = ct.term
    JOIN chunks c ON c.id = ct.chunk_id
    CROSS JOIN stats s
    WHERE ct.user_id = :user_id AND c.user_id = :user_id
      AND (CAST(:tag AS bigint) IS NULL OR c.item_id IN (
            SELECT item_id FROM item_tags WHERE user_id = :user_id AND tag = :tag))
      AND (CAST(:start_at AS timestamptz) IS NULL OR c.item_id IN (
            SELECT id FROM items WHERE user_id = :user_id
              AND created_at >= :start_at AND created_at < :end_at))
    GROUP BY c.id
    HAVING CAST(:anchor AS bigint) IS NULL OR bool_or(ct.term = CAST(:anchor AS bigint))
    ORDER BY score DESC, c.id
    LIMIT :limit
    """
).bindparams(bindparam("terms", type_=ARRAY(BigInteger)))


class PgSearch:
    def __init__(
        self,
        embedder: EmbeddingProvider | None,
        vector_weight: float = 1.0,
        vector_margin: float | None = None,
        *,
        fallback_min_cosine: float | None = None,
    ) -> None:
        self.embedder = embedder
        self.vector_weight = vector_weight
        self.vector_margin = vector_margin
        self.fallback_min_cosine = fallback_min_cosine

    @classmethod
    def from_settings(cls, settings: Settings, embedder: EmbeddingProvider | None) -> PgSearch:
        return cls(
            embedder,
            vector_weight=settings.hybrid_vector_weight,
            vector_margin=settings.vector_margin,
            fallback_min_cosine=settings.hybrid_fallback_min_cosine,
        )

    async def index_item(
        self, session: AsyncSession, ctx: UserContext, item_id: int, content: str
    ) -> int:
        """(Re)build the chunks, blind index and embeddings of one item."""
        await session.execute(
            delete(Chunk).where(Chunk.item_id == item_id, Chunk.user_id == ctx.id)
        )
        pieces = chunk_text(content)
        if not pieces:
            return 0
        vectors: Sequence[list[float] | None] = [None] * len(pieces)
        if self.embedder is not None:
            vectors = await asyncio.to_thread(self.embedder.embed_documents, pieces)
        for ordinal, (piece, vector) in enumerate(zip(pieces, vectors, strict=True)):
            terms = term_frequencies(piece)
            chunk = Chunk(
                item_id=item_id,
                user_id=ctx.id,
                ord=ordinal,
                length=max(1, sum(terms.values())),
                text_ct=ctx.cipher.encrypt(piece, "chunk.text"),
                embedding=vector,
            )
            session.add(chunk)
            await session.flush()
            postings: dict[int, int] = {}
            for term, tf in terms.items():
                key = ctx.cipher.term_hash(term)
                postings[key] = min(32767, postings.get(key, 0) + tf)
            if postings:
                await session.execute(
                    insert(ChunkTerm).values(
                        [
                            {"chunk_id": chunk.id, "term": k, "user_id": ctx.id, "tf": tf}
                            for k, tf in postings.items()
                        ]
                    )
                )
        return len(pieces)

    async def keyword(
        self,
        session: AsyncSession,
        ctx: UserContext,
        query: str,
        *,
        limit: int = 50,
        tag: str | None = None,
        day: date | None = None,
    ) -> list[ChunkHit]:
        terms = [ctx.cipher.term_hash(t) for t in keyword_query_terms(query)]
        if not terms or limit <= 0:
            return []
        start, end = day_window(day) if day else (None, None)
        params = {
            "user_id": ctx.id,
            "terms": terms,
            "start_at": start,
            "end_at": end,
            "k1": K1,
            "b": B,
            "tag": self._tag_hash(ctx, tag),
        }
        exact: list[ChunkHit] = []
        if (ref := identifier(query)) is not None:
            # A shared component is not proof of a whole code. Verify only scoped
            # anchor matches, before the candidate cutoff can hide the real item.
            candidates = await session.stream(
                _BM25_SQL,
                {**params, "anchor": ctx.cipher.term_hash(ref.anchor), "limit": None},
                execution_options={"yield_per": 50},
            )
            try:
                async for row in candidates:
                    if ref.matches(ctx.cipher.decrypt(row.candidate, "chunk.text")):
                        exact.append(ChunkHit(row.chunk_id, row.item_id, row.score, exact=True))
                        if len(exact) == limit:
                            break
            finally:
                await candidates.close()
            if ref.bare or len(exact) == limit:
                return exact

        rows = await session.execute(_BM25_SQL, {**params, "anchor": None, "limit": limit})
        seen = {hit.chunk_id for hit in exact}
        other = [ChunkHit(r.chunk_id, r.item_id, r.score) for r in rows if r.chunk_id not in seen]
        return (exact + other)[:limit]

    async def vector(
        self,
        session: AsyncSession,
        ctx: UserContext,
        query: str,
        *,
        limit: int = 50,
        tag: str | None = None,
        day: date | None = None,
    ) -> list[ChunkHit]:
        if self.embedder is None:
            return []
        lookup = respelling_terms(query)
        known = await self._known_terms(session, ctx, lookup) if lookup else set()
        q = await asyncio.to_thread(self.embedder.embed_query, respell_for_vectors(query, known))
        distance = Chunk.embedding.cosine_distance(bindparam("q", q, type_=Vector()))
        stmt = (
            select(Chunk.id, Chunk.item_id, distance.label("distance"))
            .where(Chunk.user_id == ctx.id, Chunk.embedding.is_not(None))
            .order_by(distance, Chunk.id)
            .limit(limit)
        )
        if day:
            start, end = day_window(day)
            stmt = stmt.join(Item, Item.id == Chunk.item_id).where(
                Item.user_id == ctx.id, Item.created_at >= start, Item.created_at < end
            )
        tag_hash = self._tag_hash(ctx, tag)
        if tag_hash is not None:
            stmt = stmt.where(
                Chunk.item_id.in_(
                    select(ItemTag.item_id).where(
                        ItemTag.user_id == ctx.id, ItemTag.tag == tag_hash
                    )
                )
            )
        rows = await session.execute(stmt)
        hits = [ChunkHit(int(r.id), int(r.item_id), 1.0 - float(r.distance)) for r in rows]
        return within_margin(hits, self.vector_margin)

    async def search_page(
        self,
        session: AsyncSession,
        ctx: UserContext,
        query: str,
        *,
        limit: int = 10,
        tag: str | None = None,
        day: date | None = None,
    ) -> SearchPage:
        keyword = await self.keyword(session, ctx, query, tag=tag, day=day)
        vector = (
            [] if is_lookup(query) else await self.vector(session, ctx, query, tag=tag, day=day)
        )
        hits = rrf_fuse(
            keyword,
            vector,
            limit=limit,
            vector_weight=self.vector_weight,
            fallback_min_cosine=self.fallback_min_cosine,
        )
        return SearchPage(hits)

    async def search(
        self,
        session: AsyncSession,
        ctx: UserContext,
        query: str,
        *,
        limit: int = 10,
        tag: str | None = None,
        day: date | None = None,
        mode: str = "hybrid",
    ) -> list[SearchHit]:
        if mode == "hybrid":
            page = await self.search_page(session, ctx, query, limit=limit, tag=tag, day=day)
            return page.hits
        keyword = (
            await self.keyword(session, ctx, query, tag=tag, day=day) if mode == "keyword" else []
        )
        vector = (
            await self.vector(session, ctx, query, tag=tag, day=day) if mode == "vector" else []
        )
        return rrf_fuse(keyword, vector, limit=limit, vector_weight=self.vector_weight)

    async def chunk_texts(
        self, session: AsyncSession, ctx: UserContext, chunk_ids: list[int]
    ) -> dict[int, str]:
        rows = await session.execute(
            select(Chunk.id, Chunk.text_ct).where(Chunk.user_id == ctx.id, Chunk.id.in_(chunk_ids))
        )
        return {int(r.id): ctx.cipher.decrypt(r.text_ct, "chunk.text") for r in rows}

    async def reindex_user(self, session: AsyncSession, ctx: UserContext) -> int:
        """Rebuild every item of a user (e.g. after switching embedding models)."""
        items = await session.scalars(select(Item).where(Item.user_id == ctx.id))
        total = 0
        for item in items:
            read = ctx.cipher.decrypt_optional
            content = index_text(
                title=read(item.title_ct, "item.title"),
                summary=read(item.summary_ct, "item.summary"),
                body=read(item.body_ct, "item.body"),
                url=read(item.url_ct, "item.url"),
            )
            total += await self.index_item(session, ctx, item.id, content)
        return total

    @staticmethod
    async def _known_terms(session: AsyncSession, ctx: UserContext, terms: set[str]) -> set[str]:
        """The subset of ``terms`` that occurs anywhere in this user's blind index."""
        by_hash = {ctx.cipher.term_hash(term): term for term in terms}
        rows = await session.scalars(
            select(ChunkTerm.term)
            .where(ChunkTerm.user_id == ctx.id, ChunkTerm.term.in_(list(by_hash)))
            .distinct()
        )
        return {by_hash[value] for value in rows}

    @staticmethod
    def _tag_hash(ctx: UserContext, tag: str | None) -> int | None:
        return None if not tag else ctx.cipher.term_hash(f"#{normalize_tag(tag)}")
