"""Compare automatic page layout and a single text block on synthetic Persian text."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import resource
import subprocess
import tempfile
import threading
import unicodedata
from http.server import HTTPServer
from pathlib import Path

from service import Recognition, recognize

NOTES = [
    "قرار کتابخانه فردا ساعت ۱۰ صبح است.",
    "قسط وام مسکن\nمهلت پرداخت تا ۲۵ آذر",
    "جلسه با تیم طراحی\nپنجشنبه ساعت ۱۵:۳۰\nاتاق شماره ۴",
    "خریدهای خانه: پنیر، ماست و چای\nرسید فروشگاه را نگه دار.",
    "شماره پیگیری سفارش ۴۸۲۱\nتحویل در شیراز",
    "نسخه پشتیبان\nپوشه یادداشت‌های من",
]


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans("يك", "یک"))
    return " ".join(text.split())


def edits(actual: str, expected: str) -> int:
    previous = list(range(len(expected) + 1))
    for i, a in enumerate(actual, 1):
        current = [i]
        for j, b in enumerate(expected, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def render(text: str, kind: str, font_size: int) -> bytes:
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / f"note.{kind}"
        subprocess.run(  # noqa: S603 - only the fixed notes above are rendered
            [
                "/usr/bin/pango-view",
                "--no-display",
                "--margin=20",
                "--background=white",
                f"--font=DejaVu Sans {font_size}",
                f"--text={text}",
                f"--output={path}",
            ],
            check=True,
            timeout=15,
        )
        return path.read_bytes()


def cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_stime + usage.ru_utime


def compare(images: list[bytes], layout: int) -> dict[str, object]:
    distances = []
    start = cpu_seconds()
    for data, reference in zip(images, NOTES, strict=True):
        text, partial = recognize(data, layout=layout)
        if partial:
            raise ValueError("Incomplete fixture")
        distances.append(edits(plain(text), plain(reference)))
    elapsed = cpu_seconds() - start
    total = sum(len(plain(note)) for note in NOTES)
    return {
        "psm": layout,
        "edits_by_note": distances,
        "characters": total,
        "cer": sum(distances) / total,
        "child_cpu_seconds": elapsed,
    }


def check_endpoint(data: bytes) -> None:
    with HTTPServer(("127.0.0.1", 0), Recognition) as server:
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=50)
        client.request("POST", "/recognize", data)
        response = client.getresponse()
        if response.status != 200 or not json.loads(response.read())["text"]:
            raise RuntimeError("OCR service returned no text")
        client.close()
        thread.join(timeout=5)


def main() -> None:
    version = subprocess.run(
        ["/usr/bin/tesseract", "--version"], capture_output=True, text=True, check=True, timeout=5
    ).stdout.splitlines()[0]
    report: dict[str, object] = {
        "commit": os.environ["SOURCE_REVISION"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "engine": version,
        "language": "fas",
        "data": "Synthetic clean text only, not real screenshots or phone scans.",
        "notes": len(NOTES),
        "sha256": hashlib.sha256(json.dumps(NOTES).encode()).hexdigest(),
    }
    for kind in ("png", "pdf"):
        images = [render(note, kind, 14 + i * 2) for i, note in enumerate(NOTES)]
        report[kind] = [compare(images, layout) for layout in (3, 6)]
        check_endpoint(images[0])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
