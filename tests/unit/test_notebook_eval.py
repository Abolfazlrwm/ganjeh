from __future__ import annotations

from collections import Counter

from eval.compare_notebooks import (
    Result,
    choose_floor,
    load,
    metrics,
    paired_changes,
    replay,
    search_text,
)
from ganjeh_core.search.memory import MemoryIndex


def test_notebooks_have_separate_targets_and_questions() -> None:
    names, texts, questions = set(), set(), set()
    for split, size in (("dev", 48), ("test", 72), ("pilot", 36)):
        docs, searches = load(split, {})
        assert len(docs) == size
        prompts = {search_text(row["input"]) for row in searches}
        assert names.isdisjoint(docs)
        assert texts.isdisjoint(docs.values())
        assert questions.isdisjoint(prompts)
        names.update(docs)
        texts.update(docs.values())
        questions.update(prompts)
        if split != "pilot":
            counts = Counter(row["variant"] for row in searches)
            assert counts.pop("paraphrase") == size
            assert counts.pop("absent") == size // 2
            assert len(counts) == 6 and set(counts.values()) == {size // 6}


def test_floor_is_strict_and_only_applies_without_a_keyword_match() -> None:
    vector_only = Result("absent", [], [], ["a"], ["a"], 0.41)
    lexical = Result("absent", [], ["b"], ["a"], ["a", "b"], 0.1)
    assert not vector_only.withhold(None)
    assert not vector_only.withhold(0.41)
    assert vector_only.withhold(0.42)
    assert not lexical.withhold(0.42)
    assert choose_floor([lexical]) is None
    assert choose_floor([vector_only, lexical]) == 0.42


def test_floor_protects_new_paraphrase_hits_and_every_control_hit() -> None:
    absent = Result("absent", [], [], ["b"], ["b"], 0.5)
    weak = Result("paraphrase", ["a"], [], ["a"], ["a"], 0.49)
    strong = Result("paraphrase", ["b"], [], ["b"], ["b"], 0.8)
    control = Result("typo", ["c"], [], ["c"], ["c"], 0.48)
    already_found = Result("paraphrase", ["c"], ["c"], ["c"], ["c"], 0.9)
    nine_gains = [absent, weak, already_found, *([strong] * 8)]
    assert choose_floor(nine_gains) is None
    assert choose_floor([*nine_gains, strong]) == 0.51
    assert choose_floor([*nine_gains, strong, control]) is None


def test_counts_kinds_of_questions_separately_and_keeps_losses() -> None:
    rows = [
        Result("paraphrase", ["a"], [], ["a"], ["a"], 0.7),
        Result("paraphrase", ["b"], ["b"], ["a"], ["a"], 0.8),
        Result("literal", ["c"], ["c"], ["a"], ["a", "c"], 0.6),
        Result("multiple", ["a", "b"], ["a"], ["a"], ["a"], 0.7),
        Result("absent", [], [], ["b"], ["b"], 0.45),
    ]
    changes = paired_changes(rows)
    assert changes["gained"] == changes["lost"] == 1
    stats = metrics(rows, "hybrid", 0.5)
    assert stats["single"] == {"queries": 3, "hits_at_1": 1, "hits_at_5": 2, "mrr_at_5": "1/2"}
    assert stats["multiple"] == 1 and stats["all_expected_shown"] == 0
    assert stats["absent"] == stats["empty_when_absent"] == 1
    assert metrics(rows, "hybrid")["empty_when_absent"] == 0


def test_replay_ranks_like_the_configured_search() -> None:
    from ganjeh_core.config import DEFAULT_VECTOR_MARGIN, DEFAULT_VECTOR_WEIGHT
    from ganjeh_core.providers.embeddings import HashEmbedding

    index = MemoryIndex(HashEmbedding(32), DEFAULT_VECTOR_WEIGHT, DEFAULT_VECTOR_MARGIN)
    docs, cases = load("pilot", {})
    labels = list(docs)
    rows, _ = replay(index, docs, cases)
    for case, row in zip(cases, rows, strict=True):
        for mode in ("keyword", "vector", "hybrid"):
            hits = index.search(search_text(case["input"]), limit=5, mode=mode)
            assert getattr(row, mode) == [labels[hit.item_id] for hit in hits]
