"""Bounded query expansion for Persian typed in Latin script ("Finglish").

Keyword search ORs a few Persian spellings of each Latin word into BM25, next to
the literal word. Vector search cannot take a bag of alternatives, so
:func:`respell_for_vectors` rewrites the query with one spelling per word,
picked among the spellings the user's own archive contains.
"""

from __future__ import annotations

import re
from collections.abc import Container
from typing import Final

from ganjeh_core.text import fold, query_terms, tokenize

_LATIN_WORD: Final = re.compile(r"[a-z]{3,20}")
_SURFACE_LATIN_WORD: Final = re.compile(r"(?<![A-Za-z])[A-Za-z]{3,20}(?![A-Za-z])")
_SOUND: Final = re.compile(r"aa|ae|ch|ee|gh|kh|oo|ou|sh|zh|.")
_MAX_CANDIDATES: Final = 12
_MAX_EXPANDED_WORDS: Final = 12

# High-frequency borrowed spellings whose Persian rendering is irregular.
_BORROWED: Final = {
    "email": "ایمیل",
    "internet": "اینترنت",
    "telegram": "تلگرام",
    "wifi": "وای‌فای",
}
_LETTERS: Final = {
    "a": ("", "ا"),
    "aa": ("ا",),
    "ae": ("ا", ""),
    "b": ("ب",),
    "c": ("ک", "س"),
    "ch": ("چ",),
    "d": ("د",),
    "e": ("",),
    "ee": ("ی",),
    "f": ("ف",),
    "g": ("گ",),
    "gh": ("ق", "غ"),
    "h": ("ه", "ح"),
    "i": ("ی", ""),
    "j": ("ج",),
    "k": ("ک",),
    "kh": ("خ",),
    "l": ("ل",),
    "m": ("م",),
    "n": ("ن",),
    "o": ("و", ""),
    "oo": ("و",),
    "ou": ("و",),
    "p": ("پ",),
    "q": ("ق", "غ"),
    "r": ("ر",),
    "s": ("س", "ص", "ث"),
    "sh": ("ش",),
    "t": ("ت", "ط"),
    "u": ("و", ""),
    "v": ("و",),
    "w": ("و",),
    "x": ("کس",),
    "y": ("ی",),
    "z": ("ز", "ض", "ظ", "ذ"),
    "zh": ("ژ",),
}
_LEADING_VOWELS: Final = {
    "a": ("ا", "ع"),
    "e": ("ا", "ای", "ع"),
    "i": ("ای",),
    "o": ("ا", "او", "ع"),
    "oo": ("او",),
    "ou": ("او",),
    "u": ("او",),
}
_VOWELS: Final = frozenset({"a", "aa", "ae", "e", "ee", "i", "o", "oo", "ou", "u"})


def _letters(sound: str, index: int, count: int) -> tuple[str, ...]:
    if index == 0:
        return _LEADING_VOWELS.get(sound, _LETTERS[sound])
    if index == count - 1 and sound == "e":
        return ("ه", "")
    return _LETTERS[sound]


def _candidates(word: str) -> list[str]:
    """Persian spellings of one Latin word, most likely first.

    Each later alternative of a sound adds to a spelling's cost; consonant
    look-alikes (ص ث ط ض ظ ذ ح غ) cost twice as much as vowel choices. Keeping
    the cheapest spellings at every step lets a choice late in the word compete
    with earlier ones instead of being cut off once the beam is full.
    """
    if word in _BORROWED:
        return [_BORROWED[word]]

    beam: dict[str, int] = {"": 0}
    sounds = _SOUND.findall(word)
    for index, sound in enumerate(sounds):
        step = 1 if sound in _VOWELS else 2
        grown: dict[str, int] = {}
        for form, cost in beam.items():
            for rank, letter in enumerate(_letters(sound, index, len(sounds))):
                spelling, total = form + letter, cost + rank * step
                if total < grown.get(spelling, total + 1):
                    grown[spelling] = total
        # sorted() is stable: equal costs keep the order of the cheaper prefixes.
        beam = dict(sorted(grown.items(), key=lambda entry: entry[1])[:_MAX_CANDIDATES])
    return list(beam)


def _latin_words(query: str) -> list[str]:
    words = (term for term in query_terms(query) if _LATIN_WORD.fullmatch(term))
    return list(words)[:_MAX_EXPANDED_WORDS]


def keyword_query_terms(query: str) -> list[str]:
    """Keep literal BM25 terms and add a bounded set of Persian alternatives."""
    terms = query_terms(query)
    candidates = (
        term
        for word in _latin_words(query)
        for candidate in _candidates(word)
        for term in tokenize(candidate)
    )
    return list(dict.fromkeys([*terms, *candidates]))


def _spellings(query: str) -> dict[str, list[tuple[str, str]]]:
    """Latin word -> ``(Persian spelling, its index term)`` pairs, most likely first."""
    options: dict[str, list[tuple[str, str]]] = {}
    for word in _latin_words(query):
        pairs = []
        for candidate in _candidates(word):
            terms = tokenize(candidate)
            if terms:
                pairs.append((candidate, terms[0]))
        options[word] = pairs
    return options


def respelling_terms(query: str) -> set[str]:
    """Index terms whose presence in the archive decides :func:`respell_for_vectors`."""
    terms: set[str] = set()
    for word, pairs in _spellings(query).items():
        terms.add(word)
        terms.update(term for _, term in pairs)
    return terms


def respell_for_vectors(query: str, known: Container[str]) -> str:
    """Replace Latin-script words the archive lacks with Persian spellings it has.

    ``known`` holds the archive's index terms (at least those listed by
    :func:`respelling_terms`). A Latin word the archive contains, such as a
    product name or a code, stays as typed. Otherwise the longest attested
    spelling wins, because Finglish writes out vowels that Persian spelling may
    drop; the generator's order breaks ties. The query is returned unchanged
    when fewer than half of the Latin words the archive lacks have an attested
    spelling, which keeps English queries such as "name ideas for my cat" away
    from look-alike Persian words.
    """
    replacements: dict[str, str] = {}
    unknown = 0
    for word, pairs in _spellings(query).items():
        if word in known:
            continue
        unknown += 1
        attested = [(spelling, term) for spelling, term in pairs if term in known]
        if attested:
            replacements[word] = max(attested, key=lambda pair: len(pair[1]))[0]
    # A query where most unknown Latin words are not Persian words from the
    # archive is probably English; the multilingual model reads it better as typed.
    if not replacements or len(replacements) * 2 < unknown:
        return query

    def replace(match: re.Match[str]) -> str:
        return replacements.get(fold(match.group(0)), match.group(0))

    return _SURFACE_LATIN_WORD.sub(replace, query)
