from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest
from redis.exceptions import RedisError
from sqlalchemy import select

from ganjeh_core.answer import NOT_FOUND
from ganjeh_core.db.models import User
from ganjeh_worker import pilot_search
from ganjeh_worker.search_replies import EMPTY, EXPIRED, MISSING, NEARBY, UNCERTAIN
from tests.integration import test_pilot
from tests.integration.test_pilot_replay import saved_id, visible_ids
from tests.integration.test_worker_flows import msg, say

w = test_pilot.w


@pytest.fixture
def uncertain(w, monkeypatch):
    settings = w.settings.model_copy(
        update={"hybrid_fallback_min_cosine": pilot_search.FALLBACK_FLOOR}
    )
    w.search = pilot_search.PilotSearch.from_settings(settings, None)
    model = Mock()
    model.embed_documents.side_effect = lambda texts: [[1.0, 0.0] for _ in texts]
    model.embed_query.return_value = [0.0, 1.0]
    monkeypatch.setattr(pilot_search, "model", lambda: model)
    return model


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_nearby_rechecks_the_archive_and_consumes_only_the_owners_button(
    w, uncertain, platform
):
    query = "مانیتور"
    saved = ["نمایشگر قدیمی را فروختم.", "نمایشگر جدید روی میز است.", "وسایل کوهنوردی"]
    first, second, _ = [saved_id(await say(w, msg(body, platform))) for body in saved]
    no_answer = await say(w, msg(f"/ask {query}", platform))
    assert no_answer.startswith(NOT_FOUND) and "/search" in no_answer
    assert await say(w, msg(f"؟{query}", platform)) == UNCERTAIN
    label, data = w.adapters[platform].keyboards[-1][0][0]
    assert label == NEARBY and data.startswith("near:") and len(data.encode()) <= 64
    assert query not in data
    async with w.sessions() as db:
        owner = await db.scalar(select(User.id).where(User.platform == platform))
    key = f"ganjeh:near:{owner}:{data.split(':')[1]}"
    assert 0 < await w.redis.ttl(key) <= 300
    payload = await w.redis.get(key)
    assert payload and all(value.encode() not in payload for value in [query, *saved])

    async def click(service=platform, account=100):
        return await say(
            w, msg(platform=service, user=account, callback_id="click", callback_data=data)
        )

    calls = uncertain.embed_documents.call_count
    assert await click(account=101) == EXPIRED
    assert await click("bale" if platform == "telegram" else "telegram") == EXPIRED
    assert await say(w, msg(f"/delete {first}", platform)) == "حذف شد."
    expanded = await click()
    assert visible_ids(expanded) == [second]
    assert saved[1] in expanded and saved[0] not in expanded and saved[2] not in expanded
    assert uncertain.embed_documents.call_count == calls
    assert await click() == EXPIRED
    assert not await w.redis.exists(key)


async def test_no_suggestion_after_deletion_or_expiry(w, uncertain):
    item = saved_id(await say(w, msg("گذرنامه توی کمد است.")))
    assert (await say(w, msg("؟۰۰۵۹"))).startswith("چیزی پیدا نکردم")
    assert not w.adapters["telegram"].keyboards
    uncertain.embed_query.assert_not_called()
    assert await say(w, msg("/search پاسپورت")) == UNCERTAIN
    data = w.adapters["telegram"].keyboards[-1][0][0][1]
    assert await say(w, msg(f"/delete {item}")) == "حذف شد."
    assert await say(w, msg(callback_id="removed", callback_data=data)) == EXPIRED
    assert await say(w, msg(callback_id="expired", callback_data="near:" + "a" * 16)) == EXPIRED
    assert await say(w, msg(callback_id="invalid", callback_data="near:bad")) == EXPIRED


async def test_missing_button_storage_does_not_disclose_uncertain_results(
    w, uncertain, monkeypatch
):
    note = "رایانه روی میز است."
    await say(w, msg(note))
    monkeypatch.setattr(w.redis, "set", AsyncMock(side_effect=RedisError))
    reply = await say(w, msg("؟کامپیوتر"))
    assert "دوباره جست‌وجو کن" in reply and note not in reply
    assert not w.adapters["telegram"].keyboards
    monkeypatch.setattr(w.redis, "getdel", AsyncMock(return_value="unexpected text"))
    invalid = msg(callback_id="invalid", callback_data="near:" + "b" * 16)
    assert await say(w, invalid) == EXPIRED


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_wrong_subject_creates_no_button_or_cached_list(w, uncertain, platform, monkeypatch):
    note = "کارت ورود به نمایشگاه چاپ توی جیب کت است."
    item = saved_id(await say(w, msg(note, platform)))
    query = "کارت ورود به خوابگاه رو کجا گذاشتم؟"
    answer = await say(w, msg(f"/ask {query}", platform))
    assert answer.startswith(NOT_FOUND) and "نمایشگاه" not in answer
    save = AsyncMock(wraps=w.redis.set)
    monkeypatch.setattr(w.redis, "set", save)
    assert await say(w, msg(f"؟{query}", platform)) == EMPTY
    assert not w.adapters[platform].keyboards
    save.assert_not_awaited()
    direct = await say(w, msg("؟کارت ورود به نمایشگاه", platform))
    assert visible_ids(direct) == [item]


