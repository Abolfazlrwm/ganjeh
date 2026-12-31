from __future__ import annotations

import json
import logging

import httpx
import pytest
import respx

from ganjeh_core.config import Settings
from ganjeh_core.logs import setup_logging
from ganjeh_core.providers.embeddings import (
    HashEmbedding,
    OpenAICompatibleEmbedding,
    build_embedder,
)
from ganjeh_core.providers.llm import LLMError, OpenAICompatibleLLM, build_llm
from ganjeh_core.providers.stt import OpenAICompatibleSTT, TranscriptionError, build_stt
from ganjeh_core.search.chunking import chunk_text
from ganjeh_core.search.memory import MemoryIndex


@respx.mock
async def test_llm_happy_path_and_errors() -> None:
    route = respx.post("http://llm.local/v1/chat/completions").respond(
        json={"choices": [{"message": {"content": " سلام "}}]}
    )
    llm = OpenAICompatibleLLM("http://llm.local/v1/", "qwen", api_key="k")
    assert await llm.complete("sys", "user") == "سلام"
    sent = json.loads(route.calls.last.request.content)
    assert sent["model"] == "qwen"
    assert route.calls.last.request.headers["authorization"] == "Bearer k"
    route.respond(status_code=500)
    with pytest.raises(LLMError, match="500"):
        await llm.complete("s", "u")
    route.respond(json={"unexpected": True})
    with pytest.raises(LLMError, match="unexpected"):
        await llm.complete("s", "u")
    route.mock(side_effect=httpx.ConnectTimeout("t"))
    with pytest.raises(LLMError, match="transport"):
        await llm.complete("s", "u")


@respx.mock
async def test_stt_sends_persian_language_and_handles_errors() -> None:
    route = respx.post("http://sokhan.local/v1/audio/transcriptions").respond(
        json={"text": " متن "}
    )
    stt = OpenAICompatibleSTT("http://sokhan.local/v1", "sokhan", api_key="k")
    assert await stt.transcribe(b"audio", "a.ogg", "audio/ogg") == "متن"
    body = route.calls.last.request.content
    assert b'name="language"\r\n\r\nfa' in body
    route.respond(status_code=429)
    with pytest.raises(TranscriptionError, match="429"):
        await stt.transcribe(b"a", "a.ogg", "audio/ogg")
    route.respond(json={})
    with pytest.raises(TranscriptionError):
        await stt.transcribe(b"a", "a.ogg", "audio/ogg")


