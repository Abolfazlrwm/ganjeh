"""End-to-end flows through the worker, on real PostgreSQL and Redis.

Messenger I/O is replaced by an in-memory adapter; the web, STT and LLM are stubbed.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
import respx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ganjeh_bot.adapters import BaleAdapter, BotApiError, Keyboard, TelegramAdapter
from ganjeh_bot.ingest import MESSAGE_JOB, ingest
from ganjeh_bot.models import FileRef, IncomingMessage
from ganjeh_core import access
from ganjeh_core.config import Settings
from ganjeh_core.crypto import MasterKey, encode_key, generate_key
from ganjeh_core.db.session import transaction
from ganjeh_core.processing import links
from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.queue import JobQueue
from ganjeh_core.ratelimit import RateLimiter
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.runner import consume, deliver_due_reminders, run_job
from tests.unit.test_processing import SAMAN, _tiny_pdf


class Recorder:
    """Mixin capturing everything the bot would send."""

    sent: list[tuple[int, str]]
    documents: list[tuple[int, str, bytes]]
    files: dict[str, bytes]

    keyboards: list[Keyboard]

    def _init_recorder(self) -> None:
        self.keyboards = []
        self.sent, self.documents, self.files = [], [], {}

    async def answer_callback(self, callback_id: str) -> None:
        assert callback_id

    async def send_text(
        self,
        chat_id: int,
        text: str,
        reply_to: int | None = None,
        *,
        keyboard: Keyboard | None = None,
    ) -> None:
        self.sent.append((chat_id, text))
        if keyboard:
            self.keyboards.append(keyboard)

    async def send_document(
        self, chat_id: int, filename: str, data: bytes, caption: str | None = None
    ) -> None:
        self.documents.append((chat_id, filename, data))

    async def download(self, file: FileRef, max_bytes: int) -> bytes:
        return self.files[file.file_id]


class FakeTelegram(Recorder, TelegramAdapter):
    def __init__(self) -> None:
        super().__init__("1:fake")
        self._init_recorder()


class FakeBale(Recorder, BaleAdapter):
    def __init__(self) -> None:
        super().__init__("1:fake")
        self._init_recorder()


class FakeSTT:
    async def transcribe(self, audio: bytes, filename: str, mime: str) -> str:
        return "یادم باشه برای تولد مامان کیک شکلاتی سفارش بدم"


class FakeLLM:
    name = "fake"

    async def complete(self, system: str, user: str, *, max_tokens: int = 600) -> str:
        if "پرسش:" in user:
            return "رمز وای‌فای کافه ۸۸۷۷۶۶۵۵ است [1] [9]."
        return "خلاصه"


@pytest.fixture
async def worker(
    sessions: async_sessionmaker[AsyncSession], redis_url: str
) -> AsyncIterator[WorkerContext]:
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    key = generate_key()
    settings = Settings(master_key=encode_key(key), embedding_provider="hash")  # type: ignore[arg-type]
    w = WorkerContext(
        settings=settings,
        engine=None,  # type: ignore[arg-type]
        sessions=sessions,
        redis=redis,
        queue=JobQueue(redis, key),
        store=Store(MasterKey(key)),
        search=PgSearch(HashEmbedding(64)),
        limiter=RateLimiter(redis),
        adapters={"telegram": FakeTelegram(), "bale": FakeBale()},
    )
    await w.queue.ensure_group()
    yield w
    await redis.aclose()


_update_ids = iter(range(1, 10_000))


def msg(
    text: str = "", platform: str = "telegram", user: int = 100, **extra: Any
) -> IncomingMessage:
    command, args = None, ""
    if text.startswith("/"):
        head, _, args = text.partition(" ")
        command = head[1:]
    return IncomingMessage(
        platform=platform,
        update_id=next(_update_ids),
        message_id=1,
        chat_id=user,
        user_id=user,
        date=datetime.now(UTC),
        text=text,
        command=command,
        args=args.strip(),
        **extra,
    )


async def say(w: WorkerContext, message: IncomingMessage) -> str:
    from ganjeh_worker.handlers import handle_message

    adapter = w.adapters[message.platform]
    before = len(adapter.sent)  # type: ignore[attr-defined]
    await handle_message(w, message)
    new = adapter.sent[before:]  # type: ignore[attr-defined]
    return "\n".join(text for _, text in new)


async def test_save_and_search_text(worker: WorkerContext) -> None:
    reply = await say(worker, msg("رمز وای‌فای کافه: ۸۸۷۷۶۶۵۵"))
    assert reply.startswith("یادداشت ذخیره شد #۱")
    found = await say(worker, msg("/search رمز وای فای"))
    assert "#۱" in found
    assert "۸۸۷۷۶۶۵۵" in found
    also = await say(worker, msg("؟ وایفای"))
    assert "#۱" in also


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_lookup_shows_the_code_not_just_the_start_of_the_chunk(
    worker: WorkerContext, platform: str
) -> None:
    body = "جزئیات بسته‌بندی سفارش کتاب " * 10 + "شناسهٔ مرسوله: XY-۰۰۴۲"
    await say(worker, msg(body, platform=platform))
    await say(worker, msg("چاپ برچسب XY 0042", platform=platform))
    found = await say(worker, msg("؟xy-٠٠٤٢", platform=platform))
    assert "XY-۰۰۴۲" in found and "چاپ برچسب" not in found
    missing = await say(worker, msg("/search XY-42", platform=platform))
    assert "صفرهای اول" in missing and "/recent" in missing


async def test_users_and_platforms_are_isolated(worker: WorkerContext) -> None:
    await say(worker, msg("راز من فقط برای من", user=1))
    assert "پیدا نکردم" in await say(worker, msg("/search راز", user=2))
    assert "پیدا نکردم" in await say(worker, msg("/search راز", platform="bale", user=1))


@respx.mock
async def test_link_is_fetched_summarized_and_tagged(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(links, "_resolve", resolve)
    paragraph = "داکر ابزاری برای ساخت و اجرای کانتینرهاست و استقرار نرم‌افزار را ساده می‌کند. " * 6
    respx.get("https://blog.example.ir/docker").respond(
        200,
        html=f"<html><head><title>آموزش داکر</title></head><body><article><p>{paragraph}</p></article></body></html>",
    )
    reply = await say(worker, msg("اینو بعدا بخونم https://blog.example.ir/docker"))
    assert "لینک ذخیره شد" in reply
    assert "آموزش داکر" in reply
    assert "#لینک" in reply
    assert "#برنامه_نویسی" in reply
    assert "#۱" in await say(worker, msg("/search کانتینر"))


async def test_private_link_is_saved_but_not_fetched(worker: WorkerContext) -> None:
    reply = await say(worker, msg("http://127.0.0.1:8080/admin"))
    assert "صفحه خوانده نشد" in reply


async def test_voice_with_and_without_stt(worker: WorkerContext) -> None:
    adapter = worker.adapters["telegram"]
    adapter.files["V1"] = b"OggS..."  # type: ignore[attr-defined]
    no_stt = await say(worker, msg(voice=FileRef("V1")))
    assert "فعال نیست" in no_stt
    worker.stt = FakeSTT()
    reply = await say(worker, msg(voice=FileRef("V1", "a.ogg", "audio/ogg")))
    assert "ویس ذخیره شد" in reply
    assert "#ویس" in reply
    assert "#۲" in await say(worker, msg("/search کیک تولد"))


async def test_pdf_document(worker: WorkerContext) -> None:
    worker.adapters["bale"].files["D1"] = _tiny_pdf("Quarterly report Ganjeh")  # type: ignore[attr-defined]
    reply = await say(
        worker, msg(platform="bale", document=FileRef("D1", "report.pdf", "application/pdf", 900))
    )
    assert "PDF ذخیره شد" in reply
    assert "#۱" in await say(worker, msg("/search quarterly report", platform="bale"))
    worker.adapters["bale"].files["D2"] = b"broken"  # type: ignore[attr-defined]
    bad = await say(
        worker, msg(platform="bale", document=FileRef("D2", "x.pdf", "application/pdf"))
    )
    assert "خوانده نشد" in bad


async def test_bank_sms_and_monthly_spending(worker: WorkerContext) -> None:
    reply = await say(worker, msg(SAMAN, forwarded=True))
    assert "برداشت ۱۲۵٬۰۰۰ تومان" in reply
    assert "#تراکنش" in reply
    spent = await say(worker, msg("/spent 1405/9"))
    assert "خرج: ۱۲۵٬۰۰۰ تومان" in spent
    assert "(۱ تراکنش)" in spent
    assert "تراکنشی ثبت نشده" in await say(worker, msg("/spent 1405/8"))
    assert "نشناختم" in await say(worker, msg("/spent فلان"))


async def test_index_failure_rolls_back_sms_and_amount(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        index = AsyncMock(side_effect=RuntimeError("index unavailable"))
        patch.setattr(worker.search, "index_item", index)
        assert "دوباره" in await say(worker, msg(SAMAN, forwarded=True))
        index.assert_awaited_once()
    assert "تراکنشی ثبت نشده" in await say(worker, msg("/spent 1405/9"))
    assert "هنوز چیزی" in await say(worker, msg("/recent"))

    llm = FakeLLM()
    complete = AsyncMock(return_value="مالی")
    monkeypatch.setattr(llm, "complete", complete)
    worker.llm = llm
    await say(worker, msg(SAMAN, forwarded=True))
    assert "خرج: ۱۲۵٬۰۰۰ تومان (۱ تراکنش)" in await say(worker, msg("/spent 1405/9"))
    complete.assert_not_awaited()


async def test_reminder_is_scheduled_and_delivered(worker: WorkerContext) -> None:
    reply = await say(worker, msg("۲ ساعت دیگه یادم بنداز به بانک زنگ بزنم"))
    assert reply.startswith("⏰ یادآور ۱ تنظیم شد")
    assert "به بانک زنگ بزنم" in await say(worker, msg("/reminders"))
    assert await deliver_due_reminders(worker, datetime.now(UTC)) == 0
    assert await deliver_due_reminders(worker, datetime.now(UTC) + timedelta(hours=3)) == 1
    assert worker.adapters["telegram"].sent[-1][1].startswith("یادآوری:")  # type: ignore[attr-defined]
    assert "یادآور فعالی نداری" in await say(worker, msg("/reminders"))
    assert "متوجه نشدم" in await say(worker, msg("یادم بنداز یه کاری"))


async def test_recurring_reminder_is_delivered_once_and_can_be_cancelled(
    worker: WorkerContext,
) -> None:
    message = msg("هر شنبه ساعت ۹ صبح یادم بنداز مرور برنامه")
    reply = await say(worker, message)
    assert reply.startswith("⏰ یادآور ۱ تنظیم شد")
    assert "تکرار: هر شنبه" in reply
    assert "(تکرار: هر شنبه) — مرور برنامه" in await say(worker, msg("/reminders"))
    async with transaction(worker.sessions) as session:
        user = await worker.store.get_or_create_user(
            session, message.platform, message.user_id, message.chat_id
        )
        [(reminder_id, first, _, rule)] = await worker.store.pending_reminders(session, user)
        assert rule == "weekly:5"
        exported = await worker.store.export(session, user)
        assert exported["reminders"][0]["recurrence"] == "weekly:5"
    assert await deliver_due_reminders(worker, first) == 1
    assert await deliver_due_reminders(worker, first) == 0
    async with transaction(worker.sessions) as session:
        [(same_id, second, text, _)] = await worker.store.pending_reminders(session, user)
        assert same_id == reminder_id
        assert second == first + timedelta(weeks=1)
        assert text == "مرور برنامه"
        assert await worker.store.cancel_reminder(session, user, same_id)
    assert await deliver_due_reminders(worker, second) == 0


@pytest.mark.parametrize("rule", [None, "daily:1"])
async def test_failed_reminder_keeps_its_due_time_until_delivery(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch, rule: str | None
) -> None:
    due = datetime(2026, 12, 18, 8, tzinfo=UTC)
    async with transaction(worker.sessions) as session:
        user = await worker.store.get_or_create_user(session, "telegram", 100, 100)
        reminder_id = await worker.store.add_reminder(session, user, due, "سفارش کتاب", rule)
    with monkeypatch.context() as patch:
        failed = AsyncMock(side_effect=BotApiError("sendMessage", 503, "unavailable"))
        patch.setattr(worker.adapters["telegram"], "send_text", failed)
        assert await deliver_due_reminders(worker, due) == 0
        assert await deliver_due_reminders(worker, due + timedelta(minutes=1)) == 0
        failed.assert_awaited_once()
    async with worker.sessions() as session:
        (pending,) = await worker.store.pending_reminders(session, user)
        assert pending.id == reminder_id
        assert pending.due_at == due
    retry = due + timedelta(minutes=2)
    delivered = await asyncio.gather(
        deliver_due_reminders(worker, retry), deliver_due_reminders(worker, retry)
    )
    assert sum(delivered) == 1
    async with worker.sessions() as session:
        remaining = await worker.store.pending_reminders(session, user)
        assert [r.due_at for r in remaining] == ([due + timedelta(days=1)] if rule else [])


async def test_ask_with_and_without_llm(worker: WorkerContext) -> None:
    await say(worker, msg("رمز وای‌فای کافه: ۸۸۷۷۶۶۵۵"))
    await say(worker, msg("لیست خرید: نان و شیر"))
    plain = await say(worker, msg("/ask رمز وای فای کافه چیه؟"))
    assert "[۱]" in plain
    assert "مدل زبانی روی این سرور فعال نیست" in plain
    worker.llm = FakeLLM()
    answered = await say(worker, msg("/ask رمز وای فای کافه چیه؟"))
    assert answered.startswith("رمز وای‌فای کافه ۸۸۷۷۶۶۵۵ است [1].")  # invalid [9] removed
    assert "منابع:" in answered
    assert "[۱]" in answered
    assert "#۱" in answered


async def test_tags(worker: WorkerContext) -> None:
    await say(worker, msg("هتل شیراز برای عید"))
    assert "#شیراز" in await say(worker, msg("/tag 1 شیراز نوروز"))
    listing = await say(worker, msg("/tag #نوروز"))
    assert "هتل شیراز" in listing
    assert "پیدا نشد" in await say(worker, msg("/tag 99 x"))


async def test_list_tag_counts_is_limited_to_the_current_archive(worker: WorkerContext) -> None:
    assert "هنوز هیچ برچسبی نداری" in await say(worker, msg("/tags"))
    # Stored tags are folded (normalize_tag), so pick one that folding leaves as typed.
    await say(worker, msg("مسیر پارک #دوچرخه #تعطیلات"))
    await say(worker, msg("زنگ یدکی #دوچرخه"))
    await say(worker, msg("قفل آبی #دوچرخه #امانت", user=101))

    listing = await say(worker, msg("/tags"))
    assert "#دوچرخه — ۲ مورد" in listing
    assert "#تعطیلات — ۱ مورد" in listing
    assert "#امانت" not in listing
    other = await say(worker, msg("/tags", user=101))
    assert "#امانت — ۱ مورد" in other
    assert "#دوچرخه — ۱ مورد" in other


async def test_import_telegram_export_and_enrichment(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = {
        "messages": [
            {
                "id": 1,
                "type": "message",
                "date": "2024-03-01T10:00:00",
                "date_unixtime": "1709287200",
                "text": "ایده‌ی استارتاپ: اپ نوبت‌دهی آرایشگاه",
            },
            {
                "id": 2,
                "type": "message",
                "date": "2024-03-02T10:00:00",
                "date_unixtime": "1709373600",
                "text": ["مقاله ", {"type": "link", "text": "http://10.0.0.1/x"}],
            },
            {
                "id": 3,
                "type": "message",
                "date": "2024-03-03T10:00:00",
                "date_unixtime": "1709460000",
                "text": SAMAN,
            },
        ]
    }
    adapter = worker.adapters["telegram"]
    adapter.files["J1"] = json.dumps(export, ensure_ascii=False).encode()  # type: ignore[attr-defined]
    reply = await say(worker, msg(document=FileRef("J1", "result.json", "application/json")))
    assert "۳ مورد از آرشیو تلگرام وارد شد" in reply
    assert "۱ لینک در صف بررسی" in reply
    assert "۱ پیامک بانکی" in reply
    assert "#۱" in await say(worker, msg("/search آرایشگاه"))
    jobs = await worker.queue.receive("t", block_ms=100)
    assert [j.type for j in jobs] == ["enrich_link"]
    await run_job(worker, jobs[0])  # private address: stays as imported, job acked
    assert await worker.queue.receive("t", block_ms=100) == []
    bad = await say(worker, msg(document=FileRef("J2", "x.json", "application/json")))
    assert "خطایی" in bad  # missing file -> handled error reply


async def test_export_archive(worker: WorkerContext) -> None:
    await say(worker, msg("یادداشت مهم"))
    await say(worker, msg("/export"))
    _chat_id, name, data = worker.adapters["telegram"].documents[-1]  # type: ignore[attr-defined]
    dump = json.loads(data)
    assert name == "ganjeh-export.json"
    assert dump["items"][0]["body"] == "یادداشت مهم"


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_delete_confirmation_is_private_and_single_use(
    worker: WorkerContext, platform: str
) -> None:
    adapter = worker.adapters[platform]
    assert isinstance(adapter, Recorder)
    await say(worker, msg("یادداشت امروز", platform))

    async def click(data: str, user: int = 100) -> str:
        return await say(
            worker, msg(platform=platform, user=user, callback_id="click", callback_data=data)
        )

    assert "۵ دقیقه" in await say(worker, msg("/delete_all", platform))
    cancel, delete = adapter.keyboards[-1][0]
    assert "فعال نیست" in await click(delete[1], user=101)
    assert "لغو شد" in await click(cancel[1])
    assert "فعال نیست" in await click(delete[1])
    assert "یادداشت امروز" in await say(worker, msg("/recent", platform))
    await say(worker, msg("/delete_all", platform))
    expired = adapter.keyboards[-1][0][1][1]
    async with transaction(worker.sessions) as session:
        owner = await worker.store.get_or_create_user(session, platform, 100, 100)
    key = f"ganjeh:delete:{owner.id}"
    assert 0 < await worker.redis.ttl(key) <= 300
    await worker.redis.expire(key, 0)
    assert "فعال نیست" in await click(expired)
    await say(worker, msg("/delete_all", platform))
    stale = adapter.keyboards[-1][0][1][1]
    await say(worker, msg("/delete_all", platform))
    current = adapter.keyboards[-1][0][1][1]
    assert "فعال نیست" in await click(stale)
    grant = await access.issue(worker.redis, owner.id, "web", ttl=60)
    assert "پشتیبان قبلی" in await click(current)
    assert await access.owner(worker.redis, grant, "web") is None
    assert "فعال نیست" in await click(current)
    assert "هنوز چیزی" in await say(worker, msg("/recent", platform))


async def test_snooze_does_not_shift_the_daily_schedule(worker: WorkerContext) -> None:
    due = datetime.now(UTC)
    async with transaction(worker.sessions) as session:
        user = await worker.store.get_or_create_user(session, "telegram", 100, 100)
        await worker.store.add_reminder(session, user, due, "دارو", "daily:1")
    assert await deliver_due_reminders(worker, due) == 1
    adapter = worker.adapters["telegram"]
    assert isinstance(adapter, Recorder)
    data = adapter.keyboards[-1][0][0][1]
    assert "فعال نیست" in await say(worker, msg(user=200, callback_id="other", callback_data=data))
    assert "۱۰ دقیقه" in await say(worker, msg(callback_id="a", callback_data=data))
    assert "فعال نیست" in await say(worker, msg(callback_id="b", callback_data=data))
    async with worker.sessions() as session:
        snoozed, daily = await worker.store.pending_reminders(session, user)
        assert snoozed.text == daily.text == "دارو"
        assert snoozed.recurrence is None
        assert (
            due + timedelta(minutes=10)
            <= snoozed.due_at
            <= datetime.now(UTC) + timedelta(minutes=10)
        )
        assert daily.due_at == due + timedelta(days=1)


async def test_demo_quotas(worker: WorkerContext) -> None:
    worker.settings.daily_quota_items = 1
    worker.settings.daily_quota_asks = 1
    assert "ذخیره شد" in await say(worker, msg("اولی"))
    assert "سهمیه" in await say(worker, msg("دومی"))
    assert "سهمیه" not in await say(worker, msg("/ask اولی"))
    assert "سهمیه" in await say(worker, msg("/ask اولی"))
    assert "نتایج" in await say(worker, msg("/search اولی"))  # search is not metered


async def test_through_the_queue(worker: WorkerContext) -> None:
    update = {
        "update_id": 555,
        "message": {
            "message_id": 9,
            "from": {"id": 7, "is_bot": False},
            "chat": {"id": 7, "type": "private"},
            "date": 1765180800,
            "text": "/start",
        },
    }
    adapter = worker.adapters["telegram"]
    assert await ingest(adapter, worker.queue, update)
    assert not await ingest(adapter, worker.queue, update)  # duplicate delivery
    (job,) = await worker.queue.receive("t", block_ms=100)
    await run_job(worker, job)
    assert "گنجه" in adapter.sent[-1][1]  # type: ignore[attr-defined]


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_consumer_keeps_reading_after_reply_failure(
    worker: WorkerContext,
    platform: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stop = asyncio.Event()
    replies: list[str] = []

    async def send_text(chat_id: int, text: str, reply_to: int | None = None) -> None:
        replies.append(text)
        if len(replies) == 1:
            raise BotApiError("sendMessage", 503, "private response body")
        stop.set()

    monkeypatch.setattr(worker.adapters[platform], "send_text", send_text)
    note = msg("فهرست کتاب‌های پاییز", platform)
    for message in (note, msg("/recent", platform)):
        await worker.queue.enqueue(MESSAGE_JOB, message.to_dict())

    async with asyncio.timeout(5):
        await consume(worker, "test", stop)

    assert len(replies) == 2
    assert replies[1].count(note.text) == 1
    assert await worker.redis.xlen(worker.queue.stream) == 0
    assert "503" in caplog.text
    assert "private response body" not in caplog.text
    assert note.text not in caplog.text


async def test_unknown_command_and_photo_without_caption(worker: WorkerContext) -> None:
    assert "نمی‌شناسم" in await say(worker, msg("/foo"))
    assert "OCR" in await say(worker, msg(photo=FileRef("P")))


async def test_mcp_access_is_optional_and_revocable(worker: WorkerContext) -> None:
    assert "فعال نیست" in await say(worker, msg("/mcp"))
    worker.settings.client_access = True
    worker.settings.public_url = "https://test.invalid"
    response = await say(worker, msg("/mcp"))
    grant = response.splitlines()[-1]
    assert await access.owner(worker.redis, grant, "mcp") is not None
    await say(worker, msg("/disconnect"))
    assert await access.owner(worker.redis, grant, "mcp") is None


async def test_web_link_is_optional_and_expires_on_disconnect(worker: WorkerContext) -> None:
    assert "فعال نیست" in await say(worker, msg("/web"))
    worker.settings.web_access = True
    worker.settings.public_url = "https://test.invalid/"
    response = await say(worker, msg("/web"))
    link = response.splitlines()[-1]
    assert link.startswith("https://test.invalid/app/#")
    grant = link.split("#")[1]
    assert await access.owner(worker.redis, grant, "login") is not None
    await say(worker, msg("/disconnect"))
    assert await access.owner(worker.redis, grant, "login") is None


@respx.mock
async def test_ocr_is_opt_in_and_skips_text_pdfs(worker: WorkerContext) -> None:
    adapter = worker.adapters["telegram"]
    assert isinstance(adapter, FakeTelegram)
    adapter.files.update({"scan": _tiny_pdf(""), "text": _tiny_pdf("Paper"), "photo": b"image"})
    photo = FileRef("photo")
    scan = FileRef("scan", "scan.pdf", "application/pdf")
    assert "فقط توضیح" in await say(worker, msg("کلاس", photo=photo))
    assert "نسخه‌ی متنی" in await say(worker, msg(document=scan))
    assert not respx.calls
    worker.settings.ocr_base_url = "http://ocr:8080"
    endpoint = respx.post("http://ocr:8080/recognize").respond(
        json={"text": "شماره پیگیری فارسی", "truncated": False}
    )
    await say(worker, msg(document=FileRef("text", "report.pdf")))
    assert not endpoint.called
    assert "متن عکس ذخیره شد" in await say(worker, msg("سفارش", photo=photo))
    assert endpoint.calls.last.request.content == b"image"
    assert "پیگیری" in await say(worker, msg("/search پیگیری"))
    endpoint.respond(json={"text": "ساعت پرواز", "truncated": True})
    assert "بخشی از متن" in await say(worker, msg(document=scan))
    assert endpoint.calls.last.request.content == adapter.files["scan"]
    assert "پرواز" in await say(worker, msg("/search پرواز"))


@respx.mock
async def test_ocr_failure_does_not_invent_an_empty_item(worker: WorkerContext) -> None:
    adapter = worker.adapters["bale"]
    assert isinstance(adapter, FakeBale)
    worker.settings.ocr_base_url = "http://ocr:8080/"
    adapter.files["shot"] = b"screenshot"
    document = FileRef("shot", "receipt.png", "image/png")
    route = respx.post("http://ocr:8080/recognize").respond(503)
    reply = await say(worker, msg(platform="bale", document=document))
    assert "دوباره" in reply
    assert "ذخیره شد" not in reply
    route.respond(json={"text": ""})
    reply = await say(worker, msg("رسید", platform="bale", document=document))
    assert "یادداشت ذخیره شد #۱" in reply
    assert "واضح‌تری" in reply


async def test_browser_pairing_is_optional_and_revocable(worker: WorkerContext) -> None:
    assert "فعال نیست" in await say(worker, msg("/browser"))
    worker.settings.browser_access = True
    worker.settings.public_url = "https://test.invalid"
    response = await say(worker, msg("/browser"))
    grant = response.splitlines()[-1]
    assert await access.owner(worker.redis, grant, "browser") is not None
    assert await access.owner(worker.redis, grant, "mcp") is None
    await say(worker, msg("/disconnect"))
    assert await access.owner(worker.redis, grant, "browser") is None


async def test_import_charges_per_item_without_partial_acceptance(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ganjeh_worker import handlers

    adapter = worker.adapters["telegram"]
    assert isinstance(adapter, FakeTelegram)
    rows = [
        {"type": "message", "date": "2026-12-01", "text": word}
        for word in ("دفتر", "کتاب", "پیاده‌روی")
    ]
    document = FileRef("archive", "result.json", "application/json")
    adapter.files["archive"] = json.dumps({"messages": rows}).encode()
    worker.settings.daily_quota_items = 2
    assert "۲ مورد مانده" in await say(worker, msg(document=document))
    assert "هنوز چیزی" in await say(worker, msg("/recent"))
    adapter.files["archive"] = json.dumps({"messages": rows[:2]}).encode()
    assert "۲ مورد از آرشیو" in await say(worker, msg(document=document))
    assert "سهمیه" in await say(worker, msg("یکی دیگر"))
    monkeypatch.setattr(handlers, "MAX_IMPORT_MESSAGES", 1)
    assert "بازه‌ی کوتاه‌تر" in await say(worker, msg(user=123, document=document))
    assert "هنوز چیزی" in await say(worker, msg("/recent", user=123))


async def test_direct_and_imported_links_respect_the_fetch_budget(
    worker: WorkerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ganjeh_worker import pipeline

    adapter = worker.adapters["telegram"]
    assert isinstance(adapter, FakeTelegram)
    extract = AsyncMock(return_value=links.Extracted(title="درس اول", text="کتاب سفر"))
    monkeypatch.setattr(pipeline, "_extract_link", extract)
    worker.settings.daily_quota_links = 1
    await say(worker, msg("https://example.org/first"))
    export = {
        "messages": [{"type": "message", "date": "2026-12-01", "text": "https://example.org/next"}]
    }
    adapter.files["links"] = json.dumps(export).encode()
    await say(worker, msg(document=FileRef("links", "result.json")))
    (job,) = await worker.queue.receive("t", block_ms=100)
    await run_job(worker, job)
    assert "سهمیه‌ی خواندن لینک" in await say(worker, msg("https://example.org/third"))
    assert "https://example.org/next" in await say(worker, msg("/recent"))
    extract.assert_awaited_once()


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_help_shortcuts_only_read_the_current_archive(
    worker: WorkerContext, platform: str
) -> None:
    adapter = worker.adapters[platform]
    assert isinstance(adapter, Recorder)
    await say(worker, msg("داروی امروز #دارو", platform))
    reply = await say(worker, msg("/help", platform))
    assert "بدون فایل‌های اصلی" in reply
    actions = [code for row in adapter.keyboards[-1] for _, code in row]
    assert actions == ["show:recent", "show:tags", "show:reminders", "show:spent"]

    async def click(data: str, user: int = 100) -> str:
        return await say(
            worker, msg(platform=platform, callback_id="nav", callback_data=data, user=user)
        )

    assert "داروی امروز" in await click(actions[0])
    assert "هنوز چیزی" in await click(actions[0], user=101)
    assert "#دارو" in await click(actions[1])
    assert "یادآور فعالی نداری" in await click(actions[2])
    assert "تراکنشی ثبت نشده" in await click(actions[3])
    assert "معتبر نیست" in await click("show:delete_all")
    assert "داروی امروز" in await click(actions[0])
