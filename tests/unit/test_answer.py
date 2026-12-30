from datetime import UTC, datetime

import pytest

from ganjeh_core.answer import NOT_FOUND, Source, answer, build_prompt, clean_citations
from ganjeh_core.providers.llm import LLMError

T = datetime(2026, 12, 1, tzinfo=UTC)
SOURCES = [
    Source(1, 10, "قسط وام", T, "قسط وام مسکن روز ۵ هر ماه پرداخت می‌شود."),
    Source(2, 11, "بیمه", T, "بیمه‌ی ماشین تا اسفند اعتبار دارد."),
]


class LLMStub:
    name = "stub"

    def __init__(self, reply: str | None = None, fail: bool = False) -> None:
        self.reply = reply
        self.fail = fail
        self.prompt = ""

    async def complete(self, system: str, user: str, *, max_tokens: int = 600) -> str:
        self.prompt = user
        if self.fail:
            raise LLMError("down")
        return self.reply or ""


def test_clean_citations_drops_invalid_and_normalizes_digits() -> None:
    text, cited = clean_citations("روز ۵ [۱] و نه [7]، هر دو [1، 2].", 2)
    assert text == "روز ۵ [1] و نه، هر دو [1][2]."
    assert cited == [1, 2]


def test_prompt_numbers_sources() -> None:
    prompt = build_prompt("کی؟", SOURCES)
    assert "[1] (2026-12-01) قسط وام" in prompt
    assert prompt.endswith("پرسش: کی؟")


async def test_answer_with_llm() -> None:
    llm = LLMStub("قسط روز ۵ هر ماه است [1].")
    result = await answer("قسط کی است؟", SOURCES, llm)
    assert result.used_llm
    assert result.cited == [1]
    assert "قسط وام مسکن" in llm.prompt


async def test_answer_without_llm_returns_numbered_passages() -> None:
    result = await answer("قسط", SOURCES, None)
    assert not result.used_llm
    assert result.text.startswith("[1] قسط وام")


async def test_answer_falls_back_when_llm_fails() -> None:
    result = await answer("قسط", SOURCES, LLMStub(fail=True))
    assert not result.used_llm


async def test_no_sources() -> None:
    assert (await answer("x", [], LLMStub("y"))).text == NOT_FOUND


async def test_uncited_model_text_falls_back_to_numbered_evidence() -> None:
    result = await answer("قسط", SOURCES, LLMStub("جواب بدون منبع [99]"))
    assert not result.used_llm
    assert result.cited == [1, 2]
    assert "جواب بدون منبع" not in result.text
    missing = await answer("قسط", SOURCES, LLMStub(NOT_FOUND))
    assert missing.text == NOT_FOUND
    assert not missing.sources


async def test_failed_completion_does_not_log_response_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class PrivateResponse:
        name = "unavailable"

        async def complete(self, system: str, user: str, *, max_tokens: int = 600) -> str:
            raise LLMError("synthetic provider response")

    result = await answer("قسط", SOURCES, PrivateResponse())
    assert not result.used_llm
    assert "LLMError" in caplog.text
    assert "synthetic provider response" not in caplog.text
