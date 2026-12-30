"""Redact credentials and keep exception bodies out of application logs."""

from __future__ import annotations

import logging
import re

_TOKEN = re.compile(r"bot\d{3,}:[A-Za-z0-9_-]{10,}")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")


def redact(text: str) -> str:
    return _BEARER.sub(r"\1<redacted>", _TOKEN.sub("bot<redacted>", text))


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        # A traceback may include SQL parameters or a provider's response body.
        if record.exc_info:
            kind = record.exc_info[0]
            if kind is not None:
                cleaned += f" ({kind.__name__})"
            record.exc_info = None
        record.exc_text = None
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "trafilatura", "htmldate"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
