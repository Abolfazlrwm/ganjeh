"""Telegram and Bale adapters over one shared Bot API client.

Bale's bot API mirrors the Telegram Bot API (https://docs.bale.ai), with
differences that matter here and are covered by the contract tests:

* base URL ``https://tapi.bale.ai/bot<TOKEN>/METHOD``; files at
  ``https://tapi.bale.ai/file/bot<TOKEN>/<file_path>``; method names are
  case-insensitive;
* ``setWebhook`` accepts only ``url`` (no ``secret_token``), and webhooks
  must use port 443 or 88 — so the Bale webhook secret lives in the URL path;
* forwarded messages use ``forward_from``/``forward_from_chat``/
  ``forward_date`` (Telegram replaced these with ``forward_origin`` in Bot API 7.0);
* ``Voice`` only guarantees ``file_id`` and ``file_unique_id``.

Only private chats are handled: in a group the bot would archive other
people's messages, which is a privacy problem, not a feature.
"""

from __future__ import annotations

import hmac
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, ClassVar

import httpx

from ganjeh_bot.models import FileRef, IncomingMessage, unix

TEXT_LIMIT = 4096
Keyboard = list[list[tuple[str, str]]]


class BotApiError(Exception):
    def __init__(self, method: str, code: int | None, description: str) -> None:
        super().__init__(f"{method} failed ({code}): {description[:120]}")
        self.method = method
        self.code = code


class FileTooLarge(Exception):
    pass


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    """Split on paragraph/line boundaries so no message exceeds the API limit."""
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


def _file(obj: Mapping[str, Any] | None) -> FileRef | None:
    if not obj or "file_id" not in obj:
        return None
    return FileRef(
        file_id=str(obj["file_id"]),
        file_name=obj.get("file_name"),
        mime_type=obj.get("mime_type"),
        size=int(obj["file_size"]) if obj.get("file_size") is not None else None,
    )


class MessengerAdapter(ABC):
    platform: ClassVar[str]
    default_base: ClassVar[str]

    def __init__(
        self,
        token: str,
        *,
        webhook_secret: str | None = None,
        base_url: str | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self.webhook_secret = webhook_secret
        self.base_url = (base_url or self.default_base).rstrip("/")
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=70.0))

    def __repr__(self) -> str:
        return f"{type(self).__name__}(token=<redacted>)"

    @abstractmethod
    def _forward_info(self, message: Mapping[str, Any]) -> tuple[bool, Any]:
        """(is_forwarded, unix forward date or None)."""

    @abstractmethod
    def verify_webhook(self, headers: Mapping[str, str], path_secret: str | None) -> bool:
        """Constant-time check that a webhook call really comes from the platform."""

    def _parse_callback(
        self, update: Mapping[str, Any], callback: Mapping[str, Any]
    ) -> IncomingMessage | None:
        sender = callback.get("from")
        message = callback.get("message")
        data = callback.get("data")
        if not isinstance(message, Mapping) or not isinstance(sender, Mapping):
            return None
        chat = message.get("chat")
        if not isinstance(chat, Mapping) or chat.get("type") != "private":
            return None
        if not sender.get("id") or sender.get("is_bot") or chat.get("id") != sender["id"]:
            return None
        if not callback.get("id") or not message.get("message_id"):
            return None
        if not isinstance(data, str) or not 1 <= len(data.encode()) <= 64:
            return None
        return IncomingMessage(
            platform=self.platform,
            update_id=int(update["update_id"]),
            message_id=int(message["message_id"]),
            chat_id=int(chat["id"]),
            user_id=int(sender["id"]),
            date=unix(message.get("date", 0)),
            callback_id=str(callback["id"]),
            callback_data=data,
        )

    def parse_update(self, update: Mapping[str, Any]) -> IncomingMessage | None:
        callback = update.get("callback_query")
        if isinstance(callback, Mapping):
            return self._parse_callback(update, callback)
        message = update.get("message")
        if not isinstance(message, Mapping):
            return None
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if chat.get("type") != "private" or sender.get("is_bot"):
            return None
        text = str(message.get("text") or message.get("caption") or "")
        command, args = None, text
        if text.startswith("/"):
            head, _, rest = text.partition(" ")
            command = head[1:].split("@", 1)[0].lower() or None
            args = rest.strip()
        photos = message.get("photo") or []
        largest = max(photos, key=lambda p: p.get("file_size") or 0) if photos else None
        forwarded, forward_ts = self._forward_info(message)
        return IncomingMessage(
            platform=self.platform,
            update_id=int(update["update_id"]),
            message_id=int(message["message_id"]),
            chat_id=int(chat["id"]),
            user_id=int(sender.get("id", chat["id"])),
            date=unix(message.get("date", 0)),
            text=text,
            command=command,
            args=args if command else "",
            voice=_file(message.get("voice")) or _file(message.get("audio")),
            document=_file(message.get("document")),
            photo=_file(largest),
            forwarded=forwarded,
            forward_date=unix(forward_ts) if forward_ts else None,
        )

    def _method_url(self, method: str) -> str:
        return f"{self.base_url}/bot{self._token}/{method}"

    def file_url(self, file_path: str) -> str:
        return f"{self.base_url}/file/bot{self._token}/{file_path}"

    async def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> Any:
        try:
            if files:
                response = await self._http.post(
                    self._method_url(method), data=payload, files=files
                )
            else:
                response = await self._http.post(self._method_url(method), json=payload or {})
        except httpx.HTTPError as exc:
            raise BotApiError(method, None, type(exc).__name__) from None
        try:
            body = response.json()
        except ValueError:
            raise BotApiError(method, response.status_code, "non-JSON response") from None
        if not body.get("ok"):
            code = body.get("error_code")
            raise BotApiError(
                method, code if isinstance(code, int) else response.status_code, "request rejected"
            )
        return body.get("result")

    async def answer_callback(self, callback_id: str) -> None:
        await self.call("answerCallbackQuery", {"callback_query_id": callback_id})

    async def send_text(
        self,
        chat_id: int,
        text: str,
        reply_to: int | None = None,
        *,
        keyboard: Keyboard | None = None,
    ) -> None:
        parts = split_text(text)
        for index, part in enumerate(parts):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": part}
            if reply_to and index == 0:
                payload["reply_to_message_id"] = reply_to
            if keyboard and index == len(parts) - 1:
                payload["reply_markup"] = {
                    "inline_keyboard": [
                        [{"text": label, "callback_data": data} for label, data in row]
                        for row in keyboard
                    ]
                }
            await self.call("sendMessage", payload)

    async def send_document(
        self, chat_id: int, filename: str, data: bytes, caption: str | None = None
    ) -> None:
        payload = {"chat_id": str(chat_id)}
        if caption:
            payload["caption"] = caption
        await self.call("sendDocument", payload, files={"document": (filename, data)})

    async def download(self, file: FileRef, max_bytes: int) -> bytes:
        if file.size is not None and file.size > max_bytes:
            raise FileTooLarge(file.file_id)
        info = await self.call("getFile", {"file_id": file.file_id})
        if info.get("file_size") and int(info["file_size"]) > max_bytes:
            raise FileTooLarge(file.file_id)
        try:
            async with self._http.stream("GET", self.file_url(info["file_path"])) as response:
                if response.status_code >= 400:
                    raise BotApiError("download", response.status_code, "file download failed")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise FileTooLarge(file.file_id)
        except httpx.HTTPError as exc:
            raise BotApiError("download", None, type(exc).__name__) from None
        return bytes(data)

    async def get_updates(self, offset: int | None, timeout_s: int = 50) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout_s}
        if self.platform == "telegram":
            payload["allowed_updates"] = ["message", "callback_query"]
        if offset is not None:
            payload["offset"] = offset
        result = await self.call("getUpdates", payload)
        return list(result or [])

    async def delete_webhook(self) -> None:
        await self.call("deleteWebhook", {})

    @abstractmethod
    def webhook_path(self) -> str:
        """Path (on PUBLIC_URL) this platform's webhook is served at."""

    @abstractmethod
    async def set_webhook(self, public_url: str) -> None: ...

    async def set_commands(self, commands: list[tuple[str, str]]) -> None:
        await self.call(
            "setMyCommands",
            {"commands": [{"command": c, "description": d} for c, d in commands]},
        )

    async def aclose(self) -> None:
        await self._http.aclose()


