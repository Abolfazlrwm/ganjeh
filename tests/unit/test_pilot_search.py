from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from deploy.vercel import prepare_model
from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.scoring import ChunkHit
from ganjeh_worker import pilot_search as search

SAMPLE = [search.Passage(7, 2, "قطار رشت"), search.Passage(9, 3, "رمز وای فای کافه")]


def test_bundle_and_cutoff_match_the_measured_graph():
    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    report = json.loads((folder / "pilot-e5-small-qint8.json").read_bytes())
    (graph,) = [
        digest for name, (_, digest) in prepare_model.FILES.items() if name.endswith(".onnx")
    ]
    assert report["graph_sha256"] == graph
    assert report["model_revision"] == search.REVISION
    assert report["model"] == search.MODEL
    assert report["fallback_floor"] == search.FALLBACK_FLOOR


def test_on_demand_ranking_matches_the_index_and_keeps_chunk_ids() -> None:
    provider = HashEmbedding(64)
    index = MemoryIndex(provider, vector_margin=0.03)
    for p in SAMPLE:
        index.add(p.item_id, p.text)
    for query in ("بلیط قطار", "ramz wifi kafe"):
        hits = search.rank(provider, query, SAMPLE, 5, index.vector_margin)
        expected = index.vector(query, 5)
        assert [(h.chunk_id, h.item_id, h.score) for h in hits] == [
            (SAMPLE[h.chunk_id].chunk_id, h.item_id, h.score) for h in expected
        ]


async def test_failure_does_not_log_messages_or_errors(monkeypatch, caplog) -> None:
    monkeypatch.setattr(search, "model", Mock(side_effect=RuntimeError("sensitive detail")))
    assert await search.nearest("private query", SAMPLE, 5, None) == []
    assert "RuntimeError" in caplog.text
    assert "sensitive detail" not in caplog.text
    assert "private query" not in caplog.text
    assert all(p.text not in caplog.text for p in SAMPLE)


async def test_deadline_does_not_leave_a_queue_of_background_jobs(monkeypatch) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow_model():
        entered.set()
        assert release.wait(5)
        return HashEmbedding()

    load = Mock(side_effect=slow_model)
    monkeypatch.setattr(search, "model", load)
    monkeypatch.setattr(search, "TIMEOUT", 0.1)
    try:
        pending = asyncio.create_task(search.nearest("رشت", SAMPLE, 1, None))
        assert await asyncio.to_thread(entered.wait, 2)
        assert await pending == []
        assert await search.nearest("کافه", SAMPLE, 1, None) == []
        load.assert_called_once()
    finally:
        release.set()
        assert await asyncio.to_thread(search._inference.acquire, True, 2)
        search._inference.release()
    assert (await search.nearest("قطار رشت", SAMPLE, 1, None))[0].chunk_id == 7


async def test_filters_and_long_queries_do_not_scan_the_archive() -> None:
    from datetime import date

    pg = search.PilotSearch(None)
    db = AsyncMock()
    for filters in ({"day": date(2026, 1, 2)}, {"tag": "سفر"}, {"limit": 0}):
        assert not await pg.vector(db, object(), "بلیط", **filters)
    assert not await pg.vector(db, object(), "a" * (search.MAX_QUERY + 1))
    db.execute.assert_not_awaited()


def test_loading_is_offline_and_only_the_model_is_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(search, "BUNDLE", tmp_path)
    factory = Mock()
    monkeypatch.setattr(search, "FastEmbedProvider", factory)
    monkeypatch.setattr(search, "cpu_flags", frozenset)
    for name in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "TOKENIZERS_PARALLELISM"):
        monkeypatch.setenv(name, "unset")
    search.model.cache_clear()
    try:
        with pytest.raises(FileNotFoundError):
            search.model()
        factory.assert_not_called()
        (tmp_path / "onnx").mkdir()
        (tmp_path / "onnx/model.onnx").touch()
        assert search.model() is search.model()
        factory.assert_called_once_with(
            search.MODEL,
            model_path=str(tmp_path),
            threads=1,
            batch_size=8,
            x64_quant_precision=True,
        )
        search.model(control=True)
        assert factory.call_args.kwargs["x64_quant_precision"] is False
        assert factory.call_args.kwargs["batch_size"] == 8
        search.model()
        assert factory.call_count == 2
        assert os.environ["HF_HUB_OFFLINE"] == "1"
        assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"
    finally:
        search.model.cache_clear()


