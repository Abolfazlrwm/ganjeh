"""Expiring bot-issued grants. Redis only stores digests of the random part."""

from __future__ import annotations

import hashlib
import secrets

from redis.asyncio import Redis


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


async def issue(redis: Redis, user_id: int, scope: str, *, ttl: int) -> str:
    value = secrets.token_urlsafe(32)
    await redis.set(f"ganjeh:grant:{user_id}:{scope}", _digest(value), ex=ttl)
    return f"{user_id}.{value}"


async def owner(redis: Redis, grant: str, scope: str) -> int | None:
    number, _, value = grant.partition(".")
    if not number.isascii() or not number.isdigit() or len(number) > 19 or len(value) != 43:
        return None
    expected = await redis.get(f"ganjeh:grant:{number}:{scope}")
    if not isinstance(expected, bytes) or not secrets.compare_digest(expected, _digest(value)):
        return None
    return int(number)


async def revoke(redis: Redis, user_id: int) -> None:
    await redis.delete(f"ganjeh:grant:{user_id}:mcp")
