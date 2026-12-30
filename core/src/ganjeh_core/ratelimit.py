"""Per-user limits for the public demo: an atomic token bucket and daily quotas.

The token-bucket Lua script is ported verbatim in behaviour from
Abolfazlrwm/rategate (``internal/store/redis_store.go``, Apache-2.0): refill
by elapsed time, clamp to capacity, and report the wait until enough tokens
exist. Redis runs the script atomically, so concurrent workers cannot
double-spend a bucket.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from redis.asyncio import Redis

from ganjeh_core.jalali import TEHRAN

BUCKET_SCRIPT = """
local key       = KEYS[1]
local capacity  = tonumber(ARGV[1])
local refill    = tonumber(ARGV[2])
local now_ms    = tonumber(ARGV[3])
local cost      = tonumber(ARGV[4])

local state = redis.call('HMGET', key, 'tokens', 'last')
local tokens = tonumber(state[1])
local last   = tonumber(state[2])
if tokens == nil then
  tokens = capacity
  last   = now_ms
end
local elapsed_ms = now_ms - last
if elapsed_ms > 0 then
  tokens = tokens + (elapsed_ms / 1000.0) * refill
  last = now_ms
end
if tokens > capacity then tokens = capacity end

local allowed = 0
local retry_after_ms = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_after_ms = math.ceil(((cost - tokens) / refill) * 1000.0)
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'last', tostring(last))
redis.call('EXPIRE', key, math.ceil(capacity / refill) + 60)
return {allowed, tostring(tokens), tostring(retry_after_ms)}
"""


_RESERVE_DAY = """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
local limit = tonumber(ARGV[1])
local count = tonumber(ARGV[2])
if used + count > limit then
  return {0, math.max(0, limit - used)}
end
redis.call('SET', KEYS[1], used + count, 'EX', ARGV[3])
return {1, limit - used - count}
"""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: float
    retry_after_s: float


class RateLimiter:
    def __init__(self, redis: Redis, prefix: str = "ganjeh:rl") -> None:
        self._redis = redis
        self._prefix = prefix
        self._bucket = redis.register_script(BUCKET_SCRIPT)
        self._reserve = redis.register_script(_RESERVE_DAY)

    async def take(
        self, key: str, *, capacity: float, refill_per_s: float, cost: float = 1.0
    ) -> Decision:
        now_ms = int(time.time() * 1000)
        allowed, tokens, retry_ms = await self._bucket(
            keys=[f"{self._prefix}:tb:{key}"], args=[capacity, refill_per_s, now_ms, cost]
        )
        return Decision(bool(int(allowed)), float(tokens), float(retry_ms) / 1000.0)

    async def daily(
        self, key: str, limit: int, now: datetime | None = None, *, count: int = 1
    ) -> Decision:
        """Reserve the entire batch or leave the current Tehran day's usage untouched."""
        if count < 1:
            raise ValueError("A reservation needs at least one item")
        local = (now or datetime.now(TEHRAN)).astimezone(TEHRAN)
        window = f"{self._prefix}:day:{local:%Y%m%d}:{key}"
        midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        ttl = max(1, math.ceil((midnight - local).total_seconds()))
        allowed, remaining = await self._reserve(keys=[window], args=[limit, count, ttl + 60])
        return Decision(bool(int(allowed)), int(remaining), 0.0 if int(allowed) else float(ttl))
