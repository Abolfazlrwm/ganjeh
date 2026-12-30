"""Keep the published retrieval counts tied to the frozen synthetic benchmark."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ganjeh_core.text import to_ascii_digits

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "eval"


def test_reports_use_the_same_data_and_count_every_test_query() -> None:
    checksums = {
        name: hashlib.sha256((EVAL / "data" / name).read_bytes()).hexdigest()
        for name in ("corpus.jsonl", "queries.jsonl")
    }
    queries = (EVAL / "data" / "queries.jsonl").read_text(encoding="utf-8").splitlines()
    targets = [int(json.loads(line)["expected"].split("-")[1]) for line in queries]
    dev = sum(target % 2 for target in targets)
    for model in ("multilingual-e5-small", "multilingual-e5-base", "bge-m3"):
        report = json.loads((EVAL / "results" / f"v2-{model}.json").read_bytes())
        assert report["sha256"] == checksums
        assert report["dev_queries"] == dev
        assert report["test_queries"] == len(targets) - dev
        for result in [*report["test"].values(), report["configured_test"]]:
            assert result["queries"] == report["test_queries"]
            assert result["recall@5"] == result["hits@5"] / result["queries"]


def test_readme_tables_match_the_linked_report() -> None:
    report_path = "eval/results/v2-multilingual-e5-base.json"
    report = json.loads((ROOT / report_path).read_bytes())
    assert report["embedder"] == "local:intfloat/multilingual-e5-base"
    assert report["configured_weight"] == 5
    assert report["vector_margin"] == 0.03
    rows = report["test"]["keyword"], report["test"]["vector"], report["configured_test"]
    expected = [(str(row["hits@5"]), str(row["queries"])) for row in rows]
    for name in ("README.md", "README.fa.md"):
        content = to_ascii_digits((ROOT / name).read_text(encoding="utf-8"))
        assert report_path in content
        counts = re.findall(r"\| (\d+)(?:/| از )(\d+) \|", content)
        assert counts == expected
