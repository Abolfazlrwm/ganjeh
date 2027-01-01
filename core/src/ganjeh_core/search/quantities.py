"""Bind a Persian measurement to its subject before using the passage as a source."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from ganjeh_core.search.topics import close_spelling
from ganjeh_core.search.wording import concepts
from ganjeh_core.text import STOPWORDS, ZWNJ, fold, stem

NUMBER = (
    r"\b(?:\d+(?:[٫.]\d+)?|یک|یه|دو|سه|چهار|پنج|شش|هفت|هشت|نه|ده|یازده|دوازده|سیزده|چهارده|"
    r"پانزده|شانزده|هفده|هجده|نوزده|بیست|سی|چهل|پنجاه|شصت|هفتاد|هشتاد|نود|صد|هزار|میلیون|"
    r"دویست|سیصد|چهارصد|پانصد|ششصد|هفتصد|هشتصد|نهصد|نیم|ربع)\b"
)
UNIT = re.compile(
    r"\bچند (کیلو(?:گرم)?|گرم|کیلومتر|متر|سانت(?:یمتر)?|میلیمتر|لیتر|میلیلیتر|درجه)(?:ست|ه)?\b"
)
_COUNT = re.compile(r"\bچند *(تا|عدد|نفر|صفحه)(?:ست|ه)?\b")
_CALENDAR = re.compile(r"\b(?:چه روزی|چه تاریخی|کدام روز|کدوم روز)\b")
RELATIVE_DAY = re.compile(rf"{NUMBER} (?:روز|هفته|ماه|سال) (?:دیگر|دیگه|بعد|قبل|پیش)\b")
_MONEY = re.compile(r"\b(?:قیمت|مبلغ|شهریه|بهای|چند (?:تومن|تومان|ریال)|هر)\b")
_BOUNDARY = re.compile(r"\b(?:را|رو|چه|چند|چنده|چقدر|باید|تا|توی|کدام|کدوم)\b")
_FACT_BREAK = re.compile(r"[،,](?!\d)|\b(?:ولی|اما)\b| را (?:با|به) | و (?!نیم\b|ربع\b)")
_NUMBER_WORD = re.compile(NUMBER)
_DIMENSIONS = (
    {"طول", "درازا"},
    {"عرض", "پهنا", "پهنای"},
    {"ارتفاع", "بلندی"},
    {"عمق", "گودی"},
    {"قطر"},
    {"شعاع"},
    {"ضخامت"},
)
_DEGREES = ({"دما", "دمای", "حرارت", "دماسنج"}, {"شیب", "زاویه", "چرخش"})
_FIELDS = frozenset(word for family in (*_DIMENSIONS, *_DEGREES) for word in family)
_SKIP = frozenset(
    "روی توی واسه باید تا چند چقدر چقد چه هر کدوم اون حدود تقریبا وقتی کنار پشت دارم شدن کردن "
    "اندازه ابعاد سایز وزن جرم ظرفیت گنجایش حجم حداکثر حداقل مقدار تعداد مدت زمان هزینه "
    "قیمت پول مبلغ شهریه بهای خرید پرداخت کل لازم بودش گرفتم بگیرم خریدم دادم داشت داره میشه "
    "باشه میخواد میگیره میتونم بذارم بریزم ریختم بخرم کردم بسته جلد عدد نفر صفحه "
    "کیلو کیلوگرم گرم لیتر درجه "
    "سانت سانتیمتر میلیمتر متر کیلومتر میلیلیتر تومان تومن ریال دقیقه ساعت روز ماه سال".split()
)


def _names(phrase: str) -> tuple[str, ...]:
    return tuple(
        concepts(word[:-1])[0] if word.endswith("یم") and len(word) >= 5 else word
        for word in concepts(phrase)
        if len(word) > 1
        and word.isalpha()
        and word not in STOPWORDS
        and word not in _SKIP
        and word not in _FIELDS
    )


def _same(word: str, term: str) -> bool:
    return word == term or stem(word) == stem(term) or close_spelling(word, term)


def facts(section: str) -> Iterator[str]:
    """Split coordinated facts, but keep Persian numbers such as سی و پنج intact."""
    text = fold(section).replace(ZWNJ, "")
    start = 0
    for boundary in _FACT_BREAK.finditer(text):
        left = text[start : boundary.start()].strip()
        right = text[boundary.end() :].lstrip()
        if boundary[0] in "،," and _NUMBER_WORD.match(right) and not _NUMBER_WORD.search(left):
            continue
        if (
            boundary[0] == " و "
            and _NUMBER_WORD.fullmatch(left.rpartition(" ")[2])
            and _NUMBER_WORD.match(right)
        ):
            continue
        if left:
            yield left
        start = boundary.end()
    if tail := text[start:].strip():
        yield tail


@dataclass(frozen=True)
class Quantity:
    kind: str
    names: tuple[str, ...]
    attribute: str | None = None
    purpose: str | None = None

    def owns(self, clause: str, passage: tuple[str, ...]) -> bool:
        terms = concepts(clause)
        if self.purpose and not any(_same(self.purpose, word) for word in terms):
            return False
        if self.attribute:
            family = _DEGREES if self.kind == "درجه" else _DIMENSIONS
            wanted = next(group for group in family if self.attribute in group)
            if wanted.isdisjoint(terms) and any(not group.isdisjoint(terms) for group in family):
                return False
        if self.kind == "count":
            for match in re.finditer(rf"{NUMBER} *(?:(?:عدد|تا) +)?([آ-ی]+)", clause):
                if self.names and _same(self.names[0], match[1]):
                    return True
            return False
        shared = {name for name in self.names if any(_same(name, word) for word in terms)}
        # Seeing the missing qualifier elsewhere is evidence of two different facts.
        if (set(self.names) - shared).intersection(passage):
            return False
        if not self.names:
            return True
        if self.attribute and self.names[0] not in shared:
            return False
        if self.kind in {"نفر", "صفحه"}:
            return bool(shared)
        if len(self.names) == 2:
            return self.names[-1] in shared or (
                self.names[0] in shared
                and len(self.names[-1]) >= 5
                and self.names[-1].endswith("ی")
            )
        return self.names[0] in shared and self.names[-1] in shared


def requested_quantity(prompt: str, kind: str | None) -> Quantity | None:
    if kind == "date" and _CALENDAR.search(prompt):
        return Quantity("calendar", ())
    if kind in ("tracking", "phone", "address", "date", "clock", "cost"):
        return None
    count = _COUNT.search(prompt)
    unit = UNIT.search(prompt)
    if count and kind is None:
        if count[1] in {"نفر", "صفحه"}:
            return Quantity(count[1], _names(prompt[: count.start()]))
        after = _names(prompt[count.end() :])
        names = after[:1] or _names(prompt[: count.start()])[:1]
        return Quantity("count", names) if names else None
    if kind == "price" and not _MONEY.search(prompt):
        return None
    implicit_temperature = prompt.startswith(("دمای ", "درجه حرارت ")) and re.search(
        r"\b(?:چند|چنده|چقدر)\b", prompt
    )
    if kind is None and implicit_temperature:
        kind = "درجه"
    if not unit and kind not in ("price", "size", "duration", "درجه"):
        return None
    subject = re.sub(r"^(?:تا|توی|روی) +", "", prompt)
    before = _BOUNDARY.split(subject, maxsplit=1)[0].strip()
    if kind == "duration" and (not before or before.startswith("برای ")):
        # Event paraphrases need not name any object in the recorded sentence.
        return None
    # In «برای کیک چند گرم شکر» the ingredient follows the unit. The cake
    # is still a constraint, just as in «چند گرم شکر برای کیک».
    context = ""
    if unit and (not before or prompt.startswith(("برای ", "توی "))):
        tail = _BOUNDARY.split(prompt[unit.end() :], maxsplit=1)[0]
        if _names(tail):
            context, before = before, tail
    subject, _, purpose = before.partition(" برای ")
    names = _names(subject)
    qualifiers = _names(purpose) or _names(context)
    if not names or not kind:
        return None
    family = _DEGREES if kind == "درجه" else _DIMENSIONS
    attribute = next(
        (word for word in concepts(subject) if any(word in group for group in family)), None
    )
    return Quantity(kind, names, attribute, qualifiers[-1] if qualifiers else None)
