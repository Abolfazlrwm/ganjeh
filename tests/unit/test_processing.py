from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from ganjeh_core.jalali import TEHRAN
from ganjeh_core.processing import links
from ganjeh_core.processing.finance import format_toman, parse_bank_sms
from ganjeh_core.processing.pdf import PdfError, extract_pdf
from ganjeh_core.processing.summarize import extractive_summary, summarize
from ganjeh_core.processing.tagging import auto_tags, domain_tag, rule_tags, topic_tags
from ganjeh_core.processing.telegram_export import ExportFormatError, parse_export

# ---------------------------------------------------------------- links / SSRF


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),  # cloud metadata
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("2001:4860:4860::8888", True),
    ],
)
def test_public_address_classification(address: str, public: bool) -> None:
    assert links.is_public_address(address) is public


async def test_check_url_rejects_bad_schemes_and_private_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, port: int) -> list[str]:
        return {"internal.example": ["10.1.2.3"]}.get(host, ["93.184.216.34"])

    monkeypatch.setattr(links, "_resolve", fake_resolve)
    with pytest.raises(links.FetchError, match="bad_scheme"):
        await links.check_url("file:///etc/passwd")
    with pytest.raises(links.FetchError, match="credentials"):
        await links.check_url("https://user:pw@example.com/")
    with pytest.raises(links.FetchError, match="private"):
        await links.check_url("http://internal.example/admin")
    await links.check_url("https://example.com/")


@respx.mock
async def test_fetch_follows_public_redirects_and_blocks_private_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, port: int) -> list[str]:
        return ["127.0.0.1"] if host == "localhost" else ["93.184.216.34"]

    monkeypatch.setattr(links, "_resolve", fake_resolve)
    respx.get("https://a.example/start").respond(301, headers={"location": "/final"})
    respx.get("https://a.example/final").respond(
        200, html="<html><title>t</title><p>سلام</p></html>"
    )
    page = await links.fetch("https://a.example/start", max_bytes=10_000)
    assert page.url == "https://a.example/final"
    assert page.content_type == "text/html"

    respx.get("https://b.example/").respond(302, headers={"location": "http://localhost/x"})
    with pytest.raises(links.FetchError, match="private"):
        await links.fetch("https://b.example/", max_bytes=10_000)

    respx.get("https://c.example/").respond(200, content=b"x" * 5000)
    with pytest.raises(links.FetchError, match="too_large"):
        await links.fetch("https://c.example/", max_bytes=1000)

    respx.get("https://d.example/").respond(404)
    with pytest.raises(links.FetchError, match="http_404"):
        await links.fetch("https://d.example/", max_bytes=1000)

    respx.get("https://e.example/").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(links.FetchError, match="transport"):
        await links.fetch("https://e.example/", max_bytes=1000)


def test_find_urls_strips_trailing_punctuation() -> None:
    text = "ببین https://example.com/a?b=1، و (http://x.ir/page).»"
    assert links.find_urls(text) == ["https://example.com/a?b=1", "http://x.ir/page"]


def test_extract_html_main_text_and_title() -> None:
    paragraph = "این یک پاراگراف طولانی درباره‌ی برنامه‌نویسی پایتون است. " * 8
    html = f"""<html><head><title>آموزش پايتون</title></head><body>
    <nav>منو خانه درباره</nav><article><h1>آموزش پایتون</h1><p>{paragraph}</p></article>
    <footer>کپی‌رایت</footer></body></html>"""
    out = links.extract_html(html)
    assert out.title is not None
    assert "پایتون" in out.title  # Arabic yeh normalized
    assert "برنامه‌نویسی" in out.text


# ---------------------------------------------------------------------- PDF


