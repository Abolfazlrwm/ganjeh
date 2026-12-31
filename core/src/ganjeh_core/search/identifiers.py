"""Literal references use existing index terms, not a new archive format."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ganjeh_core.text import fold

_TOKEN = re.compile(r"(?<![\w-])[a-z0-9]+(?:[-_][a-z0-9]+)*(?![\w-])")
_DIGIT = re.compile(r"\d")
_DASHES = str.maketrans("‐‑–", "---")


@dataclass(frozen=True)
class Identifier:
    value: str
    bare: bool

    @property
    def anchor(self) -> str:
        # Numeric parts survive tokenization even when a one-letter prefix does not.
        parts = re.split("[-_]", self.value)
        return max((part for part in parts if _DIGIT.search(part)), key=len)

    def matches(self, text: str) -> bool:
        normalized = fold(text).translate(_DASHES)
        return any(token[0] == self.value for token in _TOKEN.finditer(normalized))


def identifier(query: str) -> Identifier | None:
    if not _DIGIT.search(query):
        return None
    text = fold(query).translate(_DASHES).strip(" \t\n#؟?!.,،؛:()[]«»")
    values = [m[0] for m in _TOKEN.finditer(text) if _DIGIT.search(m[0])]
    if len(values) != 1:
        return None
    value = values[0]
    bare = text == value
    # Short counts in prose are weak evidence. A standalone number is a lookup.
    if not bare and value.isdecimal() and len(value) < 3:
        return None
    return Identifier(value, bare)


def is_lookup(query: str) -> bool:
    ref = identifier(query)
    return ref is not None and ref.bare
