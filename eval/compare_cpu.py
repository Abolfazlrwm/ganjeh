"""Compare two pilot recordings without loading the model or contacting a bot."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from eval.compare_notebooks import PAIRED, Result, load, metrics

SPLITS = ("dev", "test", "pilot", *PAIRED)
FIXED = (
    "benchmark",
    "sha256",
    "embedder",
    "model",
    "model_revision",
    "graph_sha256",
    "identifier_policy",
    "configured_weight",
    "vector_margin",
    "fallback_floor",
    "screening",
    "python",
    "fastembed",
    "onnxruntime",
    "numpy",
    "tokenizers",
    "threads",
)


def read_run(path: Path) -> tuple[dict, dict[str, list[Result]]]:
    report = json.loads(path.read_bytes())
    raw = path.with_suffix(".rankings.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != report["rankings_sha256"]:
        raise ValueError(f"Rankings do not match {path}")
    records = json.loads(raw)
    if set(records) != set(SPLITS):
        raise ValueError("Expected every pilot notebook")
    hashes: dict[str, str] = {}
    groups = {}
    for split in SPLITS:
        docs, cases = load(split, hashes)
        section = report[split]
        if len(docs) != section["documents"] or len(cases) != section["queries"]:
            raise ValueError(f"Wrong notebook size: {split}")
        rows = [Result(**entry) for entry in records[split]]
        for case, row in zip(cases, rows, strict=True):
            if (row.variant, row.expected) != (case["variant"], case["expected"]):
                raise ValueError(f"Different query order or target: {split}")
            if (
                not isinstance(row.deferred, bool)
                or not row.neighbors
                or len(row.neighbors) != report["screening"]["neighbors"]
                or not all(map(math.isfinite, row.neighbors))
                or row.neighbors != sorted(row.neighbors, reverse=True)
                or row.best_cosine != row.neighbors[0]
            ):
                raise ValueError(f"Missing pilot scores: {split}")
            for ids in (row.keyword, row.vector, row.hybrid, row.first_reply, row.expanded):
                if len(ids) > 5 or len(ids) != len(set(ids)) or not set(ids) <= docs.keys():
                    raise ValueError(f"Invalid ranking: {split}")
        for mode in ("first_reply", "expanded"):
            if metrics(rows, mode) != section[mode]:
                raise ValueError(f"Recorded metrics disagree with {split}/{mode}")
        groups[split] = rows
    if hashes != report["sha256"]:
        raise ValueError("Different notebook inputs")
    return report, groups


def differences(left: list[Result], right: list[Result]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for a, b in zip(left, right, strict=True):
        if (a.variant, a.expected) != (b.variant, b.expected):
            raise ValueError("Cannot compare different queries")
        before, after = a.first_reply, b.first_reply
        counts["queries"] += 1
        counts["neighbor_scores"] += a.neighbors != b.neighbors
        counts["keyword"] += a.keyword != b.keyword
        counts["vector"] += a.vector != b.vector
        counts["before_wording"] += (a.hybrid, a.deferred) != (b.hybrid, b.deferred)
        counts["first_reply"] += before != after
        counts["top_one"] += before[:1] != after[:1]
        counts["answer_decision"] += bool(before) != bool(after)
        counts["expanded"] += a.expanded != b.expanded
        counts["any_visible"] += (before, a.expanded, a.partial) != (after, b.expanded, b.partial)
        expected = set(a.expected)
        counts["gained_targets"] += len(expected.intersection(after).difference(before))
        counts["lost_targets"] += len(expected.intersection(before).difference(after))
        counts["new_false"] += not expected and not before and bool(after)
        counts["avoided_false"] += not expected and bool(before) and not after
    return counts


def compare(left: Path, right: Path, *, control: bool = False) -> dict:
    old, a = read_run(left)
    new, b = read_run(right)
    fixed = FIXED
    if control:
        fixed += ("cpu", "cpu_flags", "commit", "run_id", "run_attempt")
        if (
            old.get("cpu_policy") != "legacy"
            or old["batch_size"] != 8
            or old["x64_quant_precision"] is not False
            or new.get("cpu_policy") != "native-vnni-or-precise"
        ):
            raise ValueError("Expected the original CPU settings first and the pilot second")
    else:
        fixed += ("batch_size", "cpu_policy")
        if (old["run_id"], old.get("run_attempt")) == (new["run_id"], new.get("run_attempt")):
            raise ValueError("Expected independent runs")
    for field in fixed:
        if field not in old or field not in new or old[field] != new[field]:
            raise ValueError(f"Incompatible runs: {field}")
    groups = {name: differences(a[name], b[name]) for name in SPLITS}
    totals: Counter[str] = Counter()
    for counts in groups.values():
        totals.update(counts)
    return {
        "runs": [
            {key: report[key] for key in ("run_id", "cpu", "batch_size", "x64_quant_precision")}
            for report in (old, new)
        ],
        "totals": totals,
        "notebooks": groups,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--control", action="store_true", help="Compare modes on the same runner")
    parser.add_argument("--require-identical-replies", action="store_true")
    args = parser.parse_args()
    report = compare(args.left, args.right, control=args.control)
    print(json.dumps(report, indent=2))
    if args.require_identical_replies and report["totals"]["any_visible"]:
        raise SystemExit("Pilot replies differ")


if __name__ == "__main__":
    main()
