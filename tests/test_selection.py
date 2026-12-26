"""Highlighted text: spotting the request, borrowing the clipboard, and never pasting in the wrong place. Uses a private clipboard, not yours."""
import contextlib
import io
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import ANSWERS, assistant, decisions, do, load
from AppKit import NSPasteboard, NSPasteboardTypeString

import conversation
import selection


class Highlighted(unittest.TestCase):
    def setUp(self):
        self.board = NSPasteboard.pasteboardWithUniqueName()
        self.addCleanup(self.board.releaseGlobally)
        p = mock.patch.object(selection, "NSPasteboard", SimpleNamespace(generalPasteboard=lambda: self.board))
        p.start()
        self.addCleanup(p.stop)
        self.touched = False
        p = mock.patch.object(selection, "hands_on", lambda since: self.touched)  # your own typing can't upset the tests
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
        for t in ("translate good morning to Polish", "make it louder", "make it darker", "fix the wifi", "summarise the news", "translate to Polish good morning", "turn this off", "write a formal email to Sam"):
            self.assertFalse(decisions.TO_TEXT.match(t), t)

    def test_goes_to_the_highlighted_text_or_asks_for_it(self):
        asks = ["translate this to Polish", "make this shorter", "fix the spelling"]
        answers = load(ANSWERS)
        for c, did in do(asks, answers, highlighted=True).items():
            self.assertEqual(did, [f"changes the highlighted text: {c}"])
        for c, did in do(asks, answers).items():
            self.assertEqual(did, ["asks them to highlight it first"], c)

    def test_only_reads_it_when_they_mean_it(self):
        read = []
        chat = conversation.Conversation(lambda *a: None, dict, None, None, reach=SimpleNamespace(lock=threading.Lock()))
        chat.ending = False
        with mock.patch.object(selection, "grab", lambda h: read.append(1)), contextlib.redirect_stdout(io.StringIO()):
            for t, wanted in (("Translate good morning to Polish.", 0), ("Summarise the news.", 0), ("Read me the email from Bob.", 0), ("What does that word mean?", 0),
                              ("Translate this to Polish.", 1), ("What does this mean?", 1), ("Is the highlighted bit rude?", 1), ("Fix the spelling please.", 1)):
                read.clear()
                turn = conversation.Turn(1, t)
                turn.committed.set()
                chat._highlighted(turn)
                self.assertEqual(len(read), wanted, t)

    def test_told_not_to_change_it(self):
        chat = conversation.Conversation(lambda *a: None, dict, None, None, reach=SimpleNamespace(lock=threading.Lock(), point=lambda *a: None))
        chat.picked = object()
        with mock.patch.object(selection, "replace", lambda *a: "Swapped in"):
            for t, ok in (("Check the grammar in this sentence but do not edit it", False), ("Summarise this without changing the text", False), ("Fix the spelling, but don't change anything", False),
                          ("Shorten this, and leave it as it is", False), ("Translate this to Polish but don't change the names", True), ("Fix the spelling without changing the meaning", True),
                          ("Make this shorter without changing it too much", True), ("Rewrite this, it's not right", True)):
                chat.current = conversation.Turn(1, t)
                self.assertEqual(chat._selection_tool("replace_selection", {"text": "new"}, None) == "Swapped in", ok, t)

    def test_a_copy_of_theirs_is_never_taken(self):
        for touched, mine in ((True, True), (False, False)):
            self.put("theirs")
            self.touched = touched
            with selection.Clipboard() as board:
                self.put("their new copy")
                board.ours -= 1
                self.assertIsNone(board.copied(0.05, lambda: mine))
            self.assertEqual(self.now(), "their new copy")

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
