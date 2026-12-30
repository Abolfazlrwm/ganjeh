"""Turn incoming content into searchable, encrypted items.

Long external calls (page fetch, speech-to-text, LLM) run *outside* database
transactions: an item is created first, processed, then finalized and
indexed in a second short transaction.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_bot.adapters import BotApiError, FileTooLarge
from ganjeh_bot.models import FileRef
from ganjeh_core.db.models import ItemKind, ItemStatus
from ganjeh_core.db.session import transaction
from ganjeh_core.processing.finance import BankTransaction, parse_bank_sms
from ganjeh_core.processing.links import Extracted, FetchError, extract_html, fetch
from ganjeh_core.processing.pdf import PdfError, extract_pdf
from ganjeh_core.processing.summarize import summarize
from ganjeh_core.processing.tagging import auto_tags
from ganjeh_core.processing.telegram_export import ImportedMessage
from ganjeh_core.providers.ocr import OcrError, recognize
from ganjeh_core.providers.stt import TranscriptionError
from ganjeh_core.search.chunking import index_text
from ganjeh_core.store import ItemView, UserContext
from ganjeh_worker.context import WorkerContext

logger = logging.getLogger(__name__)

ENRICH_LINK_JOB = "enrich_link"


class ItemGone(Exception):
    """The item was deleted while it was being processed."""


async def finalize(
    w: WorkerContext,
    user: UserContext,
    item_id: int,
    *,
    kind: str,
    body: str,
    title: str | None = None,
    summary: str | None = None,
    url: str | None = None,
    error: str | None = None,
) -> ItemView:
    """Store processed content, tag it and (re)index it."""
    tags = await auto_tags(kind, f"{title or ''}\n{body}", url, w.llm)
    async with transaction(w.sessions) as session:
        await w.store.update_item(
            session,
            user,
            item_id,
            status=ItemStatus.READY,
            error=error,
            title=title,
            body=body,
            summary=summary,
            url=url,
        )
        await w.store.add_tags(session, user, item_id, tags)
        await w.search.index_item(
            session, user, item_id, index_text(title=title, summary=summary, body=body, url=url)
        )
        view = await w.store.get_item(session, user, item_id)
    if view is None:
        raise ItemGone(str(item_id))
    return view


async def create(
    w: WorkerContext,
    user: UserContext,
    *,
    kind: str,
    source: str,
    body: str | None = None,
    url: str | None = None,
    file_ref: str | None = None,
    created_at: datetime | None = None,
) -> int:
    async with transaction(w.sessions) as session:
        return await w.store.create_item(
            session,
            user,
            kind=kind,
            source=source,
            body=body,
            url=url,
            file_ref=file_ref,
            created_at=created_at,
        )


async def save_text(w: WorkerContext, user: UserContext, text: str, source: str) -> ItemView:
    item_id = await create(w, user, kind=ItemKind.TEXT, source=source)
    return await finalize(w, user, item_id, kind=ItemKind.TEXT, body=text)


async def _extract_link(w: WorkerContext, url: str) -> Extracted:
    page = await fetch(url, max_bytes=w.settings.max_link_mb * 1024 * 1024)
    if page.content_type == "application/pdf":
        return extract_pdf(page.body)
    if "html" not in page.content_type and "xml" not in page.content_type:
        raise FetchError("unsupported_content")
    return extract_html(page.body.decode("utf-8", errors="replace"))


async def process_link(
    w: WorkerContext, user: UserContext, item_id: int, url: str, note: str
) -> ItemView:
    cap = w.settings.daily_quota_links
    if cap is not None and not (await w.limiter.daily(f"u{user.id}:fetch", cap)).allowed:
        return await finalize(
            w, user, item_id, kind=ItemKind.LINK, body=note, url=url, error="link_quota"
        )
    try:
        extracted = await _extract_link(w, url)
    except (FetchError, PdfError) as exc:
        code = getattr(exc, "code", None) or "pdf_" + str(exc)
        logger.info("link item %s not fetched: %s", item_id, code)
        return await finalize(w, user, item_id, kind=ItemKind.LINK, body=note, url=url, error=code)
    body = f"{note}\n\n{extracted.text}".strip() if note else extracted.text
    summary = await summarize(extracted.text, w.llm) if extracted.text else None
    return await finalize(
        w,
        user,
        item_id,
        kind=ItemKind.LINK,
        body=body,
        title=extracted.title,
        summary=summary,
        url=url,
    )


async def save_link(
    w: WorkerContext, user: UserContext, url: str, note: str, source: str
) -> ItemView:
    item_id = await create(w, user, kind=ItemKind.LINK, source=source, url=url, body=note)
    return await process_link(w, user, item_id, url, note)


async def _download(w: WorkerContext, platform: str, file: FileRef) -> bytes:
    adapter = w.adapters[platform]
    return await adapter.download(file, max_bytes=w.settings.max_file_mb * 1024 * 1024)


async def save_voice(
    w: WorkerContext, user: UserContext, file: FileRef, caption: str, source: str
) -> tuple[ItemView, str | None]:
    """Returns the item and a user-facing note when transcription was not possible."""
    item_id = await create(w, user, kind=ItemKind.VOICE, source=source, file_ref=file.file_id)
    if w.stt is None:
        view = await finalize(w, user, item_id, kind=ItemKind.VOICE, body=caption, error="stt_off")
        return view, "تبدیل صدا به متن فعال نیست. برای جست‌وجو، توضیح ویس را هم بفرست."
    try:
        audio = await _download(w, user.platform, file)
        transcript = await w.stt.transcribe(
            audio, file.file_name or "voice.ogg", file.mime_type or "audio/ogg"
        )
    except FileTooLarge:
        view = await finalize(
            w, user, item_id, kind=ItemKind.VOICE, body=caption, error="too_large"
        )
        return view, "ویس بزرگ است. آن را در چند پیام کوتاه‌تر بفرست."
    except (TranscriptionError, BotApiError) as exc:
        logger.warning("voice item %s not transcribed: %s", item_id, type(exc).__name__)
        view = await finalize(
            w, user, item_id, kind=ItemKind.VOICE, body=caption, error="stt_failed"
        )
        return view, "صدا به متن تبدیل نشد. توضیحش را جداگانه بفرست."
    body = f"{caption}\n\n{transcript}".strip()
    summary = await summarize(transcript, w.llm) if len(transcript) > 400 else None
    view = await finalize(w, user, item_id, kind=ItemKind.VOICE, body=body, summary=summary)
    return view, None


async def _ocr(url: str, data: bytes) -> tuple[str, str]:
    try:
        text, truncated = await recognize(url, data)
    except OcrError:
        return "", "خواندن تصویر انجام نشد. دوباره امتحان کن یا متن را بفرست."
    if not text:
        return "", "متنی پیدا نشد. تصویر واضح‌تری بفرست یا متن را بنویس."
    if truncated:
        return text, "فقط بخشی از متن خوانده شد. برای ادامه، فایل را به بخش‌های کوچک‌تر تقسیم کن."
    return text, "متن خوانده‌شده، به‌ویژه اعداد را با تصویر اصلی تطبیق بده."


async def save_photo(
    w: WorkerContext, user: UserContext, file: FileRef, caption: str, url: str
) -> tuple[ItemView | None, str]:
    try:
        data = await _download(w, user.platform, file)
    except FileTooLarge:
        text, note = "", "عکس بزرگ است. نسخه‌ی کم‌حجم‌تر را بفرست."
    except BotApiError:
        text, note = "", "عکس دریافت نشد. دوباره بفرست."
    else:
        text, note = await _ocr(url, data)
    if not text:
        saved = await save_text(w, user, caption, user.platform) if caption else None
        return saved, note
    item_id = await create(
        w, user, kind=ItemKind.PHOTO, source=user.platform, file_ref=file.file_id
    )
    view = await finalize(
        w, user, item_id, kind=ItemKind.PHOTO, body=f"{caption}\n\n{text}".strip()
    )
    return view, note


async def save_pdf(
    w: WorkerContext, user: UserContext, file: FileRef, caption: str, source: str
) -> tuple[ItemView, str | None]:
    item_id = await create(w, user, kind=ItemKind.PDF, source=source, file_ref=file.file_id)
    try:
        data = await _download(w, user.platform, file)
        extracted = extract_pdf(data)
    except FileTooLarge:
        view = await finalize(
            w,
            user,
            item_id,
            kind=ItemKind.PDF,
            body=caption,
            title=file.file_name,
            error="too_large",
        )
        return view, "فایل بزرگ است. آن را به چند بخش کوچک‌تر تقسیم کن."
    except (PdfError, BotApiError) as exc:
        logger.info("pdf item %s unreadable: %s", item_id, type(exc).__name__)
        view = await finalize(
            w,
            user,
            item_id,
            kind=ItemKind.PDF,
            body=caption,
            title=file.file_name,
            error="pdf_unreadable",
        )
        return view, "متن PDF خوانده نشد. نسخه‌ی سالم و بدون رمز را بفرست."
    text = extracted.text
    note: str | None = None
    if not text:
        if w.settings.ocr_base_url:
            text, note = await _ocr(w.settings.ocr_base_url, data)
        else:
            note = "این PDF متن قابل‌استخراج ندارد. نسخه‌ی متنی یا توضیحش را بفرست."
    body = f"{caption}\n\n{text}".strip()
    summary = await summarize(text, w.llm) if text else None
    view = await finalize(
        w,
        user,
        item_id,
        kind=ItemKind.PDF,
        body=body,
        title=extracted.title or file.file_name,
        summary=summary,
    )
    return view, note


async def _insert_message(
    w: WorkerContext,
    session: AsyncSession,
    user: UserContext,
    text: str,
    source: str,
    *,
    tx: BankTransaction | None,
    url: str | None = None,
    imported_at: datetime | None = None,
) -> int:
    if tx is not None:
        kind = ItemKind.TRANSACTION
    elif url:
        kind = ItemKind.LINK
    else:
        kind = ItemKind.TEXT
    item_id = await w.store.create_item(
        session,
        user,
        kind=kind,
        source=source,
        body=text,
        url=url,
        created_at=imported_at,
        status=ItemStatus.READY,
    )
    tags = await auto_tags(kind, text, url, None)
    if tx is not None:
        await w.store.add_transaction(session, user, item_id, tx.occurred_at, tx.to_record())
        if tx.bank_name:
            tags.append(tx.bank_name)
    if imported_at is not None:
        tags.append("واردشده")
    await w.store.set_tags(session, user, item_id, tags)
    await w.search.index_item(session, user, item_id, index_text(body=text, url=url))
    return item_id


async def save_transaction(
    w: WorkerContext, user: UserContext, sms: str, tx: BankTransaction, source: str
) -> ItemView:
    async with transaction(w.sessions) as session:
        item_id = await _insert_message(w, session, user, sms, source, tx=tx)
        view = await w.store.get_item(session, user, item_id)
        assert view is not None
        return view


async def import_messages(
    w: WorkerContext, user: UserContext, messages: list[ImportedMessage], source: str
) -> tuple[int, int, int]:
    """Bulk import: index text now, fetch link pages later. Returns (items, links, transactions)."""
    items = links = transactions = 0
    for message in messages:
        text = message.text
        if message.file_name and message.media:
            text = f"{text}\n[{message.media}: {message.file_name}]".strip()
        tx = parse_bank_sms(message.text, message.date) if message.text else None
        url = message.urls[0] if message.urls else None
        async with transaction(w.sessions) as session:
            item_id = await _insert_message(
                w, session, user, text, source, tx=tx, url=url, imported_at=message.date
            )
        if tx is not None:
            transactions += 1
        items += 1
        if url is not None and tx is None:
            await w.queue.enqueue(ENRICH_LINK_JOB, {"user_id": user.id, "item_id": item_id})
            links += 1
    return items, links, transactions


async def enrich_link(w: WorkerContext, user_id: int, item_id: int) -> None:
    """Background job: fetch an imported link's page and re-index the item."""
    async with w.sessions() as session:
        user = await w.store.user_by_id(session, user_id)
        if user is None:
            return
        view = await w.store.get_item(session, user, item_id)
    if view is None or view.url is None:
        return
    try:
        await process_link(w, user, item_id, view.url, view.body or "")
    except ItemGone:
        return
