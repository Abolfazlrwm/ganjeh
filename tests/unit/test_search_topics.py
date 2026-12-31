from __future__ import annotations

from ganjeh_core.search.topics import competing_topic, missing_topic


def test_isolate_a_qualifier_even_when_two_words_and_both_rankers_agree() -> None:
    entrance = "کارت ورود به نمایشگاه چاپ در جیب کت است."
    query = "كارتِ ورود به خوابگاه رو کجا گذاشتم؟"
    assert missing_topic(query, entrance, []) == "خوابگاه"
    assert missing_topic("کارت ورود به خوابگاه", entrance, []) == "خوابگاه"
    assert missing_topic("کارت ورود به نمایشگاه", entrance, []) is None
    assert missing_topic("رسید سفارش میز چوبی را کی گرفتم؟", "رسید سفارش کاغذ", []) == "میز چوبی"
    assert missing_topic("بار قطار مسافری", "بار هواپیمای مسافری", []) == "قطار"


def test_do_not_assemble_the_subject_from_separate_passages() -> None:
    lead = "برنامه سفر به سمنان"
    query = "برنامه سفر مشهد"
    split = ["برنامه مسابقهٔ مشهد", "زمان سفر مشهد"]
    assert missing_topic(query, lead, split) == "مشهد"
    assert missing_topic(query, lead, [*split, "برنامهٔ سفر به مشهد"]) is None


def test_spelling_variants_are_not_new_subjects() -> None:
    note = "رزرو هتل اصفهان"
    for word in ("اصفهان", "اصفاهن", "اصفھان", "اصفان", "اصفهاان", "اصفهانم"):
        assert missing_topic(f"رزرو هتل {word}", note, []) is None
    assert missing_topic("رزرو هتل کرمان", note, []) == "کرمان"
    assert missing_topic("قطار رشت", "قطار دشت", []) == "رشت"
    assert missing_topic("مخزن آب‌سردکن‌ها", "مخزن آب‌سردکن", []) is None
    assert missing_topic("بلیت سالنها", "بلیت سالن", []) is None


def test_shortcuts_and_unsupported_shapes_do_not_trigger_an_extra_query() -> None:
    note = "ظرف مخصوص پیک‌نیک را گذاشتم توی سبد"
    for query in (
        "",
        "ظرف",
        "یک ظرف",
        "ظرف را کجا گذاشتم؟",
        "zarf ghaza",
        "ظرف blue",
        "ظرف ۱۲۳",
        "ظرف شماره A77",
        "ظرف آب",
        "مرغ دریایی",
        "چطور ظرف بخرم؟",
        "سفارش ظرف شکسته",
        "ظرف شیشه‌ای بلند آشپزخانهٔ مادر",
    ):
        assert missing_topic(query, note, []) is None, query


def test_missing_words_alone_do_not_establish_a_different_subject() -> None:
    assert competing_topic("قاب عگس دست‌جمعی", "قاب عکس دسته‌جمعی", []) is None
    assert competing_topic("جک ماشین دسته‌ش کجاست؟", "دستهٔ جک ماشین زیر صندلی است", []) is None
    assert competing_topic("برنامهٔ سفر زمستان", "برای سفر کفش مناسب ببرم", []) is None
    assert (
        competing_topic("کارت ورود به خوابگاه", "کارت ورود به نمایشگاه", ["کارت ورود به خوابگاه"])
        is None
    )
    assert competing_topic("رسید سفارش قهوه", "رسید سفارش را بگیرم", []) is None
    assert competing_topic("پرونده حقوقی", "پرونده ۴۷۵۱", []) is None


def test_shared_position_must_precede_the_differing_word() -> None:
    query = "کارت ورود به خوابگاه رو کجا گذاشتم؟"
    note = "برای فردا، کارت ورود به نمایشگاه در جیب کت است."
    assert competing_topic(query, note, ["شهریه خوابگاه"]) == "خوابگاه"
    assert competing_topic("هزینهٔ انبارداری", "هزینهٔ بسته‌بندی", []) == "انبارداری"
    assert competing_topic("مدرک ثبت شرکت", "مدرک ثبت پتنت", []) == "شرکت"
    assert competing_topic("کارت ورود به خوابگاه", "کارت ورودی نمایشگاه", []) is None
