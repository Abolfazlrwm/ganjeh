"""Persian bot replies."""

from __future__ import annotations

from datetime import datetime

from ganjeh_core.jalali import format_jalali
from ganjeh_core.search.identifiers import Identifier
from ganjeh_core.store import ItemView
from ganjeh_core.text import snippet, to_persian_digits

KIND_LABEL = {
    "text": "یادداشت",
    "link": "لینک",
    "voice": "اطلاعات ویس",
    "pdf": "اطلاعات PDF",
    "photo": "متن عکس",
    "transaction": "تراکنش",
}

HELP = """گنجه، آرشیو شخصی تو در همین پیام‌رسان است.

یک یادداشت یا لینک بفرست. برای پیدا کردنش بنویس «؟قسط وام».
برای یادآور بنویس «فردا ساعت ۹ یادم بنداز دارو».

/search عبارت — جست‌وجو
/ask پرسش — پاسخ یا بخش‌های مرتبط با منبع
/recent — آخرین موارد
/tag شماره برچسب — افزودن برچسب؛ /tag سفر — دیدن موارد سفر
/tags — فهرست برچسب‌ها و تعداد موارد هرکدام
/spent آذر — گزارش پیامک‌های بانکی ثبت‌شده
/reminders — یادآورها؛ /cancel شماره — لغو
/import — راهنمای واردکردن پیام‌های ذخیره‌شده‌ی تلگرام
/export — خروجی متنی آرشیو، بدون فایل‌های اصلی
/delete شماره — حذف یک مورد
/delete_all — حذف از پایگاه داده‌ی فعلی پس از تأیید

در صورت فعال بودن روی سرور:
/web — ورود به وب‌اپ؛ /browser — اتصال افزونه؛ /mcp — دسترسی خواندنی
/disconnect — لغو دسترسی برنامه‌های متصل

لینک‌ها برای خواندن صفحه باز می‌شوند. پردازش صدا، تصویر و متن به تنظیمات سرور بستگی دارد."""

IMPORT_HELP = """برای آوردن آرشیو قبلی «Saved Messages» تلگرام:
۱. در Telegram Desktop وارد Saved Messages شو.
۲. منوی ⋮ ← Export chat history.
۳. رسانه‌ها را خاموش کن و قالب را «Machine-readable JSON» بگذار.
۴. خروجی متنی را بررسی کن و فایل JSON را همین‌جا بفرست.
متن و نام فایل‌ها وارد می‌شود، نه خود رسانه‌ها. لینک‌ها ممکن است باز شوند."""


def num(value: object) -> str:
    return to_persian_digits(value)


def item_ref(item_id: int) -> str:
    return f"#{num(item_id)}"


def saved(item: ItemView, extra: str = "") -> str:
    tags = " ".join(f"#{t}" for t in item.tags)
    lines = [f"{KIND_LABEL.get(item.kind, 'مورد')} ذخیره شد {item_ref(item.id)}"]
    if item.title:
        lines.append(snippet(item.title, 90))
    if item.summary:
        lines.append(item.summary)
    if extra:
        lines.append(extra)
    if tags:
        lines.append(tags)
    return "\n".join(lines)


def _preview(text: str, reference: Identifier | None) -> str:
    short = snippet(text, 140)
    if reference is None or len(text) <= 140 or reference.matches(short):
        return short
    words = text.split()
    for pos, word in enumerate(words):
        if reference.matches(word):
            start = pos
            remaining = (138 - len(word)) // 2
            while start and len(words[start - 1]) + 1 <= remaining:
                start -= 1
                remaining -= len(words[start]) + 1
            return "…" + snippet(" ".join(words[start:]), 139)
    return short


def item_line(
    index: int, item: ItemView, preview: str | None = None, *, reference: Identifier | None = None
) -> str:
    when = format_jalali(item.created_at, with_time=False)
    head = f"{num(index)}. {KIND_LABEL.get(item.kind, '')} {item_ref(item.id)} · {when}"
    body = _preview(preview or item.title or item.summary or item.body or item.url or "", reference)
    lines = [head]
    if body:
        lines.append(f"   {body}")
    if item.url and item.kind == "link":
        lines.append(f"   {item.url}")
    return "\n".join(lines)


def when(moment: datetime) -> str:
    return format_jalali(moment)


def snippet_reminder(text: str) -> str:
    return f"یادآوری:\n{text}"
