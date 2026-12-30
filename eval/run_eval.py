"""Evaluate Ganjeh retrieval on the frozen Persian benchmark.

Metrics per (embedder, mode): Recall@1/5/10 and MRR@10 with 95% bootstrap
confidence intervals (persianeval.harness.bootstrap), a breakdown by query
variant, and a paired permutation test of hybrid vs keyword.

Examples:
    uv run --group eval python eval/run_eval.py --embedder hash
    uv run --group eval python eval/run_eval.py --finglish --embedder none --embedder hash
    uv run --group eval python eval/run_eval.py --finglish --english --embedder none --embedder hash
    uv run --group eval python eval/run_eval.py --embedder local:intfloat/multilingual-e5-small
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from persianeval.harness.bootstrap import bootstrap_ci, permutation_paired_p

from ganjeh_core.config import DEFAULT_VECTOR_MARGIN, DEFAULT_VECTOR_WEIGHT
from ganjeh_core.providers.embeddings import EmbeddingProvider, FastEmbedProvider, HashEmbedding
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.scoring import K1, B, idf

HERE = Path(__file__).parent
DATA = HERE / "data"
K_VALUES = (1, 5, 10)
BENCHMARK = "ganjeh-fa-retrieval v2"


def dataset_hashes(*names: str) -> dict[str, str]:
    return {name: hashlib.sha256((DATA / name).read_bytes()).hexdigest() for name in names}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


class NaiveIndex:
    """Baseline: BM25 over raw whitespace tokens — no Persian normalization at all."""

    def __init__(self) -> None:
        self.docs: list[tuple[int, Counter[str]]] = []

    def add(self, item_id: int, text: str) -> None:
        self.docs.append((item_id, Counter(text.lower().split())))

    def ranking(self, query: str) -> list[int]:
        n = len(self.docs)
        avg = sum(sum(t.values()) for _, t in self.docs) / n
        df = Counter(term for _, terms in self.docs for term in terms)
        scores: dict[int, float] = defaultdict(float)
        for term in set(query.lower().split()):
            for item_id, terms in self.docs:
                if term in terms:
                    tf, length = terms[term], sum(terms.values())
                    norm = 1 - B + B * length / avg
                    scores[item_id] += idf(n, df[term]) * tf * (K1 + 1) / (tf + K1 * norm)
        return sorted(scores, key=lambda i: (-scores[i], i))[:10]


@dataclass
class Result:
    name: str
    ranks: list[int | None]  # 1-based rank of the expected item, None if not in top 10
    variants: list[str]
    seconds: float

    def recall(self, k: int, subset: str | None = None) -> list[float]:
        return [
            1.0 if r is not None and r <= k else 0.0
            for r, v in zip(self.ranks, self.variants, strict=True)
            if subset is None or v == subset
        ]

    def rr(self, subset: str | None = None) -> list[float]:
        return [
            1.0 / r if r is not None else 0.0
            for r, v in zip(self.ranks, self.variants, strict=True)
            if subset is None or v == subset
        ]


def summarize(result: Result) -> dict[str, Any]:
    out: dict[str, Any] = {"name": result.name, "seconds": round(result.seconds, 2)}
    for k in K_VALUES:
        scores = result.recall(k)
        low, high = bootstrap_ci(scores, seed=0)
        out[f"recall@{k}"] = {"mean": sum(scores) / len(scores), "ci95": [low, high]}
    rr = result.rr()
    low, high = bootstrap_ci(rr, seed=0)
    out["mrr@10"] = {"mean": sum(rr) / len(rr), "ci95": [low, high]}
    out["by_variant"] = {
        variant: {
            "n": len(result.recall(5, variant)),
            "recall@5": sum(result.recall(5, variant)) / len(result.recall(5, variant)),
            "mrr@10": sum(result.rr(variant)) / len(result.rr(variant)),
        }
        for variant in sorted(set(result.variants))
    }
    return out


def build_embedder(spec: str) -> EmbeddingProvider | None:
    if spec == "none":
        return None
    if spec == "hash":
        return HashEmbedding()
    if spec.startswith("local:"):
        return FastEmbedProvider(spec.removeprefix("local:"))
    raise SystemExit(f"unknown embedder {spec}")


def evaluate(
    embedder_spec: str,
    corpus: list[dict[str, Any]],
    queries: list[dict[str, Any]],
    *,
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
    vector_margin: float | None = DEFAULT_VECTOR_MARGIN,
) -> list[Result]:
    ids = {row["id"]: index for index, row in enumerate(corpus)}
    variants = [q["metadata"]["variant"] for q in queries]
    expected = [ids[q["expected"]] for q in queries]

    def rank_of(ranking: list[int], target: int) -> int | None:
        return ranking.index(target) + 1 if target in ranking else None

    results: list[Result] = []
    if embedder_spec == "none":
        naive = NaiveIndex()
        for row in corpus:
            naive.add(ids[row["id"]], row["text"])
        start = time.perf_counter()
        ranks = [
            rank_of(naive.ranking(q["prompt"]), e) for q, e in zip(queries, expected, strict=True)
        ]
        results.append(
            Result(
                "baseline: BM25 without Persian normalization",
                ranks,
                variants,
                time.perf_counter() - start,
            )
        )

    embedder = build_embedder(embedder_spec)
    index = MemoryIndex(embedder, vector_weight=vector_weight, vector_margin=vector_margin)
    start = time.perf_counter()
    for row in corpus:
        index.add(ids[row["id"]], row["text"])
    index_seconds = time.perf_counter() - start
    modes = ["keyword"] if embedder is None else ["keyword", "vector", "hybrid"]
    for mode in modes:
        start = time.perf_counter()
        ranks = [
            rank_of([hit.item_id for hit in index.search(q["prompt"], limit=10, mode=mode)], e)
            for q, e in zip(queries, expected, strict=True)
        ]
        label = (
            "ganjeh keyword (BM25, Persian normalization)"
            if mode == "keyword"
            else f"ganjeh {mode} [{embedder_spec}]"
        )
        results.append(
            Result(
                label,
                ranks,
                variants,
                time.perf_counter() - start + (index_seconds if mode != "keyword" else 0),
            )
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedder", action="append", help="none | hash | local:<model>")
    parser.add_argument("--out", type=Path, default=HERE / "results" / "latest.json")
    parser.add_argument("--finglish", action="store_true", help="include the Finglish query set")
    parser.add_argument(
        "--english", action="store_true", help="include the English (cross-lingual) query set"
    )
    parser.add_argument("--vector-weight", type=float, default=DEFAULT_VECTOR_WEIGHT)
    parser.add_argument("--vector-margin", type=float, default=DEFAULT_VECTOR_MARGIN)
    args = parser.parse_args()
    corpus = load_jsonl(DATA / "corpus.jsonl")
    query_files = ["queries.jsonl"]
    if args.finglish:
        query_files.append("finglish.jsonl")
    if args.english:
        query_files.append("english.jsonl")
    queries = [q for name in query_files for q in load_jsonl(DATA / name)]
    report: dict[str, Any] = {
        "benchmark": BENCHMARK,
        "data": "Synthetic only; original single-author queries and a contributed extension.",
        "sha256": dataset_hashes("corpus.jsonl", *query_files),
        "vector_weight": args.vector_weight,
        "vector_margin": args.vector_margin,
        "documents": len(corpus),
        "queries": len(queries),
        "variants": dict(Counter(q["metadata"]["variant"] for q in queries)),
        "python": platform.python_version(),
        "runs": [],
    }
    all_results: dict[str, Result] = {}
    for spec in args.embedder or ["none", "hash"]:
        for result in evaluate(
            spec,
            corpus,
            queries,
            vector_weight=args.vector_weight,
            vector_margin=args.vector_margin,
        ):
            if result.name in all_results:
                continue
            all_results[result.name] = result
            report["runs"].append(summarize(result))
            row = report["runs"][-1]
            print(
                f"{result.name:60s} R@1 {row['recall@1']['mean']:.3f}  R@5 {row['recall@5']['mean']:.3f}"
                f"  R@10 {row['recall@10']['mean']:.3f}  MRR {row['mrr@10']['mean']:.3f}"
            )
    keyword = all_results.get("ganjeh keyword (BM25, Persian normalization)")
    comparisons = []
    for name, result in all_results.items():
        if keyword is not None and name.startswith("ganjeh hybrid"):
            p = permutation_paired_p(result.rr(), keyword.rr(), seed=0)
            comparisons.append({"a": name, "b": keyword.name, "metric": "mrr@10", "p_value": p})
            print(f"paired permutation p (MRR, {name} vs keyword): {p:.4f}")
    report["comparisons"] = comparisons
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
