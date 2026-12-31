"""Everything a job handler needs, built once per worker process."""

from __future__ import annotations

from dataclasses import dataclass, field

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from ganjeh_bot.adapters import MessengerAdapter
from ganjeh_bot.ingest import build_adapters
from ganjeh_core.config import Settings
from ganjeh_core.crypto import MasterKey
from ganjeh_core.db.session import make_engine, make_sessionmaker
from ganjeh_core.providers.embeddings import EmbeddingProvider, build_embedder
from ganjeh_core.providers.llm import LLM, build_llm
from ganjeh_core.providers.stt import SpeechToText, build_stt
from ganjeh_core.queue import JobQueue
from ganjeh_core.ratelimit import RateLimiter
from ganjeh_core.search.pg import PgSearch
from ganjeh_core.store import Store


@dataclass
class WorkerContext:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    queue: JobQueue
    store: Store
    search: PgSearch
    limiter: RateLimiter
    adapters: dict[str, MessengerAdapter]
    llm: LLM | None = None
    stt: SpeechToText | None = None
    embedder: EmbeddingProvider | None = None
    extras: dict[str, object] = field(default_factory=dict)

    @classmethod
    def from_settings(cls, settings: Settings) -> WorkerContext:
        master_bytes = settings.require_master_key()
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url)
        embedder = build_embedder(settings)
        return cls(
            settings=settings,
            engine=engine,
            sessions=make_sessionmaker(engine),
            redis=redis,
            queue=JobQueue(redis, master_bytes),
            store=Store(MasterKey(master_bytes)),
            search=PgSearch.from_settings(settings, embedder),
            limiter=RateLimiter(redis),
            adapters=build_adapters(settings),
            llm=build_llm(settings),
            stt=build_stt(settings),
            embedder=embedder,
        )

    async def aclose(self) -> None:
        for adapter in self.adapters.values():
            await adapter.aclose()
        await self.redis.aclose()
        await self.engine.dispose()
