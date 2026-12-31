from __future__ import annotations

from ganjeh_core.search.wording import matching_passages


def test_both_spellings_need_the_same_second_concept() -> None:
    for spoken, other in (
        ("گذرنامهٔ موقت", "پاسپورت موقت"),
        ("آدرس داروخونه", "نشانی داروخانه"),
        ("صبحونه مهمونا", "صبحانه مهمان‌ها"),
        ("بکاپ پروژه", "نسخهٔ پشتیبان پروژه"),
        ("رمز عبور مودم", "گذرواژهٔ مودم"),
        ("صورت‌حساب پارکینگ", "فاکتور پارکینگ"),
        ("خیابون شمالی", "خيابان شمالي"),
        ("ساعت کار بيمارستون", "ساعت کار بیمارستان"),
    ):
        assert matching_passages(spoken, ["تمرین", other]) == [1]
        assert matching_passages(other, [spoken]) == [0]
    assert matching_passages("پاسپورت", ["گذرنامه"]) is None
    assert matching_passages("پاسپورت پاسپورت", ["گذرنامه گذرنامه"]) is None


def test_do_not_mix_subjects_or_override_more_specific_text() -> None:
    query = "پاسپورت دانشجویی"
    assert matching_passages(query, ["گذرنامهٔ کودک", "کارت دانشجویی"]) is None
    assert matching_passages(query, ["گذرنامه. دانشجویی"]) is None
    assert matching_passages(query, ["گذرنامه؛ دانشجویی"]) is None
    assert matching_passages(query, ["گذرنامه دانشجویی", "پاسپورت دانشجویی"]) is None
    assert matching_passages(query, ["گذرنامه دانشجویی نیست"]) is None
    assert matching_passages("بلیط از تبریز", ["بلیت به تبریز"]) is None
    assert matching_passages("شماره گذرنامه ۰۰۴۲", ["شماره پاسپورت ۴۲"]) is None
    assert matching_passages("کارت ورود به خوابگاه", ["کارت ورود به نمایشگاه"]) is None
    assert matching_passages("آدرس خونه و مدرسه", ["نشانی خانه مدرسه"]) is None
    assert matching_passages("شهر کارون", ["شهر کاران"]) is None
    assert matching_passages("نسخه پشتیبان فایل", ["نسخه چاپی فایل"]) is None


def test_match_every_supporting_passage_once() -> None:
    notes = ["پسورد شبکه. گذرواژه شبکه", "شبکه برق", "رمز عبور شبکه"]
    assert matching_passages("گذرواژهٔ شبکه", notes) is None
    assert matching_passages("گذرواژهٔ شبکه", [notes[0].split(".")[0], *notes[1:]]) == [0, 2]
    assert matching_passages("گذرواژهٔ شبکه", ["پسورد شبکه. پسورد شبکه"]) == [0]


def test_passenger_and_driver_are_scoped_to_vehicle_mirrors() -> None:
    notes = ["آینه بغل سمت راننده", "آینه بغل سمت شاگرد خودرو را سفارش دادم."]
    assert matching_passages("آینهٔ راست رو نو خریدم یا دست‌دوم؟", notes) == [1]
    assert matching_passages("آینه سمت چپ ماشین", notes) == [0]
    assert matching_passages("آینه‌ی سمت راست", notes) == [1]
    assert matching_passages("آینهٔ سمت شاگرد", ["آینهٔ سمت راست"]) == [0]
    assert matching_passages("آینه طرف راننده", ["آینه چپ خودرو"]) == [0]
    assert matching_passages("آینهٔ راست", notes[:1]) == []
    assert matching_passages("سمت راست", notes) is None
    assert matching_passages("شاگرد کلاس", ["پنجره سمت راست کلاس"]) is None
    assert matching_passages("آینه سمت راست اتاق", notes) is None
    assert matching_passages("آینه سمت شاگرد", ["آینه سمت راست اتاق"]) is None
    assert matching_passages("آینه راست", ["آینه سمت شاگرد کلاس موسیقی"]) is None


def test_mixed_or_reversed_directions_do_not_confirm_a_match() -> None:
    query = "آینهٔ سمت راست"
    assert matching_passages(query, ["آینهٔ بغل سمت شاگرد خودروی فرمان‌راست"]) is None
    assert matching_passages(query, ["ماشین RHD؛ آینه بغل سمت شاگرد"]) is None
    assert matching_passages(query, ["آینه بغل سمت راننده نه شاگرد"]) is None
    assert matching_passages(query, ["آینهٔ بغل سمت شاگرد و راننده"]) is None
    assert matching_passages("آینه بغل چپ و راست", ["آینه سمت راننده"]) is None
    assert (
        matching_passages("آینهٔ راست رو در ماشین فرمان راست عوض کنم؟", ["آینه سمت شاگرد"]) is None
    )
