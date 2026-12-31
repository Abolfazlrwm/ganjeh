"""Decide when a close group of neighbors is too ambiguous to show by default."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ganjeh_core.search.finglish import respell_for_vectors, respelling_terms
from ganjeh_core.search.scoring import ChunkHit, collapse_to_items
from ganjeh_core.text import token_groups, tokenize


def covers_query(query: str, passages: Sequence[str]) -> bool:
    terms = [set(tokenize(text)) for text in passages]
    if respelling_terms(query):
        known = {term for chunk in terms for term in chunk}
        query = respell_for_vectors(query, known)
    # A word and its stems are alternatives, not independent evidence.
    words = [set(group) for group in token_groups(query)]
    return bool(words) and any(all(group & chunk for group in words) for chunk in terms)


@dataclass(frozen=True)
class Separation:
    neighbors: int
    minimum_gap: float

    def uncertain(
        self,
        query: str,
        keyword: Sequence[ChunkHit],
        vector: Sequence[ChunkHit],
        passages: Sequence[str],
        *,
        fallback_floor: float | None,
    ) -> bool:
        if not vector or any(hit.exact for hit in keyword):
            return False
        first = vector[0]
        if not keyword and fallback_floor is not None and first.score < fallback_floor:
            return True
        if keyword and keyword[0].item_id == first.item_id:
            return False
        # Inspect distinct notes before the vector margin removes competitors.
        group = collapse_to_items(vector)[: self.neighbors]
        if len(group) < 2 or first.score - group[-1].score >= self.minimum_gap:
            return False
        return not keyword or not covers_query(query, passages)
