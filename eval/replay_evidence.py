"""Check pilot replies on the recorded candidates without loading E5 or a bot."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from eval.compare_cpu import read_run
from eval.compare_notebooks import HERE, Result, evidence_changes, load, metrics, search_text
from ganjeh_core.search.evidence import supported_positions
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import MemoryIndex

FOLDER = HERE / "results" / "notebooks"
MODES = ("before_evidence", "first_reply", "expanded")


def replay(split: str, rows: list[Result]) -> list[Result]:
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
        after = before
        if before and not is_lookup(query) and not any(hit.exact for hit in keyword):
            positions = supported_positions(query, [notes[key] for key in before])
            if positions is not None:
                after = [before[pos] for pos in positions]
        checked.append(replace(row, evidence=after if after != before else None))
    return checked


def verify(path: Path) -> dict[str, list[Result]]:
    report, groups = read_run(path)
    for split, rows in groups.items():
        for i, (record, checked) in enumerate(zip(rows, replay(split, rows), strict=True)):
            if record != checked:
                raise ValueError(f"Evidence decision changed: {split}/{i}")
        section = report[split]
        if metrics(rows, "before_evidence") != section["before_evidence"]:
            raise ValueError(f"Incorrect baseline: {split}")
        if evidence_changes(rows) != section["evidence_changes"]:
            raise ValueError(f"Incorrect paired counts: {split}")
    return groups


def totals(groups: dict[str, list[Result]]) -> dict:
    earlier = [row for name, records in groups.items() if name != "details" for row in records]
    details = groups["details"]
    counts = {}
    for name, rows in (("earlier", earlier), ("details", details), ("all", earlier + details)):
        counts[name] = {mode: metrics(rows, mode) for mode in MODES}
        counts[name]["evidence_changes"] = evidence_changes(rows)
    return counts


if __name__ == "__main__":
    print(json.dumps(totals(verify(FOLDER / "pilot-evidence.json")), indent=2))