@respx.mock
def test_openai_embeddings_apply_e5_prefixes() -> None:
    route = respx.post("http://emb.local/v1/embeddings").respond(
        json={"data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]}
    )
    emb = OpenAICompatibleEmbedding("http://emb.local/v1", "intfloat/multilingual-e5-small")
    assert emb.embed_documents(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert json.loads(route.calls.last.request.content)["input"] == ["passage: a", "passage: b"]
    route.respond(json={"data": [{"index": 0, "embedding": [1, 0]}]})
    emb.embed_query("q")
    assert json.loads(route.calls.last.request.content)["input"] == ["query: q"]


def test_builders_follow_settings() -> None:
    assert build_embedder(Settings(embedding_provider="none")) is None
    assert isinstance(build_embedder(Settings(embedding_provider="hash")), HashEmbedding)
    with pytest.raises(RuntimeError, match="BASE_URL"):
        build_embedder(Settings(embedding_provider="openai"))
    assert build_llm(Settings(llm_provider="none")) is None
    assert build_llm(Settings(llm_provider="openai")) is not None
    assert build_stt(Settings()) is None
    assert build_stt(Settings(stt_base_url="http://x")) is not None  # type: ignore[call-arg]


def test_master_key_required() -> None:
    with pytest.raises(RuntimeError, match="GANJEH_MASTER_KEY"):
        Settings(master_key=None).require_master_key()


def test_hash_embedding_is_deterministic_and_normalized() -> None:
    emb = HashEmbedding(32)
    a, b = emb.embed_documents(["کتاب خوب", "کتاب خوب"])
    assert a == b
    assert abs(sum(x * x for x in a) - 1) < 1e-9


def test_chunking_packs_sentences_and_splits_giants() -> None:
    text = " ".join(f"جمله‌ی شماره‌ی {i} اینجاست." for i in range(200))
    chunks = chunk_text(text, max_chars=300, overlap=1)
    assert all(len(c) <= 300 for c in chunks)
    assert len(chunks) > 5
    giant = "کلمه " * 500
    assert all(len(c) <= 300 for c in chunk_text(giant, max_chars=300))
    assert chunk_text("") == []


def test_memory_index_modes() -> None:
    index = MemoryIndex(HashEmbedding(64))
    index.add(1, "قیمت دلار امروز")
    index.add(2, "دستور پخت قورمه سبزی")
    assert index.search("دلار", mode="keyword")[0].item_id == 1
    assert index.search("قورمه", mode="vector")[0].item_id == 2
    assert index.search("قورمه")[0].match == "both"
    assert MemoryIndex().search("x") == []


def test_setup_logging_silences_httpx() -> None:
    setup_logging("DEBUG")
    assert logging.getLogger("httpx").level == logging.WARNING
    setup_logging("INFO")


def test_weighted_rrf_prefers_the_heavier_signal() -> None:
    from ganjeh_core.search.scoring import ChunkHit, rrf_fuse

    keyword = [ChunkHit(1, 10, 5.0), ChunkHit(2, 20, 4.0)]
    vector = [ChunkHit(2, 20, 0.9), ChunkHit(1, 10, 0.8)]
    assert rrf_fuse(keyword, vector, limit=2)[0].item_id == 10  # tie -> lower id
    assert rrf_fuse(keyword, vector, limit=2, vector_weight=3)[0].item_id == 20
    assert rrf_fuse(keyword, vector, limit=2, vector_weight=0.3)[0].item_id == 10


def test_fallback_floor_accepts_or_rejects_the_whole_vector_list() -> None:
    from ganjeh_core.search.scoring import ChunkHit, rrf_fuse

    vector = [ChunkHit(1, 1, 0.80), ChunkHit(2, 2, 0.78)]
    keyword = [ChunkHit(3, 3, 2.0)]
    original = rrf_fuse([], vector, limit=5)
    assert len(original) == 2
    assert rrf_fuse([], vector, limit=5, fallback_min_cosine=0.80) == original
    assert rrf_fuse([], vector, limit=5, fallback_min_cosine=0.81) == []
    assert rrf_fuse(keyword, vector, limit=5, fallback_min_cosine=0.81) == rrf_fuse(
        keyword, vector, limit=5
    )
    assert rrf_fuse(keyword, [], limit=5, fallback_min_cosine=0.81)[0].item_id == 3
    assert rrf_fuse([], [], limit=5, fallback_min_cosine=0.81) == []


def test_fallback_cosine_is_opt_in_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    key = "GANJEH_HYBRID_FALLBACK_MIN_COSINE"
    monkeypatch.delenv(key, raising=False)
    assert Settings(_env_file=None).hybrid_fallback_min_cosine is None
    monkeypatch.setenv(key, "0.81")
    assert Settings(_env_file=None).hybrid_fallback_min_cosine == 0.81
    for value in ("-1.01", "1.01", "NaN"):
        monkeypatch.setenv(key, value)
        with pytest.raises(ValidationError, match="hybrid_fallback_min_cosine"):
            Settings(_env_file=None)


def test_vector_margin_drops_the_long_tail() -> None:
    from ganjeh_core.search.scoring import ChunkHit, within_margin

    hits = [ChunkHit(1, 1, 0.90), ChunkHit(2, 2, 0.88), ChunkHit(3, 3, 0.80)]
    assert [h.item_id for h in within_margin(hits, 0.03)] == [1, 2]
    assert within_margin(hits, None) == hits
    assert within_margin([], 0.03) == []


def test_rrf_cites_the_strongest_passage_without_changing_document_ranks() -> None:
    from ganjeh_core.search.scoring import ChunkHit, rrf_fuse

    keyword = [ChunkHit(1, 7, 9.0), ChunkHit(2, 8, 2.0)]
    vector = [ChunkHit(3, 8, 0.91), ChunkHit(4, 7, 0.88)]
    hits = rrf_fuse(keyword, vector, limit=2, vector_weight=5)
    assert [(h.item_id, h.chunk_id) for h in hits] == [(8, 3), (7, 4)]
    assert hits[0].score == round(1 / 62 + 5 / 61, 6)
    assert rrf_fuse(keyword, vector, limit=2)[0].chunk_id == 1
    assert rrf_fuse(keyword[:1], vector[1:], limit=1)[0].chunk_id == 1
