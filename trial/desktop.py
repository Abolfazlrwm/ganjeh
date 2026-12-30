"""Private text trial for Windows. No configuration file or local server."""

from __future__ import annotations

import asyncio
import re
import tkinter as tk
import webbrowser
from tkinter import messagebox

import httpx

from ganjeh_bot.adapters import ADAPTERS, BotApiError
from ganjeh_bot.trial import Notebook, poll_trial

PAPER = "#f3f5f2"
INK = "#172e31"
MUTED = "#496466"
GREEN = "#006854"
PALE = "#e6f3ed"
WHITE = "#ffffff"
ERROR = "#973928"
SAMPLE = "کلید دوچرخه در کوله‌ی آبی است."
TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]+:[A-Za-z0-9_.=-]+")
MESSENGERS = {
    "bale": ("بله", "https://ble.ir/botfather"),
    "telegram": ("تلگرام", "https://t.me/BotFather"),
}


def label(parent, text, *, size=10, color=INK, bold=False):
    return tk.Label(
        parent,
        text=text,
        fg=color,
        bg=parent["bg"],
        anchor="e",
        justify="right",
        font=("Tahoma", size, "bold" if bold else "normal"),
    )


def button(parent, text, command, *, primary=False):
    return tk.Button(
        parent,
        text=text,
        command=command,
        relief="flat",
        cursor="hand2",
        font=("Tahoma", 10),
        bd=0,
        padx=12,
        pady=5,
        bg=GREEN if primary else PALE,
        fg=WHITE if primary else GREEN,
        activebackground="#c8e6db",
        activeforeground=INK,
    )


def entry(parent, *, private=False):
    return tk.Entry(
        parent,
        font=("Consolas" if private else "Tahoma", 11),
        fg=INK,
        bg=WHITE,
        insertbackground=GREEN,
        readonlybackground=PALE,
        relief="flat",
        highlightthickness=1,
        highlightbackground="#bfd3ce",
        highlightcolor=GREEN,
        justify="left" if private else "right",
        show="*" if private else "",
        exportselection=False,
    )


def pasted_text(widget):
    try:
        return widget.clipboard_get().strip()
    except tk.TclError:
        return ""


def copy_text(widget, value):
    if not value:
        return False
    try:
        widget.clipboard_clear()
        widget.clipboard_append(value)
        widget.update_idletasks()
    except tk.TclError:
        messagebox.showwarning("گنجه", "متن کپی نشد. کمی بعد دوباره تلاش کن.", parent=widget)
        return False
    return True


def bind_clipboard(widget, *, copy, paste=None):
    menu = tk.Menu(widget, tearoff=False)

    def choices():
        available = {}
        if paste and widget["state"] == "normal":
            available["چسباندن"] = paste
        if not isinstance(widget, tk.Entry) or not widget["show"]:
            available["کپی"] = copy
        return available

    def run(label):
        action = choices().get(label)
        if action:
            action()
        return "break"

    def popup(event):
        menu.delete(0, "end")
        for label, command in choices().items():
            menu.add_command(label=label, command=command)
        if menu.index("end") is not None:
            menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def shortcut(event):
        # Windows virtual keys stay the same when the Persian layout is active.
        if event.keycode == 86:
            return run("چسباندن")
        if event.keycode == 67:
            return run("کپی")
        return None

    widget.bind("<Button-3>", popup)
    widget.bind("<<Paste>>", lambda _: run("چسباندن"))
    widget.bind("<<Copy>>", lambda _: run("کپی"))
    if widget.tk.call("tk", "windowingsystem") == "win32":
        widget.bind("<Control-KeyPress>", shortcut)


