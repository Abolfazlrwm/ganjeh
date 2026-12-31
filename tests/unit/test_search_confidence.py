from __future__ import annotations

from ganjeh_core.search.confidence import Separation, covers_query
from ganjeh_core.search.scoring import ChunkHit

RULE = Separation(neighbors=3, minimum_gap=0.125)


def test_coverage_requires_one_passage_and_one_match_per_word() -> None:
    assert covers_query("كتاب‌های قدیمی", ["یک کتاب قدیمی"])
    assert covers_query("ramz wifi", ["رمز وای‌فای کافه"])
    assert not covers_query("پمپ،بنزین", ["سرویس پمپ آب"])
    assert not covers_query("ساعت حرکت قطار", ["ساعت حرکت کشتی", "ایستگاه قطار"])
    assert not covers_query("از و در", ["از همین جا"])


def test_competitors_are_distinct_items_and_the_boundary_is_inclusive():
    top = ChunkHit(1, 1, 0.875)
    same_note = ChunkHit(2, 1, 0.875)
    second = ChunkHit(3, 2, 0.86)
    boundary = ChunkHit(4, 3, 0.75)
    far = ChunkHit(5, 4, 0.05)
    assert not RULE.uncertain("سفر", [], [top, same_note], [], fallback_floor=0.82)
    assert RULE.uncertain("سفر", [], [top, same_note, second], [], fallback_floor=0.82)
    assert not RULE.uncertain(
        "سفر", [], [top, same_note, second, boundary], [], fallback_floor=0.82
    )
    third = ChunkHit(4, 3, 0.76)
    assert RULE.uncertain("سفر", [], [top, second, third, far], [], fallback_floor=None)


def test_literal_reference_full_coverage_and_agreement_override_a_close_race():
    neighbors = [ChunkHit(9, 3, 0.84), ChunkHit(7, 2, 0.83)]
    lexical = [ChunkHit(7, 2, 2.5)]
    query = "کارت ورود"
    assert RULE.uncertain(query, lexical, neighbors, ["کارت بانکی"], fallback_floor=0.82)
    assert not RULE.uncertain(query, lexical, neighbors, ["کارت ورود به جلسه"], fallback_floor=0.82)
    agreed = [ChunkHit(8, 3, 1.1)]
    assert not RULE.uncertain(query, agreed, neighbors, [], fallback_floor=0.82)
    exact = [ChunkHit(6, 1, 1.7, exact=True)]
    assert not RULE.uncertain("پیگیری PK-0073", exact, neighbors, [], fallback_floor=0.82)
    assert not RULE.uncertain(query, lexical, [], [], fallback_floor=0.82)


def test_floor_only_suppresses_vector_only_suggestions():
    weak = [ChunkHit(1, 1, 0.819)]
    assert RULE.uncertain("کتاب", [], weak, [], fallback_floor=0.82)
    assert not RULE.uncertain("کتاب", [], weak, [], fallback_floor=None)
    assert not RULE.uncertain("کتاب", weak, weak, ["کتاب"], fallback_floor=0.82)
