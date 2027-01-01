from ganjeh_core.search.evidence import supported_positions


def test_price_belongs_to_the_same_product_and_clause() -> None:
    question = "قیمت کتاب فیزیک"
    missing = "کتاب فیزیک را خریدم."
    other = "کتاب تاریخ ۴۰۰ هزار تومان بود."
    assert supported_positions(question, [missing, other]) == []
    assert supported_positions(question, [f"{missing} {other}"]) == []
    assert supported_positions(question, [f"کتاب فیزیک فردا می‌رسد، {other}"]) == []
    assert supported_positions(
        question,
        [other, "کتاب فیزیک، هفتاد هزار تومن", missing, f"{missing} قیمتش ۶۰۰ هزار تومان شد."],
    ) == [1, 3]


def test_free_is_a_price_but_an_unknown_charge_is_not() -> None:
    notes = ["هزینه حمل بار را ننوشتم.", "حمل بار رایگان بود.", "حمل بار با تومن حساب می‌شود."]
    assert supported_positions("هزینه حمل بار", notes) == [1]
    assert supported_positions("قیمت حمل بار", notes) == [1]
    assert supported_positions("هزینه حمل بار را از کی بپرسم؟", notes) is None


def test_clock_duration_and_calendar_dates_do_not_substitute_for_each_other() -> None:
    notes = [
        "مستند یک ساعت و بیست دقیقه طول می‌کشد.",
        "پخش مستند ساعت ۲۱:۳۰ شروع می‌شود.",
        "مستند ٢٠:١٥ پخش می‌شود.",
        "پخش مستند ۱۵ آذر است.",
    ]
    assert supported_positions("ساعت پخش مستند", notes) == [1, 2]
    assert supported_positions("مستند چند دقیقه‌ست؟", notes) == [0]
    assert supported_positions("تاریخ پخش مستند", notes) == [3]
    assert supported_positions("تاریخ تحویل میز", ["رسید تحویل میز ۲۳۴۵"]) == []


def test_colloquial_names_use_the_same_normalization_as_wording() -> None:
    notes = ["كتابخونه مركزي از ٨ صبح باز است.", "کتابخانه مرکزی در حال بازسازی است."]
    assert supported_positions("ساعت کار کتابخانهٔ مرکزی", notes) == [0]
    assert supported_positions(
        "نشانی داروخانه", ["آدرس داروخانه را ندارم.", "داروخونه توی خیابون بهار است."]
    ) == [1]


def test_contact_and_tracking_queries_need_the_right_kind_of_number() -> None:
    notes = ["آزمایشگاه ۴۲۱ نمونه دریافت کرد.", "آزمایشگاه، داخلی: ۴۲۱"]
    assert supported_positions("شماره داخلی آزمایشگاه", notes) == [1]
    receipts = ["رسید خرید آینه ۴۰۰ هزار تومان است.", "کد پیگیری آینه B-۴۰۱۲ است."]
    assert supported_positions("کد پیگیری خرید آینه", receipts) == [1]
    assert supported_positions("شماره تماس آزمایشگاه", notes[:1]) == []


def test_units_match_a_value_not_any_number() -> None:
    assert supported_positions("فرش چند متره؟", ["فرش ۷ کیلو است.", "فرش ۴ متر است."]) == [1]
    assert supported_positions("دمای آب چند درجه است؟", ["۲۷ لیتر آب", "دمای آب ۲۷ درجه"]) == [1]
    assert supported_positions("کوله چند کیلو بود؟", ["کوله هشت کیلوگرم است."]) == [0]
    assert supported_positions("قطر آینه چند سانت بود؟", ["قطر آینه ٣٢ سانتی‌متر بود."]) == [0]


def test_a_competing_qualifier_must_describe_the_requested_object() -> None:
    notes = ["کلید انبار شرقی را برداشتم.", "کلید انبار غربی پشت در است."]
    assert supported_positions("کلید انبار غربی کجاست؟", notes) == [1]
    assert supported_positions("قبض گاز باغ", ["قبض آب باغ را دادم."]) == []
    assert supported_positions("پسورد شبکه خونه", ["گذرواژه شبکه دفتر توی کشو است."]) == []
    assert supported_positions("کلید انبار غربی", ["ورودی شرقی کنار نگهبانی است."]) is None
    assert supported_positions("خشکشویی خیابان بهار", ["خشکشویی خیابان بهارر"]) is None


def test_title_searches_need_a_subject_but_free_recall_is_not_an_exact_phrase() -> None:
    assert supported_positions("طرز تهیه کیک شکلاتی", ["موس شکلاتی", "کیک شکلاتی خانگی"]) == [1]
    assert supported_positions("کتاب", ["داستان برای بچه‌ها"]) is None
    note = "خمیر نان را شب در یخچال بگذارم. صبح آماده‌اش کنم."
    assert supported_positions("خمیر صبحانه شب کجا بمونه؟", [note]) is None
