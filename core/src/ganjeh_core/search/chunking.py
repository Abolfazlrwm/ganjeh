"""Split item text into overlapping, sentence-aligned chunks."""

from __future__ import annotations

from ganjeh_core.text import sentences


def index_text(
    *,
    body: str | None,
    title: str | None = None,
    summary: str | None = None,
    url: str | None = None,
) -> str:
    return "\n".join(part for part in (title, summary, body, url) if part)


def chunk_text(text: str, max_chars: int = 800, overlap: int = 1) -> list[str]:
    """Greedy sentence packing; the last ``overlap`` sentences repeat in the next chunk.

    A long sentence is split near whitespace or hard-cut if needed. Keep as
    many of the requested trailing sentences as fit with the next part.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if overlap < 0:
        raise ValueError("overlap must be non-negative")

    parts: list[str] = []
    for sentence in sentences(text) or ([text.strip()] if text.strip() else []):
        rest = sentence
        while len(rest) > max_chars:
            cut = rest.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            parts.append(rest[:cut].strip())
            rest = rest[cut:].strip()
        if rest:
            parts.append(rest)

    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for part in parts:
        if current and length + 1 + len(part) > max_chars:
            chunks.append(" ".join(current))
            current = _fitting_tail(current, overlap, max_chars - len(part))
            length = sum(map(len, current)) + max(0, len(current) - 1)
        if current:
            length += 1
        current.append(part)
        length += len(part)
    if current:
        chunks.append(" ".join(current))
    return chunks


def _fitting_tail(parts: list[str], overlap: int, available: int) -> list[str]:
    """Reserve a joining space after every repeated part, including the last."""
    start = len(parts)
    while start > 0 and len(parts) - start < overlap:
        width = len(parts[start - 1]) + 1
        if width > available:
            break
        start -= 1
        available -= width
    return parts[start:]
