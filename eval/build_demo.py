"""Render search examples with the same keyword index used in evaluation."""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path

from ganjeh_core.search.memory import MemoryIndex
from ganjeh_core.text import to_persian_digits

NOTES = [
    "قسط وام مسکن را تا ۲۵ آذر پرداخت کنم.",
    "نسخه‌ی کتاب «سمفونی مردگان» را از کتابخانه گرفتم.",
    "کتاب‌های امانی را شنبه به کتابخانه برگردانم.",
    "کد پیگیری سفارش صندلی ۴۸۲۱ است.",
    "ساعت حرکت قطار اصفهان ۸:۳۰ صبح است.",
    "کلید دوچرخه داخل جیب کوله‌ی آبی است.",
]
SEARCHES = [
    ("قسط وام", "پیدا کردن تاریخ پرداخت", {0}),
    ("كتاب ها", "کاف عربی و فاصله به‌جای نیم‌فاصله", {1, 2}),
    ("4821", "جست‌وجوی عدد با رقم انگلیسی", {3}),
    ("kelid", "جست‌وجوی فینگلیش", {5}),
    ("بلیط هواپیما", "نمونه‌ی بدون نتیجه", set()),
]


def examples() -> str:
    index = MemoryIndex()
    for number, note in enumerate(NOTES):
        index.add(number, note)
    blocks = []
    for i, (query, hint, expected) in enumerate(SEARCHES):
        hits = index.search(query, mode="keyword")
        if {hit.item_id for hit in hits} != expected:
            raise ValueError(f"Review the demo results for {query!r}")
        results = "".join(f"<li>{escape(NOTES[hit.item_id])}</li>" for hit in hits)
        body = (
            f"<ol>{results}</ol>" if hits else "<p>چیزی پیدا نشد. یک عبارت دیگر را امتحان کن.</p>"
        )
        count = to_persian_digits(len(hits))
        opened = " open" if i == 0 else ""
        blocks.append(
            f'<details name="examples"{opened}><summary><bdi>{escape(query)}</bdi>'
            f'<span>{escape(hint)}</span></summary><section aria-label="نتیجه‌ها">'
            f"<small>{count} نتیجه</small>{body}</section></details>"
        )
    return "\n".join(blocks)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    template = Path(__file__).resolve().parents[1] / "site" / "index.html"
    html = template.read_text(encoding="utf-8")
    marker = "<!-- examples -->"
    if html.count(marker) != 1:
        raise ValueError("Expected one example slot")
    output.write_text(html.replace(marker, examples()), encoding="utf-8")


if __name__ == "__main__":
    main()
