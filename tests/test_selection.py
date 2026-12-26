"""Highlighted text: spotting the request, borrowing the clipboard, and never pasting in the wrong place. Uses a private clipboard, not yours."""
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import ANSWERS, assistant, decisions, do, load
from AppKit import NSPasteboard, NSPasteboardTypeString

import selection


class Highlighted(unittest.TestCase):
    def setUp(self):
        self.board = NSPasteboard.pasteboardWithUniqueName()
        self.addCleanup(self.board.releaseGlobally)
        p = mock.patch.object(selection, "NSPasteboard", SimpleNamespace(generalPasteboard=lambda: self.board))
        p.start()
        self.addCleanup(p.stop)
        self.put("theirs")

    def put(self, text):
        self.board.clearContents()
        self.board.setString_forType_(text, NSPasteboardTypeString)

    def now(self):
        return self.board.stringForType_(NSPasteboardTypeString)

    def test_plain_requests(self):
        for t in ("translate to Polish", "can you translate this text to Polish for me?", "please translate this into Spanish", "re-write into formal language for my email to X", "make it more friendly",
                  "fix the spelling", "make this a bit shorter", "summarise this", "turn this into bullet points"):
            self.assertTrue(decisions.TO_TEXT.match(t), t)
        for t in ("translate good morning to Polish", "make it louder", "make it darker", "fix the wifi", "summarise the news", "turn this off", "write a formal email to Sam"):
            self.assertFalse(decisions.TO_TEXT.match(t), t)

    def test_goes_to_the_highlighted_text_or_asks_for_it(self):
        asks = ["translate this to Polish", "make this shorter", "fix the spelling"]
        answers = load(ANSWERS)
        for c, did in do(asks, answers, highlighted=True).items():
            self.assertEqual(did, [f"changes the highlighted text: {c}"])
        for c, did in do(asks, answers).items():
            self.assertEqual(did, ["asks them to highlight it first"], c)

    def test_clipboard_comes_back(self):
        with selection.Clipboard() as board:
            board.put("ours")
            self.assertEqual(self.now(), "ours")
        self.assertEqual(self.now(), "theirs")

    def test_a_copy_they_make_meanwhile_is_kept(self):
        with selection.Clipboard() as board:
            board.put("ours")
            self.put("something new")
        self.assertEqual(self.now(), "something new")

    def test_nothing_copied(self):
        with selection.Clipboard() as board:
            self.assertIsNone(board.copied(0.05))
        self.assertEqual(self.now(), "theirs")

    def test_code_editors_copying_a_whole_line(self):
        with selection.Clipboard() as board:
            self.put("whole line")
            self.board.setString_forType_('{"isFromEmptySelection":true}', "vscode-editor-data")
            self.assertIsNone(board.copied(0.05))

    def test_keeps_the_space_around_it(self):
        self.assertEqual(selection.fit("  Dear Sam\nHi ", "\n old \n\n", False), "\n Dear Sam\nHi \n\n")
        self.assertEqual(selection.fit("a\nb", "old", True), "a b")

    def replace(self, editable=True, there=(True, True)):
        app = SimpleNamespace(processIdentifier=lambda: 0, localizedName=lambda: "Notes")
        sel = selection.Selection(app, object(), "old", (0, 3), editable, False, False)
        hands, pressed, copied = SimpleNamespace(point=lambda *a: None), [], []
        with mock.patch.object(selection, "still_there", side_effect=list(there)), mock.patch.object(selection, "press", lambda app, key: pressed.append(key)), \
                mock.patch.object(selection, "bounds", lambda e: None), mock.patch.object(selection, "attribute", lambda e, n: "new" if pressed else "old"), \
                mock.patch.object(selection.Hands, "_select", lambda *a: True), mock.patch.object(selection.time, "sleep", lambda s: None), \
                mock.patch.object(selection.subprocess, "run", lambda *a, input, **k: copied.append(input.decode())):
            return selection.replace(hands, sel, "new"), pressed, copied

    def test_only_pastes_where_it_was_highlighted(self):
        said, pressed, copied = self.replace()
        self.assertTrue(said.startswith("Swapped in"))
        self.assertEqual((pressed, copied, self.now()), ([selection.V], [], "theirs"))
        for how in ({"editable": False}, {"there": (False,)}, {"there": (True, False)}):
            said, pressed, copied = self.replace(**how)
            self.assertEqual((pressed, copied), ([], ["new"]), how)
            self.assertIn("clipboard", said)

    def test_off_limits_places_say_so(self):
        def no(hands):
            raise selection.Problem("password boxes are off limits")
        said = []
        with mock.patch.object(selection, "grab", no), mock.patch.object(assistant, "say", lambda line, notify: said.append(line)), \
                mock.patch.object(assistant, "ask", lambda text: {k: tuple(v) for k, v in load(ANSWERS)["fix the spelling"]["one"].items()}):
            assistant.handle("fix the spelling", None, lambda *a: None, False, lambda *a: said.append("went ahead"))
        self.assertEqual(said, ["Sorry, password boxes are off limits."])


if __name__ == "__main__":
    unittest.main()
