"""Look for evidence of an explicitly requested fact in the candidate passage."""

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import pairwise

from ganjeh_core.search.finglish import respell_for_vectors, respelling_terms
from ganjeh_core.search.quantities import (
    NUMBER,
    RELATIVE_DAY,
    UNIT,
    Quantity,
    facts,
    requested_quantity,
)
from ganjeh_core.search.topics import close_spelling
from ganjeh_core.search.wording import concepts
from ganjeh_core.text import STOPWORDS, ZWNJ, fold, stem, tokenize


def _words(choices: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{choices})\b")


_COST = _words(r"هزینه|خرج|کرایه|تسویه|پرداخت|عوارض|قیمت|تعرفه|شهریه|اجرت|بها|دستمزد")
_MONEY = _words(r"تومان(?:ی)?|تومن(?:ی)?|ریال(?:ی)?|دلار|یورو")
_FREE_OR_RELATIVE = _words(r"مجانی|رایگان|بدون هزینه|نصف قیمت|نصف هزینه")
_UNRECORDED = _words(r"ندارم|نمیدانم|نمیدونم|ننوشتم|نامعلوم|نامشخص|معلوم نیست|ثبت نشده")
_CLOCK = _words(r"چه ساعتی|ساعت چند|ساعت (?:حرکت|پرواز|پخش|کار|شروع|پایان|بازشدن|تحویل)")
_CLOCK_VALUE = _words(
    rf"(?:[01]?\d|2[0-3]):[0-5]\d|صبح|ظهر|عصر|شب|غروب|نیمهشب|بعدازظهر|بامداد|سحر|ساعت +{NUMBER}"
)
_DATE = _words(r"تاریخ|مهلت|چه روزی|چه تاریخی|کدوم روز|کدام روز|تا کی فرصت")
_DAY = _words(
    r"(?:یک|دو|سه|چهار|پنج)?شنبه(?:ها)?|جمعه(?:ها)?|دیروز|امروز|فردا|پسفردا|امشب|دیشب|"
    r"فروردین|اردیبهشت|خرداد|تیر|مرداد|شهریور|مهر|ابان|اذر|دی|بهمن|اسفند|"
    r"(?:اول|اخر|پایان|هفته|ماه|روز) (?:هفته|ماه|سال|قبل|بعد|گذشته|اینده)|"
    r"\d{1,4}[/-]\d{1,2}(?:[/-]\d{1,4})?"
)
_DURATION = re.compile(rf"{NUMBER} *(?:ثانیه|دقیقه|ساعت|روز|هفته|ماه|سال)\b")
_PLACE = _words(
    r"ادرس|نشانی|نشونی|خیابان|خیابون|کوچه|پلاک|نبش|جنب|میدان|میدون|چهارراه|روبهرو|بلوار|لوکیشن|نقشه"
)
_PHONE = _words(r"شماره (?:تلفن|تماس|موبایل|همراه|داخلی)|تلفن (?:ثابت|تماس)")
_TRACKING = _words(r"(?:شماره|کد|شناسه) (?:پیگیری|رهگیری|مرسوله|سفارش)")


def requested_detail(prompt: str) -> str | None:
    if re.search(r"(?:از کی|از کجا|کجا) (?:بپرسم|بگیرم|نوشتم|پیدا)", prompt):
        return None
    if _PHONE.search(prompt):
        return "phone"
    if _TRACKING.search(prompt):
        return "tracking"
    if re.search(
        r"\b(?:قیمت|مبلغ|شهریه|بهای?|موجودی|چند (?:تومان|تومن|ریال)|"
        r"چقدر (?:پول|هزینه|دادم|پرداختم|شد)|چند خریدم)\b",
        prompt,
    ):
        return "price"
    if prompt.startswith("هزینه ") and not re.search(r"\b(?:کجا|کی|چطور|تسویه|پرداخت)\b", prompt):
        return "cost"
    if re.search(r"چند (?:دقیقه|ساعت|ثانیه|روز|هفته|ماه|سال)|چقدر طول|^مدت ", prompt):
        return "duration"
    if _CLOCK.search(prompt):
        return "clock"
    if _DATE.search(prompt) or prompt.startswith("زمان "):
        return "date"
    if prompt.startswith(("ادرس ", "نشانی ", "نشونی ")):
        return "address"
    if re.search(r"چه سایزی|چه ابعادی", prompt):
        return "size"
    if unit := UNIT.search(prompt):
        return unit[1]
    return None


