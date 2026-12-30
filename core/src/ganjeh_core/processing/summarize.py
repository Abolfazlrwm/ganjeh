"""Summaries: an LLM when configured, otherwise a cheap extractive summary."""

from __future__ import annotations

import logging
from collections import Counter

from ganjeh_core.providers.llm import LLM, LLMError
from ganjeh_core.text import sentences, snippet, tokenize

logger = logging.getLogger(__name__)

SUMMARY_SYSTEM = (
    "تو دستیار خلاصه‌سازی هستی. متن داده‌شده را در حداکثر سه جمله‌ی کوتاه و روان فارسی "
    "خلاصه کن. فقط از اطلاعات خود متن استفاده کن و چیزی اضافه نکن."
)


def extractive_summary(text: str, max_sentences: int = 2, max_chars: int = 320) -> str:
    """Pick the most central sentences (term-frequency centroid), in original order."""
    candidates = list(dict.fromkeys(s for s in sentences(text) if len(s) > 20))[:80]
    if not candidates:
        return snippet(text, max_chars)
    doc_tf = Counter(tokenize(text))
    scored = []
    for index, sentence in enumerate(candidates):
        terms = tokenize(sentence)
        if not terms:
            continue
        score = sum(doc_tf[t] for t in set(terms)) / (len(terms) ** 0.5)
        score *= 1.2 if index < 3 else 1.0  # lead bias: news and articles front-load
        scored.append((score, index, sentence))
    best = sorted(scored, reverse=True)[:max_sentences]
    summary = " ".join(s for _, _, s in sorted(best, key=lambda row: row[1]))
    return snippet(summary, max_chars)


async def summarize(text: str, llm: LLM | None) -> str:
    if llm is not None and len(text) > 400:
        try:
            result = await llm.complete(SUMMARY_SYSTEM, text[:6000], max_tokens=250)
            if result:
                return result
        except LLMError as exc:
            logger.warning("summary fell back to extractive: %s", type(exc).__name__)
    return extractive_summary(text)
