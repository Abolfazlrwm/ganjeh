"""Route one incoming message to the right action and reply in Persian.

Logging rule: ids, kinds and error codes only — never message content.
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from itertools import islice

from redis.exceptions import RedisError

from ganjeh_bot.adapters import BotApiError, FileTooLarge
from ganjeh_bot.models import FileRef, IncomingMessage
from ganjeh_core.access import issue, revoke
from ganjeh_core.answer import answer, sources_for
from ganjeh_core.db.session import transaction
from ganjeh_core.jalali import MONTHS, TEHRAN, month_bounds, today_jalali
from ganjeh_core.processing.finance import format_toman, parse_bank_sms
from ganjeh_core.processing.links import find_urls
from ganjeh_core.processing.telegram_export import ExportFormatError, parse_export
from ganjeh_core.reminders import describe_recurrence, has_trigger, parse_reminder
from ganjeh_core.search.identifiers import identifier
from ganjeh_core.store import UserContext
from ganjeh_core.text import fold, normalize, snippet, to_ascii_digits
from ganjeh_worker import pipeline, replies
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.replies import num

logger = logging.getLogger(__name__)

Handler = Callable[[WorkerContext, UserContext, IncomingMessage], Awaitable[str | None]]
SEARCH_PREFIXES = ("؟", "?")
MAX_IMPORT_MESSAGES = 20_000


async def handle_message(w: WorkerContext, msg: IncomingMessage) -> None:
    adapter = w.adapters.get(msg.platform)
    if adapter is None:
        logger.warning("no adapter configured for %s", msg.platform)
        return
    async with transaction(w.sessions) as session:
        user = await w.store.get_or_create_user(session, msg.platform, msg.user_id, msg.chat_id)
    if msg.callback_id is not None:
        try:
            await adapter.answer_callback(msg.callback_id)
        except BotApiError as exc:
            logger.warning("callback acknowledgement failed (%s)", exc.code)
    reply = await _quota_check(w, user, msg)
    if reply is None:
        try:
            reply = await dispatch(w, user, msg)
        except Exception as exc:
            logger.error(
                "message %s:%s failed (%s)", msg.platform, msg.update_id, type(exc).__name__
            )
            reply = "خطایی رخ داد. اول /recent را ببین. اگر پیام ذخیره نشده، دوباره بفرست."
    if reply:
        await adapter.send_text(msg.chat_id, reply, reply_to=msg.message_id)


def _is_export(document: FileRef | None) -> bool:
    return document is not None and (
        document.mime_type == "application/json"
        or (document.file_name or "").lower().endswith(".json")
    )


async def _quota_check(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str | None:
    s = w.settings
    if s.daily_quota_items is None and s.daily_quota_asks is None and s.daily_quota_links is None:
        return None
    burst = await w.limiter.take(f"u{user.id}", capacity=20, refill_per_s=0.2)
    if not burst.allowed:
        return f"{num(int(burst.retry_after_s) + 1)} ثانیه صبر کن و دوباره بفرست."
    if (
        msg.command == "ask"
        and s.daily_quota_asks is not None
        and not (await w.limiter.daily(f"u{user.id}:ask", s.daily_quota_asks)).allowed
    ):
        return "سهمیه‌ی پرسش امروز تمام شد. از /search استفاده کن یا فردا دوباره بپرس."
    media = msg.document is not None or msg.voice is not None or msg.photo is not None
    is_save = (
        msg.callback_id is None
        and msg.command is None
        and not _is_export(msg.document)
        and (media or not msg.text.startswith(SEARCH_PREFIXES))
    )
    if (
        is_save
        and s.daily_quota_items is not None
        and not (await w.limiter.daily(f"u{user.id}:save", s.daily_quota_items)).allowed
    ):
        return f"سهمیه‌ی امروز ({num(s.daily_quota_items)} مورد) تمام شد. فردا دوباره امتحان کن."
    return None


async def dispatch(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str | None:
    if msg.callback_id is not None:
        action, _, command = msg.callback_data.partition(":")
        if action == "show" and command in {"recent", "tags", "reminders", "spent"}:
            return await COMMANDS[command](w, user, msg)
        return await on_button(w, user, msg.callback_data)
    if msg.command is not None:
        handler = COMMANDS.get(msg.command)
        if handler is None:
            return "این دستور را نمی‌شناسم. /help را ببین."
        return await handler(w, user, msg)
    if msg.document is not None:
        return await on_document(w, user, msg)
    if msg.voice is not None:
        view, note = await pipeline.save_voice(w, user, msg.voice, msg.text, msg.platform)
        return replies.saved(view, note or "")
    text = normalize(msg.text)
    if msg.photo is not None and w.settings.ocr_base_url:
        return await photo_reply(w, user, msg.photo, text, w.settings.ocr_base_url)
    if not text:
        if msg.photo is not None:
            return "خواندن متن عکس (OCR) فعال نیست. عکس را با توضیح بفرست تا توضیحش ذخیره شود."
        return None
    if text.startswith(SEARCH_PREFIXES):
        return await search_reply(w, user, text.lstrip("؟? "))
    if has_trigger(text):
        return await on_reminder(w, user, text)
    if (tx := parse_bank_sms(text, msg.forward_date or msg.date)) is not None:
        view = await pipeline.save_transaction(w, user, text, tx, msg.platform)
        sign = "برداشت" if tx.direction == "out" else "واریز"
        bank = f" · {tx.bank_name}" if tx.bank_name else ""
        return replies.saved(view, f"{sign} {format_toman(tx.amount_rial)}{bank}")
    if urls := find_urls(text):
        note = text.replace(urls[0], "").strip()
        view = await pipeline.save_link(w, user, urls[0], note, msg.platform)
        extra = ""
        if view.error == "link_quota":
            extra = "سهمیه‌ی خواندن لینک امروز تمام شد. برای ثبت متن، آن را جداگانه بفرست."
        elif view.error:
            extra = "صفحه خوانده نشد. برای جست‌وجوی متن، آن را جداگانه بفرست."
        return replies.saved(view, extra)
    view = await pipeline.save_text(w, user, text, msg.platform)
    if msg.photo is not None:
        return replies.saved(
            view, "فقط توضیح عکس ذخیره شد. برای جست‌وجوی متن تصویر، آن را جداگانه بفرست."
        )
    return replies.saved(view)


async def photo_reply(
    w: WorkerContext, user: UserContext, file: FileRef, caption: str, url: str
) -> str:
    item, note = await pipeline.save_photo(w, user, file, caption, url)
    return replies.saved(item, note) if item else note


async def on_document(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    doc = msg.document
    assert doc is not None
    name = (doc.file_name or "").lower()
    mime = doc.mime_type or ""
    if _is_export(doc):
        return await on_import(w, user, msg)
    if w.settings.ocr_base_url and (
        mime in {"image/jpeg", "image/png"} or name.endswith((".jpg", ".jpeg", ".png"))
    ):
        return await photo_reply(w, user, doc, msg.text, w.settings.ocr_base_url)
    if mime == "application/pdf" or name.endswith(".pdf"):
        view, note = await pipeline.save_pdf(w, user, doc, msg.text, msg.platform)
        return replies.saved(view, note or "")
    if msg.text:
        view = await pipeline.save_text(w, user, normalize(msg.text), msg.platform)
        return replies.saved(view, "فقط توضیح ذخیره شد. برای جست‌وجو در متن فایل، نسخه‌ی PDF بفرست.")
    return "این فایل را نمی‌توانم بخوانم. متنش را بنویس یا نسخه‌ی PDF بفرست."


async def on_import(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    assert msg.document is not None
    try:
        data = await w.adapters[msg.platform].download(
            msg.document, max_bytes=w.settings.max_file_mb * 1024 * 1024
        )
    except FileTooLarge:
        return "فایل بزرگ است. بازه‌ی کوتاه‌تری از پیام‌ها را خروجی بگیر."
    try:
        messages = list(islice(parse_export(data), MAX_IMPORT_MESSAGES + 1))
    except ExportFormatError:
        return "این فایل خروجی JSON تلگرام نیست.\n\n" + replies.IMPORT_HELP
    if not messages:
        return "پیامی پیدا نشد. یک خروجی دارای پیام متنی بفرست."
    if len(messages) > MAX_IMPORT_MESSAGES:
        return f"فایل بیشتر از {num(MAX_IMPORT_MESSAGES)} پیام دارد. بازه‌ی کوتاه‌تری را خروجی بگیر."
    limit = w.settings.daily_quota_items
    if limit is not None:
        decision = await w.limiter.daily(f"u{user.id}:save", limit, count=len(messages))
        if not decision.allowed:
            return (
                f"سهمیه‌ی امروز برای این فایل کافی نیست. {num(int(decision.remaining))} مورد مانده است. "
                "چیزی وارد نشد. خروجی کوچک‌تری بفرست یا فردا دوباره امتحان کن."
            )
    items, links, transactions = await pipeline.import_messages(w, user, messages, "import")
    lines = [f"{num(items)} مورد از آرشیو تلگرام وارد شد."]
    if links:
        lines.append(f"{num(links)} لینک در صف بررسی است. خواندن صفحه‌ها به سهمیه‌ی سرور بستگی دارد.")
    if transactions:
        lines.append(f"{num(transactions)} پیامک بانکی به تراکنش تبدیل شد.")
    lines.append("برای دیدن پیام‌ها /recent را بفرست.")
    return "\n".join(lines)


async def on_reminder(w: WorkerContext, user: UserContext, text: str) -> str:
    request = parse_reminder(text, datetime.now(TEHRAN))
    if request is None:
        return "زمان را متوجه نشدم. مثلاً بنویس «فردا ساعت ۹ یادم بنداز دارو»."
    if request.due_at <= datetime.now(UTC):
        return "این زمان گذشته است؛ یک زمان در آینده بگو."
    async with transaction(w.sessions) as session:
        reminder_id = await w.store.add_reminder(
            session, user, request.due_at, request.text, recurrence=request.recurrence
        )
    repeat = (
        f"\nتکرار: {describe_recurrence(request.recurrence, explain_skips=True)}"
        if request.recurrence
        else ""
    )
    return (
        f"⏰ یادآور {num(reminder_id)} تنظیم شد:\n{replies.when(request.due_at)}{repeat}"
        f"\n«{request.text}»"
    )


async def cmd_help(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> None:
    await w.adapters[msg.platform].send_text(
        msg.chat_id,
        replies.HELP,
        reply_to=msg.message_id,
        keyboard=[
            [("آخرین‌ها", "show:recent"), ("برچسب‌ها", "show:tags")],
            [("یادآورها", "show:reminders"), ("خرج ماه", "show:spent")],
        ],
    )


async def search_reply(
    w: WorkerContext, user: UserContext, query: str, tag: str | None = None
) -> str:
    query = query.strip()
    if not query:
        return "بعد از /search عبارت جست‌وجو را بنویس. مثلاً: /search قسط وام"
    async with w.sessions() as session:
        hits = await w.search.search(session, user, query, limit=5, tag=tag)
        items = await w.store.get_items(session, user, [h.item_id for h in hits])
        chunks = await w.search.chunk_texts(session, user, [h.chunk_id for h in hits])
    reference = identifier(query)
    if not hits:
        if reference is not None and reference.bare:
            return "چیزی پیدا نکردم. صفرهای اول و جداکننده‌های کد را بررسی کن یا /recent را ببین."
        return "چیزی پیدا نکردم. یک کلمه‌ی دیگر امتحان کن یا /recent را ببین."
    label = "پیشنهادهای نزدیک به" if all(hit.match == "vector" for hit in hits) else "نتایج"
    lines = [f"{label} «{snippet(query, 40)}»:"]
    for index, hit in enumerate(hits, start=1):
        if (item := items.get(hit.item_id)) is not None:
            lines.append(
                replies.item_line(index, item, chunks.get(hit.chunk_id), reference=reference)
            )
    return "\n\n".join(lines)


async def cmd_search(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    return await search_reply(w, user, msg.args)


async def cmd_ask(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    question = msg.args.strip()
    if not question:
        return "بعد از /ask سؤالت را بنویس. مثلاً: /ask رمز وای‌فای کافه چی بود؟"
    async with w.sessions() as session:
        sources = await sources_for(session, user, w.search, w.store, question)
    result = await answer(question, sources, w.llm)
    if not result.sources:
        return result.text
    if not result.used_llm:
        lines = [
            "پاسخ مستند نگرفتم. بخش‌های مرتبط آرشیوت:"
            if w.llm
            else "مدل زبانی روی این سرور فعال نیست؛ مرتبط‌ترین موارد آرشیوت:"
        ]
        for source in result.sources[:3]:
            lines.append(
                f"[{num(source.number)}] {snippet(source.text, 200)} — {replies.item_ref(source.item_id)}"
            )
        return "\n\n".join(lines)
    lines = [result.text, "", "منابع:"]
    for source in result.sources:
        if source.number in result.cited:
            lines.append(
                f"[{num(source.number)}] {source.label} — {replies.item_ref(source.item_id)}"
            )
    return "\n".join(lines)


async def cmd_recent(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    async with w.sessions() as session:
        items = await w.store.recent_items(session, user, limit=8)
        counts = await w.store.count_by_kind(session, user)
    if not items:
        return "هنوز چیزی ذخیره نکرده‌ای. برای شروع یک یادداشت بفرست."
    total = sum(counts.values())
    lines = [f"آخرین‌ها از {num(total)} مورد:"]
    lines += [replies.item_line(i, item) for i, item in enumerate(items, start=1)]
    return "\n\n".join(lines)


def _item_id(token: str) -> int | None:
    token = to_ascii_digits(token).lstrip("#")
    return int(token) if token.isdigit() else None


async def cmd_tag(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    parts = msg.args.split()
    if not parts:
        return "برچسب زدن: /tag شماره برچسب۱ برچسب۲\nفهرست یک برچسب: /tag سفر"
    item_id = _item_id(parts[0])
    if item_id is not None and len(parts) > 1:
        async with transaction(w.sessions) as session:
            tags = await w.store.add_tags(session, user, item_id, parts[1:])
        if not tags:
            return f"مورد {replies.item_ref(item_id)} پیدا نشد. شماره را در /recent ببین."
        return f"برچسب‌های {replies.item_ref(item_id)}: " + " ".join(f"#{t}" for t in tags)
    async with w.sessions() as session:
        items = await w.store.items_with_tag(session, user, parts[0], limit=10)
    if not items:
        return f"چیزی با برچسب #{fold(parts[0]).lstrip('#')} پیدا نکردم. /tags را ببین."
    return "\n\n".join(replies.item_line(i, item) for i, item in enumerate(items, start=1))


async def cmd_tags(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    async with w.sessions() as session:
        counts = await w.store.count_by_tag(session, user)
    if not counts:
        return "هنوز هیچ برچسبی نداری. برای افزودن برچسب از /tag استفاده کن."
    rows = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))
    lines = ["🏷️ برچسب‌های گنجه‌ی تو"]
    lines.extend(f"#{tag} — {num(count)} مورد" for tag, count in rows)
    return "\n".join(lines)


def _month_from_args(args: str) -> tuple[int, int] | None:
    today = today_jalali()
    text = to_ascii_digits(args.strip())
    if not text:
        return today.year, today.month
    if "/" in text:
        year_text, _, month_text = text.partition("/")
        if year_text.isdigit() and month_text.isdigit() and 1 <= int(month_text) <= 12:
            return int(year_text), int(month_text)
        return None
    for index, name in enumerate(MONTHS, start=1):
        if text.startswith(name) or fold(text).startswith(fold(name)):
            rest = text[len(name) :].strip()
            year = int(rest) if rest.isdigit() else today.year
            if not rest and index > today.month:
                year -= 1  # "/spent بهمن" in Azar means last year's Bahman
            return year, index
    return None


async def cmd_spent(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    month = _month_from_args(msg.args)
    if month is None:
        return "ماه را نشناختم. مثلاً بنویس /spent آذر یا /spent ۱۴۰۵/۹"
    year, month_no = month
    start, end = month_bounds(year, month_no)
    async with w.sessions() as session:
        rows = await w.store.transactions_between(session, user, start, end)
    title = f"{MONTHS[month_no - 1]} {num(year)}"
    if not rows:
        return f"برای {title} تراکنشی ثبت نشده. پیامک بانکی را برایم فوروارد کن تا ثبت شود."
    out = [r for r in rows if r.get("direction") == "out"]
    income = [r for r in rows if r.get("direction") == "in"]
    spent = sum(int(r["amount_rial"]) for r in out)
    earned = sum(int(r["amount_rial"]) for r in income)
    lines = [
        f"گزارش {title}",
        f"خرج: {format_toman(spent)} ({num(len(out))} تراکنش)",
        f"واریز: {format_toman(earned)} ({num(len(income))} تراکنش)",
    ]
    biggest = sorted(out, key=lambda r: -int(r["amount_rial"]))[:3]
    if biggest:
        lines.append("بزرگ‌ترین خرج‌ها:")
        for r in biggest:
            moment = datetime.fromisoformat(r["occurred_at"])
            lines.append(f"• {format_toman(int(r['amount_rial']))} — {replies.when(moment)}")
    return "\n".join(lines)


async def cmd_reminders(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    async with w.sessions() as session:
        pending = await w.store.pending_reminders(session, user)
    if not pending:
        return "یادآور فعالی نداری. مثال: «فردا ساعت ۸ یادم بنداز دارو»"
    lines = ["یادآورهای فعال:"]
    lines += [
        f"{num(r.id)}. {replies.when(r.due_at)}"
        + (f" (تکرار: {describe_recurrence(r.recurrence)})" if r.recurrence else "")
        + f" — {snippet(r.text, 80)}"
        for r in pending
    ]
    lines.append("لغو: /cancel شماره")
    return "\n".join(lines)


async def cmd_cancel(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    reminder_id = _item_id(msg.args.strip() or "x")
    if reminder_id is None:
        return "شماره‌ی یادآور را بنویس: /cancel ۱۲"
    async with transaction(w.sessions) as session:
        done = await w.store.cancel_reminder(session, user, reminder_id)
    return "لغو شد." if done else "یادآور فعالی با این شماره پیدا نشد. /reminders را ببین."


async def cmd_delete(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    item_id = _item_id(msg.args.strip() or "x")
    if item_id is None:
        return "شماره‌ی مورد را بنویس: /delete ۱۲"
    async with transaction(w.sessions) as session:
        done = await w.store.delete_item(session, user, item_id)
    return "حذف شد." if done else "موردی با این شماره پیدا نشد. /recent را ببین."


async def cmd_import(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    return replies.IMPORT_HELP


async def cmd_browser(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    if not w.settings.browser_access or not w.settings.public_url:
        return "افزونه روی این سرور فعال نیست. لینک یا متن را همین‌جا بفرست."
    grant = await issue(w.redis, user.id, "browser", ttl=28800)
    return (
        "این کلید تا ۸ ساعت اجازه‌ی ذخیره و جست‌وجو می‌دهد. "
        "فقط در افزونه‌ی گنجه واردش کن. برای لغو /disconnect را بفرست.\n"
        f"{w.settings.public_url.rstrip('/')}\n{grant}"
    )


async def cmd_web(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    if not w.settings.web_access or not w.settings.public_url:
        return "وب‌اپ روی این سرور فعال نیست. از /search استفاده کن."
    grant = await issue(w.redis, user.id, "login", ttl=300)
    return (
        "این لینک یک‌بارمصرف تا ۵ دقیقه معتبر است. آن را برای کسی نفرست. "
        "برای خروج از همه‌ی برنامه‌ها /disconnect را بفرست.\n"
        f"{w.settings.public_url.rstrip('/')}/app/#{grant}"
    )


async def cmd_mcp(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    if not w.settings.client_access or not w.settings.public_url:
        return "اتصال به برنامه‌های دیگر روی این سرور فعال نیست. از /search استفاده کن."
    grant = await issue(w.redis, user.id, "mcp", ttl=86400)
    return (
        "این کلید تا ۲۴ ساعت اجازه‌ی جست‌وجو و خواندن آرشیوت را می‌دهد. "
        "فقط در برنامه‌ی مورداعتمادت واردش کن. برای لغو /disconnect را بفرست.\n"
        f"{w.settings.public_url.rstrip('/')}/mcp\n{grant}"
    )


async def cmd_disconnect(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> str:
    await revoke(w.redis, user.id)
    return "دسترسی برنامه‌های متصل لغو شد."


async def cmd_export(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> None:
    async with w.sessions() as session:
        dump = await w.store.export(session, user)
    data = json.dumps(dump, ensure_ascii=False, indent=2).encode("utf-8")
    caption = f"خروجی متنی گنجه: {num(len(dump['items']))} مورد، بدون فایل‌های اصلی. این فایل را خصوصی نگه دار."
    await w.adapters[msg.platform].send_document(msg.chat_id, "ganjeh-export.json", data, caption)


_CONSUME_CONFIRMATION = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
  return 0
end
return redis.call('DEL', KEYS[1])
"""