class LocalTrial:
    def __init__(self, parent):
        self.book = Notebook()
        card = tk.Frame(parent, bg=WHITE, padx=18, pady=13)
        card.pack(fill="x", padx=18, pady=(14, 10))
        label(card, "بدون ربات امتحان کن", size=12, bold=True).pack(fill="x")
        label(card, "متن ساختگی بنویس. برای جست‌وجو اول عبارت «؟» بگذار.", color=MUTED).pack(
            fill="x"
        )
        row = tk.Frame(card, bg=WHITE)
        row.pack(fill="x", pady=8)
        button(row, "ارسال", self.send, primary=True).pack(side="left", padx=(0, 8))
        button(row, "چسباندن", self.paste_note).pack(side="left", padx=(0, 8))
        self.line = entry(row)
        bind_clipboard(self.line, paste=self.paste_note, copy=self.copy_note)
        self.line.pack(fill="x", expand=True, ipady=5)
        self.line.bind("<Return>", self.send)
        self.line.focus_set()
        shortcuts = tk.Frame(card, bg=WHITE)
        shortcuts.pack(fill="x")
        button(shortcuts, "ذخیره‌ی نمونه", lambda: self.submit(SAMPLE)).pack(side="right")
        button(shortcuts, "جست‌وجوی نمونه", lambda: self.submit("؟kelid")).pack(side="right", padx=6)
        button(shortcuts, "یادداشت‌های اخیر", self.recent).pack(side="right")
        button(shortcuts, "پاک کردن", self.clear).pack(side="left")
        self.result_button = button(shortcuts, "کپی نتیجه", self.copy_result)
        self.result_button.pack(side="left", padx=6)
        self.output = tk.Text(
            card,
            height=4,
            width=52,
            wrap="word",
            state="disabled",
            bg=PAPER,
            fg=INK,
            font=("Tahoma", 11),
            padx=10,
            pady=6,
            bd=0,
            spacing1=3,
        )
        bind_clipboard(self.output, copy=self.copy_result)
        self.output.tag_configure("rtl", justify="right")
        self.output.pack(fill="x", pady=(10, 0))
        self.show("اول «ذخیره‌ی نمونه» و بعد «جست‌وجوی نمونه» را بزن.")

    def paste_note(self):
        text = pasted_text(self.line)
        if not text:
            self.show("متنی پیدا نشد. اول یادداشت را کپی کن.")
            return
        if self.line.selection_present():
            self.line.delete("sel.first", "sel.last")
        self.line.insert("insert", " ".join(text.splitlines()))
        self.line.focus_set()
        self.line.xview_moveto(1)

    def copy_note(self):
        text = self.line.get()
        if self.line.selection_present():
            text = text[self.line.index("sel.first") : self.line.index("sel.last")]
        copy_text(self.line, text)

    def copy_result(self):
        selected = self.output.tag_ranges("sel")
        text = self.output.get(*(selected or ("1.0", "end-1c")))
        if copy_text(self.output, text):
            self.result_button.configure(text="کپی شد")

    def show(self, text):
        self.result_button.configure(text="کپی نتیجه")
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("end", text, "rtl")
        self.output.configure(state="disabled")

    def recent(self):
        self.show(self.book.recent())

    def submit(self, text):
        self.show(self.book.submit(text))

    def send(self, event=None):
        self.submit(self.line.get())
        self.line.delete(0, "end")

    def clear(self):
        if messagebox.askyesno("گنجه", "یادداشت‌های محلی همین پنجره پاک شوند؟"):
            self.book = Notebook()
            self.recent()


def connection_error(error: BotApiError) -> str:
    if error.code in (401, 404):
        return "توکن پذیرفته نشد. توکن و نام پیام‌رسان را بررسی کن."
    if error.code == 409:
        return "این ربات اتصال دیگری دارد. یک ربات آزمایشی جدا بساز."
    if error.code == 429:
        return "پیام‌رسان محدودیت گذاشته است. چند دقیقه بعد دوباره وصل شو."
    return "ارتباط برقرار نشد یا قطع شد. اینترنت و دسترسی به پیام‌رسان را بررسی کن."