def has_detail(kind: str, passage: str) -> bool:
    if kind == "phone":
        return bool(
            re.search(r"\bداخلی\s*[:：]?\s*\d+", passage)
            or re.search(r"\b0(?:\d[ -]?){9}\d\b", passage)
            or (
                re.search(r"(?:تلفن|تماس|شماره|موبایل)", passage)
                and re.search(r"\b\d{7,8}\b", passage)
            )
        )
    if kind == "tracking":
        return bool(
            re.search(r"\b(?:[a-z]{1,8}[ -]?)?\d{3,}\b", passage)
            and re.search(r"\b(?:رهگیری|پیگیری|سفارش|مرسوله|کد|شناسه)\b", passage)
        )
    if kind in ("price", "cost"):
        amount = re.search(rf"{_COST.pattern}[: ]+{NUMBER}", passage)
        if amount or _FREE_OR_RELATIVE.search(passage):
            return True
        if _MONEY.search(passage) and re.search(NUMBER, passage):
            return True
        # A cost lookup can ask about the basis for billing, not just a sum.
        return kind == "cost" and bool(_COST.search(passage)) and not _UNRECORDED.search(passage)
    if kind == "clock":
        return bool(_CLOCK_VALUE.search(passage))
    if kind == "date":
        return bool(
            _DAY.search(passage) or re.search(rf"{NUMBER} *(?:روز|هفته|ماه|سال)\b", passage)
        )
    if kind == "duration":
        return bool(_DURATION.search(passage))
    if kind == "address":
        return bool(_PLACE.search(passage)) and not _UNRECORDED.search(passage)
    if kind == "size":
        return bool(re.search(r"\b(?:سایز|اندازه|ابعاد|سانتیمتر|متر|کوچک|متوسط|بزرگ)\b", passage))
    unit = {"کیلو": "کیلو(?:گرم)?", "سانت": "سانت(?:یمتر)?"}.get(kind, kind)
    return bool(re.search(rf"{NUMBER} *(?:{unit})\b", passage))


# These short noun phrases name an object, unlike a free paraphrase.
_LOOKUP = re.compile(
    r"^(?:طرز تهیه|دستور پخت|مدارک(?: لازم)?|ثبت ?نام|رزرو|اموزش|کتابچه راهنمای|"
    r"راهنمای|شرایط|قوانین|مراحل|گزارش|برنامه|تعمیر|اجاره|رسید خرید) +"
)
_BREAK = _words(r"را|رو|چی|چیه|کجا|کجاست|کی|کیه|الان|چطور|کدام|کدوم|چقدر|چند|چه|باید|دست")
_COMMON = frozenset(
    "روی توی واسه نزد کنار چند چقدر چقد چه کدوم کدام کجاست کیه چطور چطوری چرا بودم گرفتم "
    "گرفتیم خریدیم خریدم کردم دادم دارم میشه میدم میدن بدم بگیرم بودش داری داره میخواد "
    "قیمت مبلغ بها بهای هزینه شهریه پرداخت موجودی پول تومن تومان ریال زمان تاریخ تاریخی روز روزی "
    "ساعت ساعتی مدت دقیقه مهلت نشانی شماره کد شناسه تماس تلفن داخلی پیگیری رهگیری".split()
)
_CONTRASTS = (
    {"چپ", "راست"},
    {"جلو", "عقب"},
    {"شرقی", "غربی", "شمالی", "جنوبی"},
    {"سالم", "خراب", "سوخته"},
    {"رفت", "برگشت"},
)


def _subject(text: str) -> tuple[str, ...]:
    return tuple(
        word
        for word in concepts(text)
        if word not in STOPWORDS and word not in _COMMON and len(word) > 1
    )


def _conflict(phrase: tuple[str, ...], terms: tuple[str, ...], missing: set[str]) -> bool:
    # A compass direction in a different phrase is not a counterexample.
    for head, value in pairwise(phrase):
        for group in _CONTRASTS:
            if (
                value in group
                and value not in terms
                and any(term == head and terms[i + 1] in group for i, term in enumerate(terms[:-1]))
            ):
                return True
    if len(phrase) < 3 or not missing:
        return False
    # Require two aligned words around the qualifier, or right before it.
    a, b, c = phrase[-3:]
    for i, first in enumerate(terms[:-2]):
        if a != first:
            continue
        _, middle, last = terms[i : i + 3]
        if b == middle and c in missing and _different(c, last):
            return True
        if c == last and b in missing and not _CLOCK_VALUE.fullmatch(c) and _different(b, middle):
            return True
    return False


