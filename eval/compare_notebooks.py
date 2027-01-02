"""Compare the same five visible results per query, one synthetic archive at a time."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter_ns
from typing import TYPE_CHECKING

from ganjeh_core.search.answer_types import question_type, screen_answer
from ganjeh_core.search.evidence import screen_positions, suggestion_positions
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.scoring import ChunkHit, collapse_to_items, rrf_fuse, within_margin
from ganjeh_core.text import normalize

if TYPE_CHECKING:
    from ganjeh_core.providers.embeddings import EmbeddingProvider

HERE = Path(__file__).parent
PAIRED = ("contrasts", "subjects", "wording", "details", "quantities")


@dataclass
class Result:
    variant: str
    expected: list[str]
    keyword: list[str]
    vector: list[str]
    hybrid: list[str]
    best_cosine: float
    neighbors: list[float] | None = None
    deferred: bool | None = None
    topic_supported: bool | None = None
    wording: list[str] | None = None  # None: unchanged, []: opposite side only.
    evidence: list[str] | None = None  # Ordered subset, [] for suggestions only.
    quantity: list[str] | None = None
    suggestions: list[str] | None = None  # [] suppresses the button, not the first reply.
    answer: dict[str, list[str]] | None = None

    @property
    def before_topic(self) -> list[str]:
        return self.hybrid if self.topic_supported is False else self.before_wording

    @property
    def before_wording(self) -> list[str]:
        return [] if self.deferred else self.hybrid

    @property
    def before_evidence(self) -> list[str]:
        return self.before_wording if self.wording is None else self.wording

    @property
    def before_quantity(self) -> list[str]:
        return self.before_evidence if self.evidence is None else self.evidence

    @property
    def before_type(self) -> list[str]:
        return self.before_quantity if self.quantity is None else self.quantity

    @property
    def before_suggestions(self) -> list[str]:
        return self.quantity or self.evidence or self.wording or self.hybrid

    @property
    def before_type_expanded(self) -> list[str]:
        return self.before_suggestions if self.suggestions is None else self.suggestions

    @property
    def first_reply(self) -> list[str]:
        return self.before_type if self.answer is None else self.answer["direct"]

    @property
    def expanded(self) -> list[str]:
        if self.answer is None:
            return self.before_type_expanded
        return self.answer["direct"] or self.answer["nearby"]

    @property
    def partial(self) -> bool:
        if self.answer is not None:
            return bool(self.answer["nearby"])
        return self.before_type_partial

    @property
    def before_type_partial(self) -> bool:
        if self.suggestions == []:
            return False
        if self.quantity is not None:
            return not self.quantity
        if self.evidence is not None:
            return not self.evidence
        return self.topic_supported is False if self.wording is None else not self.wording

    def withhold(self, floor: float | None) -> bool:
        return (
            bool(self.hybrid)
            and not self.keyword
            and floor is not None
            and self.best_cosine < floor
        )

    def change(self) -> int:
        target = self.expected[0]
        return int(target in self.hybrid) - int(target in self.keyword)


def choose_floor(dev: list[Result]) -> float | None:
    gains = sum(row.change() == 1 for row in dev if row.variant == "paraphrase")
    best = None
    score = (0, 0)
    for step in range(101):
        floor = step / 100
        withheld = [row for row in dev if row.withhold(floor)]
        lost = [row for row in withheld if row.expected and row.expected[0] in row.hybrid]
        if len(lost) * 10 > gains or any(row.variant != "paraphrase" for row in lost):
            continue
        candidate = (sum(not row.expected for row in withheld), -len(lost))
        if candidate > score:
            best, score = floor, candidate
    return best


def paired_changes(rows: list[Result]) -> dict:
    # One paraphrase per target, compared with and without the vector branch.
    changes = [row.change() for row in rows if row.variant == "paraphrase"]
    rng = Random(0)
    draws = sorted(sum(rng.choices(changes, k=len(changes))) for _ in range(2000))
    return {
        "gained": changes.count(1),
        "lost": changes.count(-1),
        "net_hits_ci95": [draws[49], draws[1949]],
    }


def hits(ranks: list[int]) -> dict:
    # A zero rank is a miss, including a reply with no results.
    return {
        "queries": len(ranks),
        "hits_at_1": ranks.count(1),
        "hits_at_5": len(ranks) - ranks.count(0),
        "mrr_at_5": str(
            sum((Fraction(1, rank) for rank in ranks if rank), Fraction()) / len(ranks)
        ),
    }


def metrics(rows: list[Result], mode: str, floor: float | None = None) -> dict:
    paraphrases, controls = [], []
    absent = empty = multiple = complete = 0
    for row in rows:
        shown = [] if row.withhold(floor) else getattr(row, mode)
        if not row.expected:
            absent += 1
            empty += not shown
        elif len(row.expected) > 1:
            multiple += 1
            complete += set(row.expected) <= set(shown)
        else:
            target = row.expected[0]
            group = paraphrases if row.variant == "paraphrase" else controls
            group.append(shown.index(target) + 1 if target in shown else 0)
    return {
        "single": hits(paraphrases + controls),
        "paraphrase": hits(paraphrases),
        "controls": hits(controls),
        "absent": absent,
        "empty_when_absent": empty,
        "multiple": multiple,
        "all_expected_shown": complete,
    }


def evidence_changes(rows: list[Result], *, quantity: bool = False) -> dict[str, int]:
    lost = lost_first = expanded_lost = prevented = introduced = 0
    withheld = filtered = 0
    for row in rows:
        before, after = row.before_evidence, row.before_quantity
        expanded = row.wording or row.hybrid
        decision = row.evidence
        if quantity:
            before, after = row.before_quantity, row.before_type
            expanded = row.evidence or expanded
            decision = row.quantity
        targets = set(row.expected)
        lost += len(targets.intersection(before).difference(after))
        lost_first += bool(targets.intersection(before[:1]).difference(after[:1]))
        expanded_lost += len(targets.intersection(expanded).difference(decision or expanded))
        withheld += decision == []
        filtered += bool(decision)
        if not targets:
            prevented += bool(before) and not after
            introduced += not before and bool(after)
    return {
        "lost_targets": lost,
        "lost_at_1": lost_first,
        "lost_expanded": expanded_lost,
        "prevented_false": prevented,
        "new_false": introduced,
        "withheld": withheld,
        "filtered": filtered,
    }


def suggestion_changes(rows: list[Result]) -> dict[str, int]:
    buttons = remaining = absent = still_absent = 0
    found = lost = entries = kept = absent_entries = absent_kept = 0
    for row in rows:
        before, after = row.before_suggestions, row.before_type_expanded
        if row.before_type:
            if row.suggestions is not None or after != row.before_type:
                raise ValueError("A suggestion decision changed a direct reply")
            continue
        if after != [key for key in before if key in after]:
            raise ValueError("Suggestions must keep the original candidates and order")
        if not before:
            continue
        buttons += 1
        remaining += bool(after)
        entries += len(before)
        kept += len(after)
        if not row.expected:
            absent += 1
            still_absent += bool(after)
            absent_entries += len(before)
            absent_kept += len(after)
        targets = set(row.expected).intersection(before)
        found += len(targets)
        lost += len(targets.difference(after))
    return {
        "buttons_before": buttons,
        "buttons_after": remaining,
        "entries_before": entries,
        "entries_after": kept,
        "absent_buttons_before": absent,
        "absent_buttons_after": still_absent,
        "absent_entries_before": absent_entries,
        "absent_entries_after": absent_kept,
        "targets_before": found,
        "targets_after": found - lost,
        "lost_targets": lost,
    }


def answer_changes(rows: list[Result]) -> dict[str, int]:
    lost = first = expanded = gained = prevented = introduced = 0
    promoted = buttons = changed = 0
    for row in rows:
        before, after = row.before_type, row.first_reply
        prior, visible = row.before_type_expanded, row.expanded
        if row.answer is not None:
            if after and row.answer["nearby"]:
                raise ValueError("Cannot both cite and defer a passage")
            if not before and not (row.before_type_partial and len(prior) == 1 and after):
                raise ValueError("Only a single partial match can become direct")
            if visible != [key for key in prior if key in visible]:
                raise ValueError(
                    "Answer screening changed candidate order or restored a hidden note"
                )
        targets = set(row.expected)
        changed += before != after
        buttons += not before and bool(prior)
        promoted += not before and bool(after)
        lost += len(targets.intersection(before).difference(after))
        first += bool(targets.intersection(before[:1]).difference(after[:1]))
        expanded += len(targets.intersection(prior).difference(visible))
        gained += len(targets.intersection(after).difference(before))
        if not targets:
            prevented += bool(before) and not after
            introduced += not before and bool(after)
    return {
        "changed": changed,
        "buttons_before": buttons,
        "promoted": promoted,
        "lost_targets": lost,
        "lost_at_1": first,
        "lost_expanded": expanded,
        "gained_targets": gained,
        "prevented_false": prevented,
        "new_false": introduced,
    }


def judged_answer_types(hashes: dict[str, str]) -> dict:
    """Hold the two passages and their order fixed while the requested fact changes."""
    relative = "pilot/answer-types.jsonl"
    raw = (HERE / relative).read_bytes()
    hashes[relative] = hashlib.sha256(raw).hexdigest()
    pairs = recognized = 0
    counts = {key: {"target": 0, "target_only": 0, "false_reply": 0} for key in ("before", "after")}
    for line in raw.splitlines():
        case = json.loads(line)
        passages = case["passages"]
        target = case["target"]
        pairs += 1
        for side in ("present", "absent"):
            question = case[side]["question"]
            request = question_type(question)
            recognized += request is not None and request.kind == case[side]["kind"]
            details, screened = screen_positions(question, passages)
            all_ids = list(range(len(passages)))
            direct = all_ids if screened is None else screened
            candidates = direct or details or all_ids
            if not direct:
                kept = suggestion_positions(
                    question, [passages[i] for i in candidates], partial=True
                )
                candidates = [candidates[i] for i in kept]
            choice = screen_answer(question, [passages[i] for i in candidates], deferred=not direct)
            after = direct if choice is None else [candidates[i] for i in choice[0]]
            for key, ids in (("before", direct), ("after", after)):
                if side == "present":
                    counts[key]["target"] += target in ids
                    counts[key]["target_only"] += ids == [target]
                else:
                    counts[key]["false_reply"] += bool(ids)
    return {"pairs": pairs, "recognized": recognized, **counts}


def judged_suggestions(hashes: dict[str, str]) -> dict:
    """Judge fixed candidate lists, independently of whether E5 would show the button."""
    relative = "pilot/suggestions.jsonl"
    raw = (HERE / relative).read_bytes()
    hashes[relative] = hashlib.sha256(raw).hexdigest()
    before: Counter[str] = Counter()
    after: Counter[str] = Counter()
    total = empty = unhelpful = still_unhelpful = 0
    for line in raw.splitlines():
        case = json.loads(line)
        texts = [entry["text"] for entry in case["candidates"]]
        labels = [entry["label"] for entry in case["candidates"]]
        chosen = suggestion_positions(case["query"], texts, partial=case["partial"])
        assert chosen == sorted(set(chosen)) and set(chosen) <= set(range(len(texts)))
        total += 1
        empty += not chosen
        before.update(labels)
        after.update(labels[i] for i in chosen)
        if set(labels) == {"other"}:
            unhelpful += 1
            still_unhelpful += bool(chosen)
    return {
        "lists": total,
        "hidden": empty,
        "other_only_before": unhelpful,
        "other_only_after": still_unhelpful,
        "before": dict(before),
        "after": dict(after),
    }


def search_text(message: str) -> str:
    if message.startswith("/search "):
        return message.removeprefix("/search ").strip()
    if message.startswith(("?", "؟")):
        return normalize(message).lstrip("؟? ")
    raise ValueError(f"Not a search: {message}")


def load(split: str, hashes: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    folder = "pilot" if split == "pilot" else "notebooks"

    def read(name: str) -> list[dict]:
        relative = f"{folder}/{name}.jsonl"
        raw = (HERE / relative).read_bytes()
        hashes[relative] = hashlib.sha256(raw).hexdigest()
        rows = [json.loads(line) for line in raw.splitlines()]
        if split == "pilot" or split in PAIRED:
            return rows
        return [row for row in rows if row["split"] == split]

    if split in PAIRED:
        notes = read(split)
        searches = [
            {
                "input": row[kind],
                "variant": kind,
                "expected": [] if kind == "absent" else [row["id"]],
            }
            for row in notes
            for kind in ("paraphrase", "control", "absent")
        ]
    else:
        notes, searches = read("notes"), read("searches")
    docs = {row["id"]: normalize(row["text"]) for row in notes}
    assert len(docs) == len(notes) == len(set(docs.values()))
    assert len(searches) == len({search_text(row["input"]) for row in searches})
    assert all(set(row["expected"]) <= docs.keys() for row in searches)
    if split != "pilot":
        assert all(
            len(row["expected"]) == (0 if row["variant"] == "absent" else 1) for row in searches
        )
        for paraphrase in (True, False):
            targets = Counter(
                row["expected"][0]
                for row in searches
                if row["expected"] and (row["variant"] == "paraphrase") == paraphrase
            )
            assert targets == Counter(docs.keys())
    return docs, searches


def replay(
    index: MemoryIndex,
    docs: dict[str, str],
    searches: list[dict],
    *,
    on_demand: EmbeddingProvider | None = None,
) -> tuple[list[Result], dict]:
    labels = list(docs)
    start = perf_counter_ns()
    for item_id, text in enumerate(docs.values()):
        index.add(item_id, text)
    index_ms = (perf_counter_ns() - start) / 1_000_000
    if on_demand is not None:
        from ganjeh_worker import pilot_search  # noqa: PLC0415 - optional pilot worker

        passages = [pilot_search.Passage(c.chunk_id, c.item_id, c.text) for c in index.chunks]
        if (
            len(passages) > pilot_search.MAX_CHUNKS
            or sum(len(p.text) for p in passages) > pilot_search.MAX_CHARS
        ):
            raise ValueError("Notebook exceeds the pilot archive budget")

    def vectors(prompt: str) -> list[ChunkHit]:
        if on_demand is None:
            return index.vector(prompt)
        if len(prompt) > pilot_search.MAX_QUERY:
            raise ValueError("Query exceeds the pilot budget")
        return pilot_search.rank(on_demand, prompt, passages, pilot_search.MAX_CHUNKS, None)

    warmup = search_text(searches[0]["input"])
    index.keyword(warmup)
    vectors(warmup)

    def ranked(keyword: list[ChunkHit], vector: list[ChunkHit]) -> list[str]:
        result = rrf_fuse(keyword, vector, limit=5, vector_weight=index.vector_weight)
        return [labels[hit.item_id] for hit in result]

    rows, times = [], []
    for case in searches:
        prompt = search_text(case["input"])
        start = perf_counter_ns()
        keyword = index.keyword(prompt)
        lookup = is_lookup(prompt)
        topic_supported = None
        deferred = None
        wording = evidence = quantity = suggestions = answer = None
        if on_demand is None or lookup:
            raw = [] if lookup else vectors(prompt)
            hybrid = ranked(keyword, raw)
            if on_demand is not None:
                deferred = False
        else:
            raw, page, reviewed = pilot_search.search_with_wording(
                on_demand,
                prompt,
                keyword,
                passages,
                limit=5,
                weight=index.vector_weight,
                margin=index.vector_margin,
                floor=pilot_search.FALLBACK_FLOOR,
            )
            assert not (page.hits and page.suggestions)
            deferred = bool(page.suggestions)
            topic_supported = page.topic_supported
            hybrid = [labels[hit.item_id] for hit in page.hits or page.suggestions]
            if reviewed is not page:
                wording = [labels[hit.item_id] for hit in reviewed.hits]
            eligible, checked = pilot_search.review_evidence(prompt, keyword, passages, reviewed)
            if eligible is not reviewed:
                evidence = [labels[hit.item_id] for hit in eligible.hits]
            if checked is not eligible:
                quantity = [labels[hit.item_id] for hit in checked.hits]
            refined = pilot_search.refine_suggestions(prompt, passages, checked)
            if refined is not checked:
                suggestions = [labels[hit.item_id] for hit in refined.suggestions]
            final = pilot_search.check_answer_type(prompt, keyword, passages, refined)
            if final is not refined:
                answer = {
                    "direct": [labels[h.item_id] for h in final.hits],
                    "nearby": [labels[h.item_id] for h in final.suggestions],
                }
        times.append((perf_counter_ns() - start) / 1_000_000)
        if lookup:
            # Vector-only is a separate control, outside the timed hybrid lookup.
            raw = vectors(prompt)
        vector = within_margin(raw[:50], index.vector_margin) if on_demand else raw
        neighbors = None
        if on_demand is not None:
            neighbors = [hit.score for hit in collapse_to_items(raw)[:10]]
            assert hybrid == ranked(keyword, [] if lookup else vector)
        if not vector or not math.isfinite(vector[0].score):
            raise ValueError("Expected a finite nearest-neighbor score")
        result = Result(
            case["variant"],
            case["expected"],
            ranked(keyword, []),
            ranked([], vector),
            hybrid,
            vector[0].score,
            neighbors=neighbors,
            deferred=deferred,
            topic_supported=topic_supported,
            wording=wording,
            evidence=evidence,
            quantity=quantity,
            suggestions=suggestions,
            answer=answer,
        )
        if on_demand is not None:
            # Score the previous policy outside the timer, without a second document pass.
            prior = pilot_search.select_page(
                prompt,
                keyword,
                [] if lookup else raw,
                passages,
                limit=5,
                weight=index.vector_weight,
                margin=index.vector_margin,
                floor=pilot_search.FALLBACK_FLOOR,
            )
            assert [labels[h.item_id] for h in prior.hits] == result.before_topic
            assert [labels[h.item_id] for h in prior.hits or prior.suggestions] == hybrid
            if not lookup:
                assert [labels[h.item_id] for h in page.hits] == result.before_wording
                assert [labels[h.item_id] for h in reviewed.hits] == result.before_evidence
                assert [labels[h.item_id] for h in eligible.hits] == result.before_quantity
                assert [labels[h.item_id] for h in checked.hits] == result.before_type
                assert [
                    labels[h.item_id] for h in checked.hits or checked.suggestions
                ] == result.before_suggestions
                assert refined.hits == checked.hits and not (refined.hits and refined.suggestions)
                assert [
                    labels[h.item_id] for h in refined.hits or refined.suggestions
                ] == result.before_type_expanded
                assert (refined.topic_supported is False) == result.before_type_partial
                assert not (final.hits and final.suggestions)
                assert [labels[h.item_id] for h in final.hits] == result.first_reply
                assert [
                    labels[h.item_id] for h in final.hits or final.suggestions
                ] == result.expanded
                assert (final.topic_supported is False) == result.partial
        rows.append(result)
    return rows, {
        "index_ms": index_ms,
        "hybrid_ms_median": median(times),
        "hybrid_ms_p95": sorted(times)[math.ceil(0.95 * len(times)) - 1],
    }


def batch_probe(provider: EmbeddingProvider, passages: list[str]) -> dict[str, int]:
    # Move one passage across the boundary of every batch, then undo the permutation.
    original = provider.embed_documents(passages)
    shifted = provider.embed_documents(passages[1:] + passages[:1])
    restored = shifted[-1:] + shifted[:-1]
    changed = sum(a != b for a, b in zip(original, restored, strict=True))
    if len(original) != len(passages):
        raise ValueError("Missing document vectors")
    return {"passages": len(passages), "changed": changed}


def notebook_report(
    provider: EmbeddingProvider,
    weight: float,
    margin: float | None,
    rankings_path: Path,
    *,
    on_demand: bool = False,
) -> dict:
    hashes: dict[str, str] = {}
    rankings, summary = {}, {}
    floor = development_floor = None
    if on_demand:
        from ganjeh_worker.pilot_search import FALLBACK_FLOOR  # noqa: PLC0415

        floor = FALLBACK_FLOOR
    splits = ["dev", "test", "pilot"]
    if on_demand:
        splits.extend(PAIRED)
        summary["judged_suggestions"] = judged_suggestions(hashes)
        summary["judged_answer_types"] = judged_answer_types(hashes)
    for split in splits:
        docs, searches = load(split, hashes)
        index = MemoryIndex(
            None if on_demand else provider, vector_weight=weight, vector_margin=margin
        )
        rows, timings = replay(index, docs, searches, on_demand=provider if on_demand else None)
        if split == "dev":
            development_floor = choose_floor(rows)
            if not on_demand:
                floor = development_floor
        rankings[split] = [
            {key: value for key, value in asdict(row).items() if value is not None} for row in rows
        ]
        summary[split] = {
            "documents": len(docs),
            "queries": len(rows),
            **timings,
            "paraphrase_vs_keyword": paired_changes(rows),
            "keyword": metrics(rows, "keyword"),
            "vector": metrics(rows, "vector"),
            "hybrid": metrics(rows, "hybrid"),
            "guarded": metrics(rows, "hybrid", floor),
        }
        if on_demand:
            summary[split]["batch_probe"] = batch_probe(provider, [c.text for c in index.chunks])
            summary[split]["before_topic"] = metrics(rows, "before_topic")
            summary[split]["before_wording"] = metrics(rows, "before_wording")
            summary[split]["before_evidence"] = metrics(rows, "before_evidence")
            summary[split]["evidence_changes"] = evidence_changes(rows)
            summary[split]["before_quantity"] = metrics(rows, "before_quantity")
            summary[split]["quantity_changes"] = evidence_changes(rows, quantity=True)
            summary[split]["before_type"] = metrics(rows, "before_type")
            summary[split]["before_type_expanded"] = metrics(rows, "before_type_expanded")
            summary[split]["answer_changes"] = answer_changes(rows)
            summary[split]["first_reply"] = metrics(rows, "first_reply")
            summary[split]["before_suggestions"] = metrics(rows, "before_suggestions")
            summary[split]["suggestion_changes"] = suggestion_changes(rows)
            summary[split]["expanded"] = metrics(rows, "expanded")
            summary[split]["wording_matches"] = sum(bool(row.wording) for row in rows)
            summary[split]["opposite_side"] = sum(row.wording == [] for row in rows)
            summary[split]["topic_checks"] = sum(row.topic_supported is not None for row in rows)
            summary[split]["topic_deferrals"] = sum(row.topic_supported is False for row in rows)
            summary[split]["suggestion_buttons"] = sum(
                not row.first_reply and bool(row.expanded) for row in rows
            )
    raw = (json.dumps(rankings, allow_nan=False) + "\n").encode()
    rankings_path.write_bytes(raw)
    return {
        "benchmark": "ganjeh-fa-notebooks v1",
        "data": "Synthetic, single author. Separate archives. Pilot previously examined.",
        "sha256": hashes,
        "rankings_sha256": hashlib.sha256(raw).hexdigest(),
        "configured_weight": weight,
        "vector_margin": margin,
        "fallback_floor": floor,
        "development_floor": development_floor,
        **summary,
    }