class TelegramAdapter(MessengerAdapter):
    platform = "telegram"
    default_base = "https://api.telegram.org"

    def _forward_info(self, message: Mapping[str, Any]) -> tuple[bool, Any]:
        origin = message.get("forward_origin")
        if isinstance(origin, Mapping):
            return True, origin.get("date")
        if message.get("forward_date"):  # pre-7.0 shape, still seen from some clients
            return True, message.get("forward_date")
        return False, None

    def verify_webhook(self, headers: Mapping[str, str], path_secret: str | None) -> bool:
        if not self.webhook_secret:
            return False
        given = headers.get("x-telegram-bot-api-secret-token", "")
        return hmac.compare_digest(given.encode(), self.webhook_secret.encode())

    def webhook_path(self) -> str:
        return "/webhook/telegram"

    async def set_webhook(self, public_url: str) -> None:
        if not self.webhook_secret:
            raise ValueError("GANJEH_TELEGRAM_WEBHOOK_SECRET is required for webhooks")
        await self.call(
            "setWebhook",
            {
                "url": public_url.rstrip("/") + self.webhook_path(),
                "secret_token": self.webhook_secret,
                "allowed_updates": ["message", "callback_query"],
            },
        )


class BaleAdapter(MessengerAdapter):
    platform = "bale"
    default_base = "https://tapi.bale.ai"

    def _forward_info(self, message: Mapping[str, Any]) -> tuple[bool, Any]:
        forwarded = bool(
            message.get("forward_from")
            or message.get("forward_from_chat")
            or message.get("forward_date")
        )
        return forwarded, message.get("forward_date")

    def verify_webhook(self, headers: Mapping[str, str], path_secret: str | None) -> bool:
        if not self.webhook_secret or path_secret is None:
            return False
        return hmac.compare_digest(path_secret.encode(), self.webhook_secret.encode())

    def webhook_path(self) -> str:
        if not self.webhook_secret:
            raise ValueError("GANJEH_BALE_WEBHOOK_SECRET is required for webhooks")
        return f"/webhook/bale/{self.webhook_secret}"

    async def set_webhook(self, public_url: str) -> None:
        # Bale's setWebhook takes only `url`; the secret travels in the path.
        await self.call("setWebhook", {"url": public_url.rstrip("/") + self.webhook_path()})


ADAPTERS: dict[str, type[MessengerAdapter]] = {
    TelegramAdapter.platform: TelegramAdapter,
    BaleAdapter.platform: BaleAdapter,
}