class Connection:
    def __init__(self, parent, platform):
        self.platform = platform
        self.task = None
        title, url = MESSENGERS[platform]
        row = tk.Frame(parent, bg=WHITE)
        row.pack(fill="x", pady=(10, 0))
        label(row, title, bold=True).pack(side="right", padx=(10, 0))
        self.toggle = button(row, "اتصال", self.toggle_connection, primary=True)
        self.toggle.pack(side="left")
        self.create = lambda: webbrowser.open_new_tab(url)
        self.register = button(row, "ساخت ربات", self.create)
        self.register.pack(side="left", padx=(6, 0))
        self.action = button(row, "چسباندن توکن", self.paste_token)
        self.action.pack(side="left", padx=6)
        self.field = entry(row, private=True)
        bind_clipboard(self.field, paste=self.paste_token, copy=self.copy_invite)
        self.field.bind("<<Cut>>", lambda _: "break")
        self.field.pack(fill="x", expand=True, ipady=5)
        self.status = label(
            parent, "توکن ربات آزمایشی را کپی کن و «چسباندن توکن» را بزن.", color=MUTED
        )
        self.status.pack(fill="x", pady=(2, 0))

    def paste_token(self):
        if self.field["state"] != "normal" or not self.field["show"]:
            return
        value = (
            pasted_text(self.field)
            .strip("\u200e\u200f\u200b\ufeff\u2066\u2067\u2068\u2069")
            .strip()
        )
        if not TOKEN_FORMAT.fullmatch(value):
            self.status.configure(text="فقط خود توکن را کپی کن، نه تمام پیام را.", fg=ERROR)
            return
        self.field.delete(0, "end")
        self.field.insert(0, value)
        self.status.configure(text="توکن وارد شد. حالا «اتصال» را بزن.", fg=GREEN)

    def toggle_connection(self):
        if self.task:
            self.toggle.configure(state="disabled")
            self.task.cancel()
            return
        token = self.field.get().strip()
        self.field.delete(0, "end")
        if not TOKEN_FORMAT.fullmatch(token):
            self.status.configure(text="توکن را کامل از پیام ساخت ربات کپی کن.", fg=ERROR)
            return
        self.field.configure(state="disabled")
        self.toggle.configure(text="توقف")
        self.register.configure(state="disabled")
        self.action.configure(state="disabled")
        self.status.configure(text="در حال بررسی اتصال…", fg=MUTED)
        self.task = asyncio.create_task(self.connect(token))
        self.task.add_done_callback(self.disconnected)

    async def connect(self, token):
        async with httpx.AsyncClient(timeout=22, trust_env=False) as client:
            adapter = ADAPTERS[self.platform](token, http=client)
            await poll_trial(adapter, self.ready)

    def ready(self, username, invite):
        self.field.configure(state="normal", show="")
        self.field.insert(0, invite)
        self.field.configure(state="readonly")
        self.action.configure(text="کپی دعوت", state="normal", command=self.copy_invite)
        address = f"@{username}" if username else "ربات"
        self.status.configure(
            text=f"وصل شد. دستور دعوت را در گفت‌وگوی خصوصی {address} بفرست.", fg=GREEN
        )

    def copy_invite(self):
        if self.field["state"] != "readonly" or self.field["show"]:
            return
        if copy_text(self.field, self.field.get()):
            self.action.configure(text="کپی شد")

    def disconnected(self, task):
        self.task = None
        self.field.configure(state="normal", show="*")
        self.field.delete(0, "end")
        self.toggle.configure(text="اتصال", state="normal")
        self.register.configure(state="normal")
        self.action.configure(text="چسباندن توکن", state="normal", command=self.paste_token)
        if task.cancelled():
            self.status.configure(text="متوقف شد. یادداشت‌های این اتصال پاک شدند.", fg=MUTED)
            return
        error = task.exception()
        notice = (
            connection_error(error)
            if isinstance(error, BotApiError)
            else "اتصال قطع شد. دوباره تلاش کن."
        )
        self.status.configure(text=notice, fg=ERROR)


async def main():
    window = tk.Tk()
    window.title("گنجه | آزمایش خصوصی")
    window.configure(bg=PAPER)
    header = tk.Frame(window, bg=INK, padx=22, pady=14)
    header.pack(fill="x")
    label(header, "گنجه   /   آزمایش خصوصی", size=15, color=WHITE, bold=True).pack(side="right")
    label(header, "متن و جست‌وجوی فارسی", color="#bce6d6").pack(side="left")
    LocalTrial(window)
    chat = tk.Frame(window, bg=WHITE, padx=18, pady=12)
    chat.pack(fill="x", padx=18)
    label(chat, "اتصال به پیام‌رسان", size=12, bold=True).pack(fill="x")
    label(
        chat, "هر اتصال مستقل است. دستور دعوت را فقط برای آزمایش‌کننده‌ها بفرست.", color=MUTED
    ).pack(fill="x")
    connections = [Connection(chat, platform) for platform in MESSENGERS]
    label(
        window,
        "با بستن برنامه، یادداشت‌های موقت پاک می‌شوند؛ پیام‌ها در پیام‌رسان می‌مانند.",
        color=MUTED,
    ).pack(padx=18, pady=10, fill="x")
    window.update_idletasks()
    window.minsize(window.winfo_reqwidth(), window.winfo_reqheight())
    closed = asyncio.Event()
    window.protocol("WM_DELETE_WINDOW", closed.set)
    while not closed.is_set():
        window.update()
        await asyncio.sleep(0.04)
    tasks = [connection.task for connection in connections if connection.task]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    window.destroy()


if __name__ == "__main__":
    asyncio.run(main())
