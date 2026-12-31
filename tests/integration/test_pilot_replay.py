"""Replay one synthetic notebook through both pilot routes and score the visible replies."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from sqlalchemy import select

from deploy.vercel import app as host
from ganjeh_core import ratelimit
from ganjeh_core.db.models import Chunk, Item, User
from ganjeh_core.text import normalize
from ganjeh_worker import context, pilot_search
from ganjeh_worker.runner import deliver_due_reminders
from tests.integration import test_pilot

w = test_pilot.w

DATA = Path(__file__).parents[2] / "eval" / "pilot"
DOMAIN = "notebook-test.vercel.app"
CLOCK = "c" * 32
HOOK = "t" * 32


def read_rows(filename: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / filename).read_text("utf-8").splitlines()]


class Chat:
    def __init__(self, client, bot):
        self.client = client
        self.bot = bot
        self.seq = 0

    async def send(self, text: str, *, button: str | None = None) -> str:
        self.seq += 1
        payload = test_pilot.update(self.seq, text)
        if button:
            keys = {name: data for row in self.bot.keyboards[-1] for name, data in row}
            message = payload.pop("message")
            payload["callback_query"] = {
                "id": str(self.seq),
                "from": message["from"],
                "message": message,
                "data": keys[button],
            }
        before = len(self.bot.sent)
        if self.bot.platform == "telegram":
            reply = await self.client.post(
                "/webhook/telegram",
                headers={"X-Telegram-Bot-Api-Secret-Token": HOOK},
                json=payload,
            )
        else:
            self.bot.get_updates = AsyncMock(return_value=[payload])
            reply = await self.client.post(
                "/internal/tick", headers={"Authorization": f"Bearer {CLOCK}"}
            )
            offset = None if self.seq == 1 else self.seq
            self.bot.get_updates.assert_awaited_once_with(offset, timeout_s=0)
        assert reply.status_code == 204
        if text == "/export":
            assert self.bot.documents
            return ""
        assert len(self.bot.sent) == before + 1, (self.bot.platform, self.seq)
        return self.bot.sent[-1][1]


def saved_id(reply: str) -> int:
    match = re.search(r"ذخیره شد #(\d+)", reply)
    assert match, reply
    return int(match[1])


def visible_ids(reply: str) -> list[int]:
    if reply.startswith("چیزی پیدا نکردم"):
        return []
    lines = re.findall(r"^(\d+)\. [^#\n]+#(\d+) ·", reply, re.MULTILINE)
    assert 1 <= len(lines) <= 5, reply
    assert [int(pos) for pos, _ in lines] == list(range(1, len(lines) + 1))
    ids = [int(item) for _, item in lines]
    assert len(set(ids)) == len(ids)
    return ids


async def replay(chat: Chat, notes: dict, queries: list[dict]) -> tuple[dict, list[list[str]]]:
    assert "/search" in await chat.send(f"/start {test_pilot.INVITE}")
    assert "هنوز چیزی" in await chat.send("", button="آخرین‌ها")
    assert not visible_ids(await chat.send("?31874"))
    ids = {}
    for label, text in notes.items():
        item = saved_id(await chat.send(text))
        assert item not in ids
        ids[item] = label
    rankings = []
    for query in queries:
        visible = visible_ids(await chat.send(query["input"]))
        rankings.append([ids[item] for item in visible])
    return ids, rankings


async def exercise_archive(chat: Chat, worker, notes: dict, ids: dict) -> dict:
    first = next(iter(ids))
    assert "#تدارکات" in await chat.send(f"/tag #{first} تدارکات")
    assert visible_ids(await chat.send("/tag تدارکات")) == [first]
    assert "مرسوله" in await chat.send("/ask 31874")
    empty = await chat.send("؟")
    assert "/search" in empty
    plain = await chat.send("قطار رفت رشت چه ساعتی حرکت می‌کند؟")
    if "ذخیره شد" in plain:
        assert "حذف شد" in await chat.send(f"/delete {saved_id(plain)}")

    assert "تنظیم شد" in await chat.send("۲ ساعت دیگه یادم بنداز نمونه را تحویل بدهم")
    assert "نمونه را تحویل بدهم" in await chat.send("/reminders")
    assert await deliver_due_reminders(worker, datetime.now(UTC) + timedelta(hours=3)) == 1
    assert "نمونه را تحویل بدهم" in chat.bot.sent[-1][1]
    later = await chat.send("", button="۱۰ دقیقه بعد")
    cancel = re.search(r"/cancel (\d+)", later)
    assert cancel
    assert "لغو شد" in await chat.send(cancel[0])
    assert "یادآور فعالی نداری" in await chat.send("/reminders")

    assert "۵ دقیقه" in await chat.send("/delete_all")
    assert "حذف لغو شد" in await chat.send("", button="انصراف")
    await chat.send("/export")
    export = json.loads(chat.bot.documents[-1][2])
    assert export["platform"] == chat.bot.platform
    assert len(export["items"]) == len(notes)
    assert {row["id"]: row["body"] for row in export["items"]} == {
        item: normalize(notes[label]) for item, label in ids.items()
    }
    return {
        "empty_query_reply": empty,
        "trailing_question_reply": plain,
        "exported": len(export["items"]),
    }


def scores(rows: list[dict]) -> dict:
    single = [r for r in rows if len(r["expected"]) == 1]
    multiple = [r for r in rows if len(r["expected"]) > 1]
    absent = [r for r in rows if not r["expected"]]
    ranks = [
        r["shown"].index(r["expected"][0]) + 1 for r in single if r["expected"][0] in r["shown"]
    ]
    return {
        "single": len(single),
        "hits_at_1": ranks.count(1),
        "hits_at_5": len(ranks),
        "mrr_at_5": str(sum((Fraction(1, rank) for rank in ranks), Fraction()) / len(single)),
        "multiple": len(multiple),
        "all_expected_shown": sum(set(r["expected"]) <= set(r["shown"]) for r in multiple),
        "absent": len(absent),
        "empty_when_absent": sum(not r["shown"] for r in absent),
    }


async def test_pilot_replay(w, database_url, monkeypatch):
    notebook = read_rows("notes.jsonl")
    notes = {n["id"]: n["text"] for n in notebook}
    queries = read_rows("searches.jsonl")
    assert len(notes) == len(notebook) == len(set(notes.values()))
    assert len(queries) == len({r["input"] for r in queries})
    assert Counter(r["expected"][0] for r in queries if len(r["expected"]) == 1) == Counter(
        notes.keys()
    )
    assert all(set(r["expected"]) <= notes.keys() for r in queries)
    for name, value in {
        "VERCEL_ENV": "production",
        "VERCEL_PROJECT_PRODUCTION_URL": DOMAIN,
        "GANJEH_PILOT_CONTROL": "p" * 32,
        "GANJEH_PILOT_INVITE": test_pilot.INVITE,
        "GANJEH_TELEGRAM_WEBHOOK_SECRET": HOOK,
        "GANJEH_BALE_TOKEN": "test",
        "CRON_SECRET": CLOCK,
        "DATABASE_URL_UNPOOLED": "postgresql://db.invalid/test",
        "REDIS_URL": "rediss://cache.invalid",
    }.items():
        monkeypatch.setenv(name, value)
    config = host.settings().model_copy(
        update={
            "database_url": database_url,
            "redis_url": w.settings.redis_url,
            "master_key": w.settings.master_key,
        }
    )
    assert config.embedding_provider == config.llm_provider == "none"
    monkeypatch.setattr(host, "settings", lambda: config)
    monkeypatch.setattr(context, "build_adapters", lambda _: w.adapters)
    await w.redis.set(host.ACTIVE, host.registration_tag())
    # Space actions on the bucket clock without sleeping or removing the daily limits.
    times = count(1_800_000_000, 30)
    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(time=lambda: next(times)))
    transport = httpx.ASGITransport(app=host.app)
    async with httpx.AsyncClient(transport=transport, base_url=f"https://{DOMAIN}") as client:
        if pilot_search.bundled():
            status = await client.get(
                "/internal/status", headers={"Authorization": "Bearer " + "p" * 32}
            )
            assert status.json()["semantic"] is True
        chats = {name: Chat(client, bot) for name, bot in w.adapters.items()}
        rankings = {}
        actions = {}
        for name, chat in chats.items():
            ids, rankings[name] = await replay(chat, notes, queries)
            actions[name] = await exercise_archive(chat, w, notes, ids)
        assert rankings["telegram"] == rankings["bale"]
        async with w.sessions() as db:
            assert await db.scalar(select(Chunk.id).where(Chunk.embedding.is_not(None))) is None
        for chat in chats.values():
            await chat.send("/delete_all")
            assert "حذف شدند" in await chat.send("", button="حذف آرشیو")
    async with w.sessions() as db:
        assert await db.scalar(select(User.id)) is None
        assert await db.scalar(select(Item.id)) is None
    assert await w.redis.xlen(w.queue.stream) == 0
    rows = [dict(q, shown=shown) for q, shown in zip(queries, rankings["telegram"], strict=True)]
    report = {
        "scope": "One synthetic notebook, one author, both adapters, no live messenger traffic",
        "revision": os.getenv("GITHUB_SHA"),
        "sha256": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in DATA.glob("*.jsonl")
        },
        "notes": len(notes),
        "embedding_provider": config.embedding_provider,
        "on_demand_vectors": pilot_search.bundled(),
        "fallback_floor": config.hybrid_fallback_min_cosine,
        "matching_routes": list(rankings),
        "scores": scores(rows),
        "searches": rows,
        "archive_checks": actions,
        "deleted": True,
    }
    if output := os.getenv("GANJEH_REPLAY_REPORT"):
        await asyncio.to_thread(
            Path(output).write_text,
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
