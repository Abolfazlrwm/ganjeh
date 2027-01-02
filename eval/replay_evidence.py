"""Check pilot replies on the recorded candidates without loading E5 or a bot."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from eval.compare_cpu import read_run
from eval.compare_notebooks import (
    HERE,
    Result,
    answer_changes,
    evidence_changes,
    judged_answer_types,
    judged_suggestions,
    load,
    metrics,
    search_text,
    suggestion_changes,
)
from ganjeh_core.search.answer_types import screen_answer
from ganjeh_core.search.evidence import detail_positions, screen_positions, suggestion_positions
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import MemoryIndex

FOLDER = HERE / "results" / "notebooks"


def replay(
    split: str,
    rows: list[Result],
    *,
    quantities: bool = False,
    suggestions: bool = False,
    answer_types: bool = False,
) -> list[Result]:
    if answer_types and not (quantities and suggestions):
        raise ValueError("Answer screening needs both measurement and shortlist decisions")
    notes, cases = load(split, {})
    labels = list(notes)
    index = MemoryIndex(None)
    for i, text in enumerate(notes.values()):
        index.add(i, text)
    # The reports identify notes. A note with multiple chunks would be ambiguous.
    if [chunk.text for chunk in index.chunks] != list(notes.values()):
        raise ValueError(f"Need one complete passage per note: {split}")
    checked = []
    for i, (case, row) in enumerate(zip(cases, rows, strict=True)):
        query = search_text(case["input"])
        keyword = index.keyword(query)
        if [labels[hit.item_id] for hit in keyword[:5]] != row.keyword:
            raise ValueError(f"Keyword ranking changed: {split}/{i}")
        before = row.before_evidence
        prior = after = before
        exact = is_lookup(query) or any(hit.exact for hit in keyword)
        if before and not exact:
            texts = [notes[key] for key in before]
            if quantities:
                details, positions = screen_positions(query, texts)
            else:
                details = positions = detail_positions(query, texts)
            if details is not None:
                prior = [before[pos] for pos in details]
            if positions is not None:
                after = [before[pos] for pos in positions]
        result = replace(
            row,
            evidence=prior if prior != before else None,
            quantity=after if after != prior else None,
            suggestions=None,
            answer=None,
        )
        if suggestions and not result.before_type and result.before_suggestions:
            candidates = result.before_suggestions
            texts = [notes[key] for key in candidates]
            positions = suggestion_positions(query, texts, partial=result.partial)
            if len(positions) != len(candidates):
                result.suggestions = [candidates[pos] for pos in positions]
        candidates = result.before_type_expanded
        if (
            answer_types
            and not exact
            and candidates
            and (result.before_type or result.before_type_partial)
        ):
            choice = screen_answer(
                query, [notes[k] for k in candidates], deferred=not result.before_type
            )
            if choice is not None:
                direct, nearby = choice
                result.answer = {
                    "direct": [candidates[pos] for pos in direct],
                    "nearby": [candidates[pos] for pos in nearby],
                }
        checked.append(result)
    return checked


def verify(path: Path) -> dict[str, list[Result]]:
    report, groups = read_run(path)
    quantities = "before_quantity" in report["screening"]
    suggestions = "before_suggestions" in report["screening"]
    answer_types = "before_type" in report["screening"]
    if answer_types and judged_answer_types({}) != report["judged_answer_types"]:
        raise ValueError("Different decisions on the paired fact questions")
    if suggestions and judged_suggestions({}) != report["judged_suggestions"]:
        raise ValueError("Different results on the fixed suggestion lists")
    for split, rows in groups.items():
        replayed = replay(
            split, rows, quantities=quantities, suggestions=suggestions, answer_types=answer_types
        )
        for i, (record, checked) in enumerate(zip(rows, replayed, strict=True)):
            if record != checked:
                raise ValueError(f"Evidence decision changed: {split}/{i}")
        section = report[split]
        if metrics(rows, "before_evidence") != section["before_evidence"]:
            raise ValueError(f"Incorrect baseline: {split}")
        if evidence_changes(rows) != section["evidence_changes"]:
            raise ValueError(f"Incorrect paired counts: {split}")
        if quantities:
            if metrics(rows, "before_quantity") != section["before_quantity"]:
                raise ValueError(f"Incorrect quantity baseline: {split}")
            if evidence_changes(rows, quantity=True) != section["quantity_changes"]:
                raise ValueError(f"Incorrect quantity counts: {split}")
        if suggestions:
            if metrics(rows, "before_suggestions") != section["before_suggestions"]:
                raise ValueError(f"Incorrect button baseline: {split}")
            if suggestion_changes(rows) != section["suggestion_changes"]:
                raise ValueError(f"Incorrect button counts: {split}")
            buttons = sum(not row.first_reply and bool(row.expanded) for row in rows)
            if buttons != section["suggestion_buttons"]:
                raise ValueError(f"Incorrect number of buttons: {split}")
        if answer_types:
            for mode in ("before_type", "before_type_expanded"):
                if metrics(rows, mode) != section[mode]:
                    raise ValueError(f"Incorrect answer baseline: {split}/{mode}")
            if answer_changes(rows) != section["answer_changes"]:
                raise ValueError(f"Incorrect answer counts: {split}")
    return groups


def totals(groups: dict[str, list[Result]]) -> dict:
    quantities = "quantities" in groups
    newest = "quantities" if quantities else "details"
    baseline = "before_quantity" if quantities else "before_evidence"
    earlier = [row for name, records in groups.items() if name != newest for row in records]
    sample = groups[newest]
    counts = {}
    for name, rows in (("earlier", earlier), (newest, sample), ("all", earlier + sample)):
        counts[name] = {mode: metrics(rows, mode) for mode in (baseline, "first_reply", "expanded")}
        key = "quantity_changes" if quantities else "evidence_changes"
        counts[name][key] = evidence_changes(rows, quantity=quantities)
    return counts


def button_totals(groups: dict[str, list[Result]]) -> dict:
    rows = [row for records in groups.values() for row in records]
    return {
        "first_reply": metrics(rows, "first_reply"),
        "before_suggestions": metrics(rows, "before_suggestions"),
        "expanded": metrics(rows, "expanded"),
        "suggestion_changes": suggestion_changes(rows),
        "judged_suggestions": judged_suggestions({}),
    }


def replay_buttons(path: Path) -> dict:
    groups = verify(path)
    current = {
        name: replay(name, rows, quantities=True, suggestions=True) for name, rows in groups.items()
    }
    return button_totals(current)


def missed_targets(rows: list[Result]) -> dict[str, int]:
    """Locate single-target misses after opening every remaining suggestion button."""
    hybrid = component = neither = paraphrases = 0
    for row in rows:
        if len(row.expected) != 1 or row.expected[0] in row.expanded:
            continue
        target = row.expected[0]
        paraphrases += row.variant == "paraphrase"
        if target in row.hybrid:
            hybrid += 1
        elif target in row.keyword or target in row.vector:
            component += 1
        else:
            neither += 1
    return {
        "in_hybrid": hybrid,
        "component_only": component,
        "outside_both": neither,
        "paraphrases": paraphrases,
    }


def replay_answers(path: Path) -> dict:
    rows = [
        row
        for split, prior in verify(path).items()
        for row in replay(split, prior, quantities=True, suggestions=True, answer_types=True)
    ]
    modes = ("before_type", "first_reply", "before_type_expanded", "expanded")
    return {
        "queries": len(rows),
        **{mode: metrics(rows, mode) for mode in modes},
        "answer_changes": answer_changes(rows),
        "missed_targets": missed_targets(rows),
        "judged_answer_types": judged_answer_types({}),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument("--quantities", action="store_true", help="Replay the measurement check")
    stages.add_argument(
        "--suggestions",
        type=Path,
        nargs="?",
        const=FOLDER / "pilot-quantities.json",
        metavar="REPORT",
        help="Apply the current shortlist rule to a recording, using the same ranked passages",
    )
    stages.add_argument(
        "--answer-types",
        type=Path,
        nargs="?",
        const=FOLDER / "pilot-quantities.json",
        metavar="REPORT",
        help="Compare direct answers and optional suggestions on the same recorded candidates",
    )
    args = parser.parse_args()
    if args.answer_types:
        counts = replay_answers(args.answer_types)
    elif args.suggestions:
        counts = replay_buttons(args.suggestions)
    else:
        filename = "pilot-quantities.json" if args.quantities else "pilot-evidence.json"
        counts = totals(verify(FOLDER / filename))
    print(json.dumps(counts, indent=2))
