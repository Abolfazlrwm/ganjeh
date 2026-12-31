"""Isolate a Persian qualifier that the displayed passage does not account for."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from ganjeh_core.text import STOPWORDS, ZWNJ, fold, token_groups, tokenize

# Stop before the question about the object, e.g. "رو کجا گذاشتم؟".
_BOUNDARY = re.compile(
    r"(?<![\w\u200c])(?:رو|را|که|چرا|چطور|چطوری|چجوری|چقدر|کدوم|کدام|کی|کجا|کیه|چی|چیه|"
    r"چند|چه|با|تا|باید|بودم|داشت|دارم|کردم|کردیم|گرفتم|گرفته)(?![\w\u200c])"
)
_FILLERS = frozenset("برا توی روی واسه ایا بودیم داریم داره داری میکنه میشه هستش".split())


def _close_spelling(word: str, term: str, *, minimum: int = 4) -> bool:
    """Allow one edit or adjacent swap, but not on codes or short words."""
    if min(len(word), len(term)) < minimum or abs(len(word) - len(term)) > 1:
        return False
    if term.isascii() or not term.isalpha():
        return False
    if len(word) < len(term):
        word, term = term, word
    i = 0
    while i < len(term) and word[i] == term[i]:
        i += 1
    if len(word) != len(term):
        return word[i + 1 :] == term[i:]
    return word[i + 1 :] == term[i + 1 :] or (
        word[i : i + 2] == term[i : i + 2][::-1] and word[i + 2 :] == term[i + 2 :]
    )


def missing_topic(query: str, leading: str, alternatives: Sequence[str]) -> str | None:
    phrase = _BOUNDARY.split(fold(query), maxsplit=1)[0]
    groups = [group for group in token_groups(phrase) if group[0] not in _FILLERS]
    if len(groups) < 2 or any(g[0].isascii() or not g[0].isalpha() for g in groups):
        return None
    terms = set(tokenize(leading))
    anchor = next((i for i, group in enumerate(groups) if not terms.isdisjoint(group)), None)
    # A lone match near the end of a longer paraphrase is a weak phrase boundary.
    if anchor is None or (anchor > 0 and len(groups) - anchor < 3):
        return None
    missing = [
        group[0]
        for group in groups[anchor + 1 :]
        if len(group[0]) >= 3
        and terms.isdisjoint(group)
        and not any(_close_spelling(group[0], term) for term in terms)
    ]
    if not 1 <= len(missing) <= 3:
        return None
    # Another visible passage can answer the whole phrase. Never pool partial matches.
    for passage in alternatives:
        other = set(tokenize(passage))
        if all(not other.isdisjoint(group) for group in groups):
            return None
    return " ".join(missing)


def _slots(text: str) -> Iterator[tuple[tuple[str, str], str]]:
    # Retain connectors such as «به» in «ورود به». The empty word marks the start.
    words = ["", *re.findall(r"[^\W_]+", fold(text).replace(ZWNJ, ""))]
    for i in range(2, len(words)):
        left, head, value = words[i - 2 : i + 1]
        if not any(w and w not in STOPWORDS and w not in _FILLERS for w in (left, head)):
            continue
        if value in STOPWORDS or value in _FILLERS or _BOUNDARY.fullmatch(value):
            continue
        if value.isalpha() and len(value) >= 3:
            yield (left, head), value


def competing_topic(query: str, leading: str, alternatives: Sequence[str]) -> str | None:
    """Require a different qualifier in the same slot, not just a missing word."""
    topic = missing_topic(query, leading, alternatives)
    if not topic:
        return None
    word = topic.partition(" ")[0]
    phrase = _BOUNDARY.split(fold(query), maxsplit=1)[0]
    places = {slot for slot, value in _slots(phrase) if value == word}
    for slot, other in _slots(leading):
        # At an aligned position even a three-letter word may contain a typo.
        if slot in places and not _close_spelling(word, other, minimum=3):
            return topic
    return None
