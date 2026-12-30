"""Single-request OCR sidecar for the private Compose network."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MAX_BYTES = 20 * 1024 * 1024
MAX_CHARS = 30000
MAX_PAGES = 6
DURATION = 40


def _run(command: list[str], data: bytes, deadline: float) -> bytes:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return subprocess.run(  # noqa: S603 - fixed executables; documents go to stdin
        command,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=remaining,
        check=True,
    ).stdout


def read_image(data: bytes, deadline: float, *, layout: int = 6) -> str:
    command = ["/usr/bin/tesseract", "stdin", "stdout", "-l", "fas", "--psm", str(layout)]
    return _run(command, data, deadline).decode().strip()


def recognize(data: bytes, *, layout: int = 6) -> tuple[str, bool]:
    deadline = time.monotonic() + DURATION
    truncated = False
    if data.startswith(b"%PDF-"):
        with tempfile.TemporaryDirectory() as work:
            prefix = str(Path(work) / "page")
            command = [
                "/usr/bin/pdftoppm",
                "-f",
                "1",
                "-l",
                str(MAX_PAGES + 1),
                "-scale-to",
                "2000",
                "-png",
                "-",
                prefix,
            ]
            _run(command, data, deadline)
            pages = sorted(Path(work).glob("page-*.png"))
            truncated = len(pages) > MAX_PAGES
            text = "\n".join(
                read_image(page.read_bytes(), deadline, layout=layout) for page in pages[:MAX_PAGES]
            ).strip()
    elif data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        text = read_image(data, deadline, layout=layout)
    else:
        raise ValueError("Expected PDF, PNG or JPEG")
    return text[:MAX_CHARS], truncated or len(text) > MAX_CHARS


class Recognition(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        if self.path != "/recognize":
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BYTES:
                self.send_error(413)
                return
            data = self.rfile.read(size)
            if len(data) != size:
                self.send_error(400)
                return
            text, truncated = recognize(data)
        except (ValueError, OSError, subprocess.SubprocessError):
            self.send_error(422)
            return
        body = json.dumps({"text": text, "truncated": truncated}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("", 8080), Recognition) as server:
        server.serve_forever()
