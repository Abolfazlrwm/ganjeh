"""Run a bounded slice of the private pilot's inbox, not a resident worker."""

from __future__ import annotations

import asyncio
import hmac
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from ganjeh_bot.adapters import BotApiError, MessengerAdapter
from ganjeh_bot.ingest import MESSAGE_JOB
from ganjeh_bot.models import IncomingMessage
from ganjeh_core.db.models import Reminder, ReminderStatus, User
from ganjeh_core.db.session import transaction
from ganjeh_core.queue import Job
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.runner import deliver_due_reminders, run_job

MAX_ACCOUNTS = 10
ENROLLMENT_LOCK = 79734206
IDLE = "ganjeh:pilot:idle"
PILOT_JOB = "pilot_message"
BALE_OFFSET = "ganjeh:pilot:bale:offset"
INVITE_HINT = "این نسخه خصوصی است. دستور شروع را از دعوت‌نامه‌ات کپی کن و بفرست."
FULL = "ظرفیت آزمایش تکمیل شده است. برای دعوت بعدی به گردانندهٔ ربات پیام بده."


async def admit(w: WorkerContext, msg: IncomingMessage, invite: str) -> int | str:
    joining = (
        msg.command == "start"
        and not msg.forwarded
        and bool(invite)
        and hmac.compare_digest(msg.args.encode(), invite.encode())
    )
    async with transaction(w.sessions) as session:
        if joining:
            # Serialize the last free slot across both platforms and all function instances.
            await session.execute(select(func.pg_advisory_xact_lock(ENROLLMENT_LOCK)))
        owner = await session.scalar(
            select(User.id).where(
                User.platform == msg.platform,
                User.platform_user_id == msg.user_id,
                User.chat_id == msg.chat_id,
            )
        )
        if owner is not None:
            return owner
        if not joining:
            return INVITE_HINT
        if (await session.scalar(select(func.count()).select_from(User)) or 0) >= MAX_ACCOUNTS:
            return FULL
        user = await w.store.get_or_create_user(session, msg.platform, msg.user_id, msg.chat_id)
        return user.id


async def accept(
    w: WorkerContext, adapter: MessengerAdapter, update: dict[str, Any], invite: str
) -> bool:
    msg = adapter.parse_update(update)
    if msg is None or msg.user_id != msg.chat_id or msg.user_id <= 0:
        return False
    dedup_key = f"{msg.platform}:{msg.update_id}"
    # A replayed invitation must not reopen a deleted account before XADD deduplicates it.
    if msg.command == "start" and await w.queue.was_queued(dedup_key):
        return False
    owner = await admit(w, msg, invite)
    if isinstance(owner, str):
        key = f"ganjeh:pilot:hint:{msg.platform}:{msg.user_id}"
        if await w.redis.set(key, 1, nx=True, ex=60):
            with suppress(BotApiError):
                await adapter.send_text(msg.chat_id, owner)
        return False
    if msg.command == "start":
        msg = replace(msg, text="/start", args="")
    entry = await w.queue.enqueue(
        PILOT_JOB,
        {"owner": owner, "message": msg.to_dict()},
        dedup_key=dedup_key,
    )
    return entry is not None


async def process(w: WorkerContext, job: Job) -> None:
    if job.type == PILOT_JOB:
        # A delete followed by a new invitation creates a different archive for this chat.
        data = job.payload["message"]
        async with transaction(w.sessions) as session:
            owner = await session.scalar(
                select(User.id).where(
                    User.id == job.payload["owner"],
                    User.platform == data["platform"],
                    User.platform_user_id == data["user_id"],
                    User.chat_id == data["chat_id"],
                )
            )
        if owner is None:
            await w.queue.ack(job)
            return
        # A crash after a reminder is committed must invalidate the previous idle window.
        await w.redis.delete(IDLE)
        job = replace(job, type=MESSAGE_JOB, payload=data)
    await run_job(w, job)


async def collect_bale(w: WorkerContext, adapter: MessengerAdapter, invite: str) -> None:
    previous = await w.redis.get(BALE_OFFSET)
    offset = int(previous) if previous else None
    updates = await adapter.get_updates(offset, timeout_s=0)
    for update in updates:
        await accept(w, adapter, update, invite)
        # A crash here can replay an update, but never confirm one we haven't queued.
        await w.redis.set(BALE_OFFSET, int(update["update_id"]) + 1, ex=6 * 86400)


async def run_pending(w: WorkerContext) -> None:
    jobs = await w.queue.reclaim("pilot", count=3)
    changed = bool(jobs)
    for job in jobs:
        await process(w, job)
    for _ in range(20):
        jobs = await w.queue.receive("pilot", block_ms=None)
        if not jobs:
            break
        changed = True
        await process(w, jobs[0])
    if not changed and await w.redis.exists(IDLE):
        return
    await deliver_due_reminders(w)
    async with w.sessions() as session:
        due = await session.scalar(
            select(func.min(Reminder.due_at)).where(Reminder.status == ReminderStatus.PENDING)
        )
    # A two-minute poll must not keep a scale-to-zero database awake all month.
    idle = 3600
    if due is not None:
        idle = min(idle, int((due - datetime.now(UTC)).total_seconds()))
    await w.redis.set(IDLE, 1, ex=max(1, idle))


async def drain(w: WorkerContext, invite: str, *, scheduled: bool = False) -> bool:
    lock = w.redis.lock("ganjeh:pilot:drain", timeout=260, blocking_timeout=3)
    if not await lock.acquire():
        return False
    try:
        async with asyncio.timeout(225):
            failure = None
            bale = w.adapters.get("bale")
            if scheduled and bale is not None:
                try:
                    await collect_bale(w, bale, invite)
                except BotApiError as exc:
                    failure = exc
            await run_pending(w)
            if failure is not None:
                raise failure
            return True
    finally:
        await lock.release()
