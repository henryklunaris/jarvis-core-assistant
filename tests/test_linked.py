"""Reading Claude Code's box off the screen, and never typing where it shouldn't."""
import unittest
from unittest import mock
import helpers  # noqa: F401
import linked

LINE = "\u2500" * 60


def screen(box, below="  auto mode on"):
    return f"some earlier reply\n\x1b[38;5;244m{LINE}\x1b[39m\n{box}\n\x1b[38;5;244m{LINE}\x1b[39m\n{below}\n"


class Box(unittest.TestCase):
    def test_empty_and_grey_suggestion(self):
        self.assertEqual(linked.typed(screen("\u276f ")), "")
        self.assertEqual(linked.typed(screen('\u276f \x1b[2mTry "fix the tests"\x1b[0m')), "")

    def test_half_typed(self):
        self.assertEqual(linked.typed(screen("\u276f fix the\n  login button")), "fixtheloginbutton")

    def test_cursor_file_tag_is_not_typing(self):
        tag = "\u276f \x1b[36m[\u29c9 In selection.py]\x1b[39m "
        self.assertEqual(linked.typed(screen(tag + '\x1b[2mTry "fix"\x1b[0m')), "")
        self.assertEqual(linked.typed(screen(tag + "hello")), "hello")

    def test_colour_two_is_not_grey(self):
        self.assertEqual(linked.typed(screen("\u276f \x1b[38;2;10;2;30mhello\x1b[39m")), "hello")

    def test_no_box(self):
        self.assertIsNone(linked.typed(f"{LINE}\nDo you want to proceed?\n\u276f 1. Yes\n  2. No\n"))
        self.assertIsNone(linked.typed(screen("! ls")))


class Sending(unittest.TestCase):
    def sent(self, boxes):
        calls, boxes = [], iter(boxes)
        last = [""]

        def box(_):
            last[0] = next(boxes, last[0])
            return last[0]
        with mock.patch.object(linked, "tmux", lambda s, *a, text=None: calls.append((a[0], text or a[-1])) or "0|0|proj"), \
                mock.patch.object(linked, "box", box), mock.patch.object(linked, "listen"), \
                mock.patch.object(linked, "wait_for", lambda ready, seconds=3: any(ready() for _ in range(3))):
            try:
                linked.send("s", "hi there\x1b[201~")
            except linked.NotSent:
                calls.append(("refused", None))
        return calls

    def test_sends(self):
        calls = self.sent(["", "hithere[201~", ""])
        self.assertIn(("load-buffer", "hi there[201~"), calls)  # the escape key was taken out
        self.assertEqual(calls[-1], ("send-keys", "Enter"))

    def test_never_enter_when_it_cannot_see_the_words(self):
        for boxes in ([None], ["draft"], ["", ""]):
            calls = self.sent(boxes)
            self.assertNotIn(("send-keys", "Enter"), calls)
            self.assertEqual(calls[-1][0], "refused")


class Summary(unittest.TestCase):
    def test_short_replies_are_read_as_they_are(self):
        with mock.patch.object(linked, "quick_llm") as llm:
            self.assertEqual(linked.sum_up("Lemon."), "Claude says: Lemon.")
            llm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
