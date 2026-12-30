"""Run before pytest resets the disposable PostgreSQL service in CI."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url

import ganjeh_core
from ganjeh_core.crypto import MasterKey, generate_key
from ganjeh_core.db import migrate
from ganjeh_core.db.session import make_engine, make_sessionmaker, transaction
from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / ".upgrade-baseline" / "core" / "src"
NOTES = {"telegram": "دوچرخه", "bale": "کتابخانه"}
AMOUNTS = {"telegram": 32000, "bale": 56000}
WHEN = datetime(2030, 1, 2, 8, tzinfo=UTC)


async def require_empty_database(url: str) -> None:
    engine = make_engine(url)
    try:
        async with engine.connect() as connection:
            tables = await connection.scalar(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
            )
            if tables:
                raise RuntimeError("Upgrade test requires a fresh PostgreSQL service")
    finally:
        await engine.dispose()


async def archives(url: str, key: bytes, *, seed: bool) -> list[dict]:
    engine = make_engine(url)
    sessions = make_sessionmaker(engine)
    store = Store(MasterKey(key))
    search = PgSearch(HashEmbedding(64))
    try:
        if seed:
            async with transaction(sessions) as db:
                assert await db.scalar(text("SELECT version_num FROM alembic_version")) == "0001"
                for platform, word in NOTES.items():
                    user = await store.get_or_create_user(db, platform, 17, 17)
                    body = f"برنامه‌ی فردا برای {word}"
                    note = await store.create_item(
                        db, user, kind="text", source=platform, body=body, status="ready"
                    )
                    await store.set_tags(db, user, note, ["برنامه"])
                    await search.index_item(db, user, note, body)
                    payment = await store.create_item(
                        db, user, kind="transaction", source=platform, body=word, status="ready"
                    )
                    await store.add_transaction(
                        db, user, payment, WHEN, {"amount": AMOUNTS[platform], "direction": "out"}
                    )
                    await store.add_reminder(db, user, WHEN, word)

        exports = []
        async with sessions() as db:
            if not seed:
                states = await db.execute(text("SELECT attempts, retry_at FROM reminders"))
                assert states.all() == [(0, None), (0, None)]
            rows = await db.execute(
                text("SELECT platform, id FROM users WHERE platform_user_id = 17 AND chat_id = 17")
            )
            accounts = dict(rows.all())
            assert accounts.keys() == NOTES.keys()
            for platform, word in NOTES.items():
                user = await store.user_by_id(db, accounts[platform])
                assert user is not None and user.platform == platform
                archive = await store.export(db, user)
                assert len(archive["items"]) == 2
                assert [row["text"] for row in archive["reminders"]] == [word]
                assert [row["amount"] for row in archive["transactions"]] == [AMOUNTS[platform]]
                note = next(item for item in archive["items"] if item["kind"] == "text")
                assert note["tags"] == ["برنامه"]
                keyword = await search.keyword(db, user, word, tag="برنامه")
                vectors = await search.vector(db, user, word)
                assert [hit.item_id for hit in keyword] == [note["id"]]
                assert [hit.item_id for hit in vectors] == [note["id"]]
                for other in set(NOTES.values()) - {word}:
                    assert not await search.keyword(db, user, other)
                exports.append(archive)
        return exports
    finally:
        await engine.dispose()


def main() -> None:
    url = os.environ["GANJEH_TEST_DATABASE_URL"]
    db = make_url(url)
    if os.getenv("GITHUB_ACTIONS") != "true" or (db.host, db.port, db.database) != (
        "localhost",
        5432,
        "ganjeh_test",
    ):
        raise SystemExit("Run this check on the disposable CI database only")
    module = Path(ganjeh_core.__file__).resolve()
    if sys.argv[1:] == ["seed"]:
        assert module.is_relative_to(BASELINE) and ganjeh_core.__version__ == "0.1.0"
        asyncio.run(require_empty_database(url))
        migrate.upgrade(url)
        baseline = asyncio.run(archives(url, sys.stdin.buffer.read(), seed=True))
        sys.stdout.write(json.dumps(baseline))
        return

    assert module.is_relative_to(ROOT / "core" / "src")
    key = generate_key()
    writer = subprocess.run(
        [sys.executable, __file__, "seed"],
        env={**os.environ, "PYTHONPATH": str(BASELINE)},
        input=key,
        stdout=subprocess.PIPE,
        check=True,
    )
    expected = json.loads(writer.stdout)
    for archive in expected:
        for reminder in archive["reminders"]:
            reminder["recurrence"] = None
    migrate.upgrade(url)
    upgraded = asyncio.run(archives(url, key, seed=False))
    assert upgraded == expected


if __name__ == "__main__":
    main()
