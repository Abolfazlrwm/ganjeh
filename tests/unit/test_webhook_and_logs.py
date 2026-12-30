from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ganjeh_bot.adapters import BaleAdapter, TelegramAdapter
from ganjeh_bot.webhook import build_router
from ganjeh_core.logs import RedactingFilter, redact

FIXTURES = Path(__file__).parents[1] / "contract" / "fixtures"
TOKEN = "123456:TEST-token-not-real-0000"


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict[str, Any]]] = []
        self.seen: set[str] = set()

    async def enqueue(
        self, job_type: str, payload: dict[str, Any], *, dedup_key: str
    ) -> str | None:
        if dedup_key in self.seen:
            return None
        self.seen.add(dedup_key)
        self.jobs.append((job_type, payload))
        return str(len(self.jobs))


@pytest.fixture
def setup() -> tuple[TestClient, FakeQueue]:
    queue = FakeQueue()
    adapters = {
        "telegram": TelegramAdapter(TOKEN, webhook_secret="tg-secret"),
        "bale": BaleAdapter(TOKEN, webhook_secret="bale-secret"),
    }
    app = FastAPI()
    app.include_router(build_router(adapters, queue))  # type: ignore[arg-type]
    return TestClient(app), queue


def update(platform: str, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / platform / f"{name}.json").read_text("utf-8"))
    return data


def test_telegram_webhook_requires_header_secret(setup: tuple[TestClient, FakeQueue]) -> None:
    client, queue = setup
    body = update("telegram", "text")
    assert client.post("/webhook/telegram", json=body).status_code == 401
    bad = {"X-Telegram-Bot-Api-Secret-Token": "nope"}
    assert client.post("/webhook/telegram", json=body, headers=bad).status_code == 401
    good = {"X-Telegram-Bot-Api-Secret-Token": "tg-secret"}
    response = client.post("/webhook/telegram", json=body, headers=good)
    assert response.json() == {"ok": True, "queued": True}
    assert client.post("/webhook/telegram", json=body, headers=good).json()["queued"] is False
    assert len(queue.jobs) == 1
    assert queue.jobs[0][1]["text"] == "ایده: ربات یادداشت فارسی"


def test_bale_webhook_requires_path_secret(setup: tuple[TestClient, FakeQueue]) -> None:
    client, queue = setup
    body = update("bale", "voice")
    assert client.post("/webhook/bale/wrong", json=body).status_code == 401
    assert client.post("/webhook/bale/bale-secret", json=body).json()["queued"] is True
    assert client.post("/webhook/bale/bale-secret", json=body).json()["queued"] is False
    assert len(queue.jobs) == 1
    assert queue.jobs[0][1]["voice"]["file_id"] == "VOICE1"


def test_ignored_and_malformed_updates(setup: tuple[TestClient, FakeQueue]) -> None:
    client, queue = setup
    headers = {"X-Telegram-Bot-Api-Secret-Token": "tg-secret"}
    group = update("telegram", "group")
    assert client.post("/webhook/telegram", json=group, headers=headers).json()["queued"] is False
    assert client.post("/webhook/telegram", json={"x": 1}, headers=headers).status_code == 400
    assert client.post("/webhook/telegram", content=b"{", headers=headers).status_code == 400
    assert queue.jobs == []


def test_redact_tokens_and_bearer() -> None:
    line = f"POST https://api.telegram.org/bot{TOKEN}/sendMessage"
    line += " Authorization: Bearer sk-abcdef123456"
    out = redact(line)
    assert TOKEN not in out
    assert "sk-abcdef123456" not in out


def test_logging_filter_redacts_records(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.redaction")
    logger.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="test.redaction"):
        logger.info("calling %s", f"https://tapi.bale.ai/bot{TOKEN}/getMe")
    assert TOKEN not in caplog.text
    assert "bot<redacted>" in caplog.text


def test_log_filter_keeps_the_type_but_drops_exception_content() -> None:
    import io

    output = io.StringIO()
    logger = logging.Logger("test.provider")
    handler = logging.StreamHandler(output)
    handler.addFilter(RedactingFilter())
    logger.addHandler(handler)
    try:
        try:
            raise ValueError("synthetic note body")
        except ValueError as cause:
            raise RuntimeError("synthetic response") from cause
    except RuntimeError:
        logger.exception("could not fetch item %d", 7)
    value = output.getvalue()
    assert "could not fetch item 7" in value
    assert "RuntimeError" in value
    assert "synthetic" not in value
