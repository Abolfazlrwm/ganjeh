from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ganjeh_core.db.session import transaction
from ganjeh_core.store import Store


async def test_user_is_created_once_and_key_is_stable(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    async with transaction(sessions) as s:
        first = await store.get_or_create_user(s, "telegram", 42, 4200)
        blob = first.cipher.encrypt("hello", "f")
    async with transaction(sessions) as s:
        again = await store.get_or_create_user(s, "telegram", 42, 9999)
        assert again.id == first.id
        assert again.chat_id == 9999
        assert again.cipher.decrypt(blob, "f") == "hello"
        other = await store.get_or_create_user(s, "bale", 42, 1)
        assert other.id != first.id


async def test_content_is_encrypted_at_rest(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    secret = "رمز وای‌فای خانه: 12345678"
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "telegram", 1, 1)
        item_id = await store.create_item(
            s, ctx, kind="text", source="telegram", body=secret, title="وای‌فای"
        )
        await store.set_tags(s, ctx, item_id, ["#خانه"])
    async with sessions() as s:
        raw = (await s.execute(text("SELECT body_ct, title_ct, tags_ct FROM items"))).one()
        for column in raw:
            assert "وای".encode() not in bytes(column)
            assert b"12345678" not in bytes(column)
        view = await store.get_item(s, ctx, item_id)
        assert view is not None
        assert view.body == secret
        assert view.tags == ["خانه"]


async def test_users_cannot_read_each_others_items(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    async with transaction(sessions) as s:
        alice = await store.get_or_create_user(s, "telegram", 1, 1)
        bob = await store.get_or_create_user(s, "telegram", 2, 2)
        item_id = await store.create_item(s, alice, kind="text", source="telegram", body="x")
    async with sessions() as s:
        assert await store.get_item(s, bob, item_id) is None
        assert await store.get_items(s, bob, [item_id]) == {}
        assert await store.delete_item(s, bob, item_id) is False


async def test_tags_filter(sessions: async_sessionmaker[AsyncSession], store: Store) -> None:
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "bale", 5, 5)
        a = await store.create_item(s, ctx, kind="text", source="bale", body="a")
        b = await store.create_item(s, ctx, kind="text", source="bale", body="b")
        await store.set_tags(s, ctx, a, ["سفر", "شیراز"])
        await store.add_tags(s, ctx, b, ["#سفر"])
    async with sessions() as s:
        assert {v.id for v in await store.items_with_tag(s, ctx, "سفر")} == {a, b}
        assert [v.id for v in await store.items_with_tag(s, ctx, "#شیراز")] == [a]


async def test_transactions_round_trip(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "telegram", 1, 1)
        item = await store.create_item(s, ctx, kind="transaction", source="telegram", body="sms")
        await store.add_transaction(s, ctx, item, now, {"amount": 500000, "direction": "out"})
        await store.add_transaction(
            s, ctx, item, now - timedelta(days=40), {"amount": 1, "direction": "out"}
        )
    async with sessions() as s:
        rows = await store.transactions_between(s, ctx, now - timedelta(days=1), now + timedelta(1))
        assert [r["amount"] for r in rows] == [500000]


async def test_due_reminders_are_claimed_once(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    now = datetime.now(UTC)
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "telegram", 1, 1)
        await store.add_reminder(s, ctx, now - timedelta(minutes=1), "دارو")
        await store.add_reminder(s, ctx, now + timedelta(hours=1), "بعدا")
    async with transaction(sessions) as s:
        claimed = await store.claim_due_reminders(s, now)
        assert len(claimed) == 1
        assert ctx.cipher.decrypt(claimed[0][2], "reminder.text") == "دارو"
    async with transaction(sessions) as s:
        assert await store.claim_due_reminders(s, now) == []
        pending = await store.pending_reminders(s, ctx)
        assert [p[2] for p in pending] == ["بعدا"]
        assert await store.cancel_reminder(s, ctx, pending[0][0])


async def test_late_reminder_ack_cannot_finish_a_new_lease_or_undo_cancel(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    now = datetime.now(UTC)
    async with transaction(sessions) as session:
        user = await store.get_or_create_user(session, "bale", 3, 3)
        reminder_id = await store.add_reminder(session, user, now, "قبض")
        assert await store.reserve_reminder(session, now, ["telegram"]) is None
        first = await store.reserve_reminder(session, now, ["bale"])
        assert first is not None
    async with transaction(sessions) as session:
        second = await store.reserve_reminder(session, first.retry_at, ["bale"])
        assert second is not None
        assert second.id == first.id
        assert second.retry_at > first.retry_at
        assert not await store.claim_due_reminders(session, first.retry_at, delivery=first)
        assert await store.cancel_reminder(session, user, reminder_id)
        assert not await store.claim_due_reminders(session, first.retry_at, delivery=second)
    async with sessions() as session:
        assert await store.reserve_reminder(session, second.retry_at, ["bale"]) is None


async def test_export_and_delete_all(
    sessions: async_sessionmaker[AsyncSession], store: Store
) -> None:
    async with transaction(sessions) as s:
        ctx = await store.get_or_create_user(s, "telegram", 1, 1)
        keep = await store.get_or_create_user(s, "telegram", 2, 2)
        item = await store.create_item(s, ctx, kind="text", source="telegram", body="یادداشت")
        await store.set_tags(s, ctx, item, ["x"])
        await store.add_reminder(s, ctx, datetime.now(UTC), "r")
        await store.create_item(s, keep, kind="text", source="telegram", body="other")
    async with sessions() as s:
        dump = await store.export(s, ctx)
        assert dump["items"][0]["body"] == "یادداشت"
        assert dump["reminders"][0]["text"] == "r"
    async with transaction(sessions) as s:
        assert await store.delete_all(s, ctx) == 1
    async with sessions() as s:
        for table in ("items", "item_tags", "reminders"):
            count = await s.scalar(text(f"SELECT count(*) FROM {table} WHERE user_id = {ctx.id}"))
            assert count == 0, table
        assert await store.count_items(s, keep) == 1
