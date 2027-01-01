"""Embedding providers.

* ``local``  – ONNX models through fastembed, on the worker's CPU; nothing leaves the box.
* ``openai`` – any OpenAI-compatible ``/embeddings`` endpoint (Ollama, vLLM, TEI, ...).
* ``hash``   – deterministic hashed bag-of-words; tests and offline demos only.
* ``none``   – no vectors; search runs on BM25 alone.

Adapted from Abolfazlrwm/docubot ``apps/common/ai/embeddings.py`` (MIT).
"""

from __future__ import annotations

import hashlib
import math
import struct
import threading
from typing import Any, Protocol

import httpx

from ganjeh_core.config import Settings
from ganjeh_core.text import tokenize


class EmbeddingProvider(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class HashEmbedding:
    """Hashed bag of Persian-normalized terms. Not semantic; deterministic."""

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions
        self.name = f"hash-{dimensions}"

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for term in tokenize(text) or ["\x00"]:
            digest = b""
            counter = 0
            while len(digest) < self.dimensions * 4:
                digest += hashlib.sha256(f"{counter}:{term}".encode()).digest()
                counter += 1
            values = struct.unpack(f"<{self.dimensions}I", digest[: self.dimensions * 4])
            for i, value in enumerate(values):
                vector[i] += value / 4294967295.0 * 2.0 - 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


# Models fastembed does not ship in its catalogue but that have ONNX exports on HF.
_CUSTOM_MODELS: dict[str, dict[str, Any]] = {
    "BAAI/bge-m3": {"dim": 1024, "model_file": "onnx/model.onnx"},
    "intfloat/multilingual-e5-small": {"dim": 384, "model_file": "onnx/model.onnx"},
    "intfloat/multilingual-e5-base": {"dim": 768, "model_file": "onnx/model.onnx"},
}
_registered: set[str] = set()
_lock = threading.Lock()


def _e5_prefixes(model: str) -> tuple[str, str]:
    return ("query: ", "passage: ") if "e5" in model.lower() else ("", "")


def _quantized_cpu_model(model: str, model_path: str, threads: int | None, *, precise: bool) -> Any:
    from fastembed.text.custom_text_embedding import CustomTextEmbedding  # noqa: PLC0415

    key = "session.x64quantprecision"
    value = "1" if precise else "0"

    # FastEmbed's constructor doesn't forward arbitrary ONNX session entries.
    # Keep the hook on this model, not on the global FastEmbed registry.
    class CpuEmbedding(CustomTextEmbedding):  # type: ignore[misc]
        @classmethod
        def add_extra_session_options(cls, options: Any, extra: dict[str, Any]) -> None:
            super().add_extra_session_options(options, extra)
            options.add_session_config_entry(key, value)

    encoder = CpuEmbedding(
        model_name=model,
        specific_model_path=model_path,
        local_files_only=True,
        providers=["CPUExecutionProvider"],
        threads=threads,
    )
    if encoder.model.get_session_options().get_session_config_entry(key) != value:
        raise RuntimeError("Unexpected ONNX quantization mode")
    return encoder


class FastEmbedProvider:
    """Local ONNX embeddings. The model downloads once and is cached."""

    def __init__(
        self,
        model: str,
        cache_dir: str | None = None,
        batch_size: int = 32,
        *,
        model_path: str | None = None,
        threads: int | None = None,
        x64_quant_precision: bool | None = None,
    ) -> None:
        from fastembed import TextEmbedding  # noqa: PLC0415 - optional dependency

        with _lock:
            if model in _CUSTOM_MODELS and model not in _registered:
                from fastembed.common.model_description import (  # noqa: PLC0415
                    ModelSource,
                    PoolingType,
                )

                spec = _CUSTOM_MODELS[model]
                supported = {row["model"].lower() for row in TextEmbedding.list_supported_models()}
                if model.lower() not in supported:
                    bge_m3 = model == "BAAI/bge-m3"
                    options: dict[str, Any] = {}
                    if bge_m3:
                        options["additional_files"] = [
                            "onnx/model.onnx_data",
                            "onnx/Constant_7_attr__value",
                        ]
                        options["output_name"] = "sentence_embedding"
                    TextEmbedding.add_custom_model(
                        model=model,
                        pooling=PoolingType.DISABLED if bge_m3 else PoolingType.MEAN,
                        normalization=True,
                        sources=ModelSource(hf=model),
                        dim=spec["dim"],
                        model_file=spec["model_file"],
                        **options,
                    )
                _registered.add(model)
        self.name = model
        self.batch_size = batch_size
        self.x64_quant_precision = x64_quant_precision
        if x64_quant_precision is None:
            self._model = TextEmbedding(
                model_name=model,
                cache_dir=cache_dir,
                specific_model_path=model_path,
                threads=threads,
            )
        else:
            if not model_path or model not in _CUSTOM_MODELS:
                raise ValueError("Expected a bundled custom model for quantized CPU inference")
            self._model = _quantized_cpu_model(
                model, model_path, threads, precise=x64_quant_precision
            )
        self._query_prefix, self._passage_prefix = _e5_prefixes(model)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        inputs = [self._passage_prefix + text for text in texts]
        return [v.tolist() for v in self._model.embed(inputs, batch_size=self.batch_size)]

    def embed_query(self, text: str) -> list[float]:
        vector = next(iter(self._model.embed([self._query_prefix + text])))
        return list(vector.tolist())


class OpenAICompatibleEmbedding:
    """POST {base_url}/embeddings, OpenAI wire format."""

    def __init__(self, base_url: str, model: str, api_key: str | None = None) -> None:
        self.name = model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=60)
        self._query_prefix, self._passage_prefix = _e5_prefixes(model)

    def _embed(self, texts: list[str]) -> list[list[float]]:
        response = self._client.post("/embeddings", json={"model": self.name, "input": texts})
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda row: row["index"])
        return [list(map(float, row["embedding"])) for row in data]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed([self._passage_prefix + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._embed([self._query_prefix + text])[0]


def build_embedder(settings: Settings) -> EmbeddingProvider | None:
    match settings.embedding_provider:
        case "none":
            return None
        case "hash":
            return HashEmbedding()
        case "openai":
            if not settings.embedding_base_url:
                raise RuntimeError("GANJEH_EMBEDDING_BASE_URL is required for provider 'openai'")
            key = settings.embedding_api_key
            return OpenAICompatibleEmbedding(
                settings.embedding_base_url,
                settings.embedding_model,
                key.get_secret_value() if key else None,
            )
        case _:
            return FastEmbedProvider(settings.embedding_model, settings.embedding_cache_dir)
