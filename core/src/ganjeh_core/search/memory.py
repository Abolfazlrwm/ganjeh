"""In-memory reference implementation of the search engine.

Same tokenizer, chunking, BM25 and RRF as the Postgres backend; used by the
evaluation harness (fast, hermetic) and as an oracle in integration tests.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ganjeh_core.search.chunking import chunk_text
from ganjeh_core.search.finglish import keyword_query_terms, respell_for_vectors
from ganjeh_core.search.identifiers import identifier, is_lookup
from ganjeh_core.search.scoring import (
    ChunkHit,
    SearchHit,
    bm25_term,
    idf,
    rrf_fuse,
    within_margin,
)
from ganjeh_core.text import term_frequencies

if TYPE_CHECKING:
    from ganjeh_core.providers.embeddings import EmbeddingProvider


@dataclass
class _Chunk:
    chunk_id: int
    item_id: int
    text: str
    terms: Counter[str]
    length: int
    vector: list[float] | None = None


@dataclass
class MemoryIndex:
    embedder: EmbeddingProvider | None = None
    vector_weight: float = 1.0
    vector_margin: float | None = None
    fallback_min_cosine: float | None = field(default=None, kw_only=True)
    chunks: list[_Chunk] = field(default_factory=list)
    _postings: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))

    def add(self, item_id: int, text: str) -> None:
        pieces = chunk_text(text) or [text]
        vectors = self.embedder.embed_documents(pieces) if self.embedder else [None] * len(pieces)
        for piece, vector in zip(pieces, vectors, strict=True):
            terms = term_frequencies(piece)
            chunk = _Chunk(len(self.chunks), item_id, piece, terms, sum(terms.values()), vector)
            self.chunks.append(chunk)
            for term in terms:
                self._postings[term].append(chunk.chunk_id)

    def keyword(self, query: str, limit: int = 50) -> list[ChunkHit]:
        if not self.chunks:
            return []
        n = len(self.chunks)
        avg = sum(c.length for c in self.chunks) / n
        scores: dict[int, float] = defaultdict(float)
        for term in keyword_query_terms(query):
            postings = self._postings.get(term, [])
            if not postings:
                continue
            term_idf = idf(n, len(postings))
            for chunk_id in postings:
                chunk = self.chunks[chunk_id]
                scores[chunk_id] += bm25_term(chunk.terms[term], chunk.length, avg, term_idf)
        ranked = sorted(scores, key=lambda cid: (-scores[cid], cid))
        exact: set[int] = set()
        if (ref := identifier(query)) is not None:
            exact = {
                cid
                for cid in self._postings.get(ref.anchor, [])
                if cid in scores and ref.matches(self.chunks[cid].text)
            }
            if ref.bare:
                ranked = [cid for cid in ranked if cid in exact]
            else:
                ranked.sort(key=lambda cid: cid not in exact)
        return [
            ChunkHit(cid, self.chunks[cid].item_id, scores[cid], exact=cid in exact)
            for cid in ranked[:limit]
        ]

    def vector(self, query: str, limit: int = 50) -> list[ChunkHit]:
        if self.embedder is None or not self.chunks:
            return []
        q = self.embedder.embed_query(respell_for_vectors(query, self._postings))
        vectors = ((c.chunk_id, c.item_id, c.vector) for c in self.chunks if c.vector is not None)
        return rank_vectors(q, vectors, limit=limit, margin=self.vector_margin)

    def search(self, query: str, limit: int = 10, mode: str = "hybrid") -> list[SearchHit]:
        keyword = self.keyword(query) if mode in ("hybrid", "keyword") else []
        use_vectors = mode == "vector" or (mode == "hybrid" and not is_lookup(query))
        vector = self.vector(query) if use_vectors else []
        return rrf_fuse(
            keyword,
            vector,
            limit=limit,
            vector_weight=self.vector_weight,
            fallback_min_cosine=self.fallback_min_cosine if mode == "hybrid" else None,
        )


def rank_vectors(
    query: list[float],
    vectors: Iterable[tuple[int, int, list[float]]],
    *,
    limit: int,
    margin: float | None,
) -> list[ChunkHit]:
    hits = [ChunkHit(cid, item, _cosine(query, vector)) for cid, item, vector in vectors]
    hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    return within_margin(hits[:limit], margin)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
