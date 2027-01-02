from __future__ import annotations

import json
import re
import secrets

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_core.search.answer_types import question_type
from ganjeh_core.search.identifiers import Identifier, identifier
from ganjeh_core.store import UserContext
from ganjeh_core.text import snippet
from ganjeh_worker import replies
from ganjeh_worker.context import WorkerContext

NEARBY = "نمایش پیشنهادهای نزدیک"
UNCERTAIN = (
    "نتیجهٔ مطمئنی پیدا نکردم. دقیق‌تر بپرس یا پیشنهادهای نزدیک را ببین. این دکمه ۵ دقیقه فعال است."
)
PARTIAL = (
    "یادداشت مشابهی هست، اما جواب دقیق پیدا نکردم. دقیق‌تر بپرس یا تا ۵ دقیقه پیشنهادها را ببین."
)
_DETAILS = {
    "person": "نام فرد",
    "time": "زمان دقیق",
    "place": "محل دقیق",
    "color": "رنگ",
    "material": "جنس",
    "price": "مبلغ",
}
MISSING = {
    kind: f"{label} را در یادداشت‌های نزدیک پیدا نکردم. تا ۵ دقیقه می‌توانی آن‌ها را ببینی."
    for kind, label in _DETAILS.items()
}
EXPIRED = "این پیشنهادها دیگر در دسترس نیستند. دوباره جست‌وجو کن."
EMPTY = "چیزی پیدا نکردم. یک واژهٔ دیگر امتحان کن یا /recent را ببین."


async def _render(
    w: WorkerContext,
    session: AsyncSession,
    user: UserContext,
    pairs: list[tuple[int, int]],
    heading: str,
    *,
    reference: Identifier | None = None,
) -> str:
    items = await w.store.get_items(session, user, [item for item, _ in pairs])
    chunks = await w.search.chunk_texts(session, user, [chunk for _, chunk in pairs])
    lines = [heading]
    for item_id, chunk_id in pairs:
        if item_id in items and chunk_id in chunks:
            lines.append(
                replies.item_line(len(lines), items[item_id], chunks[chunk_id], reference=reference)
            )
    return "\n\n".join(lines) if len(lines) > 1 else EXPIRED


async def search_reply(
    w: WorkerContext,
    user: UserContext,
    query: str,
    tag: str | None = None,
    *,
    reply_to: int | None = None,
) -> str | None:
    query = query.strip()
    if not query:
        return "بعد از /search عبارت جست‌وجو را بنویس. مثلاً: /search قسط وام"
    reference = identifier(query)
    async with w.sessions() as session:
        page = await w.search.search_page(session, user, query, limit=5, tag=tag)
        if page.hits:
            semantic = all(hit.match == "vector" for hit in page.hits)
            label = "پیشنهادهای نزدیک به" if semantic else "نتایج"
            return await _render(
                w,
                session,
                user,
                [(h.item_id, h.chunk_id) for h in page.hits],
                f"{label} «{snippet(query, 40)}»:",
                reference=reference,
            )
    if reference is not None and reference.bare:
        return "چیزی پیدا نکردم. صفرهای اول و جداکننده‌های کد را بررسی کن یا /recent را ببین."
    if not page.suggestions or reply_to is None:
        return EMPTY

    nonce = secrets.token_urlsafe(12)
    pairs = [(h.item_id, h.chunk_id) for h in page.suggestions]
    payload = user.cipher.encrypt(json.dumps(pairs), f"search.near:{nonce}")
    try:
        await w.redis.set(f"ganjeh:near:{user.id}:{nonce}", payload, ex=300)
    except RedisError:
        return "نتیجهٔ مطمئنی پیدا نکردم. کمی بعد دوباره جست‌وجو کن."
    message = UNCERTAIN
    if page.topic_supported is False:
        question = question_type(query)
        message = MISSING.get(question.kind, PARTIAL) if question and question.subject else PARTIAL
    await w.adapters[user.platform].send_text(
        user.chat_id, message, reply_to=reply_to, keyboard=[[(NEARBY, f"near:{nonce}")]]
    )
    return None


async def show_suggestions(w: WorkerContext, user: UserContext, nonce: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{16}", nonce):
        return EXPIRED
    try:
        payload = await w.redis.getdel(f"ganjeh:near:{user.id}:{nonce}")
    except RedisError:
        return "پیشنهادها باز نشدند. کمی بعد دوباره جست‌وجو کن."
    if not isinstance(payload, bytes):
        return EXPIRED
    pairs = json.loads(user.cipher.decrypt(payload, f"search.near:{nonce}"))
    async with w.sessions() as session:
        return await _render(w, session, user, pairs, "پیشنهادهای نزدیک:")
