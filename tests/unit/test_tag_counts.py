import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_bot.models import IncomingMessage
from ganjeh_core.crypto import MasterKey, UserCipher
from ganjeh_core.store import Store, UserContext
from ganjeh_worker.context import WorkerContext
from ganjeh_worker.handlers import dispatch


async def test_count_by_tag_reads_only_encrypted_tags_for_the_current_user() -> None:
    key = bytes(range(32))
    cipher = UserCipher(key, 17)
    user = UserContext(17, "telegram", 100, cipher)
    encrypted = [
        cipher.encrypt(json.dumps(tags), "item.tags")
        for tags in (["سفر", "سفر", "پیاده"], ["سفر"], [])
    ]
    load = AsyncMock(return_value=encrypted)
    session = cast(AsyncSession, SimpleNamespace(scalars=load))

    assert await Store(MasterKey(key)).count_by_tag(session, user) == {"سفر": 2, "پیاده": 1}
    query = load.call_args.args[0]
    assert list(query.selected_columns.keys()) == ["tags_ct"]
    sql = str(query.compile(compile_kwargs={"literal_binds": True}))
    assert "items.user_id = 17" in sql
    assert "items.tags_ct IS NOT NULL" in sql


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ({}, ["هنوز هیچ برچسبی نداری. برای افزودن برچسب از /tag استفاده کن."]),
        ({"کم": 1, "زیاد": 2}, ["🏷️ برچسب‌های گنجه‌ی تو", "#زیاد — ۲ مورد", "#کم — ۱ مورد"]),
    ],
)
async def test_tags_command_displays_counts_or_an_empty_state(
    counts: dict[str, int], expected: list[str]
) -> None:
    user = UserContext(17, "telegram", 100, UserCipher(bytes(range(32)), 17))
    count_by_tag = AsyncMock(return_value=counts)
    worker = cast(
        WorkerContext,
        SimpleNamespace(sessions=nullcontext, store=SimpleNamespace(count_by_tag=count_by_tag)),
    )
    message = IncomingMessage(
        platform="telegram",
        update_id=1,
        message_id=1,
        chat_id=100,
        user_id=100,
        date=datetime(2026, 1, 1, tzinfo=UTC),
        text="/tags",
        command="tags",
    )
    reply = await dispatch(worker, user, message)
    assert reply is not None
    assert reply.splitlines() == expected
    count_by_tag.assert_awaited_once_with(None, user)
