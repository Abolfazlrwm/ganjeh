from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from ganjeh_worker.pilot_search import BUNDLE, MODEL, REVISION, probe

FILES = {
    "config.json": (
        655,
        "69137736cab8b8903a07fe8afaafdda25aac55415a12a55d1bffa9f581abf959",
    ),
    "sentencepiece.bpe.model": (
        5_069_051,
        "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    ),
    "special_tokens_map.json": (
        167,
        "d05497f1da52c5e09554c0cd874037a083e1dc1b9cfd48034d1c717f1afc07a7",
    ),
    "tokenizer.json": (
        17_082_730,
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
    "tokenizer_config.json": (
        443,
        "a1d6bc8734a6f635dc158508bef000f8e2e5a759c7d92f984b2c86e5ff53425b",
    ),
    "onnx/model_qint8_avx512_vnni.onnx": (
        118_346_824,
        "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
    ),
}


def fetch(client: httpx.Client, source: str, target: Path) -> None:
    size, expected = FILES[source]
    url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{source}"
    target.parent.mkdir(exist_ok=True, parents=True)
    digest = hashlib.sha256()
    with client.stream("GET", url) as response, target.open("xb") as output:
        if response.status_code != 200:
            raise RuntimeError(f"Cannot fetch {source}: HTTP {response.status_code}")
        for block in response.iter_bytes():
            if output.tell() + len(block) > size:
                raise ValueError(f"Oversized asset: {source}")
            digest.update(block)
            output.write(block)
    if target.stat().st_size != size or digest.hexdigest() != expected:
        raise ValueError(f"Unexpected content: {source}")


def prepare() -> None:
    if os.getenv("GITHUB_ACTIONS") != "true" and os.getenv("VERCEL") != "1":
        raise SystemExit("Prepare the pilot model in CI, not on a workstation")
    with TemporaryDirectory(dir=BUNDLE.parent) as folder:
        stage = Path(folder) / "e5"
        with httpx.Client(follow_redirects=True, timeout=90) as client:
            for source in FILES:
                target = "onnx/model.onnx" if source.endswith(".onnx") else source
                try:
                    fetch(client, source, stage / target)
                except httpx.HTTPError as exc:
                    raise SystemExit(f"Cannot fetch {source}: {type(exc).__name__}") from None
        stage.rename(BUNDLE)
    if not asyncio.run(probe()):
        raise SystemExit("Offline Persian retrieval check failed")
    print("Verified E5 Small qint8 and ranked the synthetic travel note first")


if __name__ == "__main__" and os.getenv("GANJEH_PILOT_MODEL") == "e5-small-qint8":
    prepare()
