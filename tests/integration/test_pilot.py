from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from ganjeh_bot.adapters import BotApiError
from ganjeh_core.config import Settings
from ganjeh_core.crypto import encode_key, generate_key
from ganjeh_core.db.models import Item, User
from ganjeh_core.db.session import transaction
from ganjeh_worker import pilot
from ganjeh_worker.context import WorkerContext
from tests.integration.test_worker_flows import FakeBale, FakeTelegram

INVITE = "synthetic-invitation"
START = f"/start {INVITE}"


@pytest.fixture
async def w(sessions, redis_url: str) -> AsyncIterator[WorkerContext]:
    settings = Settings(
        redis_url=redis_url,
        master_key=encode_key(generate_key()),
        embedding_provider="none",
        telegram_token=None,
        bale_token=None,
    )
    ctx = WorkerContext.from_settings(settings)
    ctx.sessions = sessions
    ctx.adapters = {"telegram": FakeTelegram(), "bale": FakeBale()}
    await ctx.redis.flushdb()
    await ctx.queue.ensure_group()
    try:
        yield ctx
    finally:
        await ctx.aclose()


def update(seq: int, text: str, user: int = 10) -> dict:
    return {
        "update_id": seq,
        "message": {
            "message_id": seq,
            "from": {"id": user},
            "chat": {"type": "private", "id": user},
            "date": 1765180800,
            "text": text,
        },
    }


async def test_uninvited_messages_never_reach_storage(w: WorkerContext) -> None:
    bot = w.adapters["telegram"]
    group = update(1, START)
    group["message"]["chat"]["type"] = "group"
    mismatch = update(2, START)
    mismatch["message"]["from"]["id"] = 300
    forwarded = update(3, START)
    forwarded["message"]["forward_origin"] = {"date": 1765180800}
    for payload in (group, mismatch, forwarded, update(4, "/start wrong"), update(5, "متن")):
        assert not await pilot.accept(w, bot, payload, INVITE)
    assert bot.sent == [(10, pilot.INVITE_HINT)]
    async with w.sessions() as db:
        assert await db.scalar(select(User.id)) is None
    assert await w.redis.xlen(w.queue.stream) == 0


async def test_invite_is_scrubbed_and_retries_cannot_duplicate_notes(w: WorkerContext) -> None:
    tg = w.adapters["telegram"]
    bale = w.adapters["bale"]
    assert await pilot.accept(w, tg, update(1, START), INVITE)
    (job,) = await w.queue.receive("pilot", block_ms=None)
    assert INVITE not in str(job.payload)
    await pilot.process(w, job)
    note = update(2, "شناسهٔ آزمایشی گلخانه ۶۷۵۳ در زمین")
    assert await pilot.accept(w, tg, note, INVITE)
    assert not await pilot.accept(w, tg, note, INVITE)
    assert await pilot.accept(w, bale, update(1, START), INVITE)
    await pilot.drain(w, INVITE)
    async with w.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Item)) == 1
    for bot in (tg, bale):
        assert await pilot.accept(w, bot, update(3, "؟6753"), INVITE)
    await pilot.drain(w, INVITE)
    assert "گلخانه" in tg.sent[-1][1]
    assert "چیزی پیدا نکردم" in bale.sent[-1][1]


async def test_last_slot_is_shared_by_both_platforms(w: WorkerContext, monkeypatch) -> None:
    monkeypatch.setattr(pilot, "MAX_ACCOUNTS", 1)
    accepted = await asyncio.gather(
        *(pilot.accept(w, bot, update(1, START), INVITE) for bot in w.adapters.values())
    )
    assert sorted(accepted) == [False, True]
    async with w.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 1


async def test_old_jobs_cannot_repopulate_a_rejoined_chat(w: WorkerContext) -> None:
    bot = w.adapters["telegram"]
    await pilot.accept(w, bot, update(1, START), INVITE)
    await pilot.accept(w, bot, update(2, "باید کنار گذاشته شود"), INVITE)
    async with transaction(w.sessions) as db:
        previous = await w.store.user_by_id(db, await db.scalar(select(User.id)))
        await w.store.delete_all(db, previous)
    assert not await pilot.accept(w, bot, update(1, START), INVITE)
    async with w.sessions() as db:
        assert await db.scalar(select(User.id)) is None
    assert await pilot.accept(w, bot, update(3, START), INVITE)
    await pilot.drain(w, INVITE)
    async with w.sessions() as db:
        assert await db.scalar(select(Item.id)) is None
    assert await w.redis.xlen(w.queue.stream) == 0
    assert len(bot.sent) == 1


async def test_bale_offset_advances_only_after_success(w: WorkerContext, monkeypatch) -> None:
    bot = w.adapters["bale"]
    collect = AsyncMock(return_value=[update(7, START), update(8, "یادداشت")])
    monkeypatch.setattr(bot, "get_updates", collect)
    with monkeypatch.context() as patch:
        patch.setattr(w.queue, "enqueue", AsyncMock(side_effect=TimeoutError))
        with pytest.raises(TimeoutError):
            await pilot.drain(w, INVITE, scheduled=True)
    assert await w.redis.get(pilot.BALE_OFFSET) is None
    await pilot.drain(w, INVITE, scheduled=True)
    collect.assert_awaited_with(None, timeout_s=0)
    assert await w.redis.get(pilot.BALE_OFFSET) == b"9"
    collect.side_effect = BotApiError("getUpdates", 503, "offline")
    await pilot.accept(w, bot, update(9, "؟یادداشت"), INVITE)
    with pytest.raises(BotApiError):
        await pilot.drain(w, INVITE, scheduled=True)
    collect.assert_awaited_with(9, timeout_s=0)
    assert "نتایج" in bot.sent[-1][1]
    assert await w.redis.xlen(w.queue.stream) == 0


async def test_idle_tick_does_not_wake_postgres(w: WorkerContext, monkeypatch) -> None:
    deliver = AsyncMock(return_value=0)
    monkeypatch.setattr(pilot, "deliver_due_reminders", deliver)
    await pilot.drain(w, INVITE)
    await pilot.drain(w, INVITE)
    deliver.assert_awaited_once()
    await pilot.accept(w, w.adapters["telegram"], update(1, START), INVITE)
    await pilot.drain(w, INVITE)
    assert deliver.await_count == 2


async def test_busy_worker_does_not_report_a_completed_poll(w: WorkerContext) -> None:
    async with w.redis.lock("ganjeh:pilot:drain", timeout=15):
        assert not await pilot.drain(w, INVITE, scheduled=True)
    assert await pilot.drain(w, INVITE)
