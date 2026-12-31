"""Replay a narrower decision on the recorded qualifier probes, without a model."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from eval.compare_notebooks import HERE, Result, load, metrics, search_text
from ganjeh_core.search.chunking import chunk_text
from ganjeh_core.search.topics import competing_topic


def replay_topics() -> dict[str, list[Result]]:
    folder = HERE / "results" / "notebooks"
    report = json.loads((folder / "pilot-qualifiers.json").read_bytes())
    raw = (folder / "pilot-qualifiers.rankings.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == report["rankings_sha256"]
    hashes: dict[str, str] = {}
    replayed = {}
    for split, records in json.loads(raw).items():
        docs, queries = load(split, hashes)
        # The recording identifies notes, not chunks. This is only valid for short notes.
        assert all(chunk_text(body) == [body] for body in docs.values())
        rows = []
        for case, record in zip(queries, records, strict=True):
            row = Result(**record)
            assert row.expected == case["expected"] and row.variant == case["variant"]
            if row.topic_supported is not None:
                first, *rest = row.hybrid
                topic = competing_topic(
                    search_text(case["input"]), docs[first], [docs[key] for key in rest]
                )
                if topic is None:
                    # No longer eligible: restore the original immediate list, not a new ranking.
                    row = replace(row, deferred=False, topic_supported=None)
            rows.append(row)
        replayed[split] = rows
    assert hashes == report["sha256"]
    return replayed


if __name__ == "__main__":
    counts = {}
    for split, rows in replay_topics().items():
        counts[split] = {
            mode: metrics(rows, mode) for mode in ("before_topic", "first_reply", "hybrid")
        }
        counts[split]["topic_checks"] = sum(row.topic_supported is not None for row in rows)
        counts[split]["topic_deferrals"] = sum(row.topic_supported is False for row in rows)
    print(json.dumps(counts, indent=2))
