"""Fail CI when search quality regresses below a floor."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

KEYWORD = "ganjeh keyword (BM25, Persian normalization)"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--min-recall5", type=float, required=True)
    args = parser.parse_args()
    report = json.loads(args.report.read_text("utf-8"))
    run = next(r for r in report["runs"] if r["name"] == KEYWORD)
    value = run["recall@5"]["mean"]
    print(f"keyword Recall@5 = {value} (floor {args.min_recall5})")
    if value < args.min_recall5:
        sys.exit(1)


if __name__ == "__main__":
    main()
