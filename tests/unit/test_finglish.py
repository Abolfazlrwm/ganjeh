from ganjeh_core.search.finglish import keyword_query_terms
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.text import query_terms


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
