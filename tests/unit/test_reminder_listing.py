from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

from ganjeh_bot.models import IncomingMessage
from ganjeh_core.crypto import UserCipher
from ganjeh_core.jalali import TEHRAN
from ganjeh_core.store import PendingReminder, UserContext
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.handlers import dispatch


async def test_reminders_listing_marks_recurring_rules() -> None:
    user = UserContext(17, "telegram", 100, UserCipher(bytes(range(32)), 17))
    pending = [
        PendingReminder(3, datetime(2026, 12, 12, 9, tzinfo=TEHRAN), "مرور برنامه", "weekly:5"),
        PendingReminder(4, datetime(2026, 12, 13, 8, tzinfo=TEHRAN), "قسط وام", None),
    ]
    worker = cast(
        WorkerContext,
        SimpleNamespace(
            sessions=nullcontext,
            store=SimpleNamespace(pending_reminders=AsyncMock(return_value=pending)),
        ),
    )
    message = IncomingMessage(
        platform="telegram",
        update_id=1,
        message_id=1,
        chat_id=100,
        user_id=100,
        date=datetime(2026, 12, 8, tzinfo=UTC),
        text="/reminders",
        command="reminders",
    )
    reply = await dispatch(worker, user, message)
    assert reply is not None
    lines = reply.splitlines()
    assert lines[1].startswith("۳. ") and lines[1].endswith("(تکرار: هر شنبه) — مرور برنامه")
    assert lines[2].startswith("۴. ") and "تکرار:" not in lines[2]
