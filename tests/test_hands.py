"""Where a new line is safe, and where Enter could send something."""
import unittest
from unittest import mock
import helpers  # noqa: F401
import hands


def app(bundle):
    return mock.Mock(bundleIdentifier=lambda: bundle)


def box(name, kind="text box"):
    return hands.Item(None, kind, name, None)


class NewLines(unittest.TestCase):
    def test_only_notes_and_email_bodies(self):
        brave = app("com.brave.Browser")
        self.assertTrue(hands.takes_lines(brave, box("Message Body")))
        self.assertTrue(hands.takes_lines(app("com.apple.Notes"), box("")))
        for name in ("Message to Sam", "Type a message", "Subject", ""):
            self.assertFalse(hands.takes_lines(brave, box(name)), name)
        self.assertFalse(hands.takes_lines(brave, box("Message Body", "text field")))

    def test_enter_is_never_pressed_in_a_chat_box(self):
        for text in ("Hi\n\nthere\n", "Hi there\n", "\nHi there"):
            h, typed = hands.Hands(lambda r, p: None), []
            h.joined = False
            with mock.patch.object(hands, "attribute", lambda *a: None), mock.patch.object(h, "_press", lambda *a: typed.append("KEY")), \
                    mock.patch.object(h, "_letters", lambda a, t: typed.append(t)):
                h._write(app("com.brave.Browser"), box("Type a message"), text, lambda: False)
            self.assertEqual("".join(typed), "Hi there")
            self.assertEqual(h.joined, "\n" in text.strip())


if __name__ == "__main__":
    unittest.main()
