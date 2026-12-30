"""Opt-in archive access for user-paired clients."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from ganjeh_core.access import owner
from ganjeh_core.config import Settings
from ganjeh_core.crypto import MasterKey
from ganjeh_core.db.session import make_sessionmaker
from ganjeh_core.providers.embeddings import build_embedder
from ganjeh_core.ratelimit import RateLimiter
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store, UserContext

COOKIE = "__Host-ganjeh"


class Archive:
    def __init__(self, settings: Settings, redis: Redis, engine: AsyncEngine) -> None:
        origin = (settings.public_url or "").rstrip("/")
        url = urlsplit(origin)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("Client access requires a public HTTPS origin without a path")
        self.origin = origin
        self.settings = settings
        self.redis = redis
        self.sessions = make_sessionmaker(engine)
        self.store = Store(MasterKey(settings.require_master_key()))
        self.limiter = RateLimiter(redis)
        self._lock = asyncio.Lock()
        self._index: PgSearch | None = None

    async def index(self) -> PgSearch:
        async with self._lock:
            if self._index is None:
                s = self.settings
                embedder = await asyncio.to_thread(build_embedder, s)
                self._index = PgSearch(embedder, s.hybrid_vector_weight, s.vector_margin)
            return self._index

    def check_origin(self, request: Request) -> None:
        if request.headers.get("origin") != self.origin:
            raise HTTPException(403)

    async def authorize(self, request: Request, scope: str) -> UserContext:
        if scope == "web":
            self.check_origin(request)
            grant = request.cookies.get(COOKIE, "")
        else:
            origin = request.headers.get("origin")
            if origin is not None:
                if scope == "browser":
                    if not re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
                        raise HTTPException(403)
                else:
                    self.check_origin(request)
            scheme, _, grant = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer":
                raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
        user_id = await owner(self.redis, grant, scope)
        if user_id is None:
            raise HTTPException(
                401, headers={"WWW-Authenticate": "Bearer"} if scope != "web" else None
            )
        decision = await self.limiter.take(f"client:{user_id}", capacity=20, refill_per_s=0.5)
        if not decision.allowed:
            raise HTTPException(429)
        async with self.sessions() as session:
            user = await self.store.user_by_id(session, user_id)
        if user is None:
            raise HTTPException(401)
        return user
