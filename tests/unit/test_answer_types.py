from ganjeh_core.search.answer_types import answer_positions, question_type, screen_answer


def test_who_and_when_need_different_evidence() -> None:
    passages = [
        "پروژکتور را به آزاده تحویل دادم.",
        "پروژکتور را شنبه تحویل دادم.",
        "پروژکتور را از نوید قرض گرفتم.",
    ]
    for wanted, prompt in enumerate(
        (
            "پروژکتور رو به کی تحویل دادم؟",
            "پروژکتور رو کی تحویل دادم؟",
            "پروژکتور رو از کی قرض گرفتم؟",
        )
    ):
        assert screen_answer(prompt, passages, deferred=False) == ([wanted], [])


def test_promote_only_a_single_explicit_transfer_in_the_right_direction() -> None:
    query = "جعبه سازم رو به کی قرض دادم؟"
    note = "جعبه ویولا را به بهار امانت دادم."
    assert screen_answer(query, [note], deferred=True) == ([0], [])
    assert screen_answer(query, [note, "جعبه فلوت را به نرگس دادم."], deferred=True) is None
    for wrong in (
        "جعبه گیتار را از مهسا قرض گرفتم.",
        "جعبه نقاشی را به مهسا قرض دادم.",
        "جعبه گیتار را به مهسا قرض ندادم.",
        "جعبه گیتار را به کسی ندادم.",
        "جعبه گیتار را به رنگ سبز سفارش دادم.",
        "جعبه گیتار خراب شد. دفتر را به مهسا دادم.",
    ):
        assert screen_answer(query, [wrong], deferred=True) is None
        assert answer_positions(query, [wrong], deferred=False) == []
    assert (
        answer_positions(
            "جعبه ویولا رو به کی قرض دادم؟", ["جعبه ساز را به سارا دادم."], deferred=False
        )
        == []
    )


def test_only_the_named_object_supplies_an_attribute() -> None:
    prompt = "جعبه‌ی ویولا چه رنگیه؟"
    unrelated = [
        "جعبه ویولا را به بهار دادم. کیف فلوت قرمز است.",
        "جعبه ویولا را داخل کیف آبی گذاشتم.",
        "جعبه ویولا چوبی است؛ رنگش را هنوز نمی‌دانم.",
        "جعبه ویولا آبی نیست.",
        "جعبه مداد فیروزه‌ای بود.",
    ]
    assert answer_positions(prompt, unrelated, deferred=False) == []
    notes = [*unrelated, "جعبه ویولا را عوض کردم. رنگش سرمه‌ای است.", "جعبه ویولا سبز بود."]
    assert screen_answer(prompt, notes, deferred=False) == ([5, 6], [])
    assert screen_answer("جنس جعبه ویولا چیه؟", notes, deferred=False) == ([2], [])
    assert screen_answer(prompt, unrelated[:1], deferred=False) == ([], [0])
    assert screen_answer(prompt, unrelated[-1:], deferred=False) == ([], [])


def test_a_storage_location_is_not_a_vendor_or_the_stored_object() -> None:
    passages = ["دوربین را توی کمد گذاشتم.", "دوربین را از فروشگاه سپهر خریدم."]
    assert screen_answer("دوربین را از کجا خریدم؟", passages, deferred=False) == ([1], [])
    assert answer_positions("کمد کجاست؟", passages[:1], deferred=False) == []
    assert answer_positions("کوله کجاست؟", passages[:1], deferred=False) == []


def test_keep_a_spelling_variant_and_ignore_a_leading_time_modifier() -> None:
    assert answer_positions(
        "سایه‌بان تراس چه رنگی بود؟", ["سایبان تراس زرد بود."], deferred=False
    ) == [0]
    assert answer_positions(
        "بعد از تمرین کلید پیش کی موند؟", ["کلید را به مربی برگرداندم."], deferred=False
    ) == [0]


def test_leave_ambiguous_or_unrecognized_questions_alone() -> None:
    for query in (
        "کی گفته؟",
        "موعد جلسه کی و کجا بود؟",
        "رنگ اتاق",
        "به کی زنگ بزنم؟",
        "از کجا بفهمم؟",
    ):
        assert question_type(query) is None
        assert screen_answer(query, ["یادداشت"], deferred=False) is None
    assert screen_answer("کجاست؟", ["کوچه"], deferred=False) is None
    assert screen_answer("جنس کیف چیه؟", ["کیف از چرم ساخته شده."], deferred=False) is None


def test_a_return_and_a_purchase_are_not_the_loan() -> None:
    notes = [
        "دفتر را به بهار پس دادم.",
        "دفتر را دوشنبه خریدم.",
        "دفتر را پنجشنبه به زهرا امانت دادم.",
        "دفتر را به نیلوفر قرض دادم.",
    ]
    assert answer_positions("دفتر رو به کی قرض دادم؟", notes, deferred=False) == [2, 3]
    assert answer_positions("دفتر رو کی قرض دادم؟", notes, deferred=False) == [2]
    assert answer_positions("دفتر رو به چه کسی پس دادم؟", notes, deferred=False) == [0]
    assert screen_answer("دفتر رو به کی قرض دادم؟", notes[:1], deferred=True) is None
    assert answer_positions("دفتر دست کیه؟", ["دفتر پیش از جلسه آماده است."], deferred=False) == []


def test_spoken_predicate_still_needs_the_right_owner() -> None:
    notes = ["کوله را عوض کردم. رنگش نارنجیه.", "کوله را توی ماشین سبز گذاشتم."]
    assert answer_positions("کوله چه رنگیه؟", notes, deferred=False) == [0]
    covers = ["جلد کاغذیه.", "جلد توی کیف چرمیه."]
    assert answer_positions("جلد از چه جنسیه؟", covers, deferred=False) == [0]


def test_the_neighbour_can_be_mentioned_first() -> None:
    passages = ["کیف آبی کنار جعبه است.", "جعبه را داخل کیف قرمز گذاشتم."]
    assert answer_positions("جعبه چه رنگیه؟", passages, deferred=False) == []
    assert answer_positions("کیف چه رنگیه؟", passages, deferred=False) == [0, 1]
