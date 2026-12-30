"""Long polling: for local development or hosts without public HTTPS."""

from __future__ import annotations

import asyncio
import logging

from ganjeh_bot.adapters import BotApiError, MessengerAdapter
from ganjeh_bot.ingest import ingest
from ganjeh_core.queue import JobQueue

logger = logging.getLogger(__name__)


async def poll_forever(adapter: MessengerAdapter, queue: JobQueue, stop: asyncio.Event) -> None:
    await adapter.delete_webhook()
    offset: int | None = None
    backoff = 1.0
    logger.info("polling %s for updates", adapter.platform)
    while not stop.is_set():
        try:
            updates = await adapter.get_updates(offset)
            backoff = 1.0
        except BotApiError as exc:
            logger.warning("getUpdates failed on %s (code %s)", adapter.platform, exc.code)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
            continue
        for update in updates:
            offset = int(update["update_id"]) + 1
            await ingest(adapter, queue, update)
