"""Match short Persian phrases without changing the saved note or its index."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from ganjeh_core.text import ZWNJ, fold

# Keep the spelling families explicit. An unrestricted ون -> ان rewrite changes names.
_FAMILIES = (
    ("خانه", "خونه"),
    ("آشپزخانه", "آشپزخونه"),
    ("کتابخانه", "کتابخونه"),
    ("داروخانه", "داروخونه"),
    ("بیمارستان", "بیمارستون"),
    ("خیابان", "خیابون"),
    ("میدان", "میدون"),
    ("ساختمان", "ساختمون"),
    ("تابستان", "تابستون"),
    ("زمستان", "زمستون"),
    ("باران", "بارون"),
    ("بارانی", "بارونی"),
    ("دندان", "دندون"),
    ("دندان‌پزشکی", "دندون‌پزشکی"),
    ("کودکان", "بچه‌ها"),
    ("مهمان", "مهمون"),
    ("مهمان‌ها", "مهمون‌ها", "مهمونا", "مهمانان"),
    ("صبحانه", "صبحونه"),
    ("نان", "نون"),
    ("گذرنامه", "پاسپورت"),
    ("نشانی", "آدرس", "نشونی"),
    ("صورت حساب", "فاکتور"),
    ("گذرواژه", "رمز عبور", "پسورد"),
    ("رایانامه", "ایمیل"),
    ("رایانه", "کامپیوتر"),
    ("نمایشگر", "مانیتور"),
    ("تلفن همراه", "موبایل"),
    ("نسخه پشتیبان", "بکاپ"),
    ("هدیه", "کادو"),
    ("بلیت", "بلیط"),
)


def _joined(text: str) -> str:
    text = re.sub(rf"ه{ZWNJ}ی(?![\w{ZWNJ}])", "ه", fold(text))
    return text.replace(ZWNJ, "")


_CONCEPT = {
    _joined(name).replace(" ", ""): _joined(group[0]).replace(" ", "")
    for group in _FAMILIES
    for name in group
}
_COMPOUNDS = {
    tuple(fold(name).replace(ZWNJ, " ").split())
    for group in _FAMILIES
    for name in group
    if " " in name or ZWNJ in name
}
_GLUE = frozenset("را رو من این اون یک یه".split())
_QUESTIONS = frozenset(
    "کجا کجاست کجاس کی کیه کدام کدوم چی چیه چه چند چقدر بود بودش هست است گذاشتم".split()
)
_EXCLUDE = frozenset("نه نیست نبود غیر جز نکن نکنم بجز".split())
_CLAUSE = re.compile(r"[.؟?!،,؛;\n]+")
_WORD = re.compile(r"[^\W_]+")


def _terms(words: list[str]) -> tuple[str, ...]:
    parts = []
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if i < len(words) and (word, words[i]) in _COMPOUNDS:
            word += words[i]
            i += 1
        if word not in _GLUE:
            parts.append(word)
    return tuple(parts)


def _key(words: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_CONCEPT.get(word, word) for word in words)


def concepts(text: str) -> tuple[str, ...]:
    """Use the pilot's spelling families without inferring directions or dropping negation."""
    words = _terms(_WORD.findall(_joined(text)))
    return tuple(_CONCEPT.get(word, _CONCEPT.get(word.removesuffix("ی"), word)) for word in words)


def _phrases(passage: str) -> Iterator[tuple[str, ...]]:
    for clause in _CLAUSE.split(_joined(passage)):
        words = _WORD.findall(clause)
        if words and _EXCLUDE.isdisjoint(words):
            yield _terms(words)


_MIRROR = re.compile(
    r"\bاینه(?: (?:بغل|جانبی|ماشین|خودرو)){0,2}(?: (?:سمت|طرف))? "
    r"(راست|چپ|شاگرد|راننده)(?: (?:ماشین|خودرو))?\b"
)
_SIDE = {"راست": "راست", "چپ": "چپ", "شاگرد": "راست", "راننده": "چپ"}
_ROLE = {"راننده", "شاگرد"}
_VEHICLE = {"بغل", "جانبی", "ماشین", "خودرو"}


def _mirror_matches(words: list[str], passages: Sequence[str]) -> list[int] | None:
    # Only a vehicle mirror can give "passenger" a side. Never rewrite راست globally.
    subject = re.split(r" (?:را|رو|کجا|کجاست|کی|چقدر|چی)\b", " ".join(words), maxsplit=1)[0]
    asked = _MIRROR.fullmatch(subject)
    if not asked or "فرمان" in " ".join(words) or len(set(words) & _SIDE.keys()) != 1:
        return None
    side = asked[1]
    matches: list[int] = []
    alternate = opposite = False
    for index, passage in enumerate(passages):
        text = _joined(passage)
        if "فرمان" in text or "rhd" in text:
            continue
        for clause in _CLAUSE.split(text):
            tokens = _WORD.findall(clause)
            if len(set(tokens) & _SIDE.keys()) != 1 or not _EXCLUDE.isdisjoint(tokens):
                continue
            sentence = " ".join(tokens)
            found = _MIRROR.search(sentence)
            if not found:
                continue
            other = found[1]
            vehicle = not _VEHICLE.isdisjoint(found[0].split())
            tail = sentence[found.end() :].strip().partition(" ")[0]
            if not vehicle:
                if tail not in ("", "را", "رو"):
                    continue
                if side not in _ROLE and other not in _ROLE:
                    continue
                if "سمت" not in found[0] and "طرف" not in found[0]:
                    continue
            # A driver or passenger role implies a left-hand-drive car in this pilot.
            if _SIDE[side] == _SIDE[other]:
                if not matches or matches[-1] != index:
                    matches.append(index)
                alternate |= side != other
            else:
                opposite = True
    return matches if alternate or opposite else None


def matching_passages(query: str, passages: Sequence[str]) -> list[int] | None:
    """Return grounded passage positions, [] for the opposite side, or None to abstain."""
    words = _WORD.findall(_joined(query))
    if (
        not words
        or not _EXCLUDE.isdisjoint(words)
        or any(not w.isalpha() or w.isascii() for w in words)
    ):
        return None
    if "اینه" in words:
        return _mirror_matches(words, passages)
    if "یا" in words or "و" in words:
        return None
    if words[0] in {"واسه", "برای"}:
        words = words[1:]
    phrase = _terms([word for word in words if word not in _QUESTIONS])
    if len(phrase) < 2 or _CONCEPT.keys().isdisjoint(phrase):
        return None
    wanted = _key(phrase)
    if len(set(wanted) - {"به", "از", "با", "در", "برای", "واسه", "توی"}) < 2:
        return None
    matches: list[int] = []
    for index, passage in enumerate(passages):
        for terms in _phrases(passage):
            concepts = _key(terms)
            for start in range(len(terms) - len(phrase) + 1):
                end = start + len(phrase)
                if terms[start:end] == phrase:
                    return None  # Never move an alias ahead of the requested wording.
                if concepts[start:end] == wanted and (not matches or matches[-1] != index):
                    matches.append(index)
    return matches or None
