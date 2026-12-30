"""Invitation-only text trial. Each poller owns its notebooks for one session."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ganjeh_bot.adapters import BotApiError, Keyboard, MessengerAdapter
from ganjeh_bot.models import IncomingMessage
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.text import snippet, to_ascii_digits, to_persian_digits

MAX_GUESTS = 10
MAX_NOTES = 50
MAX_CHARS = 800
GUIDE = (
    "این نسخه برای آزمایش متن ساختگی است. اطلاعات شخصی نفرست.\n"
    "بنویس: کلید دوچرخه در کوله‌ی آبی است.\n"
    "بعد بفرست: ؟کلید یا ؟kelid\n"
    "یادداشت‌ها با توقف آزمایش پاک می‌شوند، نه از تاریخچه‌ی پیام‌رسان."
)
MENU: Keyboard = [[("یادداشت‌های اخیر", "trial:recent"), ("راهنما", "trial:help")]]


@dataclass
class Notebook:
    notes: list[str] = field(default_factory=list)
    index: MemoryIndex = field(default_factory=MemoryIndex)

    def recent(self) -> str:
        if not self.notes:
            return "هنوز یادداشتی نداری. یک متن ساختگی بفرست."
        return "\n".join(snippet(text) for text in reversed(self.notes[-5:]))

    def submit(self, text: str) -> str:
        text = text.strip()
        if not text or len(text) > MAX_CHARS:
            return f"یک متن کوتاه، حداکثر {to_persian_digits(MAX_CHARS)} حرف، بفرست."
        if text.startswith(("؟", "?")):
            query = text.lstrip("؟? ")
            if not query:
                return "بعد از علامت سؤال یک کلمه بنویس. مثلاً ؟کلید"
            hits = self.index.search(query, mode="keyword", limit=5)
            if not hits:
                return "چیزی پیدا نشد. کلمه‌ی دیگری را امتحان کن."
            return "\n".join(snippet(self.notes[hit.item_id]) for hit in hits)
        if text.startswith("/"):
            return "برای جست‌وجو با علامت سؤال شروع کن. مثلاً ؟کلید"
        if len(self.notes) >= MAX_NOTES:
            return "ظرفیت آزمایش پر است. برای شروع دوباره یادداشت‌ها را پاک کن."
        self.index.add(len(self.notes), text)
        self.notes.append(text)
        return f"ذخیره شد. تعداد یادداشت‌ها: {to_persian_digits(len(self.notes))}"


class Trial:
    def __init__(self) -> None:
        self.invite = f"{secrets.randbelow(10**12):012d}"
        self.guests: dict[tuple[str, int], Notebook] = {}
        self.confirmations: dict[tuple[str, int], tuple[str, float]] = {}

    def reply(self, message: IncomingMessage) -> tuple[str, Keyboard] | None:
        if message.chat_id != message.user_id or message.forwarded:
            return None
        key = message.platform, message.user_id
        if key not in self.guests:
            if message.command != "start":
                return None
            if to_ascii_digits(message.args) != self.invite:
                return "آزمایش خصوصی است. دستور دعوت را از پنجره‌ی گنجه کپی کن و اینجا بفرست.", []
            if len(self.guests) >= MAX_GUESTS:
                return "ظرفیت تکمیل است. در نوبت بعدی آزمایش وارد شو.", []
            self.guests[key] = Notebook()
        notebook = self.guests[key]
        pending = self.confirmations.pop(key, None)
        action = message.callback_data
        if message.voice or message.document or message.photo:
            return "در این آزمایش فقط متن ساده بفرست.", MENU
        if message.command in {"start", "help"} or action == "trial:help":
            return GUIDE, MENU
        if message.command == "recent" or action == "trial:recent":
            return notebook.recent(), MENU
        if message.command == "delete_all":
            confirm = "trial:clear:" + secrets.token_hex(8)
            self.confirmations[key] = confirm, time.monotonic() + 60
            buttons = [[("پاک کن", confirm), ("انصراف", "trial:cancel")]]
            return "همه‌ی یادداشت‌های این آزمایش پاک شوند؟", buttons
        if message.callback_id:
            if action == "trial:cancel":
                return "چیزی پاک نشد.", MENU
            if pending and pending[0] == action and time.monotonic() < pending[1]:
                del self.guests[key]
                return "پاک شد. برای ورود دوباره دستور دعوت را بفرست.", []
            return "چیزی پاک نشد. برای حذف دوباره /delete_all را بفرست.", MENU
        if message.command == "search":
            return notebook.submit("؟" + message.args), MENU
        return notebook.submit(message.text), MENU


async def poll_trial(adapter: MessengerAdapter, ready: Callable[[str, str], None]) -> None:
    identity = await adapter.call("getMe")
    webhook = await adapter.call("getWebhookInfo")
    if not isinstance(webhook, dict) or webhook.get("url") != "":
        raise BotApiError("getWebhookInfo", 409, "a dedicated polling bot is required")
    trial = Trial()
    ready(identity.get("username") or "", "/start " + trial.invite)
    offset: int | None = None
    while True:
        updates = await adapter.get_updates(offset, timeout_s=10)
        if not updates:
            await asyncio.sleep(0.5)
        for update in updates:
            update_id = int(update["update_id"])
            if offset is not None and update_id < offset:
                continue
            offset = update_id + 1
            message = adapter.parse_update(update)
            if message is None:
                continue
            reply = trial.reply(message)
            if reply is None:
                continue
            body, buttons = reply
            try:
                await adapter.send_text(message.chat_id, body, keyboard=buttons)
                if message.callback_id:
                    await adapter.answer_callback(message.callback_id)
            except BotApiError as exc:
                if exc.code not in (400, 403):
                    raise