def _different(word: str, other: str) -> bool:
    return (
        min(len(word), len(other)) >= 2
        and other.isalpha()
        and word.isalpha()
        and other not in STOPWORDS
        and other not in _COMMON
        and not _DAY.fullmatch(other)
        and not _CLOCK_VALUE.fullmatch(other)
        and other not in {"زیر", "بالا", "کنار", "داخل", "خارج", "پشت"}
        and not other.startswith("می")
        and not close_spelling(word, other, minimum=2)
    )


def _matched(focus: set[str], words: tuple[str, ...], text: str) -> set[str]:
    terms = set(words) | set(tokenize(text))
    return {
        word
        for word in focus
        if word in terms or stem(word) in terms or any(close_spelling(word, term) for term in terms)
    }


_NAMED = _words(r"قیمت|مبلغ|شهریه|هزینه|تاریخ|ساعت|زمان|نشانی|ادرس|نشونی|موجودی")
_GENERIC = frozenset("خرید کار حرکت شروع پخش پایان اخرین جدید تعداد هر هزینه کرایه تحویل".split())
_SECTION = re.compile(r"[؛;؟!\n]|(?<=\.)\s+")
_PRICE_BREAK = re.compile(rf"[،,]\s+(?!{NUMBER}|{_FREE_OR_RELATIVE.pattern})")
_CONTINUATION = _words(
    rf"قیمتش|مبلغش|شماره(?:اش|ش)|هزینهاش|ساعتش|مدتش|تاریخش|بعد از {_DURATION.pattern}"
)


def _sections(text: str, kind: str | None) -> list[str]:
    if kind in ("price", "cost"):
        text = _PRICE_BREAK.sub("\n", text)
    sections: list[str] = []
    for section in _SECTION.split(text):
        part = section.strip()
        if not part:
            continue
        if sections and _CONTINUATION.match(fold(part).replace(ZWNJ, "")):
            sections[-1] += " " + part
        else:
            sections.append(part)
    return sections


def detail_positions(query: str, passages: Sequence[str]) -> list[int] | None:
    """Return eligible hit positions, [] to defer, or None to leave the ranking alone."""
    prompt = fold(query).replace(ZWNJ, "").strip(" ?؟")
    kind = requested_detail(prompt)
    title = _LOOKUP.match(prompt) if not _BREAK.search(prompt) else None
    phrase = _subject(_BREAK.split(prompt, maxsplit=1)[0])
    if not kind and not title and not 2 <= len(phrase) <= 5:
        return None
    focus = set(phrase or _subject(prompt))
    if title:
        focus = set(_subject(prompt[title.end() :]))
    if kind:
        focus = focus - _GENERIC or focus
    named = title or (kind and (_NAMED.match(prompt) or kind in {"phone", "tracking"}))
    required = min(2, len(focus)) if named else 0
    collision = False
    candidates: list[tuple[int, int]] = []
    for i, text in enumerate(passages):
        best = -1
        for section in _sections(text, kind):
            words = concepts(section)
            shared = _matched(focus, words, section)
            if 2 <= len(phrase) <= 5 and _conflict(phrase, words, set(phrase) - shared):
                collision = True
                continue
            if kind:
                # A better subject match without a value cannot borrow the value
                # from a less specific hit, even another sentence of the same note.
                if phrase and any(len(w) >= 3 for w in shared):
                    required = max(required, len(shared))
                if not has_detail(kind, fold(section).replace(ZWNJ, "")):
                    continue
            best = max(best, len(shared))
        if best >= 0:
            candidates.append((i, best))
    if collision:
        required = len(focus)
    if not (kind or title or collision):
        return None
    if kind and any(matches for _, matches in candidates):
        required = max(1, required)
    return [i for i, matches in candidates if matches >= required]


def _bound(quantity: Quantity, text: str) -> bool:
    terms = concepts(text)
    for section in _sections(text, quantity.kind):
        for fact in facts(section):
            if quantity.kind == "calendar":
                if _DAY.search(fact) or RELATIVE_DAY.search(fact):
                    return True
            elif (quantity.kind == "count" or has_detail(quantity.kind, fact)) and quantity.owns(
                fact, terms
            ):
                return True
    return False


