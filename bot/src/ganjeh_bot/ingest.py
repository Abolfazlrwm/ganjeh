"""Updates in, jobs out. The bot does no processing of its own."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ganjeh_bot.adapters import ADAPTERS, MessengerAdapter
from ganjeh_core.config import Settings
from ganjeh_core.queue import JobQueue

logger = logging.getLogger(__name__)

MESSAGE_JOB = "message"


async def ingest(adapter: MessengerAdapter, queue: JobQueue, update: Mapping[str, Any]) -> bool:
    """Parse, de-duplicate and enqueue one update. Returns True when a job was created."""
    message = adapter.parse_update(update)
    if message is None:
        return False
    key = f"{message.platform}:{message.update_id}"
    job_id = await queue.enqueue(MESSAGE_JOB, message.to_dict(), dedup_key=key)
    if job_id is None:
        logger.info("duplicate update %s ignored", key)
        return False
    return True


def build_adapters(settings: Settings) -> dict[str, MessengerAdapter]:
    adapters: dict[str, MessengerAdapter] = {}
    configured = {
        "telegram": (
            settings.telegram_token,
            settings.telegram_webhook_secret,
            settings.telegram_api_base,
        ),
        "bale": (settings.bale_token, settings.bale_webhook_secret, settings.bale_api_base),
    }
    for platform, (token, secret, base) in configured.items():
        if token is None:
            continue
        adapters[platform] = ADAPTERS[platform](
            token.get_secret_value(),
            webhook_secret=secret.get_secret_value() if secret else None,
            base_url=base,
        )
    return adapters
