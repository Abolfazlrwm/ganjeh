"""Platform-neutral message model: what every adapter must produce."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class FileRef:
    file_id: str
    file_name: str | None = None
    mime_type: str | None = None
    size: int | None = None


@dataclass(frozen=True)
class IncomingMessage:
    platform: str
    update_id: int
    message_id: int
    chat_id: int
    user_id: int
    date: datetime
    text: str = ""  # message text, or the caption of a media message
    command: str | None = None  # "ask" for "/ask@ganjeh_bot ..."
    args: str = ""
    voice: FileRef | None = None  # voice note or audio file
    document: FileRef | None = None
    photo: FileRef | None = None  # largest size
    forwarded: bool = False
    forward_date: datetime | None = None
    callback_id: str | None = None
    callback_data: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["date"] = self.date.isoformat()
        data["forward_date"] = self.forward_date.isoformat() if self.forward_date else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IncomingMessage:
        values = dict(data)
        values["date"] = datetime.fromisoformat(values["date"])
        if values.get("forward_date"):
            values["forward_date"] = datetime.fromisoformat(values["forward_date"])
        for key in ("voice", "document", "photo"):
            if values.get(key):
                values[key] = FileRef(**values[key])
        return cls(**values)


def unix(ts: Any) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=UTC)
