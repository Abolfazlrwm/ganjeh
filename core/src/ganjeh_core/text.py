"""Persian text normalization and search tokenization.

Two levels of normalization, on purpose:

* :func:`normalize` is *conservative* and safe for display: it fixes Arabic
  look-alike letters (ي ك ة), strips tatweel/diacritics and stray zero-width
  characters, and collapses whitespace. Persian digits are kept.
* :func:`fold` is *aggressive* and only used for matching: lower-case,
  ASCII digits, alef/hamza variants folded, ZWNJ kept as a joint marker.

:func:`tokenize` turns folded text into index terms. Persian writers join
compounds in three ways ("کتاب‌ها", "کتابها", "کتاب ها"); the tokenizer emits
the joined form, the ZWNJ parts and a light suffix-stripped stem so all three
spellings meet on at least one shared term, on both the index and the query
side.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from typing import Final

ZWNJ: Final = "\u200c"

_CHAR_MAP: Final[dict[int, str | None]] = {
    # Arabic look-alikes -> Persian letters
    ord("ي"): "ی",
    ord("ى"): "ی",
    ord("ك"): "ک",
    ord("ة"): "ه",
    ord("ۀ"): "هٔ",
    # zero-width noise (ZWNJ U+200C is meaningful and kept)
    0x200B: None,  # zero width space
    0x200D: None,  # zero width joiner
    0x2060: None,  # word joiner
    0xFEFF: None,  # BOM
    0x0640: None,  # tatweel / kashida
    0x00AD: None,  # soft hyphen
}

_DIACRITICS: Final = re.compile("[\u064b-\u065f\u0670\u06d6-\u06ed]")
_SPACES: Final = re.compile(r"[ \t\u00a0\u2000-\u200a\u202f\u205f\u3000]+")
_ZWNJ_RUNS: Final = re.compile(f"{ZWNJ}{{2,}}")
_ZWNJ_EDGES: Final = re.compile(rf"\s*{ZWNJ}\s*(?=\s)|(?<=\s){ZWNJ}|^{ZWNJ}|{ZWNJ}$", re.MULTILINE)

_PERSIAN_DIGITS: Final = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC_DIGITS: Final = "٠١٢٣٤٥٦٧٨٩"
_TO_ASCII_DIGITS: Final = str.maketrans(_PERSIAN_DIGITS + _ARABIC_DIGITS, "0123456789" * 2)
_TO_PERSIAN_DIGITS: Final = str.maketrans("0123456789", _PERSIAN_DIGITS)

_FOLD_MAP: Final = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ؤ": "و",
        "ئ": "ی",
        "ء": "",
        "\u0654": "",  # hamza above (هٔ -> ه)
        "\u0655": "",
    }
)


def to_ascii_digits(text: str) -> str:
    """Convert Persian and Arabic-Indic digits to ASCII digits."""
    return text.translate(_TO_ASCII_DIGITS)


def to_persian_digits(value: object) -> str:
    """Render ASCII digits of ``value`` with Persian digits (for replies)."""
    return str(value).translate(_TO_PERSIAN_DIGITS)


def normalize(text: str) -> str:
    """Display-safe normalization: fix letters, strip noise, keep meaning."""
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_CHAR_MAP)
    text = _DIACRITICS.sub("", text)
    text = _ZWNJ_RUNS.sub(ZWNJ, text)
    text = _ZWNJ_EDGES.sub("", text)
    text = _SPACES.sub(" ", text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def fold(text: str) -> str:
    """Aggressive matching form: normalized, lower-case, ASCII digits, folded alef/hamza."""
    text = normalize(text)
    text = to_ascii_digits(text).translate(_FOLD_MAP)
    return text.casefold()


# A token is a run of letters/digits, optionally joined by ZWNJ.
_TOKEN: Final = re.compile(rf"[^\W_]+(?:{ZWNJ}[^\W_]+)*")

STOPWORDS: Final[frozenset[str]] = frozenset(
    """
    و در به از که این ان با را برای تا یا هم نیز اما ولی اگر چون پس بر
    می نمی ها های ای ی است هست بود شد شده باشد کرد کن کنم کند کنید
    من تو او ما شما انها اون اینو اونو یه یک رو هر چه چی چیه کجا کی
    the a an of to in on and or is are was be for with at by from it this that
    """.split()
)

# Longest first; stripped only when the remaining stem keeps >= 3 letters.
_SUFFIXES: Final[tuple[str, ...]] = (
    "هایمان",
    "هایتان",
    "هایشان",
    "هایی",
    "هایم",
    "هایت",
    "هایش",
    "ترین",
    "های",
    "یان",
    "ها",
    "ان",
    "ات",
    "ی",
)


def stem(token: str) -> str:
    """Light, conservative Persian suffix stripping (one suffix at most)."""
    if not token or token.isascii():
        return token
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token


def _expand(raw: str) -> list[str]:
    """All index terms produced by one surface token."""
    joined = raw.replace(ZWNJ, "")
    terms = [joined]
    if ZWNJ in raw:
        terms.extend(part for part in raw.split(ZWNJ) if part)
    stems = [stem(term) for term in terms]
    out: list[str] = []
    for term in terms + stems:
        if term and term not in STOPWORDS and term not in out and (len(term) > 1 or term.isdigit()):
            out.append(term)
    return out


def token_groups(text: str) -> Iterator[list[str]]:
    """Yield the alternative index terms for each non-stopword."""
    for match in _TOKEN.finditer(fold(text)):
        if terms := _expand(match.group(0)):
            yield terms


def tokenize(text: str) -> list[str]:
    """Search terms of ``text`` in order (with repetitions, for term frequency)."""
    return [term for group in token_groups(text) for term in group]


def term_frequencies(text: str) -> Counter[str]:
    """Term -> frequency, the BM25 document representation."""
    return Counter(tokenize(text))


def query_terms(text: str) -> list[str]:
    """Unique query terms, order preserved."""
    return list(dict.fromkeys(tokenize(text)))


_SENTENCE_END: Final = re.compile(r"[\r\n]+|(?<=[.!?؟…])\s+")


def sentences(text: str) -> list[str]:
    """Split text into rough sentences (Persian and Latin punctuation)."""
    return [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]


def snippet(text: str, limit: int = 160) -> str:
    """A one-line preview, cut on a word boundary."""
    flat = " ".join(normalize(text).split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0]
    return cut + "…"
