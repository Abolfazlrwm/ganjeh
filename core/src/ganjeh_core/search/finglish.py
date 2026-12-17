"""Conservative, bounded query expansion for Persian typed in Latin script."""

from __future__ import annotations

import re
from typing import Final

from ganjeh_core.text import query_terms, tokenize

_LATIN_WORD: Final = re.compile(r"[a-z]{3,20}")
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
    "a": ("ا",),
    "e": ("ا", "ای"),
    "i": ("ای",),
    "o": ("ا", "او"),
    "oo": ("او",),
    "ou": ("او",),
    "u": ("او",),
}


def _candidates(word: str) -> list[str]:
    if word in _BORROWED:
        return [_BORROWED[word]]

    forms = [""]
    sounds = _SOUND.findall(word)
    for index, sound in enumerate(sounds):
        letters = _LETTERS[sound]
        if index == 0:
            letters = _LEADING_VOWELS.get(sound, letters)
        elif index == len(sounds) - 1 and sound == "e":
            letters = ("ه", "")
        # Prefer the first spelling for each sound and preserve existing alternatives.
        forms = list(dict.fromkeys(base + letter for letter in letters for base in forms))[
            :_MAX_CANDIDATES
        ]
    return forms


def keyword_query_terms(query: str) -> list[str]:
    """Keep literal BM25 terms and add a bounded set of Persian alternatives."""
    terms = query_terms(query)
    latin = [term for term in terms if _LATIN_WORD.fullmatch(term)]
    candidates = (
        term
        for word in latin[:_MAX_EXPANDED_WORDS]
        for candidate in _candidates(word)
        for term in tokenize(candidate)
    )
    return list(dict.fromkeys([*terms, *candidates]))