def screen_positions(
    query: str, passages: Sequence[str]
) -> tuple[list[int] | None, list[int] | None]:
    """Keep both decisions so deferring a measurement never revives an earlier rejection."""
    eligible = detail_positions(query, passages)
    if eligible == []:
        return eligible, eligible
    prompt = fold(query).replace(ZWNJ, "").strip(" ?؟")
    quantity = requested_quantity(prompt, requested_detail(prompt))
    if quantity is None:
        return eligible, eligible
    indices = range(len(passages)) if eligible is None else eligible
    kept = [i for i in indices if _bound(quantity, passages[i])]
    return eligible, kept if len(kept) != len(indices) else eligible


def supported_positions(query: str, passages: Sequence[str]) -> list[int] | None:
    return screen_positions(query, passages)[1]


_CONVERSATION = _words(
    r"ایا|اگه|اگر|که|چرا|چجوری|چطوری|چیه|چنده|کیه|کجاس|بود|بودم|شد|میشه|میتونم|دارم|کردم|دادم"
)
_HANDOVERS = (
    _words(r"(?:امانت|قرض) (?:داد|سپرد)\w*"),
    _words(r"پس (?:داد|فرستاد)\w*|برگردان\w*|برگشت\w*|عودت داد\w*"),
)


def handover_pattern(action: str) -> re.Pattern[str] | None:
    return next((pattern for pattern in _HANDOVERS if pattern.search(action)), None)


def _competing_value(quantity: Quantity, text: str) -> bool:
    # A receipt without a price can help. A price for another object can mislead.
    if quantity.kind == "count":
        return False
    value = fold(text).replace(ZWNJ, "")
    if quantity.kind == "calendar":
        present = bool(_DURATION.search(value))
    else:
        present = has_detail(quantity.kind, value)
    return present and not _bound(quantity, text)


def _suggestion_subject(
    prompt: str, kind: str | None, quantity: Quantity | None
) -> tuple[str, ...]:
    head = _BREAK.split(prompt, maxsplit=1)[0]
    head = _LOOKUP.sub("", head, count=1)
    phrase = _subject(head) or _subject(prompt)
    if kind in {"price", "cost"} and (price := _COST.match(head)):
        # In a price lookup, ساعت and تلفن can name the object itself.
        phrase = tuple(word for word in concepts(head[price.end() :]) if word not in STOPWORDS)
    elif quantity and quantity.names:
        phrase = quantity.names
        if quantity.purpose:
            phrase += (quantity.purpose,)
    if kind:
        phrase = tuple(word for word in phrase if word not in _GENERIC) or phrase
    return phrase


def suggestion_positions(query: str, passages: Sequence[str], *, partial: bool) -> list[int]:
    """Prune an existing shortlist. A weak vector lead is not a topic conflict."""
    unchanged = list(range(len(passages)))
    if respelling_terms(query):
        known = {term for text in passages for term in tokenize(text)}
        query = respell_for_vectors(query, known)
        if not partial and query.strip(" ?؟").isascii() and known.isdisjoint(tokenize(query)):
            return unchanged
    prompt = fold(query).replace(ZWNJ, "").strip(" ?؟")
    boundary = _BREAK.search(prompt)
    kind = requested_detail(prompt)
    quantity = requested_quantity(prompt, kind)
    # A free paraphrase may share no words with the answer. Uncertainty
    # alone is not enough to turn a natural question into a keyword lookup.
    named = (
        bool(quantity and quantity.names)
        or _NAMED.match(prompt) is not None
        or kind in {"phone", "tracking"}
    )
    if not partial and not named and (boundary or _CONVERSATION.search(prompt)):
        return unchanged

    phrase = _suggestion_subject(prompt, kind, quantity)
    if not phrase:
        return [] if partial else unchanged

    focus = set(phrase)
    event = None
    if not kind and boundary and boundary[0] in {"را", "رو"}:
        # Look after the object marker, not in a noun such as «تاریخ برگشت».
        action = prompt[boundary.end() :]
        event = handover_pattern(action)
    kept = []
    for i, text in enumerate(passages):
        if quantity and _competing_value(quantity, text):
            continue
        for section in _sections(text, kind):
            words = concepts(section)
            shared = _matched(focus, words, section)
            if not shared or _conflict(phrase, words, focus - shared):
                continue
            # A borrowed object may be described rather than named exactly.
            if shared == focus or (
                event and phrase[0] in shared and event.search(fold(section).replace(ZWNJ, ""))
            ):
                kept.append(i)
                break
    return kept
