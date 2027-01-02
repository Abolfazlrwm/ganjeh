"""Check whether a passage says the kind of thing a Persian question asks for."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from ganjeh_core.search.evidence import (
    handover_pattern,
    has_detail,
    requested_detail,
    suggestion_positions,
)
from ganjeh_core.search.topics import close_spelling
from ganjeh_core.search.wording import concepts
from ganjeh_core.text import STOPWORDS, ZWNJ, fold, stem, tokenize


def _words(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{pattern})\b")


_WHO = r"(?:کی|کیه|کیست|چه کسی|چه کسیه|چه کسیست|کدوم شخص|کدام شخص)"
_RECIPIENT = _words(rf"(?:به|دست|پیش|نزد) {_WHO}")
_FROM = _words(rf"از {_WHO} (?:قرض|امانت) گرفتم")
_TRANSFER = _words(r"داد\w*|بدم|بدهم|سپرد\w*|بسپرم|برگردان\w*|برگردون\w*|فرستاد\w*")
_EVENT = _words(r"جلسه|نوبت|قرار|کلاس|کارگاه|مراسم|جشن|نمایش|تحویل|اجرای|حرکت|مصاحبه|زنگ|موعد")
_WHEN = _words(r"کیه|کیست|کی (?:بود|هست|شروع|تموم|تمام|برگزار)")
_WHEN_ACTION = _words(r"کی (?:(?:تحویل|قرض|امانت|پس) )?(?:دادم|گرفتم|سپردم|فرستادم|خریدم)")
_WHERE = _words(r"کجا|کجاست|کجاس|کجای|(?:کدام|کدوم) (?:کمد|قفسه|کشو|فروشگاه|مغازه|دفترخونه|خیریه)")
_COLOR = _words(r"چه رنگ(?:ی|یه|یست|یهست)?|به چه رنگی|رنگش چیه")
_MATERIAL = _words(r"از چه جنس(?:ی|یه|یست)?|از چی ساخته|جنسش چیه")


def _attribute(values: str) -> re.Pattern[str]:
    # Colloquial predicates attach the copula: «نارنجیه».
    return re.compile(rf"\b({values})(?:ه|ست)?\b")


_COLORS = _attribute(
    r"قرمز|سرخ|ابی|سبز|زرد|سفید|سیاه|مشکی|نارنجی|بنفش|صورتی|طلایی|قهوهای|کرم|خاکستری|"
    r"طوسی|توسی|نقرهای|سرمهای|سورمهای|فیروزهای|زیتونی|یاسی|زرشکی|عنابی|ابیتیره|"
    r"لاکی|نخودی|ارغوانی|لیمویی|سرخابی|بژ|نیلی|یشمی|لاجوردی|گلبهی|البالویی"
)
_MATERIALS = _attribute(
    r"چوبی?|فلزی?|اهنی?|فولادی?|استیل|مس(?:ی)?|برنجی|الومینیومی?|شیشه(?:ای)?|سرامیک(?:ی)?|"
    r"سنگی?|سفالی?|پلاستیک(?:ی)?|پارچه(?:ای)?|کتان(?:ی)?|پنبه(?:ای)?|نخ(?:ی)?|پشمی?|چرمی?|"
    r"سیلیکون(?:ی)?|رزین(?:ی)?|کاغذی?|مقوایی?|مقوا|لاستیک(?:ی)?|ابریشم(?:ی)?|نمدی?"
)
_LOCATION = _words(
    r"(?:در|توی|تو|روی|زیر|پشت|کنار|داخل|لای|بالای|جلوی|بغل|پایین|روبروی|نزدیک) "
    r"(?!سال\b|وقت\b|تاریخ\b|ساعت\b|روز\b|ماه\b|هفته\b)[^\W\d_]{2,}|"
    r"صندوق|کشو|طبقه|قفسه|کمد|پوشه|اتاق|میدان|مغازه|کوچه|خیابان|بازار|پلاک|"
    r"سایت|فروشگاه|غرفه|لابراتوار|گیشه|زیرزمین|محوطه|نانوایی"
)
_PURCHASE = _words(
    r"(?:از|توی|در) (?:[^\W\d_]+ ){1,6}(?:خرید\w*|گرفت\w*|سفارش داد\w*)|"
    r"فروشگاه|مغازه|بازار|غرفه|سایت|کتابفروشی|داروخانه"
)
_TO = _words(
    r"به (?!کسی\b|هیچ|من\b|رنگ\b|عنوان\b|انبار\b)(?:[^\W\d_]+ ){1,4}"
    r"(?:دادم|دادیم|سپردم|سپردیم|برگرداندم|برگردوندم|فرستادم)"
)
_CONTAINER = _words(r"توی|زیر|روی|کنار|داخل|پشت|لای|در")
_HOLD = _words(
    r"(?:دست|پیش|نزد) (?!کسی\b|هیچ|از\b|راست\b|چپ\b)[^\W\d_]{2,}|"
    r"را [^\W\d_]+(?: [^\W\d_]+){0,4} دارد"
)
_BORROW = _words(r"از (?!کسی\b|هیچ)(?:[^\W\d_]+ ){1,4}(?:قرض|امانت) گرفت(?:م|یم)")
_NEGATIVE = _words(
    r"نیست|نبود|نامشخص|نامعلوم|نمیدانم|نمیدونم|ننوشتم|ثبت نشده|یادم نیست|مشخص نشده|"
    r"ندادم|نگرفتم|نسپردم|نمیدهم|لغو شد|ثبت نکردم|معلوم نشد"
)
_SPLIT = re.compile(r"[.؟!؛;\n]|[،,](?!\d)| و | اما | ولی ")
_FOLLOW = _words(r"رنگش|جنسش|رنگ ان|جنس ان|قیمتش|ساعتش|جایش|جاش")
_SKIP = frozenset(
    "الان واسه بعد قبل توی روی بودش خودم همون چیزی کدام کدوم گرفتم دادم کردم "
    "ساخته قیمت مبلغ هزینه زمان تاریخ رنگ جنس انتخاب".split()
)
_INSTRUMENTS = frozenset(
    "ویولن ویولون ویولا گیتار فلوت تار سهتار سنتور کمانچه دف تنبک پیانو".split()
)


@dataclass(frozen=True)
class Question:
    kind: str
    subject: tuple[str, ...]
    role: str = ""


def _subject(phrase: str) -> tuple[str, ...]:
    return tuple(
        term
        for term in dict.fromkeys(concepts(phrase))
        if term not in STOPWORDS and term not in _SKIP
    )


def question_type(query: str) -> Question | None:
    text = re.sub(r"ه‌ی\b", "ه", fold(query)).replace(ZWNJ, "").strip(" ?؟")
    if re.search(r"\b(?:کی و کجا|کی یا کجا|کجا و کی|چه رنگی و|چه جنسی و)\b", text):
        return None
    if match := _FROM.search(text):
        return Question("person", _subject(text[: match.start()]), "source")
    if match := _RECIPIENT.search(text):
        if match[0].startswith("به ") and not _TRANSFER.search(text[match.end() :]):
            return None
        role = "holder" if match[0].startswith(("دست ", "پیش ", "نزد ")) else "recipient"
        head = re.sub(r"^(?:بعد|قبل) از \S+ (?=\S)", "", text[: match.start()])
        return Question("person", _subject(head), role)
    for kind, pattern, label in (("color", _COLOR, "رنگ"), ("material", _MATERIAL, "جنس")):
        if match := pattern.search(text):
            head = text[: match.start()] or text[match.end() :]
            return Question(kind, _subject(head))
        if text.startswith(label + " ") and not _WHERE.search(text):
            # A bare paint topic can mean paint supplies rather than a named colour.
            if kind == "color" and not re.search(r"\b(?:چی|چیه|کدوم|کدام)\b", text):
                return None
            return Question(kind, _subject(text))
    detail = requested_detail(text)
    if detail in {"price", "clock", "date"}:
        prefix = re.split(r"\b(?:را|رو|چه|چند|چقدر|کیه)\b", text, maxsplit=1)[0]
        return Question(
            "price" if detail == "price" else "time", _subject(prefix.removeprefix("ساعت ")), detail
        )
    if match := _WHEN_ACTION.search(text):
        return Question("time", _subject(text[: match.start()]), "event")
    if (match := _WHEN.search(text)) and _EVENT.search(text):
        head = re.sub(r"^(?:نوبت|کلاس|جلسه|زنگ|کارگاه) ", "", text[: match.start()])
        return Question("time", _subject(head), "event")
    if match := _WHERE.search(text):
        if re.search(r"از کجا (?:بفهمم|بدونم|بدانم|بپرسم)", text):
            return None
        head = text[: match.start()].split(" که ", 1)[0]
        subject = _subject(head)
        if match[0].startswith(("کدوم ", "کدام ")):
            return Question("place", subject, match[0].split()[-1])
        if re.search(r"کجا (?:خرید|سفارش)", text):
            return Question("place", subject, "purchase")
        if re.search(r"کجا (?:جا )?(?:گذاشت|چاپ)", text):
            return Question("place", subject, "object")
        if match[0] in {"کجاست", "کجاس"} and len(subject) <= 2:
            return Question("place", subject, "object")
        return Question("place", subject)
    return None


def _claims(text: str, *, attribute: bool) -> Iterator[str]:
    previous = ""
    for piece in _SPLIT.split(fold(text)):
        claim = piece.strip()
        if not claim:
            continue
        if previous and _FOLLOW.match(claim):
            yield previous + " " + claim
        elif attribute:
            # In «کیف آبی کنار جعبه», only the bag has a colour.
            yield from _CONTAINER.split(claim)
        else:
            yield claim
        previous = claim


def _supports(question: Question, text: str) -> bool:
    text = text.replace(ZWNJ, "")
    if _NEGATIVE.search(text):
        return False
    if question.kind == "person":
        if question.role == "source":
            return bool(_BORROW.search(text))
        transfer = _TO.search(text)
        if transfer and not re.search(
            r"(?:سفارش|انجام|اطلاع|نشان|توضیح|قول|پاسخ) داد", transfer[0]
        ):
            return True
        return question.role == "holder" and bool(_HOLD.search(text))
    if question.kind in {"color", "material"}:
        attribute = _COLORS if question.kind == "color" else _MATERIALS
        owner = _FOLLOW.split(text)[-1]
        return any(match[1] not in question.subject for match in attribute.finditer(owner))
    if question.kind == "place":
        if question.role == "purchase":
            return bool(_PURCHASE.search(text))
        if question.role == "object":
            # In «کلید توی کیف است», the bag is the location, not the thing found.
            head = question.subject[0]
            if re.search(rf"\b(?:توی|داخل|زیر|کنار|روی|در) {re.escape(head)}\b", text):
                return False
        elif question.role:
            return question.role in concepts(text)
        return bool(_LOCATION.search(text))
    if question.role == "event":
        return has_detail("clock", text) or has_detail("date", text) or "پریروز" in text
    return has_detail(question.role, text)


def _matches(question: Question, text: str) -> set[str]:
    words = set(concepts(text)) | set(tokenize(text))
    # A category in a question can refer to a concrete instrument, not vice versa.
    if not words.isdisjoint(_INSTRUMENTS):
        words.add("ساز")
    return {
        word
        for word in question.subject
        if word in words
        or stem(word) in words
        or (len(word) >= 4 and word[-1] in "مه" and word[:-1] in words)
        or (
            question.kind in {"color", "material"}
            and any(close_spelling(word, other, minimum=5) for other in words)
        )
    }


def answer_positions(query: str, passages: Sequence[str], *, deferred: bool) -> list[int] | None:
    """None leaves the page alone. An empty list withholds every direct source."""
    question = question_type(query)
    if question is None or not question.subject:
        return None
    if deferred and (question.role not in {"source", "recipient"} or len(passages) != 1):
        return None
    action = None
    if question.role in {"recipient", "event"}:
        action = handover_pattern(fold(query).replace(ZWNJ, ""))
    strongest = 0
    candidates = []
    attribute = question.kind in {"color", "material"}
    for text in passages:
        best = -1
        for claim in _claims(text, attribute=attribute):
            shared = _matches(question, claim)
            strongest = max(strongest, len(shared))
            if (
                question.role in {"event", "object", "purchase"}
                and question.subject[0] not in shared
            ):
                continue
            if action and not action.search(claim.replace(ZWNJ, "")):
                continue
            if _supports(question, claim):
                best = max(best, len(shared))
        candidates.append(best)
    full = len(question.subject)
    if deferred:
        return [0] if candidates == [full] else None
    named = full <= 2 and (attribute or question.role in {"event", "object", "holder"})
    if strongest == full or named or question.role in {"source", "recipient"}:
        return [i for i, score in enumerate(candidates) if score == full]
    # For a loose paraphrase with no full match, keep the earlier value check.
    if question.role in {"price", "date"} or (question.role == "clock" and full > 2):
        return None
    minimum = 0 if question.kind == "place" and not question.role else 1
    return [i for i, score in enumerate(candidates) if score >= minimum]


def screen_answer(
    query: str, passages: Sequence[str], *, deferred: bool
) -> tuple[list[int], list[int]] | None:
    """Return new direct and button positions, or None to retain the existing page."""
    direct = answer_positions(query, passages, deferred=deferred)
    if direct is None or (not deferred and len(direct) == len(passages)):
        return None
    if direct:
        return direct, []
    return [], suggestion_positions(query, passages, partial=True)
