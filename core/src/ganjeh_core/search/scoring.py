"""BM25 and Reciprocal Rank Fusion, shared by the Postgres and in-memory backends.

RRF follows Abolfazlrwm/docubot (``apps/chat/retrieval.py``, MIT): each
signal contributes ``1 / (k + rank)``; items seen by both signals accumulate
weight from both rankings; ties are broken by id for determinism.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

K1: Final = 1.2
B: Final = 0.75
RRF_K: Final = 60


def idf(n_docs: float, df: float) -> float:
    """BM25+ style IDF that never goes negative."""
    return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))


def bm25_term(tf: float, length: float, avg_length: float, term_idf: float) -> float:
    norm = 1.0 - B + B * (length / avg_length if avg_length else 1.0)
    return term_idf * tf * (K1 + 1.0) / (tf + K1 * norm)


@dataclass(frozen=True)
class ChunkHit:
    chunk_id: int
    item_id: int
    score: float
    exact: bool = False


@dataclass(frozen=True)
class SearchHit:
    item_id: int
    chunk_id: int  # best-matching chunk (for snippets and citations)
    score: float  # RRF weight
    match: str  # "keyword", "vector", "both" or a verified "wording" match


@dataclass(frozen=True)
class SearchPage:
    hits: list[SearchHit]
    suggestions: list[SearchHit] = field(default_factory=list)
    topic_supported: bool | None = None  # None when no separate qualifier was tested.


def within_margin(hits: Sequence[ChunkHit], margin: float | None) -> list[ChunkHit]:
    """Keep vector hits within the requested similarity gap of the top result."""
    if margin is None or not hits:
        return list(hits)
    best = max(hit.score for hit in hits)
    return [hit for hit in hits if hit.score >= best - margin]


def collapse_to_items(hits: Iterable[ChunkHit]) -> list[ChunkHit]:
    """Keep the best chunk per item, preserving rank order."""
    seen: set[int] = set()
    out: list[ChunkHit] = []
    for hit in hits:
        if hit.item_id not in seen:
            seen.add(hit.item_id)
            out.append(hit)
    return out


def rrf_fuse(
    keyword: Sequence[ChunkHit],
    vector: Sequence[ChunkHit],
    *,
    limit: int,
    k: int = RRF_K,
    vector_weight: float = 1.0,
    fallback_min_cosine: float | None = None,
) -> list[SearchHit]:
    """Fuse ranked chunks by item. The fallback floor uses the top cosine, not RRF scores."""
    if (
        fallback_min_cosine is not None
        and not keyword
        and vector
        and vector[0].score < fallback_min_cosine
    ):
        return []
    weights: dict[int, float] = defaultdict(float)
    best_chunk: dict[int, tuple[float, int]] = {}
    exact_chunks: dict[int, int] = {}
    signals: dict[int, set[str]] = defaultdict(set)
    for name, ranking, weight in (("keyword", keyword, 1.0), ("vector", vector, vector_weight)):
        for rank, hit in enumerate(collapse_to_items(ranking), start=1):
            contribution = weight / (k + rank)
            weights[hit.item_id] += contribution
            signals[hit.item_id].add(name)
            if name == "keyword" and hit.exact:
                exact_chunks[hit.item_id] = hit.chunk_id
            # Both rankings can find the same document through different passages.
            previous = best_chunk.get(hit.item_id)
            if previous is None or contribution > previous[0]:
                best_chunk[hit.item_id] = (contribution, hit.chunk_id)
    # Protect the matching passage before truncation, regardless of the vector weight.
    order = sorted(weights, key=lambda item: (item not in exact_chunks, -weights[item], item))[
        :limit
    ]
    return [
        SearchHit(
            item_id=item,
            chunk_id=exact_chunks.get(item, best_chunk[item][1]),
            score=round(weights[item], 6),
            match="both" if len(signals[item]) > 1 else next(iter(signals[item])),
        )
        for item in order
    ]