def _tiny_pdf(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


def test_extract_pdf_text() -> None:
    out = extract_pdf(_tiny_pdf("Ganjeh invoice 1405"))
    assert "Ganjeh invoice 1405" in out.text


def test_extract_pdf_rejects_garbage() -> None:
    with pytest.raises(PdfError):
        extract_pdf(b"not a pdf at all")


# ---------------------------------------------------------------- summaries


def test_extractive_summary_picks_central_sentences() -> None:
    text = (
        "قیمت دلار امروز در بازار آزاد افزایش یافت. "
        "کارشناسان می‌گویند افزایش قیمت دلار به دلیل تقاضای بازار است. "
        "هوا امروز آفتابی است و باد ملایمی می‌وزد. "
        "بانک مرکزی برای کنترل قیمت دلار در بازار اقدام کرد."
    )
    summary = extractive_summary(text, max_sentences=2)
    assert "دلار" in summary
    assert "آفتابی" not in summary


async def test_summarize_without_llm_is_extractive() -> None:
    assert await summarize("جمله‌ی اول به اندازه‌ی کافی بلند است.", None)


class _FakeLLM:
    name = "fake"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    async def complete(self, system: str, user: str, *, max_tokens: int = 600) -> str:
        self.calls += 1
        return self.reply


async def test_summarize_uses_llm_for_long_text() -> None:
    llm = _FakeLLM("خلاصه‌ی مدل")
    assert await summarize("متن " * 200, llm) == "خلاصه‌ی مدل"


# ---------------------------------------------------------------------- tags


def test_rule_tags() -> None:
    tags = rule_tags(
        "link", "آموزش داکر و پایتون روی سرور لینوکس #devops", "https://www.github.com/x"
    )
    assert tags[0] == "لینک"
    assert "devops" in tags
    assert "github" in tags
    assert "برنامه_نویسی" in tags


def test_topic_tags_need_evidence() -> None:
    assert topic_tags("سلام خوبی؟") == []
    assert "سلامت" in topic_tags("نوبت دندانپزشک فردا ساعت ۵")


def test_topic_tags_recognize_persian_pet_notes() -> None:
    assert "حیوان_خانگی" in topic_tags("نوبت دامپزشکی برای توله‌سگ")
    assert "حیوان_خانگی" not in topic_tags("جلسه پروژه برای فردا")


def test_domain_tag() -> None:
    assert domain_tag("https://m.youtube.com/watch") == "youtube"
    assert domain_tag(None) is None


async def test_auto_tags_merges_llm_suggestions() -> None:
    tags = await auto_tags(
        "text", "یادداشتی درباره‌ی سفر به شیراز و رزرو هتل", None, _FakeLLM("شیراز، تعطیلات")
    )
    assert "سفر" in tags
    assert "شیراز" in tags


SAMAN = "\n".join(
    [
        "بانك سامان",
        "برداشت مبلغ 1,250,000ريال",
        "از 841-800-2203117-1",
        "مانده 905,330,214",
        "1405/9/12",
        "18:03",
    ]
)


def test_parse_bank_sms_outgoing_with_jalali_date() -> None:
    tx = parse_bank_sms(SAMAN, datetime(2026, 12, 8, tzinfo=UTC))
    assert tx is not None
    assert tx.direction == "out"
    assert tx.amount_rial == 1_250_000
    assert tx.date_from_sms
    assert tx.occurred_at.astimezone(TEHRAN) == datetime(2026, 12, 3, 18, 3, tzinfo=TEHRAN)
    assert tx.to_record()["bank"] == "SAMAN"


@pytest.mark.parametrize("balance", ["-1,750,000", "1,750,000-"])
def test_overdrawn_balance_after_midnight(balance: str) -> None:
    sms = SAMAN.replace("مانده 905,330,214", f"مانده:{balance}").replace("18:03", "00:07:05")
    tx = parse_bank_sms(sms, datetime(2026, 12, 8, tzinfo=UTC))
    assert tx is not None
    assert tx.amount_rial == 1_250_000
    assert tx.balance_rial == -1_750_000
    assert tx.occurred_at.astimezone(TEHRAN) == datetime(2026, 12, 3, 0, 7, 5, tzinfo=TEHRAN)


def test_ordinary_notes_are_not_transactions() -> None:
    now = datetime.now(UTC)
    assert parse_bank_sms("فردا باید ۲۰۰ هزار تومان به علی بدم", now) is None
    assert parse_bank_sms("کد تایید شما 12345 است", now) is None


def test_format_toman() -> None:
    assert format_toman(1_250_000) == "۱۲۵٬۰۰۰ تومان"


# ----------------------------------------------------------- Telegram export


def test_parse_telegram_export() -> None:
    export = {
        "name": "Saved Messages",
        "type": "saved_messages",
        "messages": [
            {"id": 1, "type": "service", "date": "2024-01-01T10:00:00", "text": ""},
            {
                "id": 2,
                "type": "message",
                "date": "2024-01-02T10:00:00",
                "date_unixtime": "1704189600",
                "text": ["مقاله‌ی خوب: ", {"type": "link", "text": "https://example.com/a"}],
            },
            {
                "id": 3,
                "type": "message",
                "date": "2024-01-03T10:00:00",
                "text": [{"type": "text_link", "text": "اینجا", "href": "https://x.ir/"}],
            },
            {
                "id": 4,
                "type": "message",
                "date": "2024-01-04T10:00:00",
                "media_type": "voice_message",
                "file": "voice_messages/audio_1.ogg",
                "text": "",
            },
            {"id": 5, "type": "message", "date": "2024-01-05T10:00:00", "text": "  "},
        ],
    }
    messages = list(parse_export(json.dumps(export, ensure_ascii=False)))
    assert len(messages) == 3
    assert messages[0].urls == ["https://example.com/a"]
    assert messages[0].date == datetime(2024, 1, 2, 10, 0, tzinfo=UTC)
    assert messages[1].urls == ["https://x.ir/"]
    assert messages[2].media == "voice_message"


def test_parse_telegram_export_rejects_other_json() -> None:
    with pytest.raises(ExportFormatError):
        list(parse_export(b"{}"))
    with pytest.raises(ExportFormatError):
        list(parse_export(b"not json"))
