"""Worker loops: job consumers, crashed-job recovery and the reminder clock."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import socket
from datetime import UTC, datetime

from redis.exceptions import RedisError

from ganjeh_bot.adapters import BotApiError, Keyboard
from ganjeh_bot.ingest import MESSAGE_JOB
from ganjeh_bot.models import IncomingMessage
from ganjeh_core.db.session import transaction
from ganjeh_core.queue import Job
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.handlers import handle_message
from ganjeh_worker.pipeline import ENRICH_LINK_JOB, enrich_link
from ganjeh_worker.replies import snippet_reminder

logger = logging.getLogger(__name__)


async def run_job(w: WorkerContext, job: Job) -> None:
    if job.type == MESSAGE_JOB:
        try:
            await handle_message(w, IncomingMessage.from_dict(job.payload))
        except BotApiError as exc:
            # A failed reply doesn't undo the save. Replaying the message could duplicate it.
            logger.warning("reply for job %s failed (code %s)", job.id, exc.code)
        finally:
            await w.queue.ack(job)
        return
    if job.type == ENRICH_LINK_JOB:
        try:
            await enrich_link(w, int(job.payload["user_id"]), int(job.payload["item_id"]))
        except Exception:
            logger.exception("job %s (%s) failed on attempt %s", job.id, job.type, job.attempt)
            if not await w.queue.retry_or_drop(job):
                logger.error("job %s dropped after retries", job.id)
            return
        await w.queue.ack(job)
        return
    logger.error("unknown job type %s (%s)", job.type, job.id)
    await w.queue.ack(job)


async def consume(w: WorkerContext, consumer: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            for job in await w.queue.receive(consumer, count=1, block_ms=2000):
                await run_job(w, job)
        except Exception as exc:
            logger.error("consumer %s failed (%s)", consumer, type(exc).__name__)
            await _sleep(stop, 2)


async def reclaim_loop(w: WorkerContext, consumer: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            for job in await w.queue.reclaim(consumer):
                logger.warning("reclaimed job %s (%s)", job.id, job.type)
                await run_job(w, job)
        except Exception:
            logger.exception("reclaim failed")
        await _sleep(stop, 60)


async def deliver_due_reminders(w: WorkerContext, now: datetime | None = None) -> int:
    sent = 0
    for _ in range(50):
        async with transaction(w.sessions) as session:
            delivery = await w.store.reserve_reminder(
                session, now or datetime.now(UTC), list(w.adapters)
            )
            if delivery is None:
                break
            user = await w.store.user_by_id(session, delivery.user_id)
            if user is None:
                continue
        text = user.cipher.decrypt(delivery.text_ct, "reminder.text")
        nonce = secrets.token_urlsafe(16)
        keyboard: Keyboard | None = None
        try:
            await w.redis.set(f"ganjeh:snooze:{user.id}:{nonce}", delivery.id, ex=86400)
        except RedisError:
            logger.warning("snooze unavailable for reminder %s", delivery.id)
        else:
            keyboard = [[("۱۰ دقیقه بعد", f"snooze:{nonce}")]]
        try:
            async with asyncio.timeout(90):
                await w.adapters[user.platform].send_text(
                    user.chat_id, snippet_reminder(text), keyboard=keyboard
                )
        except (BotApiError, TimeoutError) as exc:
            code = exc.code if isinstance(exc, BotApiError) else "timeout"
            logger.warning("reminder %s not delivered (%s)", delivery.id, code)
            continue
        async with transaction(w.sessions) as session:
            await w.store.claim_due_reminders(session, now or datetime.now(UTC), delivery=delivery)
        sent += 1
    return sent


async def reminder_loop(w: WorkerContext, stop: asyncio.Event, every_s: float = 15.0) -> None:
    while not stop.is_set():
        try:
            await deliver_due_reminders(w)
        except Exception:
            logger.exception("reminder delivery failed")
        await _sleep(stop, every_s)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def run(w: WorkerContext, stop: asyncio.Event, concurrency: int = 4) -> None:
    await w.queue.ensure_group()
    base = f"{socket.gethostname()}-{os.getpid()}"
    tasks = [asyncio.create_task(consume(w, f"{base}-{i}", stop)) for i in range(concurrency)]
    tasks.append(asyncio.create_task(reclaim_loop(w, f"{base}-reclaim", stop)))
    tasks.append(asyncio.create_task(reminder_loop(w, stop)))
    logger.info("worker started with %s consumers", concurrency)
    await stop.wait()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
