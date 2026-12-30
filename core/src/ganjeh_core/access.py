"""Expiring bot-issued grants. Redis only stores digests of the random part."""

from __future__ import annotations

import hashlib
import secrets

from redis.asyncio import Redis

SESSION_TTL = 8 * 60 * 60

_EXCHANGE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
  return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
redis.call('DEL', KEYS[1])
return 1
"""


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


async def exchange(redis: Redis, grant: str) -> str | None:
    user_id = await owner(redis, grant, "login")
    if user_id is None:
        return None
    value = secrets.token_urlsafe(32)
    consume = redis.register_script(_EXCHANGE)
    replaced = await consume(
        keys=[f"ganjeh:grant:{user_id}:login", f"ganjeh:grant:{user_id}:web"],
        args=[_digest(grant.partition(".")[2]), _digest(value), SESSION_TTL],
    )
    return f"{user_id}.{value}" if replaced else None


async def revoke(redis: Redis, user_id: int) -> None:
    await redis.delete(
        *(f"ganjeh:grant:{user_id}:{scope}" for scope in ("login", "web", "mcp", "browser"))
    )
