"""Check pilot replies on the recorded candidates without loading E5 or a bot."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from eval.compare_cpu import read_run
from eval.compare_notebooks import HERE, Result, evidence_changes, load, metrics, search_text
from ganjeh_core.search.evidence import detail_positions, screen_positions
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import MemoryIndex

FOLDER = HERE / "results" / "notebooks"


def replay(split: str, rows: list[Result], *, quantities: bool = False) -> list[Result]:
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
        if before and not is_lookup(query) and not any(hit.exact for hit in keyword):
            texts = [notes[key] for key in before]
            if quantities:
                details, positions = screen_positions(query, texts)
            else:
                details = positions = detail_positions(query, texts)
            if details is not None:
                prior = [before[pos] for pos in details]
            if positions is not None:
                after = [before[pos] for pos in positions]
        checked.append(
            replace(
                row,
                evidence=prior if prior != before else None,
                quantity=after if after != prior else None,
            )
        )
    return checked


def verify(path: Path) -> dict[str, list[Result]]:
    report, groups = read_run(path)
    quantities = "before_quantity" in report["screening"]
    for split, rows in groups.items():
        replayed = replay(split, rows, quantities=quantities)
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--quantities", action="store_true", help="Replay the later measurement check"
    )
    filename = "pilot-quantities.json" if parser.parse_args().quantities else "pilot-evidence.json"
    print(json.dumps(totals(verify(FOLDER / filename)), indent=2))
