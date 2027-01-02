"""Compare pinned embedding models on the v2 benchmark or isolated notebooks."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import time
from collections import defaultdict
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from random import Random
from statistics import mean, median

from compare_notebooks import notebook_report
from run_eval import BENCHMARK, DATA, build_embedder, dataset_hashes, load_jsonl

from ganjeh_core.config import DEFAULT_VECTOR_MARGIN, DEFAULT_VECTOR_WEIGHT
from ganjeh_core.providers.embeddings import EmbeddingProvider, FastEmbedProvider
from ganjeh_core.search.identifiers import is_lookup
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.scoring import ChunkHit, rrf_fuse

WEIGHTS = (0.5, 1.0, 1.5, 2.0, 3.0, 5.0)


@dataclass
class Ranking:
    target: int
    keyword: list[ChunkHit]
    vector: list[ChunkHit]
    lookup: bool

    def rank(self, weight: float, mode: str = "hybrid") -> int | None:
        if self.lookup and mode == "hybrid":
            mode = "keyword"
        hits = rrf_fuse(
            self.keyword if mode != "vector" else [],
            self.vector if mode != "keyword" else [],
            limit=10,
            vector_weight=weight,
        )
        return next((i for i, hit in enumerate(hits, 1) if hit.item_id == self.target), None)


def metrics(rows: list[Ranking], weight: float, mode: str = "hybrid") -> dict:
    ranks = [row.rank(weight, mode) for row in rows]
    hits = sum(rank is not None and rank <= 5 for rank in ranks)
    return {
        "queries": len(rows),
        "hits@5": hits,
        "recall@5": hits / len(rows),
        "mrr@10": mean(1 / rank if rank else 0.0 for rank in ranks),
    }


def recall_interval(rows: list[Ranking], weight: float) -> list[float]:
    # Keep variants of the same target together when resampling.
    groups: dict[int, list[bool]] = defaultdict(list)
    for row in rows:
        rank = row.rank(weight)
        groups[row.target].append(rank is not None and rank <= 5)
    counts = [(sum(values), len(values)) for values in groups.values()]
    rng = Random(0)
    recalls = []
    for _ in range(2000):
        sample = rng.choices(counts, k=len(counts))
        recalls.append(sum(h for h, _ in sample) / sum(n for _, n in sample))
    recalls.sort()
    return [recalls[49], recalls[1949]]


def pinned_provider(model: str, revision: str) -> FastEmbedProvider:
    from huggingface_hub import snapshot_download  # noqa: PLC0415 - optional provider

    model_path = snapshot_download(
        repo_id=model,
        revision=revision,
        allow_patterns=[
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "sentencepiece.bpe.model",
            "onnx/model.onnx",
            "onnx/model.onnx_data",
            "onnx/Constant_7_attr__value",
        ],
    )
    return FastEmbedProvider(model, model_path=model_path, threads=2)


def v2_report(provider: EmbeddingProvider) -> dict:
    corpus = load_jsonl(DATA / "corpus.jsonl")
    queries = load_jsonl(DATA / "queries.jsonl")
    ids = {row["id"]: i for i, row in enumerate(corpus)}
    index = MemoryIndex(provider, vector_margin=DEFAULT_VECTOR_MARGIN)
    start = time.perf_counter()
    for row in corpus:
        index.add(ids[row["id"]], row["text"])
    index_seconds = time.perf_counter() - start
    index.search(queries[0]["prompt"])
    elapsed_ms = []
    dev, test = [], []
    distinct: dict[tuple[int, str], Ranking] = {}
    for q in queries:
        prompt = q["prompt"]
        target = ids[q["expected"]]
        start_ns = time.perf_counter_ns()
        lookup = is_lookup(prompt)
        ranking = Ranking(
            target, index.keyword(prompt), [] if lookup else index.vector(prompt), lookup
        )
        ranking.rank(DEFAULT_VECTOR_WEIGHT)
        elapsed_ms.append((time.perf_counter_ns() - start_ns) / 1_000_000)
        if lookup:
            ranking.vector = index.vector(prompt)
        split = dev if int(q["expected"].split("-")[1]) % 2 else test
        split.append(ranking)
        distinct.setdefault((target, prompt), ranking)

    tuning = [{"weight": w, **metrics(dev, w)} for w in WEIGHTS]
    best = max(tuning, key=lambda r: (r["mrr@10"], -abs(r["weight"] - 1)))["weight"]
    results = {mode: metrics(test, best, mode) for mode in ("keyword", "vector", "hybrid")}
    results["hybrid"]["recall@5_ci95_by_target"] = recall_interval(test, best)
    return {
        "benchmark": BENCHMARK,
        "data": "Synthetic only; original single-author queries and a contributed extension.",
        "sha256": dataset_hashes("corpus.jsonl", "queries.jsonl"),
        "documents": len(corpus),
        "dev_queries": len(dev),
        "test_queries": len(test),
        "vector_margin": index.vector_margin,
        "tuning": tuning,
        "chosen_weight": best,
        "test": results,
        "all": metrics(dev + test, best),
        "distinct_pairs": metrics(list(distinct.values()), best),
        "configured_weight": DEFAULT_VECTOR_WEIGHT,
        "configured_test": metrics(test, DEFAULT_VECTOR_WEIGHT),
        "configured_all": metrics(dev + test, DEFAULT_VECTOR_WEIGHT),
        "index_seconds": index_seconds,
        "query_ms_median": median(elapsed_ms),
        "query_ms_p95": sorted(elapsed_ms)[math.ceil(0.95 * len(elapsed_ms)) - 1],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedder", required=True)
    parser.add_argument("--revision")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--suite", choices=("v2", "notebooks"), default="v2")
    parser.add_argument(
        "--pilot-control",
        action="store_true",
        help="Use the original batches of eight without the x64 precision option",
    )
    args = parser.parse_args()
    if args.pilot_control and args.embedder != "pilot":
        parser.error("--pilot-control requires --embedder pilot")
    if args.revision and not args.embedder.startswith("local:"):
        parser.error("Only local models accept --revision")
    pilot = args.embedder == "pilot"
    metadata = {}
    if pilot:
        from ganjeh_worker import pilot_search  # noqa: PLC0415 - isolate worker RSS

        if args.suite != "notebooks":
            parser.error("The pilot only supports the isolated notebooks")
        with (pilot_search.BUNDLE / "onnx/model.onnx").open("rb") as graph:
            digest = hashlib.file_digest(graph, "sha256").hexdigest()
        start = time.perf_counter()
        provider = pilot_search.model(control=args.pilot_control)
        metadata = {
            "model": pilot_search.MODEL,
            "model_revision": pilot_search.REVISION,
            "graph_sha256": digest,
            "architecture": platform.machine(),
            "model_load_seconds": time.perf_counter() - start,
            "fastembed": version("fastembed"),
            "onnxruntime": version("onnxruntime"),
            "numpy": version("numpy"),
            "tokenizers": version("tokenizers"),
            "cpu_policy": "legacy" if args.pilot_control else "native-vnni-or-precise",
            "x64_quant_precision": provider.x64_quant_precision,
            "cpu_flags": sorted(pilot_search.cpu_flags() & pilot_search.VNNI_FLAGS),
            "run_attempt": os.getenv("GITHUB_RUN_ATTEMPT"),
            "threads": 1,
            "batch_size": provider.batch_size,
            "screening": {
                "neighbors": pilot_search.RULE.neighbors,
                "minimum_gap": pilot_search.RULE.minimum_gap,
                "topic": "An alternative in the same phrase position triggers a separate qualifier check.",
                "hybrid": "Unmodified RRF list before wording evidence.",
                "before_wording": "First reply with separation and topic screening only.",
                "before_evidence": "Same ranked hits after wording, before checking the requested detail.",
                "before_quantity": "Same first reply before binding measurements to their subjects.",
                "before_suggestions": "If all previous buttons were opened on the same candidates.",
                "before_type": "Direct sources before checking the requested kind of fact.",
                "before_type_expanded": "Same candidates with the previous shortlists open.",
                "expanded": "Results if every suggestion button is pressed, not observed clicks.",
            },
            "measurement": "Re-embed all passages per search. No storage or network latency.",
        }
        if platform.system() == "Linux":
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    metadata["cpu"] = line.partition(":")[2].strip()
                    break
    else:
        provider = (
            pinned_provider(args.embedder.removeprefix("local:"), args.revision)
            if args.revision
            else build_embedder(args.embedder)
        )
    if provider is None:
        parser.error("Model comparison requires vectors")
    args.out.parent.mkdir(exist_ok=True, parents=True)
    if args.suite == "notebooks":
        results = notebook_report(
            provider,
            DEFAULT_VECTOR_WEIGHT,
            DEFAULT_VECTOR_MARGIN,
            args.out.with_suffix(".rankings.json"),
            on_demand=pilot,
        )
    else:
        results = v2_report(provider)
    report = {
        "commit": os.getenv("GITHUB_SHA"),
        "run_id": os.getenv("GITHUB_RUN_ID"),
        "identifier_policy": "exact-only for bare identifiers, exact first in context",
        "embedder": args.embedder,
        "model_revision": args.revision,
        "python": platform.python_version(),
        "fastembed": version("fastembed") if args.embedder.startswith("local:") else None,
        "threads": 2 if args.revision else None,
        **metadata,
        **results,
    }
    if platform.system() == "Linux":
        import resource  # noqa: PLC0415 - Linux reports peak RSS in KiB

        report["peak_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
