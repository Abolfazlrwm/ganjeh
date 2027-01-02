from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from eval.compare_notebooks import (
    Result,
    choose_floor,
    evidence_changes,
    load,
    metrics,
    paired_changes,
    replay,
    search_text,
    suggestion_changes,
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


def test_topic_notebooks_are_disjoint_from_the_older_archives() -> None:
    older = ["dev", "test", "pilot"]
    for split, size in (
        ("contrasts", 24),
        ("subjects", 30),
        ("wording", 28),
        ("details", 32),
        ("quantities", 30),
    ):
        hashes = {}
        docs, queries = load(split, hashes)
        assert len(docs) == size
        assert Counter(row["variant"] for row in queries) == {
            "paraphrase": size,
            "control": size,
            "absent": size,
        }
        assert set(hashes) == {f"notebooks/{split}.jsonl"}
        prompts = {search_text(row["input"]) for row in queries}
        for other in older:
            previous, cases = load(other, {})
            assert docs.keys().isdisjoint(previous)
            assert set(docs.values()).isdisjoint(previous.values())
            assert prompts.isdisjoint(search_text(case["input"]) for case in cases)
        older.append(split)


def test_pilot_replay_does_not_retune_the_deployed_cutoff(monkeypatch, tmp_path):
    from eval import compare_notebooks
    from ganjeh_core.providers.embeddings import HashEmbedding
    from ganjeh_worker.pilot_search import FALLBACK_FLOOR

    monkeypatch.setattr(compare_notebooks, "choose_floor", lambda _: 0.99)
    path = tmp_path / "rankings.json"
    report = compare_notebooks.notebook_report(HashEmbedding(8), 5.0, 0.03, path, on_demand=True)
    assert report["development_floor"] == 0.99
    assert report["fallback_floor"] == FALLBACK_FLOOR
    rows = [Result(**raw) for raw in json.loads(path.read_bytes())["dev"]]
    assert report["dev"]["guarded"] == metrics(rows, "hybrid", FALLBACK_FLOOR)
    for row in rows:
        assert row.neighbors and row.neighbors[0] == row.best_cosine
        assert row.neighbors == sorted(row.neighbors, reverse=True)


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


def test_evidence_counts_losses_even_when_top_one_totals_are_flat() -> None:
    rows = [
        Result("multiple", ["a", "b"], [], [], ["a", "b"], 0.8, evidence=["b"]),
        Result("paraphrase", ["a"], [], [], ["a"], 0.9, wording=["c"], evidence=[]),
        Result("control", ["a"], [], [], ["a"], 0.9, evidence=[]),
        Result("control", ["c"], [], [], ["b", "c"], 0.7, evidence=["c"]),
        Result("absent", [], [], [], ["d"], 0.8, evidence=[]),
        Result("absent", [], [], [], ["e"], 0.8, deferred=True, evidence=["e"]),
    ]
    assert rows[1].partial and rows[1].expanded == ["c"]
    assert rows[2].partial and rows[2].expanded == ["a"]
    assert rows[3].first_reply == rows[3].expanded == ["c"]
    assert evidence_changes(rows) == {
        "lost_targets": 2,
        "lost_at_1": 2,
        "lost_expanded": 1,
        "prevented_false": 1,
        "new_false": 1,
        "withheld": 3,
        "filtered": 3,
    }


def test_replay_ranks_like_the_configured_search() -> None:
    from ganjeh_core.config import DEFAULT_VECTOR_MARGIN, DEFAULT_VECTOR_WEIGHT
    from ganjeh_core.providers.embeddings import HashEmbedding

    index = MemoryIndex(HashEmbedding(32), DEFAULT_VECTOR_WEIGHT, DEFAULT_VECTOR_MARGIN)
    docs, cases = load("pilot", {})
    labels = list(docs)
    rows, _ = replay(index, docs, cases)
    index.fallback_min_cosine = 0.5
    for case, row in zip(cases, rows, strict=True):
        for mode in ("keyword", "vector", "hybrid"):
            hits = index.search(search_text(case["input"]), limit=5, mode=mode)
            withheld = mode == "hybrid" and row.withhold(index.fallback_min_cosine)
            expected = [] if withheld else getattr(row, mode)
            assert expected == [labels[hit.item_id] for hit in hits]


def test_published_counts_replay_from_the_frozen_rankings() -> None:
    hashes = {}
    inputs = {split: load(split, hashes) for split in ("dev", "test", "pilot")}
    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    for name in ("multilingual-e5-small", "multilingual-e5-base", "bge-m3", "pilot-e5-small-qint8"):
        report = json.loads((folder / f"{name}.json").read_bytes())
        raw = (folder / f"{name}.rankings.json").read_bytes()
        assert hashes == report["sha256"]
        assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
        records = json.loads(raw)
        floor = report["fallback_floor"]
        for split, (docs, cases) in inputs.items():
            rows = [Result(**row) for row in records[split]]
            if split == "dev":
                assert floor == choose_floor(rows)
            summary = report[split]
            assert len(docs) == summary["documents"]
            assert len(cases) == len(rows) == summary["queries"]
            for case, row in zip(cases, rows, strict=True):
                assert row.variant == case["variant"] and row.expected == case["expected"]
                for shown in (row.keyword, row.vector, row.hybrid):
                    assert len(shown) == len(set(shown)) <= 5
                    assert set(shown) <= docs.keys()
            assert paired_changes(rows) == summary["paraphrase_vs_keyword"]
            for mode in ("keyword", "vector", "hybrid"):
                assert metrics(rows, mode) == summary[mode]
            assert metrics(rows, "hybrid", floor) == summary["guarded"]


def test_notebook_tables_match_the_linked_model_and_mode() -> None:
    root = Path(__file__).parents[2] / "eval"
    text = (root / "README.md").read_text("utf-8")
    for name in ("multilingual-e5-small", "multilingual-e5-base", "bge-m3"):
        path = f"results/notebooks/{name}"
        report = json.loads((root / f"{path}.json").read_bytes())
        test = report["test"]
        methods = {
            "keyword": "| BM25",
            "vector": f"]({path}.json) alone",
            "hybrid": f"]({path}.json) + BM25",
        }
        if (floor := report["fallback_floor"]) is not None:
            methods["guarded"] = f"{methods['hybrid']}, floor {floor}"
        for mode, label in methods.items():
            counts = test[mode]
            para, control = counts["paraphrase"], counts["controls"]
            row = (
                f"{label} | {para['hits_at_1']}/{para['queries']} | "
                f"{para['hits_at_5']}/{para['queries']} | "
                f"{control['hits_at_5']}/{control['queries']} | "
                f"{counts['empty_when_absent']}/{counts['absent']} |"
            )
            assert row in text
        cost = f"]({path}.rankings.json) | {report['peak_rss_kib']} | {test['hybrid_ms_p95']} |"
        assert cost in text


def test_identifier_rerun_tracks_every_prompt_in_the_same_order() -> None:
    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    original = json.loads((folder / "multilingual-e5-base.rankings.json").read_bytes())
    report = json.loads((folder / "identifiers-e5-base.json").read_bytes())
    raw = (folder / "identifiers-e5-base.rankings.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
    rerun = json.loads(raw)
    hashes = {}
    for split in ("dev", "test", "pilot"):
        _, cases = load(split, hashes)
        rows = [Result(**row) for row in rerun[split]]
        assert metrics(rows, "hybrid") == report[split]["hybrid"]
        for case, before, row in zip(cases, original[split], rows, strict=True):
            assert row.variant == case["variant"] and row.expected == case["expected"]
            if row.variant == "paraphrase":
                assert row.hybrid == before["hybrid"]
            if split == "test" and row.variant == "identifier":
                assert row.hybrid[:1] == row.expected
    assert hashes == report["sha256"]


def test_published_suggestions_keep_first_replies_separate():
    root = Path(__file__).parents[2] / "eval"
    folder = root / "results" / "notebooks"
    report = json.loads((folder / "pilot-suggestions.json").read_bytes())
    raw = (folder / "pilot-suggestions.rankings.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
    records = json.loads(raw)
    hashes = {}
    for split in ("dev", "test", "pilot", "contrasts"):
        docs, queries = load(split, hashes)
        rows = [Result(**row) for row in records[split]]
        block = report[split]
        assert block["documents"] == len(docs)
        assert block["queries"] == len(rows) == len(queries)
        assert block["suggestion_buttons"] == sum(row.deferred is True for row in rows)
        assert block["first_reply"] == metrics(rows, "first_reply")
        assert block["hybrid"] == metrics(rows, "hybrid")
        assert block["guarded"] == metrics(rows, "hybrid", report["fallback_floor"])
        if split == "dev":
            assert choose_floor(rows) == report["development_floor"]
        for case, row in zip(queries, rows, strict=True):
            assert row.expected == case["expected"] and row.variant == case["variant"]
            assert row.neighbors and row.neighbors[0] == row.best_cosine
            assert row.neighbors == sorted(row.neighbors, reverse=True)
            assert isinstance(row.deferred, bool)
            assert len(row.hybrid) == len(set(row.hybrid)) <= 5
            assert set(row.hybrid) <= docs.keys()
            if row.deferred:
                assert row.hybrid and not row.first_reply
            else:
                assert row.first_reply == row.hybrid
            if row.variant == "identifier":
                assert row.first_reply[:1] == row.expected
    assert hashes == report["sha256"]


def test_topic_report_preserves_the_old_list_and_counts_the_cost_of_deferral() -> None:
    from eval.replay_topics import replay_topics

    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    report = json.loads((folder / "pilot-qualifiers.json").read_bytes())
    raw = (folder / "pilot-qualifiers.rankings.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
    archived = json.loads((folder / "pilot-suggestions.rankings.json").read_bytes())
    groups = json.loads(raw)
    assert set(groups) == {*archived, "subjects"}
    hashes = {}
    for split, records in groups.items():
        docs, cases = load(split, hashes)
        rows = [Result(**record) for record in records]
        block = report[split]
        assert block["documents"] == len(docs)
        assert block["queries"] == len(rows) == len(cases)
        assert block["topic_checks"] == sum(row.topic_supported is not None for row in rows)
        assert block["topic_deferrals"] == sum(row.topic_supported is False for row in rows)
        assert block["suggestion_buttons"] == sum(row.deferred is True for row in rows)
        for mode in ("before_topic", "first_reply", "hybrid"):
            assert block[mode] == metrics(rows, mode)
        if split in archived:
            for row, old in zip(rows, archived[split], strict=True):
                previous = Result(**old)
                assert row.hybrid == previous.hybrid
                assert row.before_topic == previous.first_reply
        for row, case in zip(rows, cases, strict=True):
            assert row.expected == case["expected"] and row.variant == case["variant"]
            assert len(row.hybrid) == len(set(row.hybrid)) <= 5
            assert set(row.hybrid) <= docs.keys()
            if row.topic_supported is not None:
                assert row.before_topic and row.deferred is (not row.topic_supported)
            if row.variant == "identifier":
                assert row.first_reply[:1] == row.expected
    assert hashes == report["sha256"]
    for split, rows in replay_topics().items():
        broad = [Result(**record) for record in groups[split]]
        for row, trial in zip(rows, broad, strict=True):
            assert row.hybrid == trial.hybrid and row.before_topic == trial.before_topic
            if row.first_reply != trial.first_reply:
                assert trial.topic_supported is False and row.first_reply == trial.before_topic
        if split == "dev":
            earlier = metrics(rows, "before_topic")
            direct = metrics(rows, "first_reply")
            assert direct["empty_when_absent"] > earlier["empty_when_absent"]
            for group, percent in (("paraphrase", 90), ("controls", 97)):
                assert direct[group]["hits_at_5"] * 100 >= earlier[group]["hits_at_5"] * percent


def test_recorded_wording_preserves_answers_and_does_not_add_false_replies() -> None:
    from ganjeh_core.search.wording import matching_passages

    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    report = json.loads((folder / "pilot-wording.json").read_bytes())
    raw = (folder / "pilot-wording.rankings.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
    hashes = {}
    gained = 0
    for split, records in json.loads(raw).items():
        docs, cases = load(split, hashes)
        labels = list(docs)
        rows = [Result(**event) for event in records]
        block = report[split]
        assert block["queries"] == len(rows) == len(cases)
        assert block["documents"] == len(docs)
        assert block["wording_matches"] == sum(bool(row.wording) for row in rows)
        assert block["opposite_side"] == sum(row.wording == [] for row in rows)
        assert block["suggestion_buttons"] == sum(
            not row.first_reply and bool(row.expanded) for row in rows
        )
        for mode in ("before_wording", "first_reply", "hybrid", "expanded"):
            assert block[mode] == metrics(rows, mode)
        for row, case in zip(rows, cases, strict=True):
            assert row.expected == case["expected"] and row.variant == case["variant"]
            indices = matching_passages(search_text(case["input"]), list(docs.values()))
            assert row.wording == (None if indices is None else [labels[i] for i in indices])
            targets = set(row.expected)
            before = targets.intersection(row.before_wording)
            after = targets.intersection(row.first_reply)
            assert before <= after
            assert targets.intersection(row.hybrid) <= set(row.expanded)
            if not targets and not row.before_wording:
                assert not row.first_reply
            if row.variant == "identifier":
                assert row.first_reply == row.before_wording
            gained += len(after - before)
    assert gained > 0 and hashes == report["sha256"]


def test_wording_on_the_earlier_topic_recording() -> None:
    from eval.replay_topics import replay_topics
    from ganjeh_core.search.wording import matching_passages

    # This recording predates the wording run and used a different CPU.
    changed = []
    for name, prior in replay_topics().items():
        docs, cases = load(name, {})
        labels = list(docs)
        for case, row in zip(cases, prior, strict=True):
            indices = matching_passages(search_text(case["input"]), list(docs.values()))
            if indices is None:
                continue
            assert len(indices) <= 1  # No full vector ordering needed for these rows.
            hits = [labels[i] for i in indices]
            assert set(row.expected).intersection(row.first_reply) <= set(hits)
            if not row.first_reply and hits:
                assert hits == row.expected
                changed.extend(hits)
    assert changed == ["mirror"]


def test_evidence_tables_replay_from_the_same_candidates() -> None:
    from eval.replay_evidence import FOLDER, totals, verify

    table = (FOLDER.parents[1] / "README.md").read_text(encoding="utf-8")
    for filename, check, labels in (
        (
            "pilot-evidence.json",
            "evidence",
            {"earlier": "Earlier six", "details": "Missing details", "all": "All seven"},
        ),
        (
            "pilot-quantities.json",
            "quantity",
            {"earlier": "Earlier seven", "quantities": "Measurements", "all": "All eight"},
        ),
    ):
        groups = verify(FOLDER / filename)
        baseline = f"before_{check}"
        for name, counts in totals(groups).items():
            changes = counts[f"{check}_changes"]
            assert changes["prevented_false"] > 0 and changes["new_false"] == 0
            assert changes["lost_targets"] == changes["lost_at_1"] == changes["lost_expanded"] == 0
            for mode, stage in ((baseline, "Before"), ("first_reply", "After")):
                scores = counts[mode]
                single = scores["single"]
                false = scores["absent"] - scores["empty_when_absent"]
                line = (
                    f"| {labels[name]} | {stage} | {false}/{scores['absent']} | "
                    f"{single['hits_at_1']}/{single['queries']} | "
                    f"{single['hits_at_5']}/{single['queries']} |"
                )
                assert line in table
        for rows in groups.values():
            for row in rows:
                before = getattr(row, baseline)
                assert row.first_reply == [key for key in before if key in row.first_reply]
                if getattr(row, check) == []:
                    assert row.partial and row.expanded == before and before
                if row.variant == "identifier":
                    assert row.first_reply == before


def test_evidence_on_both_archived_cpu_rankings() -> None:
    from eval.compare_cpu import validate
    from eval.replay_evidence import FOLDER, replay

    pairs = json.loads((FOLDER / "pilot-cpu.json").read_bytes())
    for run, filename in (
        (pairs["original"][1], "pilot-legacy-vnni.rankings.json"),
        (pairs["precision_only"][0], "pilot-precise-avx2.rankings.json"),
    ):
        _, groups = validate(run, (FOLDER / filename).read_bytes())
        checked = [case for name, rows in groups.items() for case in replay(name, rows)]
        changes = evidence_changes(checked)
        assert changes["prevented_false"] > 0 and changes["new_false"] == 0
        assert changes["lost_targets"] == changes["lost_at_1"] == changes["lost_expanded"] == 0


def test_deferring_a_quantity_keeps_only_the_earlier_direct_candidates() -> None:
    kept = Result("control", ["oven"], [], [], ["milk", "oven"], 0.9, quantity=["oven"])
    hidden = Result("absent", [], [], [], ["manual", "milk"], 0.8, evidence=["milk"], quantity=[])
    assert kept.before_quantity == kept.hybrid and kept.first_reply == ["oven"]
    assert not kept.partial and kept.expanded == ["oven"]
    assert hidden.partial and not hidden.first_reply
    assert hidden.expanded == hidden.before_quantity == ["milk"]
    assert evidence_changes([kept, hidden])["prevented_false"] == 0
    assert evidence_changes([kept, hidden], quantity=True) == {
        "lost_targets": 0,
        "lost_at_1": 0,
        "lost_expanded": 0,
        "prevented_false": 1,
        "new_false": 0,
        "withheld": 1,
        "filtered": 1,
    }


def test_measurement_screen_replays_the_original_seven_notebooks() -> None:
    from eval.replay_evidence import FOLDER, replay, verify

    prior = verify(FOLDER / "pilot-evidence.json")
    current = verify(FOLDER / "pilot-quantities.json")
    rows = []
    for name, original in prior.items():
        checked = replay(name, original, quantities=True)
        for saved, recent in zip(checked, current[name], strict=True):
            # Hosts may disagree on the order, but the same false replies went away.
            if not saved.expected:
                was_fixed = bool(saved.before_quantity) and not saved.first_reply
                assert was_fixed == (bool(recent.before_quantity) and not recent.first_reply)
        rows.extend(checked)
    changes = evidence_changes(rows, quantity=True)
    assert changes["lost_targets"] == changes["lost_at_1"] == changes["lost_expanded"] == 0
    assert changes["new_false"] == 0 and changes["prevented_false"] > 0
    for row in rows:
        if row.variant == "identifier" or not row.before_quantity:
            assert row.before_quantity == row.first_reply


def test_an_empty_shortlist_suppresses_the_button_not_the_previous_ranks() -> None:
    rows = [
        Result("control", ["a"], [], [], ["a"], 0.9),
        Result(
            "multiple", ["a", "b"], [], [], ["b", "c", "a"], 0.8, deferred=True, suggestions=["b"]
        ),
        Result("absent", [], [], [], ["x", "y"], 0.8, evidence=["x"], quantity=[], suggestions=[]),
        Result("paraphrase", ["x"], [], [], ["y"], 0.8, deferred=True),
    ]
    assert rows[2].before_suggestions == ["x"]
    assert rows[2].expanded == [] and not rows[2].partial
    changes = suggestion_changes(rows)
    assert changes["buttons_before"] == 3 and changes["buttons_after"] == 2
    assert changes["absent_buttons_before"] == 1 and changes["absent_buttons_after"] == 0
    assert changes["entries_before"] == 5 and changes["entries_after"] == 2
    assert changes["targets_before"] == 2 and changes["targets_after"] == 1
    assert changes["lost_targets"] == 1


def test_reject_reordering_or_reviving_a_filtered_candidate() -> None:
    import pytest

    for changed in (["b", "a"], ["c"], ["a", "a"]):
        row = Result(
            "control",
            ["a"],
            [],
            [],
            ["a", "b", "c"],
            0.8,
            evidence=["a", "b"],
            quantity=[],
            suggestions=changed,
        )
        with pytest.raises(ValueError, match="order"):
            suggestion_changes([row])
    direct = Result("control", ["a"], [], [], ["a"], 0.8, suggestions=[])
    with pytest.raises(ValueError, match="direct reply"):
        suggestion_changes([direct])


def test_fixed_suggestion_lists_separate_answers_from_useful_context() -> None:
    from eval.compare_notebooks import HERE, judged_suggestions

    raw = (HERE / "pilot/suggestions.jsonl").read_bytes()
    cases = [json.loads(line) for line in raw.splitlines()]
    assert len(cases) == len({case["query"] for case in cases}) == 32
    assert Counter(case["partial"] for case in cases) == {True: 16, False: 16}
    for case in cases:
        texts = [entry["text"] for entry in case["candidates"]]
        assert 1 <= len(texts) == len(set(texts)) <= 5
    hashes = {}
    scores = judged_suggestions(hashes)
    assert hashes == {"pilot/suggestions.jsonl": hashlib.sha256(raw).hexdigest()}
    assert scores["before"] == {"answer": 15, "context": 10, "other": 71}
    for label in ("answer", "context"):
        assert scores["after"][label] == scores["before"][label]
    assert scores["after"]["other"] < scores["before"]["other"]
    assert scores["other_only_after"] < scores["other_only_before"]
    guide = (HERE / "README.md").read_text(encoding="utf-8")
    for key, label in (
        ("answer", "Answers"),
        ("context", "Useful context"),
        ("other", "Unrelated"),
    ):
        assert f"| {label} | {scores['before'][key]} | {scores['after'][key]} |" in guide


def test_suggestions_keep_every_saved_target_on_both_cpu_recordings() -> None:
    from eval.replay_evidence import FOLDER, replay, verify

    guide = (FOLDER.parents[1] / "README.md").read_text(encoding="utf-8")
    for filename, label in (
        ("pilot-evidence.json", "EPYC, seven notebooks"),
        ("pilot-quantities.json", "Xeon, eight notebooks"),
    ):
        rows = []
        for split, previous in verify(FOLDER / filename).items():
            prior = replay(split, previous, quantities=True)
            after = replay(split, previous, quantities=True, suggestions=True)
            for old, new in zip(prior, after, strict=True):
                assert old.first_reply == new.first_reply
                assert old.expanded == new.before_suggestions
                assert new.expanded == [key for key in old.expanded if key in new.expanded]
                assert set(old.expected).intersection(old.expanded) <= set(new.expanded)
            rows.extend(after)
        changes = suggestion_changes(rows)
        assert changes["targets_before"] > 0 and changes["lost_targets"] == 0
        assert changes["absent_buttons_after"] < changes["absent_buttons_before"]
        absent = sum(not row.expected for row in rows)
        line = (
            f"| {label} | {len(rows)} | {absent} | {changes['absent_buttons_before']} | "
            f"{changes['absent_buttons_after']} | {changes['targets_after']}/{changes['targets_before']} |"
        )
        assert line in guide


def test_answer_pairs_change_the_requested_fact_not_the_candidates() -> None:
    from eval.compare_notebooks import HERE, judged_answer_types

    raw = (HERE / "pilot/answer-types.jsonl").read_bytes()
    pairs = [json.loads(line) for line in raw.splitlines()]
    prompts = {pair[side]["question"] for pair in pairs for side in ("present", "absent")}
    assert len(prompts) == 2 * len(pairs) == 72
    assert Counter(pair["target"] for pair in pairs) == {0: 18, 1: 18}
    for pair in pairs:
        assert len(pair["passages"]) == len(set(pair["passages"])) == 2
        assert pair["present"]["kind"] != pair["absent"]["kind"]
    for side in ("present", "absent"):
        kinds = ("person", "time", "place", "price", "material", "color")
        assert Counter(pair[side]["kind"] for pair in pairs) == dict.fromkeys(kinds, 6)
    hashes = {}
    result = judged_answer_types(hashes)
    assert hashes == {"pilot/answer-types.jsonl": hashlib.sha256(raw).hexdigest()}
    assert result["recognized"] == len(prompts)
    assert result["pairs"] == result["before"]["target"] == result["after"]["target_only"]
    assert result["after"]["false_reply"] == 0
    guide = (HERE / "README.md").read_text(encoding="utf-8")
    for key, label in (
        ("target", "Target shown"),
        ("target_only", "Only the target shown"),
        ("false_reply", "A note shown for the missing fact"),
    ):
        assert f"| {label} | {result['before'][key]} | {result['after'][key]} |" in guide


def test_a_gain_cannot_mask_a_lost_target_or_change_earlier_decisions() -> None:
    from eval.compare_notebooks import answer_changes

    gain = Result("control", ["loan"], [], [], ["loan"], 0.9, deferred=True, topic_supported=False)
    loss = Result("control", ["bag"], [], [], ["bag", "coat"], 0.8)
    old = [gain, loss]
    buttons = suggestion_changes(old)
    previous = evidence_changes(old, quantity=True)
    gain.answer = {"direct": ["loan"], "nearby": []}
    loss.answer = {"direct": [], "nearby": ["coat"]}
    assert gain.before_type_partial and not gain.partial
    assert loss.partial and not loss.before_type_partial
    assert buttons == suggestion_changes(old)
    assert previous == evidence_changes(old, quantity=True)
    changes = answer_changes(old)
    assert changes["promoted"] == changes["gained_targets"] == 1
    assert changes["lost_targets"] == changes["lost_at_1"] == changes["lost_expanded"] == 1


def test_answer_check_preserves_targets_on_both_recordings() -> None:
    from eval.replay_evidence import FOLDER, replay_answers

    guide = (FOLDER.parents[1] / "README.md").read_text(encoding="utf-8")
    for filename, host in (("pilot-quantities.json", "Xeon"), ("pilot-evidence.json", "EPYC")):
        report = replay_answers(FOLDER / filename)
        changes = report["answer_changes"]
        assert changes["prevented_false"] > 0 and changes["new_false"] == 0
        assert changes["lost_targets"] == changes["lost_at_1"] == changes["lost_expanded"] == 0
        for label, direct, expanded in (
            ("before", "before_type", "before_type_expanded"),
            ("after", "first_reply", "expanded"),
        ):
            first, opened = report[direct], report[expanded]
            assert first["all_expected_shown"] == first["multiple"] == opened["all_expected_shown"]
            single, absent = first["single"], first["absent"]
            total = single["queries"]
            shown = absent - first["empty_when_absent"]
            any_note = absent - opened["empty_when_absent"]
            line = (
                f"| {host}, {label} | {report['queries']} | {single['hits_at_1']}/{total} | "
                f"{single['hits_at_5']}/{total} | {opened['single']['hits_at_5']}/{total} | "
                f"{shown}/{absent} | {any_note}/{absent} |"
            )
            assert line in guide
        misses = report["missed_targets"]
        single = report["expanded"]["single"]
        assert (
            misses["in_hybrid"] + misses["component_only"] + misses["outside_both"]
            == single["queries"] - single["hits_at_5"]
        )
        if host == "Xeon":
            assert misses == {
                "in_hybrid": 0,
                "component_only": 7,
                "outside_both": 39,
                "paraphrases": 43,
            }