def test_native_vnni_must_be_available_on_every_core(monkeypatch):
    flags = " ".join(sorted(search.VNNI_FLAGS))
    read = Mock(return_value=f"flags : {flags}\nflags : {flags} sse\n")
    monkeypatch.setattr(Path, "read_text", read)
    assert search.cpu_flags() == search.VNNI_FLAGS
    read.return_value = f"flags : {flags}\nflags : avx2\n"
    assert search.cpu_flags() == {"avx2"}
    read.return_value = "model name : unknown"
    assert not search.cpu_flags()
    read.side_effect = FileNotFoundError
    assert not search.cpu_flags()


def test_native_vnni_keeps_the_fast_path(monkeypatch):
    monkeypatch.setattr(search, "bundled", lambda: True)
    monkeypatch.setattr(search, "cpu_flags", lambda: search.VNNI_FLAGS)
    factory = Mock()
    monkeypatch.setattr(search, "FastEmbedProvider", factory)
    for name in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "TOKENIZERS_PARALLELISM"):
        monkeypatch.setenv(name, "unset")
    search.model.cache_clear()
    try:
        search.model()
        assert factory.call_args.kwargs["x64_quant_precision"] is False
        assert factory.call_args.kwargs["batch_size"] == search.DOCUMENT_BATCH
    finally:
        search.model.cache_clear()