async def cmd_delete_all(w: WorkerContext, user: UserContext, msg: IncomingMessage) -> None:
    nonce = secrets.token_urlsafe(16)
    await w.redis.set(f"ganjeh:delete:{user.id}", nonce, ex=300)
    await w.adapters[msg.platform].send_text(
        msg.chat_id,
        "آرشیو، تراکنش‌ها، یادآورها و کلیدت از پایگاه داده‌ی جاری حذف می‌شوند. "
        "نسخه‌های پشتیبان قبلی و تاریخچه‌ی پیام‌رسان باقی می‌مانند.\n"
        "برای دریافت خروجی، اول /export را بفرست. تا ۵ دقیقه برای تأیید فرصت داری.",
        keyboard=[[("انصراف", f"cancel:{nonce}"), ("حذف آرشیو", f"delete:{nonce}")]],
    )


async def on_button(w: WorkerContext, user: UserContext, data: str) -> str:
    action, _, nonce = data.partition(":")
    if action == "snooze":
        reminder_id = await w.redis.getdel(f"ganjeh:snooze:{user.id}:{nonce}")
        if reminder_id is not None:
            due_at = datetime.now(UTC) + timedelta(minutes=10)
            async with transaction(w.sessions) as session:
                new_id = await w.store.snooze_reminder(session, user, int(reminder_id), due_at)
            if new_id is not None:
                return f"۱۰ دقیقه‌ی دیگر یادآوری می‌کنم. لغو: /cancel {num(new_id)}"
        return "این دکمه دیگر فعال نیست. برای دیدن یادآورها /reminders را بفرست."
    if action not in {"delete", "cancel"} or not nonce:
        return "این دکمه معتبر نیست. /help را بفرست."
    consume = w.redis.register_script(_CONSUME_CONFIRMATION)
    if not await consume(keys=[f"ganjeh:delete:{user.id}"], args=[nonce]):
        return "این درخواست دیگر فعال نیست. برای شروع دوباره /delete_all را بفرست."
    if action == "cancel":
        return "حذف لغو شد."
    async with transaction(w.sessions) as session:
        count = await w.store.delete_all(session, user)
    try:
        await revoke(w.redis, user.id)
    except RedisError:
        logger.warning("client cleanup failed for deleted archive %s", user.id)
    return (
        f"آرشیو ({num(count)} مورد) و کلیدت از پایگاه داده‌ی جاری حذف شدند. "
        "نسخه‌های پشتیبان قبلی و تاریخچه‌ی پیام‌رسان پاک نشدند."
    )


COMMANDS: dict[str, Handler] = {
    "start": cmd_help,
    "help": cmd_help,
    "search": cmd_search,
    "s": cmd_search,
    "ask": cmd_ask,
    "recent": cmd_recent,
    "tag": cmd_tag,
    "tags": cmd_tags,
    "spent": cmd_spent,
    "reminders": cmd_reminders,
    "cancel": cmd_cancel,
    "delete": cmd_delete,
    "import": cmd_import,
    "export": cmd_export,
    "browser": cmd_browser,
    "web": cmd_web,
    "mcp": cmd_mcp,
    "disconnect": cmd_disconnect,
    "delete_all": cmd_delete_all,
}
