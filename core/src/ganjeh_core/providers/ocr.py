"""Send an uploaded image or textless PDF only to the configured OCR service."""

from __future__ import annotations

import unicodedata

import httpx

from ganjeh_core.text import normalize


class OcrError(Exception):
    pass


async def recognize(base_url: str, data: bytes) -> tuple[str, bool]:
    try:
        async with httpx.AsyncClient(timeout=50, trust_env=False) as client:
            response = await client.post(
                base_url.rstrip("/") + "/recognize",
                content=data,
                headers={"Content-Type": "application/octet-stream"},
            )
            response.raise_for_status()
            result = response.json()
    except (httpx.HTTPError, ValueError):
        raise OcrError from None
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise OcrError
    text = normalize(unicodedata.normalize("NFKC", result["text"]))
    return text[:30000], bool(result.get("truncated")) or len(text) > 30000
