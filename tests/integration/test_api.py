from __future__ import annotations

import redis
from fastapi.testclient import TestClient

from ganjeh_api.app import create_app
from ganjeh_core.config import Settings
from ganjeh_core.crypto import encode_key, generate_key


def make_settings(database_url: str, redis_url: str, **extra: object) -> Settings:
    return Settings(  # type: ignore[arg-type]
        database_url=database_url,
        redis_url=redis_url,
        master_key=encode_key(generate_key()),
        telegram_token="1:fake",
        telegram_webhook_secret="tg",
        bale_token="2:fake",
        bale_webhook_secret="bl",
        **extra,
    )


def test_health_ready_and_webhooks(database_url: str, redis_url: str) -> None:
    redis.Redis.from_url(redis_url).flushdb()
    app = create_app(make_settings(database_url, redis_url))
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/readyz").json() == {"database": "ok", "redis": "ok"}
        assert client.get("/").json()["platforms"] == ["bale", "telegram"]
        assert client.get("/docs").status_code == 404
        assert client.get("/app/").status_code == 404
        assert client.post("/v1/session").status_code == 404
        assert client.post("/mcp").status_code == 404
        assert client.post("/v1/browser/check").status_code == 404
        update = {
            "update_id": 31337,
            "message": {
                "message_id": 1,
                "from": {"id": 5, "is_bot": False},
                "chat": {"id": 5, "type": "private"},
                "date": 1765180800,
                "text": "سلام",
            },
        }
        assert client.post("/webhook/bale/bl", json=update).json() == {"ok": True, "queued": True}
        assert client.post("/webhook/bale/nope", json=update).status_code == 401
        headers = {"X-Telegram-Bot-Api-Secret-Token": "tg"}
        assert client.post("/webhook/telegram", json=update, headers=headers).json()["queued"]


def test_readiness_reports_outage(database_url: str, redis_url: str) -> None:
    app = create_app(make_settings(database_url, "redis://localhost:1/0"))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/readyz")
        assert response.status_code == 503
        assert response.json()["redis"] == "down"
