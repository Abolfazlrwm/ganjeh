from __future__ import annotations

from ganjeh_core.search.identifiers import identifier
from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.search.scoring import ChunkHit, rrf_fuse


class DistractorEmbedding:
    """The semantic neighbor deliberately disagrees with the code on the receipt."""

    name = "distractor"

    def __init__(self) -> None:
        self.queries: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [1.0, 0.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.0, 1.0] if "رسید" in text else [1.0, 0.0] for text in texts]


def test_bare_numbers_do_not_call_the_embedder_even_on_miss() -> None:
    vectors = DistractorEmbedding()
    index = MemoryIndex(vectors, vector_weight=5, vector_margin=0.03)
    index.add(1, "رسید مسابقه: ۱۹۲۶")
    for n in range(2, 9):
        index.add(n, f"مسابقه {n} شمارهٔ ۰۱۹۲۶")
    for query in ("1926", "١٩۲۶", "#۱۹۲۶؟"):
        assert [hit.item_id for hit in index.search(query)] == [1]
    assert not index.search("926")
    assert not index.search("001926")
    assert not vectors.queries
    assert index.search("1926", mode="vector")[0].item_id != 1
    assert len(vectors.queries) == 1


def test_compound_code_is_not_a_bag_of_its_parts() -> None:
    index = MemoryIndex()
    for item, text in enumerate(("xy ۰۰۴۲", "XY-42", "xy-0042-a", "X-0042", "0042-xy", "0042")):
        index.add(item, text)
    index.add(6, "مرسوله: XY‑۰۰۴۲، تحویل شد.")
    index.add(7, "کد مرجوعی: XY_۰۰۴۲")
    index.add(8, "شمارهٔ قطعه T۶۲")
    for query, expected in (("xy-٠٠٤٢", 6), ("xy_0042", 7), ("t62", 8)):
        assert [hit.item_id for hit in index.search(query, mode="keyword")] == [expected]
    assert [hit.item_id for hit in index.search("0042")] == [5, 0]
    assert not index.search("Z-0042")
    assert not index.search("T۶")


def test_mixed_query_keeps_the_code_before_clipping_and_keeps_semantic_candidates() -> None:
    vectors = DistractorEmbedding()
    index = MemoryIndex(vectors, vector_weight=100, vector_margin=0.01)
    for item in range(60):
        index.add(item, "پیگیری xy 0042")
    index.add(60, "رسید خرید کتاب برای کتابخانهٔ دانشکده، شمارهٔ پیگیری XY-۰۰۴۲")
    query = "پیگیری xy-0042"
    assert index.keyword(query, limit=1)[0].item_id == 60
    hits = index.search(query, limit=2)
    assert [hit.item_id for hit in hits] == [60, 0]
    assert hits[0].match == "keyword"
    assert len(vectors.queries) == 1


def test_exact_chunk_wins_the_citation_even_when_a_different_passage_scores_higher() -> None:
    keyword = [ChunkHit(12, 1, 2.0, exact=True)]
    vector = [ChunkHit(20, 2, 0.95), ChunkHit(13, 1, 0.94)]
    (hit,) = rrf_fuse(keyword, vector, limit=1, vector_weight=1000)
    assert (hit.item_id, hit.chunk_id, hit.match) == (1, 12, "both")


def test_counts_dates_and_several_numbers_are_not_single_references() -> None:
    for query in ("۲ بسته مداد", "۱۴۰۵/۰۸/۲۴", "کلاس ۲ ساعت ۱۰", "فصل ۱۴۰۱ تا ۱۴۰۲", "ebook"):
        assert identifier(query) is None
    ref = identifier("هندزفری مدل E۲۱")
    assert ref is not None and not ref.bare and ref.matches("مدل e21")
    ref = identifier("کد پیگیری ۰۰۱۲۳۴")
    assert ref is not None and not ref.bare and ref.anchor == "001234"
    assert not ref.matches("کد قبلی: X001234")
