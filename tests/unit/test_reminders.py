from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from ganjeh_core.crypto import MasterKey, generate_key
from ganjeh_core.db.models import Reminder, ReminderStatus
from ganjeh_core.jalali import TEHRAN, jalali_to_gregorian
from ganjeh_core.reminders import has_trigger, next_occurrence, parse_reminder
from ganjeh_core.store import Store

# Tuesday 17 Azar 1405, 10:00 Tehran
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=TEHRAN)


def local(text: str) -> tuple[datetime, str]:
    parsed = parse_reminder(text, NOW)
    assert parsed is not None, text
    return parsed.due_at.astimezone(TEHRAN), parsed.text


def test_day_and_month_name_in_the_future() -> None:
    due, what = local("۲۵ آذر یادم بنداز قسط وام رو بدم")
    assert due == datetime(2026, 12, 16, 9, 0, tzinfo=TEHRAN)
    assert what == "قسط وام رو بدم"


def test_past_day_and_month_rolls_to_next_year() -> None:
    due, _ = local("۵ آذر یادم بنداز تولد سارا")
    assert due.date() == datetime(2027, 11, 26).date()  # 5 Azar 1406


def test_explicit_date_and_evening_time() -> None:
    due, what = local("1405/10/01 ساعت ۸:۳۰ شب یادآوری کن جلسه")
    assert due == datetime(2026, 12, 22, 20, 30, tzinfo=TEHRAN)
    assert what == "جلسه"


@pytest.mark.parametrize(
    ("text", "delta"),
    [
        ("۲ ساعت دیگه یادم بنداز زنگ بزنم", timedelta(hours=2)),
        ("نیم ساعت بعد یادم بنداز", timedelta(minutes=30)),
        ("سه روز دیگر یادآوری کن", timedelta(days=3)),
        ("یه هفته دیگه یادم بنداز", timedelta(weeks=1)),
        ("10 دقیقه دیگه یادم بنداز چای", timedelta(minutes=10)),
    ],
)
def test_relative_expressions(text: str, delta: timedelta) -> None:
    due, _ = local(text)
    assert due == NOW + delta


def test_tomorrow_defaults_to_nine() -> None:
    due, what = local("فردا یادم بنداز نون بخرم")
    assert due == datetime(2026, 12, 9, 9, 0, tzinfo=TEHRAN)
    assert what == "نون بخرم"


def test_day_after_tomorrow_with_zwnj() -> None:
    due, _ = local("پس‌فردا ساعت ۱۱ صبح یادم بنداز")
    assert due == datetime(2026, 12, 10, 11, 0, tzinfo=TEHRAN)


def test_tonight_defaults_to_nine_pm() -> None:
    due, _ = local("امشب یادم بنداز دارو")
    assert due == datetime(2026, 12, 8, 21, 0, tzinfo=TEHRAN)


def test_weekday_is_next_occurrence() -> None:
    due, _ = local("شنبه یادم بنداز")
    assert due.date() == datetime(2026, 12, 12).date()
    due, _ = local("سه‌شنبه ساعت ۱۰ یادم بنداز")  # today is Tuesday -> next week
    assert due == datetime(2026, 12, 15, 10, 0, tzinfo=TEHRAN)


def test_recurring_weekday_uses_tehran_time() -> None:
    request = parse_reminder("هر شنبه ساعت ۹ صبح یادم بنداز تمرین", NOW)
    assert request is not None
    assert request.recurrence == "weekly:5"
    assert request.text == "تمرین"
    first = datetime(2026, 12, 12, 9, tzinfo=TEHRAN)
    assert request.due_at == first.astimezone(UTC)
    assert next_occurrence(request.recurrence, first, time(9)) == (
        first + timedelta(weeks=1)
    ).astimezone(UTC)


def test_monthly_recurrence_skips_jalali_months_without_requested_day() -> None:
    now = datetime.combine(jalali_to_gregorian(1405, 7, 2), time(12), TEHRAN)
    request = parse_reminder("هر ماه ۳۱ام یادآوری کن مرور برنامه", now)
    assert request is not None
    assert request.recurrence == "jalali-monthly:31"
    assert request.text == "مرور برنامه"
    assert request.due_at == datetime.combine(
        jalali_to_gregorian(1406, 1, 31), time(9), TEHRAN
    ).astimezone(UTC)
    assert parse_reminder("هر ماه ۳۲ام یادم بنداز", now) is None


def test_recurring_reminder_can_use_a_still_upcoming_time_today() -> None:
    request = parse_reminder("هر سه‌شنبه ساعت ۱۱ صبح یادم باشه", NOW)
    assert request is not None
    assert request.due_at == (NOW + timedelta(hours=1)).astimezone(UTC)


async def test_claim_advances_overdue_recurring_rows_without_replaying_missed_occurrences() -> None:
    due = datetime(2026, 12, 12, 9, tzinfo=TEHRAN).astimezone(UTC)
    now = due + timedelta(weeks=2, hours=1)
    recurring = Reminder(
        id=1,
        user_id=2,
        due_at=due,
        status=ReminderStatus.PENDING,
        recurrence="weekly:5",
        text_ct=b"recurring",
    )
    once = Reminder(
        id=3,
        user_id=4,
        due_at=due,
        status=ReminderStatus.PENDING,
        text_ct=b"once",
    )
    session = AsyncMock(spec=AsyncSession)
    session.scalars.return_value = [recurring, once]
    store = Store(MasterKey(generate_key()))

    assert await store.claim_due_reminders(session, now) == [(1, 2, b"recurring"), (3, 4, b"once")]
    stmt = session.scalars.await_args.args[0].compile(dialect=postgresql.dialect())
    assert "FOR UPDATE SKIP LOCKED" in str(stmt)
    assert recurring.due_at == due + timedelta(weeks=3)
    assert recurring.status == ReminderStatus.PENDING
    assert once.status == ReminderStatus.SENT
    assert recurring.sent_at == once.sent_at == now
    session.flush.assert_awaited_once()


def test_bare_afternoon_hour_and_time_passed_today() -> None:
    due, _ = local("ساعت ۵ یادم بنداز")
    assert due == datetime(2026, 12, 8, 17, 0, tzinfo=TEHRAN)
    due, _ = local("ساعت ۹ صبح یادم بنداز")
    assert due == datetime(2026, 12, 9, 9, 0, tzinfo=TEHRAN)


def test_without_time_expression_returns_none() -> None:
    assert parse_reminder("یادم بنداز یه چیزی", NOW) is None


def test_invalid_date_returns_none() -> None:
    assert parse_reminder("1404/12/30 یادم بنداز", NOW) is None


def test_result_is_utc_and_naive_now_rejected() -> None:
    parsed = parse_reminder("فردا یادم بنداز", NOW)
    assert parsed is not None
    assert parsed.due_at.utcoffset() == timedelta(0)
    with pytest.raises(ValueError, match="aware"):
        parse_reminder("فردا", datetime(2026, 1, 1))


def test_has_trigger() -> None:
    assert has_trigger("فردا یادم بنداز")
    assert has_trigger("/remind فردا")
    assert not has_trigger("یادداشت معمولی")
