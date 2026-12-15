import pytest

from ganjeh_core.search.chunking import chunk_text
from ganjeh_core.text import (
    ZWNJ,
    fold,
    normalize,
    query_terms,
    sentences,
    snippet,
    stem,
    to_ascii_digits,
    to_persian_digits,
    tokenize,
)


def test_normalize_fixes_arabic_letters_and_noise() -> None:
    assert normalize("كتاب علي") == "کتاب علی"
    assert normalize("سلامـــــ") == "سلام"
    assert normalize("كِتَابٌ") == "کتاب"
    assert normalize("  دو   فاصله \u200b ") == "دو فاصله"


def test_normalize_keeps_meaningful_zwnj_but_drops_stray_ones() -> None:
    assert normalize(f"می{ZWNJ}خواهم") == f"می{ZWNJ}خواهم"
    assert normalize(f"کتاب{ZWNJ}{ZWNJ}ها") == f"کتاب{ZWNJ}ها"
    assert normalize(f"سلام {ZWNJ}دنیا") == "سلام دنیا"


def test_digits_round_trip() -> None:
    assert to_ascii_digits("۱۴۰۵/٠٩/۰۵") == "1405/09/05"
    assert to_persian_digits(1405) == "۱۴۰۵"


def test_fold_unifies_alef_and_case() -> None:
    assert fold("آب") == fold("اب")
    assert fold("Python") == "python"
    assert fold("مسئله") == fold("مسيله")


@pytest.mark.parametrize(
    "spelling",
    [f"کتاب{ZWNJ}ها", "کتابها", "کتاب ها", "كتاب‌ها"],
)
def test_zwnj_spellings_share_a_term(spelling: str) -> None:
    assert "کتاب" in tokenize(spelling)


@pytest.mark.parametrize("spelling", [f"می{ZWNJ}خواهم", "می خواهم"])
def test_verb_prefix_spellings_share_a_term(spelling: str) -> None:
    assert "خواهم" in tokenize(spelling)


def test_joined_verb_matches_its_joined_query() -> None:
    assert set(query_terms("میخواهم")) & set(tokenize(f"می{ZWNJ}خواهم"))


def test_stem_is_conservative() -> None:
    assert stem("دانشجویان") == "دانشجو"
    assert stem("کتابها") == "کتاب"
    assert stem("ماه") == "ماه"  # too short to strip
    assert stem("python") == "python"


def test_tokenize_drops_stopwords_and_keeps_numbers() -> None:
    terms = tokenize("قسط وام در ۱۴۰۵ را بده")
    assert "در" not in terms and "را" not in terms
    assert "1405" in terms and "قسط" in terms


def test_tokenize_term_frequency_is_preserved() -> None:
    assert tokenize("سفر سفر شیراز").count("سفر") == 2


def test_query_terms_are_unique() -> None:
    assert query_terms("سفر سفر") == ["سفر"]


def test_snippet_cuts_on_word_boundary() -> None:
    text = "کلمه " * 100
    out = snippet(text, 20)
    assert out.endswith("…") and len(out) <= 21


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r", "\n\n"])
def test_sentence_boundaries_include_single_line_breaks(ending: str) -> None:
    text = f"یادداشت اول{ending}یادداشت دوم؟  سوم."
    assert sentences(text) == ["یادداشت اول", "یادداشت دوم؟", "سوم."]


def test_chunks_keep_only_the_sentence_overlap_that_fits() -> None:
    text = "One. A. Three."
    assert chunk_text(text, max_chars=9, overlap=3) == ["One. A.", "A. Three."]
    assert chunk_text(text, max_chars=9, overlap=0) == ["One. A.", "Three."]


def test_one_character_chunks_make_progress() -> None:
    assert chunk_text("آب\nسیب", max_chars=1, overlap=2) == list("آبسیب")


@pytest.mark.parametrize("size", [0, -1])
def test_rejects_nonpositive_chunk_sizes(size: int) -> None:
    with pytest.raises(ValueError, match="max_chars"):
        chunk_text("متن", max_chars=size)


def test_rejects_negative_overlap() -> None:
    with pytest.raises(ValueError, match="overlap"):
        chunk_text("متن", overlap=-1)
