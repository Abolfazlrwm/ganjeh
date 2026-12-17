"""Parse Persian reminder requests: «۵ آذر ساعت ۱۰ یادم بنداز قسط وام».

Supported time expressions (any digits: Persian, Arabic or ASCII):

* explicit Jalali date: ``1405/9/5``
* day + month name, optional year: ``۵ آذر``, ``۱۲ فروردین ۱۴۰۶``
* ``امروز``, ``امشب``, ``فردا``, ``پس‌فردا``
* weekdays: ``شنبه`` … ``جمعه`` (next occurrence)
* recurrence: ``هر روز``, ``هر شنبه`` or ``هر ماه ۵ام`` in the Jalali calendar
* relative: ``۲ ساعت دیگه``, ``نیم ساعت بعد``, ``سه روز دیگر``, ``یک هفته دیگه``
* time of day: ``ساعت ۱۰``, ``ساعت ۸:۳۰ شب``, ``۱۷:۴۵``

A date without a time defaults to 09:00; an hour from 1 to 6 without
``صبح``/``شب`` is read as the afternoon, as it usually is in conversation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from ganjeh_core.jalali import MONTHS, TEHRAN, gregorian_to_jalali, jalali_to_gregorian
from ganjeh_core.text import ZWNJ, normalize, to_ascii_digits, to_persian_digits

TRIGGERS: Final[tuple[str, ...]] = (
    "یادم بنداز",
    "یادم بینداز",
    "یادم بیار",
    "یادم باشه",
    "یادآوری کن",
    "یاداوری کن",
    "یادآوری",
    "یاداوری",
    "/remind",
)

_NUMBER_WORDS: Final[dict[str, int]] = {
    "یک": 1,
    "یه": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "شیش": 6,
    "هفت": 7,
    "هشت": 8,
    "نه": 9,
    "ده": 10,
    "یازده": 11,
    "دوازده": 12,
    "پانزده": 15,
    "بیست": 20,
    "سی": 30,
    "چهل": 40,
}
_NUM: Final = r"(\d+|نیم|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + ")"
_B: Final = r"(?<![\w])"  # left word boundary that also works for Persian letters
_E: Final = r"(?![\w])"

_MONTH_NAMES: Final[dict[str, int]] = {name: i + 1 for i, name in enumerate(MONTHS)}
_MONTH_NAMES.update({"ابان": 8, "امرداد": 5})
_MONTH_RE: Final = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))

_WEEKDAY_NAMES: Final[dict[str, int]] = {
    "دوشنبه": 0,
    "سه شنبه": 1,
    "سهشنبه": 1,
    "چهارشنبه": 2,
    "چهار شنبه": 2,
    "پنجشنبه": 3,
    "پنج شنبه": 3,
    "جمعه": 4,
    "شنبه": 5,
    "یکشنبه": 6,
    "یک شنبه": 6,
}
_WEEKDAY_RE: Final = "|".join(sorted(_WEEKDAY_NAMES, key=len, reverse=True))
_WEEKDAY_LABELS: Final = ("دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه")

_RELATIVE: Final = re.compile(_B + _NUM + r"\s*(دقیقه|ساعت|روز|هفته|ماه)\s*(?:دیگه|دیگر|بعد)" + _E)
_EXPLICIT: Final = re.compile(_B + r"(1[34]\d\d)[/\-.](\d{1,2})[/\-.](\d{1,2})" + _E)
_DAY_MONTH: Final = re.compile(
    _B + r"(\d{1,2})\s*(?:ام|م)?\s+(" + _MONTH_RE + r")" + _E + r"(?:\s+(1[34]\d\d)" + _E + ")?"
)
_DAY_WORD: Final = re.compile(_B + r"(پس فردا|پسفردا|فردا|امروز|امشب)" + _E)
_WEEKDAY: Final = re.compile(_B + r"(" + _WEEKDAY_RE + r")" + _E)
_WEEKLY: Final = re.compile(_B + r"هر\s+(" + _WEEKDAY_RE + r")" + _E)
_DAILY: Final = re.compile(_B + r"هر\s+روز" + _E)
_MONTHLY: Final = re.compile(_B + r"هر\s+ماه\s+(\d{1,2})\s*(?:ام|م)?" + _E)
_TIME: Final = re.compile(
    _B + r"(?:ساعت\s*)?(\d{1,2})(?:[:.](\d{2}))?\s*" + r"(صبح|ظهر|بعد از ظهر|بعدازظهر|عصر|شب)?" + _E
)
_TIME_REQUIRED: Final = re.compile(_B + r"ساعت\s*\d|\d{1,2}:\d{2}")
_FILLER: Final = re.compile(r"^(?:که|،|,|:|-|\s)+|(?:که|،|,|:|-|\s)+$")


@dataclass(frozen=True)
class ReminderRequest:
    due_at: datetime  # timezone-aware (UTC)
    text: str
    recurrence: str | None = None


def has_trigger(text: str) -> bool:
    prepared = _prepare(text)
    return any(trigger in prepared for trigger in TRIGGERS)


def _prepare(text: str) -> str:
    return to_ascii_digits(normalize(text)).replace(ZWNJ, " ").replace("  ", " ")


def _number(word: str) -> float:
    if word == "نیم":
        return 0.5
    if word.isdigit():
        return float(word)
    return float(_NUMBER_WORDS[word])


def _apply_meridiem(hour: int, word: str | None) -> int:
    if word in ("بعد از ظهر", "بعدازظهر", "عصر") and hour < 12:
        return hour + 12
    if word == "ظهر" and hour <= 4:
        return hour + 12
    if word == "شب" and 5 <= hour < 12:
        return hour + 12
    if word is None and 1 <= hour <= 6:
        return hour + 12
    return hour


_RELATIVE_UNITS: Final[dict[str, timedelta]] = {
    "دقیقه": timedelta(minutes=1),
    "ساعت": timedelta(hours=1),
    "روز": timedelta(days=1),
    "هفته": timedelta(weeks=1),
    "ماه": timedelta(days=30),
}


def _parse_day(body: str, local_now: datetime) -> tuple[date | None, time, str]:
    """Find a calendar day; returns (day, default time of day, remaining body)."""
    if match := _EXPLICIT.search(body):
        day = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        return day, time(9, 0), _cut(body, match)
    if match := _DAY_MONTH.search(body):
        today = gregorian_to_jalali(local_now.date())
        month, day_of_month = _MONTH_NAMES[match.group(2)], int(match.group(1))
        year = int(match.group(3)) if match.group(3) else today.year
        day = _safe_date(year, month, day_of_month)
        if day is not None and match.group(3) is None and day < local_now.date():
            day = _safe_date(year + 1, month, day_of_month)
        return day, time(9, 0), _cut(body, match)
    if match := _DAY_WORD.search(body):
        word = match.group(1)
        offset = {"امروز": 0, "امشب": 0, "فردا": 1}.get(word, 2)
        default = time(21, 0) if word == "امشب" else time(9, 0)
        return local_now.date() + timedelta(days=offset), default, _cut(body, match)
    if match := _WEEKDAY.search(body):
        target = _WEEKDAY_NAMES[match.group(1)]
        ahead = (target - local_now.weekday()) % 7 or 7
        return local_now.date() + timedelta(days=ahead), time(9, 0), _cut(body, match)
    return None, time(9, 0), body


def _parse_clock(body: str) -> tuple[time | None, str]:
    anchor = _TIME_REQUIRED.search(body)
    if anchor and (match := _TIME.search(body, anchor.start())):
        hour = _apply_meridiem(int(match.group(1)), match.group(3))
        minute = int(match.group(2) or 0)
        if hour < 24 and minute < 60:
            return time(hour, minute), _cut(body, match)
    return None, body


def next_occurrence(recurrence: str, after: datetime, clock: time) -> datetime:
    """Return the next matching Tehran wall-clock time, in UTC."""
    kind, value = recurrence.split(":", 1)
    target = int(value)
    local_after = after.astimezone(TEHRAN)
    if kind == "daily" and target == 1:
        due = datetime.combine(local_after.date(), clock, TEHRAN)
        if due <= local_after:
            due += timedelta(days=1)
        return due.astimezone(UTC)
    if kind == "weekly" and 0 <= target <= 6:
        day = local_after.date() + timedelta(days=(target - local_after.weekday()) % 7)
        due = datetime.combine(day, clock, TEHRAN)
        if due <= local_after:
            due += timedelta(weeks=1)
        return due.astimezone(UTC)
    if kind != "jalali-monthly" or not 1 <= target <= 31:
        raise ValueError("invalid reminder recurrence")

    today = gregorian_to_jalali(local_after.date())
    current_month = today.year * 12 + today.month - 1
    # Skip months that do not contain this day instead of changing the requested date.
    for offset in range(13):
        year, month = divmod(current_month + offset, 12)
        month_day = _safe_date(year, month + 1, target)
        if month_day is not None:
            due = datetime.combine(month_day, clock, TEHRAN)
            if due > local_after:
                return due.astimezone(UTC)
    raise ValueError("no matching Jalali date in the next year")


def parse_reminder(text: str, now: datetime) -> ReminderRequest | None:
    """Return the requested reminder, or None if no time expression was found.

    ``now`` must be timezone-aware; results are returned in UTC.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local_now = now.astimezone(TEHRAN)
    body = _prepare(text)
    for trigger in TRIGGERS:
        body = body.replace(trigger, " ")

    recurrence = None
    if match := _MONTHLY.search(body):
        day_of_month = int(match.group(1))
        if not 1 <= day_of_month <= 31:
            return None
        recurrence = f"jalali-monthly:{day_of_month}"
    elif match := _WEEKLY.search(body):
        recurrence = f"weekly:{_WEEKDAY_NAMES[match.group(1)]}"
    elif match := _DAILY.search(body):
        recurrence = "daily:1"

    if recurrence is not None and match is not None:
        clock, body = _parse_clock(_cut(body, match))
        due = next_occurrence(recurrence, local_now, clock or time(9, 0))
    elif match := _RELATIVE.search(body):
        due = local_now + _number(match.group(1)) * _RELATIVE_UNITS[match.group(2)]
        body = _cut(body, match)
    else:
        day, default_time, body = _parse_day(body, local_now)
        clock, body = _parse_clock(body)
        if day is None and clock is None:
            return None
        if day is None:
            day = local_now.date()
            if clock is not None and datetime.combine(day, clock, TEHRAN) <= local_now:
                day += timedelta(days=1)
        due = datetime.combine(day, clock or default_time, TEHRAN)

    what = _FILLER.sub("", " ".join(body.split())).strip()
    return ReminderRequest(
        due_at=due.astimezone(UTC), text=what or "یادآوری", recurrence=recurrence
    )


def describe_recurrence(recurrence: str, *, explain_skips: bool = False) -> str:
    """Persian label for a stored rule: «هر روز», «هر شنبه» or «روز ۵ هر ماه»."""
    kind, value = recurrence.split(":", 1)
    target = int(value)
    if kind == "daily" and target == 1:
        return "هر روز"
    if kind == "weekly" and 0 <= target <= 6:
        return f"هر {_WEEKDAY_LABELS[target]}"
    if kind == "jalali-monthly" and 1 <= target <= 31:
        label = f"روز {to_persian_digits(target)} هر ماه"
        # Months 7-11 have 30 days and Esfand 29 (30 in leap years); next_occurrence skips them.
        if explain_skips and target >= 30:
            label += "؛ ماه‌هایی که این روز را ندارند رد می‌شوند"
        return label
    raise ValueError("invalid reminder recurrence")


def _cut(body: str, match: re.Match[str]) -> str:
    return body[: match.start()] + " " + body[match.end() :]


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return jalali_to_gregorian(year, month, day)
    except ValueError:
        return None
