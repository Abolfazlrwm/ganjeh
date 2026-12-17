import pytest

from ganjeh_core.providers.embeddings import HashEmbedding
from ganjeh_core.search.finglish import (
    _candidates,
    keyword_query_terms,
    respell_for_vectors,
    respelling_terms,
)
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.text import query_terms, term_frequencies


def test_finglish_expands_borrowed_words_and_persian_consonants() -> None:
    terms = keyword_query_terms("Ramz WiFi ۱۴۰۵")
    assert terms[:3] == ["ramz", "wifi", "1405"]
    assert {"رمز", "وایفای", "وای", "فای"} <= set(terms)
    assert len(terms) == len(set(terms))


def test_finglish_leaves_numbers_and_persian_queries_alone() -> None:
    query = "تعمیر پمپ آب ۱۴۰۵"
    assert keyword_query_terms(query) == query_terms(query)
    assert keyword_query_terms("AB12 0913") == ["ab12", "0913"]


def test_finglish_ambiguity_is_bounded() -> None:
    terms = keyword_query_terms("ghoshghoshghosh")
    assert terms[0] == "ghoshghoshghosh"
    assert 1 < len(terms) <= 13


def test_finglish_matches_persian_and_original_latin_terms() -> None:
    index = MemoryIndex()
    index.add(1, "رمز وای‌فای کافه")
    index.add(2, "دستور پخت ماکارونی")
    index.add(3, "WiFi setup for guests")
    assert {hit.item_id for hit in index.search("ramz wifi", mode="keyword")} == {1, 3}


@pytest.mark.parametrize(
    ("word", "spelling"),
    [
        ("liste", "لیست"),  # silent final e, after every other letter kept its first choice
        ("tavalode", "تولد"),  # two dropped vowels
        ("nahare", "ناهار"),
        ("daroohaye", "داروهای"),
    ],
)
def test_candidates_keep_late_alternatives_within_the_bound(word: str, spelling: str) -> None:
    candidates = _candidates(word)
    assert spelling in candidates
    assert len(candidates) <= 12


@pytest.mark.parametrize(("word", "spelling"), [("eyd", "عید"), ("ali", "علی"), ("asal", "عسل")])
def test_a_leading_vowel_may_be_spelled_with_ain(word: str, spelling: str) -> None:
    assert spelling in _candidates(word)


def _known(*texts: str) -> set[str]:
    return {term for text in texts for term in term_frequencies(text)}


def test_respelling_uses_spellings_the_archive_contains() -> None:
    known = _known("رمز وای‌فای کافه لمیز", "تولد سارا")
    assert respell_for_vectors("Ramz WiFi kafe lamiz", known) == "رمز وای‌فای کافه لمیز"
    # "سر" is attested too, but the longer spelling keeps the vowels the user typed.
    assert respell_for_vectors("tavalode sara", known | {"سر"}) == "تولد سارا"


def test_respelling_keeps_latin_words_the_archive_contains() -> None:
    known = _known("پاک کردن ایمیج‌های docker")
    assert respell_for_vectors("pak kardan docker", known) == "پاک کردن docker"


def test_respelling_leaves_english_and_persian_queries_alone() -> None:
    known = _known("نامه به مدرسه", "کار امروز")
    # One look-alike ("name" -> نامه) among three unknown English words is not Finglish.
    assert respell_for_vectors("name ideas for my cat", known) == "name ideas for my cat"
    assert respell_for_vectors("نامه مدرسه", known) == "نامه مدرسه"
    assert respelling_terms("نامه مدرسه ۱۴۰۵") == set()


def test_respelling_terms_cover_every_spelling_it_may_choose() -> None:
    terms = respelling_terms("ramz wifi")
    assert {"ramz", "wifi", "رمز", "وایفای"} <= terms


def test_finglish_query_reaches_the_vector_side_of_hybrid_search() -> None:
    index = MemoryIndex(HashEmbedding(64))
    index.add(1, "رمز وای‌فای کافه لمیز")
    index.add(2, "دستور پخت ماکارونی با سس سفید")
    index.add(3, "قبض برق آپارتمان")
    assert index.vector("ramz wifi kafe")[0].item_id == 1
    best = index.search("ramz wifi kafe")[0]
    assert (best.item_id, best.match) == (1, "both")
