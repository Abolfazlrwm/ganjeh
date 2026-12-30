"""Run on a desktop with `python -m unittest trial.test_desktop`."""

import tkinter as tk
import unittest
from unittest.mock import patch

from trial.desktop import Connection, LocalTrial


class ClipboardTest(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(tk.Misc, "clipboard_get"))
        self.write = self.enterContext(patch.object(tk.Misc, "clipboard_append"))
        self.enterContext(patch.object(tk.Misc, "clipboard_clear"))
        self.window = tk.Tk()
        self.window.withdraw()
        self.addCleanup(self.window.destroy)

    def test_copy_is_only_available_for_the_invitation(self):
        for platform in ("bale", "telegram"):
            with self.subTest(platform=platform):
                row = Connection(self.window, platform)
                self.read.return_value = "\u2066example:fixture\u2069"
                row.action.invoke()
                row.action.invoke()
                assert row.field.get() == "example:fixture"
                assert row.field["show"] == "*"
                assert row.task is None
                row.copy_invite()
                self.write.assert_not_called()
                self.read.side_effect = tk.TclError("busy")
                row.action.invoke()
                assert row.field.get() == "example:fixture"
                self.read.side_effect = None
                row.field.delete(0, "end")
                row.ready("test_bot", "/start sample")
                row.action.invoke()
                self.write.assert_called_once_with("/start sample")
                self.write.reset_mock()

    def test_paste_and_copy_persian_search_result(self):
        local = LocalTrial(self.window)
        self.read.return_value = "کلید دوچرخه"
        local.paste_note()
        local.send()
        local.submit("؟کلید")
        local.result_button.invoke()
        self.write.assert_called_once_with("کلید دوچرخه")
