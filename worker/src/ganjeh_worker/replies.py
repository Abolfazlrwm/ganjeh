"""Persian reply texts and formatting helpers (one place to review the bot's voice)."""

from __future__ import annotations

from datetime import datetime

from ganjeh_core.jalali import format_jalali
from ganjeh_core.store import ItemView
from ganjeh_core.text import snippet, to_persian_digits

KIND_LABEL = {
    "text": "یادداشت",
    "link": "لینک",
    "voice": "ویس",
    "pdf": "PDF",
    "photo": "متن عکس",
    "transaction": "تراکنش",
}

HELP = """سلام! من «گنجه» هستم؛ حافظه‌ی دوم تو 🗂️

هر چیزی بفرستی نگه می‌دارم و بعداً به فارسی پیدایش می‌کنم:
• متن و یادداشت
• لینک (صفحه را می‌خوانم و خلاصه می‌کنم)
• ویس (به متن تبدیل می‌کنم، اگر روی سرور فعال باشد)
• فایل PDF
• پیامک بانکی فورواردشده ← تراکنش
• «۵ دی ساعت ۱۰ یادم بنداز قسط وام» ← یادآور

دستورها:
/search عبارت — جستجو (یا پیام را با «؟» شروع کن)
/ask پرسش — پرسش از آرشیو با ارجاع به منبع
/recent — آخرین موارد
/tag شماره برچسب — برچسب زدن؛ /tag برچسب — فهرست
/tags — فهرست برچسب‌ها و تعداد موارد هرکدام
/spent — جمع خرج ماه جاری (یا: /spent آذر)
/reminders — یادآورهای فعال؛ /cancel شماره — لغو
/delete شماره — حذف یک مورد
/import — واردکردن خروجی JSON «Saved Messages» تلگرام
/export — دریافت کل داده‌ها
/delete_all — حذف کامل داده‌ها

🔒 محتوای تو رمزنگاری‌شده ذخیره می‌شود و فقط برای خودت قابل جستجوست."""

IMPORT_HELP = """برای آوردن آرشیو قبلی «Saved Messages» تلگرام:
۱. در Telegram Desktop وارد Saved Messages شو.
۲. منوی ⋮ ← Export chat history.
۳. رسانه‌ها را خاموش کن و قالب را «Machine-readable JSON» بگذار.
۴. فایل result.json را همین‌جا بفرست (حداکثر ۲۰ مگابایت)."""


def num(value: object) -> str:
    return to_persian_digits(value)


def item_ref(item_id: int) -> str:
    return f"#{num(item_id)}"


def saved(item: ItemView, extra: str = "") -> str:
    tags = " ".join(f"#{t}" for t in item.tags)
    lines = [f"✅ {KIND_LABEL.get(item.kind, 'مورد')} ذخیره شد {item_ref(item.id)}"]
    if item.title:
        lines.append(f"📌 {snippet(item.title, 90)}")
    if item.summary:
        lines.append(f"📝 {item.summary}")
    if extra:
        lines.append(extra)
    if tags:
        lines.append(tags)
    return "\n".join(lines)


def item_line(index: int, item: ItemView, preview: str | None = None) -> str:
    when = format_jalali(item.created_at, with_time=False)
    head = f"{num(index)}. {KIND_LABEL.get(item.kind, '')} {item_ref(item.id)} · {when}"
    body = snippet(preview or item.title or item.summary or item.body or item.url or "", 140)
    lines = [head]
    if body:
        lines.append(f"   {body}")
    if item.url and item.kind == "link":
        lines.append(f"   {item.url}")
    return "\n".join(lines)


def when(moment: datetime) -> str:
    return format_jalali(moment)


def snippet_reminder(text: str) -> str:
    return f"⏰ یادآوری:\n{text}"
