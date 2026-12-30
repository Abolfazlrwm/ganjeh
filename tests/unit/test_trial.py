from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from ganjeh_bot.adapters import ADAPTERS, BotApiError
from ganjeh_bot.models import FileRef, IncomingMessage
from ganjeh_bot.trial import GUIDE, MAX_CHARS, MAX_GUESTS, MAX_NOTES, Notebook, Trial, poll_trial

NOTE = "کلید دوچرخه در کوله‌ی آبی است."
MESSAGE = IncomingMessage("bale", 1, 1, 7, 7, datetime(2026, 1, 1, tzinfo=UTC), NOTE)


def test_trial_searches_only_its_own_notes_without_vectors() -> None:
    book = Notebook()
    assert "هنوز" in book.recent()
    book.submit(NOTE)
    book.submit("سفارش کتاب ۴۸۲۱")
    assert "کلید" in book.submit("؟kelid")
    assert "کتاب" in book.submit("؟كتاب")
    assert "کتاب" in book.submit("?4821")
    assert "پیدا نشد" in book.submit("؟هواپیما")
    assert "علامت سؤال" in book.submit("؟")
    assert "علامت سؤال" in book.submit("/unknown")
    assert "حداکثر" in book.submit("ب" * (MAX_CHARS + 1))
    assert len(book.notes) == 2
    assert book.index.embedder is None
    for i in range(MAX_NOTES - 2):
        book.submit(f"یادداشت {i}")
    assert "ظرفیت" in book.submit(NOTE)
    assert len(book.recent().splitlines()) == 5


def test_invitation_is_required_per_account_and_messenger() -> None:
    trial = Trial()
    join = replace(MESSAGE, command="start", args=trial.invite)
    assert trial.reply(MESSAGE) is None
    assert "دستور دعوت" in trial.reply(replace(join, args="wrong"))[0]
    assert trial.reply(replace(join, forwarded=True)) is None
    assert trial.reply(replace(join, chat_id=92)) is None
    assert not trial.guests
    assert trial.reply(join)[0] == GUIDE
    trial.reply(MESSAGE)
    trial.reply(replace(MESSAGE, photo=FileRef("example")))
    for guest in [replace(join, platform="telegram"), replace(join, user_id=8, chat_id=8)]:
        query = replace(guest, command="search", args="کلید")
        assert trial.reply(query) is None
        trial.reply(guest)
        assert "پیدا نشد" in trial.reply(query)[0]
    assert trial.reply(replace(MESSAGE, command="recent"))[0] == NOTE
    for i in range(100, 100 + MAX_GUESTS):
        trial.reply(replace(join, user_id=i, chat_id=i))
    assert len(trial.guests) == MAX_GUESTS
    assert Trial().reply(MESSAGE) is None


def test_delete_requires_a_fresh_confirmation_in_the_same_chat() -> None:
    trial = Trial()
    trial.reply(replace(MESSAGE, command="start", args=trial.invite))
    trial.reply(MESSAGE)
    remove = replace(MESSAGE, command="delete_all")
    button = replace(MESSAGE, callback_id="button")
    cancelled = trial.reply(remove)[1][0][0][1]
    trial.reply(replace(button, callback_data="trial:cancel"))
    assert "پاک نشد" in trial.reply(replace(button, callback_data=cancelled))[0]
    with patch("ganjeh_bot.trial.time.monotonic", return_value=1):
        expired = trial.reply(remove)[1][0][0][1]
    with patch("ganjeh_bot.trial.time.monotonic", return_value=62):
        assert "پاک نشد" in trial.reply(replace(button, callback_data=expired))[0]
    confirmation = replace(button, callback_data=trial.reply(remove)[1][0][0][1])
    assert trial.reply(replace(confirmation, chat_id=8, user_id=8)) is None
    assert "پاک شد" in trial.reply(confirmation)[0]
    assert trial.reply(confirmation) is None
    assert not trial.guests


async def test_an_active_webhook_is_never_removed_or_polled() -> None:
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.split("/")[-1])
        return httpx.Response(200, json={"ok": True, "result": {"url": "https://example.org"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        adapter = ADAPTERS["bale"]("unused", http=client)
        try:
            await poll_trial(adapter, lambda *_: None)
        except BotApiError as exc:
            status = exc.code
        else:
            raise AssertionError("An active webhook must stop the trial")
    assert status == 409
    assert calls == ["getMe", "getWebhookInfo"]


async def test_polling_invite_save_and_find_on_both_adapters() -> None:
    for platform in ADAPTERS:
        await exercise_messenger(platform)


async def exercise_messenger(platform: str) -> None:
    sent = []
    offsets = []
    received = asyncio.Event()
    invitation = ""

    def ready(username: str, command: str) -> None:
        nonlocal invitation
        assert username == "trial_bot"
        invitation = command

    def update(number: int, text: str, kind: str = "private") -> dict:
        return {
            "update_id": number,
            "message": {
                "message_id": number,
                "text": text,
                "date": 1,
                "from": {"id": 7},
                "chat": {"id": 7, "type": kind},
            },
        }

    async def respond(request: httpx.Request) -> httpx.Response:
        method = request.url.path.split("/")[-1]
        data = json.loads(request.content)
        if method == "getMe":
            result = {"username": "trial_bot"}
        elif method == "getWebhookInfo":
            result = {"url": ""}
        elif method == "getUpdates":
            offsets.append(data.get("offset"))
            if len(offsets) > 1:
                received.set()
                await asyncio.Event().wait()
            result = [
                update(1, invitation, "group"),
                update(2, NOTE),
                update(3, invitation),
                update(4, NOTE),
                update(4, NOTE),
                update(5, "/search kelid"),
            ]
        else:
            assert method == "sendMessage"
            sent.append(data["text"])
            result = True
        return httpx.Response(200, json={"ok": True, "result": result})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        adapter = ADAPTERS[platform]("unused", http=client)
        task = asyncio.create_task(poll_trial(adapter, ready))
        try:
            await asyncio.wait_for(received.wait(), timeout=3)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert offsets == [None, 6]
    assert sent == [GUIDE, "ذخیره شد. تعداد یادداشت‌ها: ۱", NOTE]
