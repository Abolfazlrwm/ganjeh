"""Contract tests: Telegram and Bale must yield the same IncomingMessage for the same intent.

Fixtures are real-shaped updates for each platform (Bale shapes follow
https://docs.bale.ai: Voice carries only file ids; forwards use
``forward_from``/``forward_date``; Telegram uses ``forward_origin``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from ganjeh_bot.adapters import (
    BaleAdapter,
    BotApiError,
    FileTooLarge,
    MessengerAdapter,
    TelegramAdapter,
    split_text,
)
from ganjeh_bot.models import FileRef, IncomingMessage

pytestmark = pytest.mark.contract

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "123456:TEST-token-not-real-0000"
SENT = datetime(2025, 12, 8, 8, 0, tzinfo=UTC)
PLATFORMS: dict[str, type[MessengerAdapter]] = {"telegram": TelegramAdapter, "bale": BaleAdapter}


def load(platform: str, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / platform / f"{name}.json").read_text("utf-8"))
    return data


@pytest.fixture(params=sorted(PLATFORMS))
def adapter(request: pytest.FixtureRequest) -> MessengerAdapter:
    cls = PLATFORMS[request.param]
    return cls(TOKEN, webhook_secret="s3cret-value")


def parse(adapter: MessengerAdapter, name: str) -> IncomingMessage | None:
    return adapter.parse_update(load(adapter.platform, name))


def test_every_platform_has_every_fixture() -> None:
    names = {p.name for p in (FIXTURES / "telegram").glob("*.json")}
    assert names == {p.name for p in (FIXTURES / "bale").glob("*.json")}


def test_plain_text(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "text")
    assert msg is not None
    assert msg.platform == adapter.platform
    assert msg.text == "ایده: ربات یادداشت فارسی"
    assert msg.command is None
    assert msg.date == SENT
    assert msg.chat_id == msg.user_id
    assert not msg.forwarded


def test_command_with_bot_suffix(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "command")
    assert msg is not None
    assert msg.command == "ask"
    assert msg.args == "قسط وام کی بود؟"


def test_voice(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "voice")
    assert msg is not None
    assert msg.voice is not None
    assert msg.voice.file_id == "VOICE1"


def test_pdf_document(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "pdf")
    assert msg is not None
    assert msg.document == FileRef("DOC1", "invoice.pdf", "application/pdf", 2048)


def test_photo_caption_picks_largest(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "photo_caption")
    assert msg is not None
    assert msg.text == "رسید خرید"
    assert msg.photo is not None
    assert msg.photo.file_id == "big"


def test_forwarded_message(adapter: MessengerAdapter) -> None:
    msg = parse(adapter, "forwarded")
    assert msg is not None
    assert msg.forwarded
    assert msg.forward_date == datetime(2025, 12, 8, 7, 0, tzinfo=UTC)


@pytest.mark.parametrize("name", ["group", "edited", "callback"])
def test_ignored_updates(adapter: MessengerAdapter, name: str) -> None:
    assert parse(adapter, name) is None


def test_job_round_trip(adapter: MessengerAdapter) -> None:
    for name in ("text", "voice", "pdf", "forwarded", "photo_caption"):
        msg = parse(adapter, name)
        assert msg is not None
        assert IncomingMessage.from_dict(json.loads(json.dumps(msg.to_dict()))) == msg


def test_same_intent_same_message_across_platforms() -> None:
    tg, bale = TelegramAdapter(TOKEN), BaleAdapter(TOKEN)
    ignore = {"platform", "update_id", "chat_id", "user_id"}
    for name in ("text", "command", "voice", "pdf", "forwarded", "photo_caption"):
        a, b = parse(tg, name), parse(bale, name)
        assert a is not None
        assert b is not None
        da = {k: v for k, v in a.to_dict().items() if k not in ignore}
        db = {k: v for k, v in b.to_dict().items() if k not in ignore}
        if name == "voice":  # Bale's Voice has no size/mime
            da["voice"] = db["voice"] = None
        assert da == db, name


def test_private_button(adapter: MessengerAdapter) -> None:
    update = load(adapter.platform, "private_button")
    message = adapter.parse_update(update)
    assert message is not None
    assert message.callback_id == "click-1"
    assert message.callback_data == "snooze:example"
    assert message.text == ""
    assert IncomingMessage.from_dict(message.to_dict()) == message
    update["callback_query"]["from"]["id"] += 1
    assert adapter.parse_update(update) is None


@respx.mock
async def test_button_on_last_message_and_ack(adapter: MessengerAdapter) -> None:
    route = respx.post(f"{adapter.base_url}/bot{TOKEN}/sendMessage").respond(json={"ok": True})
    ack = respx.post(f"{adapter.base_url}/bot{TOKEN}/answerCallbackQuery").respond(
        json={"ok": True}
    )
    await adapter.send_text(42, "سلام\n" * 1200, keyboard=[[("انصراف", "cancel:test")]])
    assert "reply_markup" not in json.loads(route.calls[0].request.content)
    markup = json.loads(route.calls[-1].request.content)["reply_markup"]
    assert markup == {"inline_keyboard": [[{"text": "انصراف", "callback_data": "cancel:test"}]]}
    await adapter.answer_callback("click-1")
    assert json.loads(ack.calls.last.request.content) == {"callback_query_id": "click-1"}


def test_telegram_webhook_uses_header_secret() -> None:
    tg = TelegramAdapter(TOKEN, webhook_secret="abc")
    assert tg.verify_webhook({"x-telegram-bot-api-secret-token": "abc"}, None)
    assert not tg.verify_webhook({"x-telegram-bot-api-secret-token": "abd"}, None)
    assert not tg.verify_webhook({}, "abc")
    assert not TelegramAdapter(TOKEN).verify_webhook({"x-telegram-bot-api-secret-token": ""}, None)


def test_bale_webhook_uses_path_secret() -> None:
    bale = BaleAdapter(TOKEN, webhook_secret="abc")
    assert bale.verify_webhook({}, "abc")
    assert not bale.verify_webhook({"x-telegram-bot-api-secret-token": "abc"}, None)
    assert not bale.verify_webhook({}, "abd")
    assert bale.webhook_path() == "/webhook/bale/abc"


@respx.mock
async def test_set_webhook_payloads_differ_by_platform() -> None:
    tg_route = respx.post(f"https://api.telegram.org/bot{TOKEN}/setWebhook").respond(
        json={"ok": True, "result": True}
    )
    bale_route = respx.post(f"https://tapi.bale.ai/bot{TOKEN}/setWebhook").respond(
        json={"ok": True, "result": True}
    )
    await TelegramAdapter(TOKEN, webhook_secret="abc").set_webhook("https://g.example/")
    await BaleAdapter(TOKEN, webhook_secret="xyz").set_webhook("https://g.example")
    tg_body = json.loads(tg_route.calls.last.request.content)
    assert tg_body == {
        "url": "https://g.example/webhook/telegram",
        "secret_token": "abc",
        "allowed_updates": ["message", "callback_query"],
    }
    bale_body = json.loads(bale_route.calls.last.request.content)
    assert bale_body == {"url": "https://g.example/webhook/bale/xyz"}  # no secret_token on Bale


# ---------------------------------------------------------------- outgoing


@respx.mock
async def test_send_text_splits_long_messages(adapter: MessengerAdapter) -> None:
    route = respx.post(f"{adapter.base_url}/bot{TOKEN}/sendMessage").respond(
        json={"ok": True, "result": {}}
    )
    await adapter.send_text(42, "سلام\n" * 1500, reply_to=7)
    assert route.call_count == 2
    first = json.loads(route.calls[0].request.content)
    second = json.loads(route.calls[1].request.content)
    assert first["chat_id"] == 42
    assert first["reply_to_message_id"] == 7
    assert "reply_to_message_id" not in second
    assert all(len(json.loads(c.request.content)["text"]) <= 4096 for c in route.calls)


@respx.mock
async def test_download_uses_platform_file_url(adapter: MessengerAdapter) -> None:
    respx.post(f"{adapter.base_url}/bot{TOKEN}/getFile").respond(
        json={"ok": True, "result": {"file_id": "F", "file_path": "voice/f.ogg", "file_size": 3}}
    )
    respx.get(f"{adapter.base_url}/file/bot{TOKEN}/voice/f.ogg").respond(content=b"abc")
    assert await adapter.download(FileRef("F"), max_bytes=10) == b"abc"
    with pytest.raises(FileTooLarge):
        await adapter.download(FileRef("F", size=11), max_bytes=10)
    with pytest.raises(FileTooLarge):
        await adapter.download(FileRef("F"), max_bytes=2)


@respx.mock
async def test_api_errors_never_contain_the_token(adapter: MessengerAdapter) -> None:
    respx.post(f"{adapter.base_url}/bot{TOKEN}/sendMessage").respond(
        json={"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked"}
    )
    with pytest.raises(BotApiError) as info:
        await adapter.send_text(1, "x")
    assert info.value.code == 403
    assert "bot was blocked" not in str(info.value)
    assert TOKEN not in str(info.value)
    respx.post(f"{adapter.base_url}/bot{TOKEN}/getMe").mock(
        side_effect=httpx.ConnectError(f"cannot reach /bot{TOKEN}/getMe")
    )
    with pytest.raises(BotApiError) as info:
        await adapter.call("getMe")
    assert TOKEN not in str(info.value)
    assert TOKEN not in repr(adapter)


def test_split_text() -> None:
    assert split_text("short") == ["short"]
    parts = split_text("کلمه " * 2000, limit=100)
    assert all(len(p) <= 100 for p in parts)
    assert "".join(parts).replace(" ", "") == ("کلمه" * 2000)
