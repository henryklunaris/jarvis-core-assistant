"""Pasting the last dictation again. Nothing is really pasted."""
import os
import tempfile
import unittest
from unittest import mock

from helpers import assistant
import dictation


class PasteAgain(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "dictations.jsonl")
        self.pasted, self.said = [], []
        for p in (mock.patch.object(dictation, "HISTORY", self.path),
                  mock.patch.object(assistant, "paste", lambda text, enter=False: self.pasted.append((text, enter))),
                  mock.patch.object(assistant, "say", lambda line, notify: self.said.append(line))):
            p.start()
            self.addCleanup(p.stop)

    def test_phrases(self):
        for t in ("paste that again", "Paste it again.", "please paste that again", "repaste that", "paste my last dictation", "paste the last transcript here"):
            self.assertTrue(dictation.PASTE_AGAIN.match(t), t)
        for t in ("paste", "paste that", "play that again", "paste that again in Slack", "copy my last dictation", "write an email and paste it again"):
            self.assertFalse(dictation.PASTE_AGAIN.match(t), t)

    def test_wakes_when_name_is_misheard(self):
        self.assertTrue(assistant.WAKE.search("Hey Paul, paste that again."))
        for t in ("Hey Paul, paste that again in Slack", "Hey Paul, paste the link"):
            self.assertFalse(assistant.WAKE.search(t), t)

    def test_new_entry_after_a_cut_off_one(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"text": "old one"}\n{"text": "half wri')
        dictation.save_dictation({"text": "caf\u00e9"})
        dictation.save_dictation({"text": "newest"})
        self.assertEqual(dictation.last_dictation(), "newest")
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 4)

    def test_skips_odd_lines(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('null\n[1]\n{"text": "good"}\n{"text": 5}\n{"text": " "}\n{}\n')
        self.assertEqual(dictation.last_dictation(), "good")

    def test_pastes_the_newest(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"text": "old one"}\n{"text": "new\\n\\none"}\n{"text": "half wri')
        assistant.paste_again(None)
        self.assertEqual((self.pasted, self.said), ([("new\n\none", False)], []))

    def test_says_when_part_is_missing(self):
        told = []
        dictation.save_dictation({"text": "hello [missing part]", "failed_parts": 1})
        assistant.paste_again(lambda state, detail: told.append(detail))
        self.assertEqual((len(self.pasted), told), (1, ["Pasted 1 words again, but part of it is missing"]))
        dictation.save_dictation({"text": "[missing part] [missing part]", "failed_parts": 2})
        assistant.paste_again(None)
        self.assertEqual((len(self.pasted), len(self.said)), (1, 1))
        self.assertIn("didn't get written down", self.said[0])

    def test_only_mentioned(self):
        for t, mentioned in (("Never say Hey Core, paste that again.", True), ("Hey Core, paste that again.", False), ("Right, hey Core, open Slack", False)):
            self.assertEqual(assistant.only_mentioned(t, assistant.WAKE.search(t)), mentioned, t)

    def test_nothing_saved(self):
        assistant.paste_again(None)
        self.assertEqual((self.pasted, len(self.said)), ([], 1))


if __name__ == "__main__":
    unittest.main()
