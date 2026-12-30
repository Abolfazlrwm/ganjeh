"""``ganjeh-bot``: poll for updates, or register webhooks and commands."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal

from redis.asyncio import Redis

from ganjeh_bot.ingest import build_adapters
from ganjeh_bot.poller import poll_forever
from ganjeh_core.config import get_settings
from ganjeh_core.logs import setup_logging
from ganjeh_core.queue import JobQueue

COMMANDS: list[tuple[str, str]] = [
    ("start", "شروع و راهنما"),
    ("search", "جست‌وجو در آرشیو"),
    ("ask", "پرسش از آرشیو با ارجاع به منبع"),
    ("recent", "آخرین موارد ذخیره‌شده"),
    ("tag", "برچسب زدن یا فهرست یک برچسب"),
    ("tags", "فهرست برچسب‌ها و تعداد موارد"),
    ("spent", "جمع خرج ماه جلالی"),
    ("reminders", "یادآورهای فعال"),
    ("cancel", "لغو یادآور با شماره"),
    ("import", "راهنمای واردکردن پیام‌های تلگرام"),
    ("export", "خروجی متنی، بدون فایل‌های اصلی"),
    ("delete", "حذف یک مورد با شماره"),
    ("delete_all", "حذف از پایگاه داده‌ی فعلی پس از تأیید"),
    ("help", "راهنما"),
]


async def _poll(platforms: list[str]) -> None:
    settings = get_settings()
    adapters = build_adapters(settings)
    redis = Redis.from_url(settings.redis_url)
    queue = JobQueue(redis, settings.require_master_key())
    await queue.ensure_group()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(sig, stop.set)
    selected = [adapters[p] for p in platforms if p in adapters]
    if not selected:
        raise SystemExit(
            "no configured platform to poll; set GANJEH_TELEGRAM_TOKEN or GANJEH_BALE_TOKEN"
        )
    await asyncio.gather(*(poll_forever(a, queue, stop) for a in selected))


async def _setup(platforms: list[str]) -> None:
    settings = get_settings()
    if not settings.public_url:
        raise SystemExit("GANJEH_PUBLIC_URL is required to register webhooks")
    commands = COMMANDS.copy()
    if settings.web_access:
        commands.append(("web", "ورود به وب‌اپ"))
    if settings.browser_access:
        commands.append(("browser", "اتصال افزونه‌ی مرورگر"))
    if settings.client_access:
        commands.append(("mcp", "دسترسی فقط‌خواندنی برای جست‌وجو"))
    if settings.web_access or settings.browser_access or settings.client_access:
        commands.append(("disconnect", "لغو دسترسی برنامه‌های متصل"))
    for platform, adapter in build_adapters(settings).items():
        if platform not in platforms:
            continue
        await adapter.set_webhook(settings.public_url)
        await adapter.set_commands(commands)
        print(f"{platform}: webhook and commands registered")
        await adapter.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="ganjeh-bot")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("poll", "set-webhook"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--platform", action="append", choices=["telegram", "bale"])
    args = parser.parse_args()
    setup_logging(get_settings().log_level)
    platforms = args.platform or ["telegram", "bale"]
    if args.command == "poll":
        asyncio.run(_poll(platforms))
    else:
        asyncio.run(_setup(platforms))


if __name__ == "__main__":
    main()