@pytest.mark.parametrize("platform", ["telegram", "bale"])
async def test_only_the_matching_side_supplies_an_answer(w, uncertain, platform):
    driver = "آینه بغل سمت راننده در انبار است."
    passenger = "آینه بغل سمت شاگرد را از اوراقی گرفتم."
    await say(w, msg(driver, platform))
    query = "آینهٔ راست رو نو خریدم یا دست‌دوم؟"
    assert await say(w, msg(f"؟{query}", platform)) == EMPTY
    assert (await say(w, msg(f"/ask {query}", platform))).startswith(NOT_FOUND)
    expected = saved_id(await say(w, msg(passenger, platform)))
    reply = await say(w, msg(f"؟{query}", platform))
    assert visible_ids(reply) == [expected]
    assert "اوراقی" in reply and "راننده" not in reply
    answer = await say(w, msg(f"/ask {query}", platform))
    assert "اوراقی" in answer and "راننده" not in answer
    assert await say(w, msg(f"/delete {expected}", platform)) == "حذف شد."
    assert await say(w, msg(f"؟{query}", platform)) == EMPTY


async def test_wording_never_draws_context_from_a_different_account(w, uncertain):
    await say(w, msg("شبکهٔ شرکت", user=101))
    await say(w, msg("رمز عبور شبکه دفتر", user=100))
    await say(w, msg("گذرواژه شبکه شرکت", user=101))
    found = await say(w, msg("؟پسورد شبکه شرکت", user=101))
    assert "گذرواژه شبکه شرکت" in found and "دفتر" not in found
    other = await say(w, msg("؟پسورد شبکه شرکت", user=100))
    assert "گذرواژه شبکه شرکت" not in other


@pytest.mark.parametrize("platform", ["telegram", "bale"])
@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize(
    ("query", "note", "other", "source", "has_context"),
    [
        (
            "قیمت کتاب فیزیک",
            "کتاب فیزیک را از غرفه روبه‌رو گرفتم.",
            "قیمت کتاب فیزیک برای من ۹۰ هزار تومان بود.",
            "قیمت کتاب فیزیک هشتاد هزار تومان بود.",
            True,
        ),
        (
            "دمای فر برای پخت کروسان چند درجه است؟",
            "شیر ماست را تا دمای ۴۲ درجه خنک کنم.",
            "دمای فر برای پخت کروسان ۲۱۰ درجه است.",
            "برای پخت کروسان دمای فر را روی ۱۹۰ درجه تنظیم کنم.",
            False,
        ),
    ],
)
async def test_ask_cites_only_a_quantity_for_the_right_subject(
    w, uncertain, platform, busy, monkeypatch, query, note, other, source, has_context
):
    if busy:
        monkeypatch.setattr(pilot_search, "_on_cpu", AsyncMock(return_value=None))
    uncertain.embed_query.return_value = [1.0, 0.0]
    uncertain.embed_documents.side_effect = lambda texts: [
        [1.0, 0.0] if source in text else [0.99, 0.01] for text in texts
    ]
    first = saved_id(await say(w, msg(note, platform)))
    await say(w, msg(other, platform, user=101))
    assert (await say(w, msg(f"/ask {query}", platform))).startswith(NOT_FOUND)
    expected = MISSING["price"] if has_context else EMPTY
    assert await say(w, msg(f"؟{query}", platform)) == expected
    calls = uncertain.embed_documents.call_count
    assert calls == (0 if busy else 2)
    if has_context:
        label, data = w.adapters[platform].keyboards[-1][0][0]
        assert label == NEARBY
        expanded = await say(w, msg(platform=platform, callback_id="nearby", callback_data=data))
        assert visible_ids(expanded) == [first]
        assert uncertain.embed_documents.call_count == calls
    else:
        assert not w.adapters[platform].keyboards

    second = saved_id(await say(w, msg(source, platform)))
    assert visible_ids(await say(w, msg(f"/search {query}", platform))) == [second]
    answer = await say(w, msg(f"/ask {query}", platform))
    assert source in answer and note not in answer and other not in answer
    assert await say(w, msg(f"/delete {second}", platform)) == "حذف شد."
    assert await say(w, msg(f"؟{query}", platform)) == expected


@pytest.mark.parametrize("platform", ["telegram", "bale"])
@pytest.mark.parametrize("busy", [False, True])
async def test_loan_is_not_a_colour_source(w, uncertain, platform, busy, monkeypatch):
    if busy:
        monkeypatch.setattr(pilot_search, "_on_cpu", AsyncMock(return_value=None))
    loan = "جعبه ویولا را به بهار امانت دادم. قرار شد بعد از اجرا برگرداند."
    colour = "جعبه ویولا سرمه‌ای است."
    who = "جعبه سازم رو به کی قرض دادم؟"
    which = "جعبه ویولا چه رنگیه؟"
    uncertain.embed_query.return_value = [1.0, 0.0]
    uncertain.embed_documents.side_effect = lambda texts: [
        [1.0, 0.0] if colour in text else [0.99, 0.01] for text in texts
    ]
    first = saved_id(await say(w, msg(loan, platform)))
    await say(w, msg("جعبه ویولا قرمز است.", platform, user=101))
    assert visible_ids(await say(w, msg(f"؟{who}", platform))) == [first]
    assert loan in await say(w, msg(f"/ask {who}", platform))
    assert (await say(w, msg(f"/ask {which}", platform))).startswith(NOT_FOUND)
    hint = await say(w, msg(f"؟{which}", platform))
    assert hint == MISSING["color"] and "رنگ" in hint and "۵ دقیقه" in hint
    label, data = w.adapters[platform].keyboards[-1][0][0]
    assert label == NEARBY
    expanded = await say(w, msg(platform=platform, callback_id="context", callback_data=data))
    assert visible_ids(expanded) == [first]
    second = saved_id(await say(w, msg(colour, platform)))
    assert visible_ids(await say(w, msg(f"/search {which}", platform))) == [second]
    answer = await say(w, msg(f"/ask {which}", platform))
    assert colour in answer and loan not in answer and "قرمز" not in answer
    assert await say(w, msg(f"/delete {second}", platform)) == "حذف شد."
    assert await say(w, msg(f"؟{which}", platform)) == hint
