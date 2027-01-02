"""Search a small encrypted archive without storing embeddings between requests."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from functools import cache
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_core.db.models import Chunk
from ganjeh_core.providers.embeddings import EmbeddingProvider, FastEmbedProvider
from ganjeh_core.search.answer_types import screen_answer
from ganjeh_core.search.confidence import Separation
from ganjeh_core.search.evidence import screen_positions, suggestion_positions
from ganjeh_core.search.finglish import respell_for_vectors, respelling_terms
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import rank_vectors
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.search.scoring import ChunkHit, SearchPage, rrf_fuse, within_margin
from ganjeh_core.search.topics import competing_topic
from ganjeh_core.search.wording import matching_passages
from ganjeh_core.store import UserContext
from ganjeh_core.text import term_frequencies

MODEL = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
BUNDLE = Path(__file__).resolve().with_name("e5")
# Selected on the development notebook for this quantized graph, not E5 base.
FALLBACK_FLOOR = 0.82
RULE = Separation(neighbors=10, minimum_gap=0.018)
VNNI_FLAGS = frozenset({"avx2", "avx512f", "avx512bw", "avx512dq", "avx512vl", "avx512_vnni"})
DOCUMENT_BATCH = 8
MAX_CHUNKS = 96
MAX_CHARS = 8192
MAX_QUERY = 512
TIMEOUT = 6.0
_inference = threading.Lock()
logger = logging.getLogger(__name__)


class Passage(NamedTuple):
    chunk_id: int
    item_id: int
    text: str


def bundled() -> bool:
    return (BUNDLE / "onnx/model.onnx").is_file()


def cpu_flags() -> frozenset[str]:
    try:
        lines = Path("/proc/cpuinfo").read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return frozenset()
    cores = [
        frozenset(line.partition(":")[2].split()) for line in lines if line.startswith("flags")
    ]
    return cores[0].intersection(*cores[1:]) if cores else frozenset()


@cache
def model(*, control: bool = False) -> FastEmbedProvider:
    if not bundled():
        raise FileNotFoundError("Pilot model is not bundled")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    # Older x86 kernels can saturate intermediate sums. Only skip the slower
    # conversion when every core supports the graph's native VNNI path.
    return FastEmbedProvider(
        MODEL,
        model_path=str(BUNDLE),
        threads=1,
        batch_size=DOCUMENT_BATCH,
        x64_quant_precision=not control and not VNNI_FLAGS.issubset(cpu_flags()),
    )


type Vectors = list[tuple[int, int, list[float]]]


def _encode(
    provider: EmbeddingProvider, query: str, passages: list[Passage]
) -> tuple[list[float], Vectors]:
    texts = [p.text for p in passages]
    if respelling_terms(query):
        known = {term for text in texts for term in term_frequencies(text)}
        query = respell_for_vectors(query, known)
    prompt = provider.embed_query(query)
    documents = provider.embed_documents(texts)
    vectors = [
        (p.chunk_id, p.item_id, vector) for p, vector in zip(passages, documents, strict=True)
    ]
    return prompt, vectors


def rank(
    provider: EmbeddingProvider,
    query: str,
    passages: list[Passage],
    limit: int,
    margin: float | None,
) -> list[ChunkHit]:
    prompt, vectors = _encode(provider, query, passages)
    return rank_vectors(prompt, vectors, limit=limit, margin=margin)


def _infer[T](work: Callable[[EmbeddingProvider], T]) -> T | None:
    # A timeout cancels the waiter, not the ONNX thread. Never queue work behind it.
    if not _inference.acquire(blocking=False):
        return None
    try:
        return work(model())
    finally:
        _inference.release()


async def _on_cpu[T](work: Callable[[EmbeddingProvider], T]) -> T | None:
    try:
        async with asyncio.timeout(TIMEOUT):
            return await asyncio.to_thread(_infer, work)
    except Exception as exc:
        logger.warning("Pilot vectors unavailable (%s)", type(exc).__name__)
        return None


async def nearest(
    query: str, passages: list[Passage], limit: int, margin: float | None
) -> list[ChunkHit]:
    hits = await _on_cpu(lambda provider: rank(provider, query, passages, limit, margin))
    return hits or []


async def probe() -> bool:
    sample = [
        Passage(1, 1, "برای کیک دو لیوان آرد لازم است"),
        Passage(2, 2, "پرواز تهران به شیراز صبح پنجشنبه است"),
    ]
    hits = await nearest("بلیط هواپیما", sample, 1, None)
    return bool(hits and hits[0].item_id == 2)


def select_page(
    query: str,
    keyword: list[ChunkHit],
    raw: list[ChunkHit],
    passages: list[Passage],
    *,
    limit: int,
    weight: float,
    margin: float | None,
    floor: float | None,
) -> SearchPage:
    vector = within_margin(raw[:50], margin)
    hits = rrf_fuse(keyword, vector, limit=limit, vector_weight=weight)
    if RULE.uncertain(query, keyword, raw, [p.text for p in passages], fallback_floor=floor):
        return SearchPage([], suggestions=hits)
    return SearchPage(hits)


def _supports_topic(
    provider: EmbeddingProvider,
    topic: str,
    vectors: Vectors,
    chunk_id: int,
    floor: float | None,
) -> bool:
    # Being first in a one-note archive is not independent evidence.
    if len({item for _, item, _ in vectors}) < 2:
        return False
    try:
        prompt = provider.embed_query(topic)
    except Exception as exc:
        logger.warning("Topic check unavailable (%s)", type(exc).__name__)
        return False
    probe = rank_vectors(prompt, vectors, limit=MAX_CHUNKS, margin=None)
    if probe[0].chunk_id != chunk_id or probe[0].score == probe[1].score:
        return False
    return not RULE.uncertain(topic, (), probe, (), fallback_floor=floor)


def ranked_page(
    provider: EmbeddingProvider,
    query: str,
    keyword: list[ChunkHit],
    passages: list[Passage],
    *,
    limit: int,
    weight: float,
    margin: float | None,
    floor: float | None,
) -> tuple[list[ChunkHit], SearchPage]:
    prompt, vectors = _encode(provider, query, passages)
    raw = rank_vectors(prompt, vectors, limit=MAX_CHUNKS, margin=None)
    page = select_page(
        query, keyword, raw, passages, limit=limit, weight=weight, margin=margin, floor=floor
    )
    if not page.hits or not keyword or any(hit.exact for hit in keyword):
        return raw, page
    by_chunk = {p.chunk_id: p.text for p in passages}
    first, *rest = page.hits
    topic = competing_topic(
        query, by_chunk[first.chunk_id], [by_chunk[hit.chunk_id] for hit in rest]
    )
    if not topic:
        return raw, page
    if _supports_topic(provider, topic, vectors, first.chunk_id, floor):
        return raw, SearchPage(page.hits, topic_supported=True)
    return raw, SearchPage([], suggestions=page.hits, topic_supported=False)


def search_with_wording(
    provider: EmbeddingProvider,
    query: str,
    keyword: list[ChunkHit],
    passages: list[Passage],
    *,
    limit: int,
    weight: float,
    margin: float | None,
    floor: float | None,
) -> tuple[list[ChunkHit], SearchPage, SearchPage]:
    raw, prior = ranked_page(
        provider, query, keyword, passages, limit=limit, weight=weight, margin=margin, floor=floor
    )
    if not raw or any(hit.exact for hit in keyword):
        return raw, prior, prior
    positions = matching_passages(query, [p.text for p in passages])
    if positions is None:
        return raw, prior, prior
    if not positions:
        deferred = SearchPage(
            [], suggestions=prior.hits or prior.suggestions, topic_supported=False
        )
        return raw, prior, deferred

    # A phrase can be outside the original five. Restrict both rankings to the
    # supporting chunks, not all chunks of a matching item.
    allowed = {passages[i].chunk_id for i in positions}
    hits = rrf_fuse(
        [hit for hit in keyword if hit.chunk_id in allowed],
        [hit for hit in raw if hit.chunk_id in allowed],
        limit=limit,
        vector_weight=weight,
    )
    page = SearchPage([replace(hit, match="wording") for hit in hits])
    return raw, prior, page


def review_evidence(
    query: str, keyword: list[ChunkHit], passages: list[Passage], page: SearchPage
) -> tuple[SearchPage, SearchPage]:
    if not page.hits or any(hit.exact for hit in keyword):
        return page, page
    by_chunk = {p.chunk_id: p.text for p in passages}
    before, after = screen_positions(query, [by_chunk[h.chunk_id] for h in page.hits])

    def page_for(positions: list[int] | None, fallback: SearchPage) -> SearchPage:
        if positions is None or len(positions) == len(page.hits):
            return page
        if not positions:
            return SearchPage([], suggestions=fallback.hits, topic_supported=False)
        return SearchPage([page.hits[i] for i in positions])

    eligible = page_for(before, page)
    return eligible, eligible if before == after else page_for(after, eligible)


def check_evidence(
    query: str, keyword: list[ChunkHit], passages: list[Passage], page: SearchPage
) -> SearchPage:
    return review_evidence(query, keyword, passages, page)[1]


def refine_suggestions(query: str, passages: list[Passage], page: SearchPage) -> SearchPage:
    if page.hits or not page.suggestions:
        return page
    by_chunk = {p.chunk_id: p.text for p in passages}
    kept = suggestion_positions(
        query,
        [by_chunk[hit.chunk_id] for hit in page.suggestions],
        partial=page.topic_supported is False,
    )
    if not kept:
        return SearchPage([])
    if len(kept) == len(page.suggestions):
        return page
    return replace(page, suggestions=[page.suggestions[i] for i in kept])


def check_answer_type(
    query: str, keyword: list[ChunkHit], passages: list[Passage], page: SearchPage
) -> SearchPage:
    candidates = page.hits or page.suggestions
    if not candidates or any(hit.exact for hit in keyword):
        return page
    # A weak vector ranking is not evidence of a missing detail.
    if not page.hits and page.topic_supported is not False:
        return page
    by_chunk = {p.chunk_id: p.text for p in passages}
    choice = screen_answer(
        query, [by_chunk[h.chunk_id] for h in candidates], deferred=not page.hits
    )
    if choice is None:
        return page
    direct, nearby = choice
    return SearchPage(
        [candidates[i] for i in direct],
        suggestions=[candidates[i] for i in nearby],
        topic_supported=False if nearby else None,
    )


class PilotSearch(PgSearch):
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
        if is_lookup(query):
            return await super().search_page(session, ctx, query, limit=limit, tag=tag, day=day)
        keyword = await self.keyword(session, ctx, query, tag=tag, day=day)
        passages = await self._passages(session, ctx, query, limit=limit, tag=tag, day=day)

        def finish(page: SearchPage) -> SearchPage:
            checked = check_evidence(query, keyword, passages, page)
            refined = refine_suggestions(query, passages, checked)
            return check_answer_type(query, keyword, passages, refined)

        def retrieve(provider: EmbeddingProvider) -> SearchPage:
            _, _, page = search_with_wording(
                provider,
                query,
                keyword,
                passages,
                limit=limit,
                weight=self.vector_weight,
                margin=self.vector_margin,
                floor=self.fallback_min_cosine,
            )
            return finish(page)

        if passages and (page := await _on_cpu(retrieve)) is not None:
            return page
        fallback = SearchPage(rrf_fuse(keyword, [], limit=limit))
        return finish(fallback) if passages else fallback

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
        passages = await self._passages(session, ctx, query, limit=limit, tag=tag, day=day)
        if not passages:
            return []
        return await nearest(query, passages, limit, self.vector_margin)

    async def _passages(
        self,
        session: AsyncSession,
        ctx: UserContext,
        query: str,
        *,
        limit: int,
        tag: str | None,
        day: date | None,
    ) -> list[Passage]:
        if tag or day or limit <= 0 or not query.strip() or len(query) > MAX_QUERY:
            return []
        rows = (
            await session.execute(
                select(Chunk.id, Chunk.item_id, Chunk.text_ct)
                .where(Chunk.user_id == ctx.id)
                .order_by(Chunk.id)
                .limit(MAX_CHUNKS + 1)
            )
        ).all()
        # A prefix of an archive would systematically favor older notes.
        if not rows or len(rows) > MAX_CHUNKS:
            return []
        passages = [
            Passage(row.id, row.item_id, ctx.cipher.decrypt(row.text_ct, "chunk.text"))
            for row in rows
        ]
        if sum(len(p.text) for p in passages) > MAX_CHARS:
            return []
        return passages
