"""Repository: every read/write of user data goes through here.

All methods take a :class:`UserContext`, and every query filters on its
``user_id`` — there is no code path that reads another user's rows. Content is
encrypted on the way in and decrypted on the way out.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_core.crypto import MasterKey, UserCipher
from ganjeh_core.db.models import (
    Item,
    ItemStatus,
    ItemTag,
    Reminder,
    ReminderStatus,
    Transaction,
    User,
)
from ganjeh_core.jalali import TEHRAN
from ganjeh_core.reminders import next_occurrence
from ganjeh_core.text import fold


@dataclass(frozen=True)
class UserContext:
    id: int
    platform: str
    chat_id: int
    cipher: UserCipher = field(repr=False)


@dataclass(frozen=True)
class ItemView:
    id: int
    kind: str
    status: str
    source: str
    created_at: datetime
    title: str | None
    body: str | None
    summary: str | None
    url: str | None
    file_ref: str | None
    tags: list[str]
    error: str | None

    def label(self) -> str:
        """Short human label for lists and citations."""
        from ganjeh_core.text import snippet  # noqa: PLC0415 - avoid cycle at import time

        return snippet(self.title or self.summary or self.body or self.url or self.kind, 70)


class ReminderDelivery(NamedTuple):
    id: int
    user_id: int
    text_ct: bytes
    retry_at: datetime


class PendingReminder(NamedTuple):
    id: int
    due_at: datetime
    text: str
    recurrence: str | None  # see ganjeh_core.reminders.next_occurrence


def normalize_tag(tag: str) -> str:
    return fold(tag).lstrip("#").replace(" ", "_").replace("\u200c", "_")


class Store:
    def __init__(self, master: MasterKey) -> None:
        self.master = master

    # ---- users -------------------------------------------------------------
    async def get_or_create_user(
        self, session: AsyncSession, platform: str, platform_user_id: int, chat_id: int
    ) -> UserContext:
        stmt = (
            insert(User)
            .values(platform=platform, platform_user_id=platform_user_id, chat_id=chat_id)
            .on_conflict_do_update(
                index_elements=["platform", "platform_user_id"], set_={"chat_id": chat_id}
            )
            .returning(User.id, User.wrapped_key)
        )
        user_id, wrapped = (await session.execute(stmt)).one()
        if wrapped is None:
            # Lock the row so two concurrent first messages cannot mint two keys.
            locked = await session.execute(
                select(User.wrapped_key).where(User.id == user_id).with_for_update()
            )
            wrapped = locked.scalar_one()
            if wrapped is None:
                cipher, wrapped = self.master.new_user_cipher(user_id)
                await session.execute(
                    update(User).where(User.id == user_id).values(wrapped_key=wrapped)
                )
                return UserContext(user_id, platform, chat_id, cipher)
        return UserContext(user_id, platform, chat_id, self.master.user_cipher(wrapped, user_id))

    async def user_by_id(self, session: AsyncSession, user_id: int) -> UserContext | None:
        user = await session.get(User, user_id)
        if user is None or user.wrapped_key is None:
            return None
        cipher = self.master.user_cipher(user.wrapped_key, user.id)
        return UserContext(user.id, user.platform, user.chat_id, cipher)

    async def delete_all(self, session: AsyncSession, ctx: UserContext) -> int:
        """Delete the user and, by cascade, every row they own. Returns item count."""
        count = await self.count_items(session, ctx)
        await session.execute(delete(User).where(User.id == ctx.id))
        return count

    # ---- items -------------------------------------------------------------
    async def create_item(
        self,
        session: AsyncSession,
        ctx: UserContext,
        *,
        kind: str,
        source: str,
        body: str | None = None,
        title: str | None = None,
        url: str | None = None,
        file_ref: str | None = None,
        created_at: datetime | None = None,
        status: str = ItemStatus.PENDING,
    ) -> int:
        c = ctx.cipher
        item = Item(
            user_id=ctx.id,
            kind=kind,
            source=source,
            status=status,
            body_ct=c.encrypt_optional(body, "item.body"),
            title_ct=c.encrypt_optional(title, "item.title"),
            url_ct=c.encrypt_optional(url, "item.url"),
            file_ref_ct=c.encrypt_optional(file_ref, "item.file_ref"),
        )
        if created_at is not None:
            item.created_at = created_at
        session.add(item)
        await session.flush()
        return item.id

    async def update_item(
        self,
        session: AsyncSession,
        ctx: UserContext,
        item_id: int,
        *,
        status: str | None = None,
        error: str | None = None,
        **content: str | None,
    ) -> None:
        values: dict[str, Any] = {}
        for name, value in content.items():
            if name not in {"title", "body", "summary", "url", "file_ref"}:
                raise ValueError(f"unknown item field {name}")
            values[f"{name}_ct"] = ctx.cipher.encrypt_optional(value, f"item.{name}")
        if status is not None:
            values["status"] = status
        if error is not None:
            values["error"] = error[:64]
        if values:
            await session.execute(
                update(Item).where(Item.id == item_id, Item.user_id == ctx.id).values(**values)
            )

    def _view(self, ctx: UserContext, item: Item) -> ItemView:
        c = ctx.cipher
        tags_json = c.decrypt_optional(item.tags_ct, "item.tags")
        return ItemView(
            id=item.id,
            kind=item.kind,
            status=item.status,
            source=item.source,
            created_at=item.created_at,
            title=c.decrypt_optional(item.title_ct, "item.title"),
            body=c.decrypt_optional(item.body_ct, "item.body"),
            summary=c.decrypt_optional(item.summary_ct, "item.summary"),
            url=c.decrypt_optional(item.url_ct, "item.url"),
            file_ref=c.decrypt_optional(item.file_ref_ct, "item.file_ref"),
            tags=json.loads(tags_json) if tags_json else [],
            error=item.error,
        )

    async def get_item(
        self, session: AsyncSession, ctx: UserContext, item_id: int
    ) -> ItemView | None:
        item = await session.scalar(select(Item).where(Item.id == item_id, Item.user_id == ctx.id))
        return None if item is None else self._view(ctx, item)

    async def get_items(
        self, session: AsyncSession, ctx: UserContext, item_ids: list[int]
    ) -> dict[int, ItemView]:
        if not item_ids:
            return {}
        rows = await session.scalars(
            select(Item).where(Item.user_id == ctx.id, Item.id.in_(item_ids))
        )
        return {item.id: self._view(ctx, item) for item in rows}

    async def recent_items(
        self, session: AsyncSession, ctx: UserContext, limit: int = 10
    ) -> list[ItemView]:
        rows = await session.scalars(
            select(Item)
            .where(Item.user_id == ctx.id)
            .order_by(Item.created_at.desc(), Item.id.desc())
            .limit(limit)
        )
        return [self._view(ctx, item) for item in rows]

    async def count_items(self, session: AsyncSession, ctx: UserContext) -> int:
        total = await session.scalar(select(func.count()).where(Item.user_id == ctx.id))
        return int(total or 0)

    async def count_by_kind(self, session: AsyncSession, ctx: UserContext) -> dict[str, int]:
        rows = await session.execute(
            select(Item.kind, func.count()).where(Item.user_id == ctx.id).group_by(Item.kind)
        )
        return {str(row[0]): int(row[1]) for row in rows}

    async def delete_item(self, session: AsyncSession, ctx: UserContext, item_id: int) -> bool:
        result = await session.execute(
            delete(Item).where(Item.id == item_id, Item.user_id == ctx.id).returning(Item.id)
        )
        return result.first() is not None

    # ---- tags --------------------------------------------------------------
    async def set_tags(
        self, session: AsyncSession, ctx: UserContext, item_id: int, tags: list[str]
    ) -> list[str]:
        clean = list(dict.fromkeys(t for t in (normalize_tag(tag) for tag in tags) if t))[:12]
        await session.execute(
            update(Item)
            .where(Item.id == item_id, Item.user_id == ctx.id)
            .values(tags_ct=ctx.cipher.encrypt(json.dumps(clean, ensure_ascii=False), "item.tags"))
        )
        await session.execute(
            delete(ItemTag).where(ItemTag.item_id == item_id, ItemTag.user_id == ctx.id)
        )
        c = ctx.cipher
        if clean:
            await session.execute(
                insert(ItemTag)
                .values(
                    [
                        {"item_id": item_id, "user_id": ctx.id, "tag": c.term_hash(f"#{t}")}
                        for t in clean
                    ]
                )
                .on_conflict_do_nothing()
            )
        return clean

    async def add_tags(
        self, session: AsyncSession, ctx: UserContext, item_id: int, tags: list[str]
    ) -> list[str]:
        view = await self.get_item(session, ctx, item_id)
        if view is None:
            return []
        return await self.set_tags(session, ctx, item_id, [*view.tags, *tags])

    async def count_by_tag(self, session: AsyncSession, ctx: UserContext) -> dict[str, int]:
        encrypted_tags = await session.scalars(
            select(Item.tags_ct).where(Item.user_id == ctx.id, Item.tags_ct.is_not(None))
        )
        counts: Counter[str] = Counter()
        for ciphertext in encrypted_tags:
            tags_json = ctx.cipher.decrypt_optional(ciphertext, "item.tags")
            if tags_json:
                counts.update(set(json.loads(tags_json)))
        return dict(counts)

    async def items_with_tag(
        self, session: AsyncSession, ctx: UserContext, tag: str, limit: int = 20
    ) -> list[ItemView]:
        tag_hash = ctx.cipher.term_hash(f"#{normalize_tag(tag)}")
        rows = await session.scalars(
            select(Item)
            .join(ItemTag, ItemTag.item_id == Item.id)
            .where(ItemTag.user_id == ctx.id, ItemTag.tag == tag_hash)
            .order_by(Item.created_at.desc())
            .limit(limit)
        )
        return [self._view(ctx, item) for item in rows]

    # ---- transactions ------------------------------------------------------
    async def add_transaction(
        self,
        session: AsyncSession,
        ctx: UserContext,
        item_id: int,
        occurred_at: datetime,
        data: dict[str, Any],
    ) -> None:
        blob = ctx.cipher.encrypt(json.dumps(data, ensure_ascii=False), "transaction.data")
        session.add(
            Transaction(user_id=ctx.id, item_id=item_id, occurred_at=occurred_at, data_ct=blob)
        )
        await session.flush()

    async def transactions_between(
        self, session: AsyncSession, ctx: UserContext, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        rows = await session.scalars(
            select(Transaction)
            .where(
                Transaction.user_id == ctx.id,
                Transaction.occurred_at >= start,
                Transaction.occurred_at < end,
            )
            .order_by(Transaction.occurred_at)
        )
        out = []
        for row in rows:
            data = json.loads(ctx.cipher.decrypt(row.data_ct, "transaction.data"))
            data["occurred_at"] = row.occurred_at.isoformat()
            out.append(data)
        return out

    async def add_reminder(
        self,
        session: AsyncSession,
        ctx: UserContext,
        due_at: datetime,
        text: str,
        recurrence: str | None = None,
    ) -> int:
        reminder = Reminder(
            user_id=ctx.id,
            due_at=due_at,
            recurrence=recurrence,
            status=ReminderStatus.PENDING,
            text_ct=ctx.cipher.encrypt(text, "reminder.text"),
        )
        session.add(reminder)
        await session.flush()
        return reminder.id

    async def pending_reminders(
        self, session: AsyncSession, ctx: UserContext
    ) -> list[PendingReminder]:
        rows = await session.scalars(
            select(Reminder)
            .where(Reminder.user_id == ctx.id, Reminder.status == ReminderStatus.PENDING)
            .order_by(Reminder.due_at)
        )
        return [
            PendingReminder(
                r.id, r.due_at, ctx.cipher.decrypt(r.text_ct, "reminder.text"), r.recurrence
            )
            for r in rows
        ]

    async def reserve_reminder(
        self, session: AsyncSession, now: datetime, platforms: list[str]
    ) -> ReminderDelivery | None:
        row = await session.scalar(
            select(Reminder)
            .join(User, Reminder.user_id == User.id)
            .where(
                User.platform.in_(platforms),
                Reminder.status == ReminderStatus.PENDING,
                Reminder.due_at <= now,
                (Reminder.retry_at.is_(None)) | (Reminder.retry_at <= now),
            )
            .order_by(Reminder.due_at, Reminder.id)
            .limit(1)
            .with_for_update(of=Reminder, skip_locked=True)
        )
        if row is None:
            return None
        # The first lease outlasts the send timeout. Later failures back off to avoid a hot loop.
        delays = (2, 5, 15, 60, 360)
        retry_at = now + timedelta(minutes=delays[min(row.attempts, len(delays) - 1)])
        row.retry_at = retry_at
        row.attempts += 1
        return ReminderDelivery(row.id, row.user_id, row.text_ct, retry_at)

    async def claim_due_reminders(
        self,
        session: AsyncSession,
        now: datetime,
        limit: int = 50,
        *,
        delivery: ReminderDelivery | None = None,
    ) -> list[tuple[int, int, bytes]]:
        """Advance only the occurrence covered by an acknowledged delivery, or unleased rows."""
        query = select(Reminder).where(
            Reminder.status == ReminderStatus.PENDING, Reminder.due_at <= now
        )
        if delivery is not None:
            query = query.where(Reminder.id == delivery.id, Reminder.retry_at == delivery.retry_at)
        else:
            query = query.where(Reminder.retry_at.is_(None))
        rows = await session.scalars(
            query.order_by(Reminder.due_at)
            .limit(limit)
            .with_for_update(skip_locked=delivery is None)
        )
        claimed = []
        for reminder in rows:
            reminder.sent_at = now
            reminder.retry_at = None
            reminder.attempts = 0
            if reminder.recurrence is None:
                reminder.status = ReminderStatus.SENT
            else:
                clock = reminder.due_at.astimezone(TEHRAN).time()
                reminder.due_at = next_occurrence(reminder.recurrence, now, clock)
            claimed.append((reminder.id, reminder.user_id, reminder.text_ct))
        if claimed:
            await session.flush()
        return claimed

    async def snooze_reminder(
        self, session: AsyncSession, ctx: UserContext, reminder_id: int, due_at: datetime
    ) -> int | None:
        text_ct = await session.scalar(
            select(Reminder.text_ct).where(
                Reminder.id == reminder_id,
                Reminder.user_id == ctx.id,
                Reminder.status != ReminderStatus.CANCELLED,
                Reminder.sent_at.is_not(None),
            )
        )
        if text_ct is None:
            return None
        return await self.add_reminder(
            session, ctx, due_at, ctx.cipher.decrypt(text_ct, "reminder.text")
        )

    async def cancel_reminder(
        self, session: AsyncSession, ctx: UserContext, reminder_id: int
    ) -> bool:
        result = await session.execute(
            update(Reminder)
            .where(
                Reminder.id == reminder_id,
                Reminder.user_id == ctx.id,
                Reminder.status == ReminderStatus.PENDING,
            )
            .values(status=ReminderStatus.CANCELLED)
            .returning(Reminder.id)
        )
        return result.first() is not None

    # ---- export ------------------------------------------------------------
    async def export(self, session: AsyncSession, ctx: UserContext) -> dict[str, Any]:
        items = await session.scalars(
            select(Item).where(Item.user_id == ctx.id).order_by(Item.created_at, Item.id)
        )
        transactions = await session.scalars(
            select(Transaction).where(Transaction.user_id == ctx.id).order_by(Transaction.id)
        )
        reminders = await session.scalars(
            select(Reminder).where(Reminder.user_id == ctx.id).order_by(Reminder.id)
        )
        return {
            "format": "ganjeh-export/v1",
            "platform": ctx.platform,
            "items": [
                {
                    "id": v.id,
                    "kind": v.kind,
                    "status": v.status,
                    "source": v.source,
                    "created_at": v.created_at.isoformat(),
                    "title": v.title,
                    "body": v.body,
                    "summary": v.summary,
                    "url": v.url,
                    "tags": v.tags,
                }
                for v in (self._view(ctx, item) for item in items)
            ],
            "transactions": [
                {
                    "item_id": t.item_id,
                    "occurred_at": t.occurred_at.isoformat(),
                    **json.loads(ctx.cipher.decrypt(t.data_ct, "transaction.data")),
                }
                for t in transactions
            ],
            "reminders": [
                {
                    "due_at": r.due_at.isoformat(),
                    "status": r.status,
                    "recurrence": r.recurrence,
                    "text": ctx.cipher.decrypt(r.text_ct, "reminder.text"),
                }
                for r in reminders
            ],
        }
