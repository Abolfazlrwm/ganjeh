"""Forwarded bank SMS -> transaction, via Abolfazlrwm/bank-sms-ir."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime

import bank_sms_ir

from ganjeh_core.jalali import TEHRAN, jalali_to_gregorian
from ganjeh_core.text import to_persian_digits


@dataclass(frozen=True)
class BankTransaction:
    bank: str | None
    bank_name: str | None
    direction: str  # "in" | "out"
    amount_rial: int
    balance_rial: int | None
    channel: str
    occurred_at: datetime  # aware
    date_from_sms: bool

    def to_record(self) -> dict[str, object]:
        record = asdict(self)
        record["occurred_at"] = self.occurred_at.isoformat()
        return record


def parse_bank_sms(text: str, received_at: datetime) -> BankTransaction | None:
    """Parse a forwarded bank SMS. Requires a recognised bank and a completed transaction.

    Forwarded messages carry no SMS sender, so the bank is recognised from the
    body; anything ambiguous (balance-only notices, OTPs, adverts) is ignored.
    """
    parsed = bank_sms_ir.parse(text)
    if parsed is None or parsed.kind != "transaction" or parsed.bank is None:
        return None
    if parsed.amount is None or parsed.direction not in ("in", "out"):
        return None
    occurred_at, from_sms = received_at.astimezone(UTC), False
    date = parsed.date
    if date is not None and date.year and date.month and date.day:
        try:
            day = jalali_to_gregorian(date.year, date.month, date.day)
            occurred_at = datetime(
                day.year,
                day.month,
                day.day,
                date.hour if date.hour is not None else 12,
                date.minute or 0,
                date.second or 0,
                tzinfo=TEHRAN,
            ).astimezone(UTC)
            from_sms = True
        except ValueError:
            pass
    return BankTransaction(
        bank=parsed.bank,
        bank_name=parsed.bank_name,
        direction=parsed.direction,
        amount_rial=int(parsed.amount),
        balance_rial=int(parsed.balance) if parsed.balance is not None else None,
        channel=parsed.channel,
        occurred_at=occurred_at,
        date_from_sms=from_sms,
    )


def format_toman(rial: int) -> str:
    return to_persian_digits(f"{rial // 10:,}").replace(",", "٬") + " تومان"