def test_quantization_mode_is_local_to_the_cpu_session(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    from ganjeh_core.providers.embeddings import _quantized_cpu_model

    class CustomEmbedding:
        @classmethod
        def add_extra_session_options(cls, options, extra):
            options.update(extra)

        def __init__(self, **kwargs):
            assert kwargs["providers"] == ["CPUExecutionProvider"]
            assert kwargs["local_files_only"] and kwargs["specific_model_path"] == str(tmp_path)
            self.options = {}
            session = SimpleNamespace(
                update=self.options.update,
                add_session_config_entry=self.options.__setitem__,
                get_session_config_entry=self.options.get,
            )
            self.add_extra_session_options(session, {"arena": True})
            self.model = SimpleNamespace(get_session_options=lambda: session)

    module = SimpleNamespace(CustomTextEmbedding=CustomEmbedding)
    monkeypatch.setitem(sys.modules, "fastembed.text.custom_text_embedding", module)
    precise = _quantized_cpu_model(search.MODEL, str(tmp_path), 1, precise=True)
    control = _quantized_cpu_model(search.MODEL, str(tmp_path), 1, precise=False)
    assert precise.options == {"arena": True, "session.x64quantprecision": "1"}
    assert control.options == {"arena": True, "session.x64quantprecision": "0"}

    def skip_options(instance, **kwargs):
        instance.model = Mock()
        instance.model.get_session_options.return_value.get_session_config_entry.return_value = "0"

    monkeypatch.setattr(CustomEmbedding, "__init__", skip_options)
    with pytest.raises(RuntimeError, match="quantization mode"):
        _quantized_cpu_model(search.MODEL, str(tmp_path), 1, precise=True)


def test_build_rejects_unverified_assets(tmp_path, monkeypatch, respx_mock):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(SystemExit, match="in CI"):
        prepare_model.prepare()
    sample = b"test"
    monkeypatch.setattr(
        prepare_model, "FILES", {"config.json": (4, hashlib.sha256(sample).hexdigest())}
    )
    url = f"https://huggingface.co/{search.MODEL}/resolve/{search.REVISION}/config.json"
    route = respx_mock.get(url)
    with httpx.Client() as client:
        for i, invalid in enumerate((b"tes", b"test!", b"fail")):
            route.mock(return_value=httpx.Response(200, content=invalid))
            with pytest.raises(ValueError, match=r"asset|content"):
                prepare_model.fetch(client, "config.json", tmp_path / str(i))
        route.mock(return_value=httpx.Response(200, content=sample))
        prepare_model.fetch(client, "config.json", tmp_path / "checked")
        assert (tmp_path / "checked").read_bytes() == sample


def test_topic_can_confirm_a_synonym_but_not_a_different_passage(caplog) -> None:
    query = "بلیت هواپیما"
    passages = [
        search.Passage(11, 4, "بلیت پرواز تبریز"),
        search.Passage(13, 4, "ساعت حرکت اتوبوس"),
        search.Passage(20, 6, "خرید لوازم سفر"),
    ]
    model = Mock()
    model.embed_documents.return_value = [[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]]
    keyword = [ChunkHit(11, 4, 2.0)]
    for answer, supported in (
        ([1.0, 0.0], True),
        ([0.0, 1.0], False),
        ([-1.0, 0.0], False),
        ([1.0, 1.0], False),
        ([0.8, 0.6], False),
        (RuntimeError("private detail"), False),
    ):
        model.reset_mock()
        model.embed_query.side_effect = [[1.0, 0.0], answer]
        raw, page = search.ranked_page(
            model, query, keyword, passages, limit=5, weight=5.0, margin=0.03, floor=0.82
        )
        assert raw[0].chunk_id == 11 and page.topic_supported is supported
        assert bool(page.hits) is supported and bool(page.suggestions) is not supported
        assert [hit.chunk_id for hit in page.hits or page.suggestions] == [11]
        assert model.embed_query.call_args_list == [call(query), call("هواپیما")]
        model.embed_documents.assert_called_once_with([p.text for p in passages])
    assert "private detail" not in caplog.text and "هواپیما" not in caplog.text


def test_two_chunks_from_a_single_note_cannot_confirm_each_other() -> None:
    model = Mock()
    model.embed_query.return_value = [1.0, 0.0]
    model.embed_documents.return_value = [[1.0, 0.0], [0.0, 1.0]]
    passages = [search.Passage(1, 8, "کارت ورود به نمایشگاه"), search.Passage(2, 8, "نقشه غرفه")]
    query = "کارت ورود به خوابگاه"
    _, page = search.ranked_page(
        model, query, [ChunkHit(1, 8, 1.0)], passages, limit=5, weight=5, margin=0.03, floor=0.82
    )
    assert page.topic_supported is False
    assert not page.hits and [h.item_id for h in page.suggestions] == [8]
    model.embed_query.assert_called_once_with(query)


def test_verified_reference_never_needs_extra_support() -> None:
    model = Mock()
    model.embed_query.return_value = [1.0, 0.0]
    model.embed_documents.return_value = [[1.0, 0.0], [0.0, 1.0]]
    passages = [search.Passage(2, 2, "کارت ورود به نمایشگاه ۴۸۲۱"), search.Passage(6, 6, "تابلو")]
    query = "کارت ورود به خوابگاه رو با 4821 پیدا کن"
    _, page = search.ranked_page(
        model,
        query,
        [ChunkHit(2, 2, 3.0, exact=True)],
        passages,
        limit=5,
        weight=5,
        margin=0.03,
        floor=0.82,
    )
    assert page.topic_supported is None and page.hits[0].chunk_id == 2
    model.embed_query.assert_called_once_with(query)


def test_wording_can_find_a_passage_outside_the_original_five() -> None:
    provider = Mock()
    provider.embed_query.return_value = [1.0, 0.0]
    provider.embed_documents.return_value = [[1.0, 0.0]] * 5 + [[0.0, 1.0]]
    passages = [search.Passage(i, i, "کارت دانشجویی") for i in range(1, 6)]
    passages.append(search.Passage(9, 4, "گذرنامه دانشجویی را تحویل گرفتم."))
    keyword = [ChunkHit(i, i, 1.0) for i in range(1, 6)]
    raw, before, after = search.search_with_wording(
        provider, "پاسپورت دانشجویی", keyword, passages, limit=5, weight=5, margin=0.03, floor=0.82
    )
    assert raw[-1].chunk_id == 9
    assert [hit.chunk_id for hit in before.hits] == [1, 2, 3, 4, 5]
    assert [(h.item_id, h.chunk_id, h.match) for h in after.hits] == [(4, 9, "wording")]
    assert not after.suggestions
    provider.embed_documents.assert_called_once_with([p.text for p in passages])
    provider.embed_query.assert_called_once_with("پاسپورت دانشجویی")


def test_verified_code_takes_precedence_over_a_phrase() -> None:
    provider = Mock()
    provider.embed_query.return_value = [0.0, 1.0]
    provider.embed_documents.return_value = [[1.0, 0.0], [0.0, 1.0]]
    passages = [search.Passage(1, 1, "رسید ۴۸۲۱"), search.Passage(2, 2, "آینه بغل سمت شاگرد")]
    _, before, after = search.search_with_wording(
        provider,
        "آینه سمت راست ۴۸۲۱",
        [ChunkHit(1, 1, 0.8, exact=True)],
        passages,
        limit=5,
        weight=5,
        margin=0.03,
        floor=0.82,
    )
    assert after == before and after.hits[0].item_id == 1


def test_evidence_only_uses_the_passage_that_would_be_cited() -> None:
    query = "قیمت چراغ مطالعه"
    passages = [
        search.Passage(10, 4, "چراغ مطالعه روی میز است."),
        search.Passage(11, 4, "چراغ مطالعه ۶۰۰ هزار تومان بود."),
        search.Passage(12, 5, "چراغ مطالعه دویست تومان بود."),
        search.Passage(13, 6, "چراغ مطالعه ۸۰۰ هزار تومان است."),
    ]
    keyword = [ChunkHit(10, 4, 3.0), ChunkHit(13, 6, 2.0), ChunkHit(12, 5, 1.0)]
    hits = search.rrf_fuse(keyword, [], limit=3)
    page = search.check_evidence(query, keyword, passages, search.SearchPage(hits))
    assert page.hits == hits[1:] and not page.suggestions
    first = search.SearchPage(hits[:1])
    partial = search.check_evidence(query, keyword, passages, first)
    assert not partial.hits and partial.suggestions == first.hits
    assert partial.topic_supported is False
    assert search.check_evidence(query, keyword, passages, partial) is partial


def test_evidence_cannot_override_a_verified_identifier_or_restore_hidden_hits() -> None:
    query = "قیمت کتاب ۴۸۲۱"
    keyword = [ChunkHit(7, 2, 3.0, exact=True)]
    page = search.SearchPage(search.rrf_fuse(keyword, [], limit=5))
    passages = [search.Passage(7, 2, "کتاب شماره ۴۸۲۱ را پس دادم.")]
    assert search.check_evidence(query, keyword, passages, page) is page
    hidden = search.SearchPage([], suggestions=page.hits)
    assert search.check_evidence("کتاب", [], passages, hidden) is hidden


def test_evidence_deferral_does_not_restore_previously_filtered_notes() -> None:
    query = "دمای فر چند درجه است؟"
    notes = [
        search.Passage(5, 1, "دفترچه راهنما روی میز است."),
        search.Passage(9, 3, "شیر ماست را تا ۴۲ درجه خنک کنم."),
    ]
    hits = search.rrf_fuse([ChunkHit(5, 1, 2.0), ChunkHit(9, 3, 1.0)], [], limit=5)
    prior, current = search.review_evidence(query, [], notes, search.SearchPage(hits))
    assert prior.hits == hits[1:]
    assert not current.hits and current.suggestions == prior.hits
    assert current.topic_supported is False
    assert search.check_evidence(query, [], notes, current) is current


def test_refine_suggestions_reads_only_the_selected_chunks_and_keeps_their_order() -> None:
    passages = [
        search.Passage(10, 1, "نمایشگر اتاق کار"),
        search.Passage(11, 1, "کابل برق"),
        search.Passage(17, 2, "نمایشگر کارگاه"),
        search.Passage(18, 3, "نمایشگر قدیمی"),
        search.Passage(19, 4, "نمایشگر دیگری کنار در است."),
    ]
    hits = search.rrf_fuse(
        [ChunkHit(18, 3, 3.0), ChunkHit(11, 1, 2.0), ChunkHit(17, 2, 1.0)], [], limit=5
    )
    direct = search.SearchPage(hits)
    assert search.refine_suggestions("یخچال", passages, direct) is direct
    page = search.SearchPage([], suggestions=hits, topic_supported=False)
    kept = search.refine_suggestions("مانیتور", passages, page)
    assert kept.suggestions == [hits[0], hits[2]]
    assert not kept.hits and kept.topic_supported is False
    assert search.refine_suggestions("یخچال", passages, page) == search.SearchPage([])
    assert search.refine_suggestions("مانیتور", passages, kept) is kept


def test_answer_type_uses_the_cited_chunk_not_another_chunk_of_the_same_note() -> None:
    passages = [
        search.Passage(10, 1, "کلاه سفر دست سحر است."),
        search.Passage(11, 1, "کلاه سفر آبی بود."),
        search.Passage(12, 2, "کلاه سفر مشکی است."),
        search.Passage(13, 3, "کلاه سفر قرمز بود."),
    ]
    query = "کلاه سفر چه رنگیه؟"
    keyword = [ChunkHit(10, 1, 3.0), ChunkHit(13, 3, 2.0), ChunkHit(12, 2, 1.0)]
    hits = search.rrf_fuse(keyword, [], limit=3)
    page = search.check_answer_type(query, keyword, passages, search.SearchPage(hits))
    assert page.hits == hits[1:] and not page.suggestions
    missing = search.check_answer_type(query, keyword, passages, search.SearchPage(hits[:1]))
    assert not missing.hits and missing.suggestions == hits[:1]
    assert missing.topic_supported is False


def test_answer_type_respects_exact_identifiers_and_weak_vector_deferrals() -> None:
    passages = [search.Passage(7, 2, "جعبه ویولا را به سارا امانت دادم.")]
    keyword = [ChunkHit(7, 2, 3.0, exact=True)]
    page = search.SearchPage(search.rrf_fuse(keyword, [], limit=5))
    assert search.check_answer_type("جعبه چه رنگی بود؟", keyword, passages, page) is page
    question = "جعبه ویولا رو به کی قرض دادم؟"
    weak = search.SearchPage([], suggestions=page.hits)
    assert search.check_answer_type(question, [], passages, weak) is weak
    partial = search.SearchPage([], suggestions=page.hits, topic_supported=False)
    assert search.check_answer_type(question, [], passages, partial) == page
    assert search.check_answer_type(question, keyword, passages, partial) is partial
