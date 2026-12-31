"""The Local setting never goes online, and knows Core's own phrases when TinyASR misspells them."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

from helpers import assistant
import dictation
import local


class Local(unittest.TestCase):
    def dictate(self, *said, heard="stop transcribing"):
        d = dictation.Dictation(assistant.NAMES, lambda: ("fish", "openai", "openrouter"), 16000, "tiny")
        saved = []
        with mock.patch.object(local, "write_down", side_effect=said), mock.patch.object(dictation, "save_dictation", saved.append), \
                mock.patch.object(dictation.requests, "post", side_effect=AssertionError("went online")), \
                mock.patch.object(dictation.sf, "write"), mock.patch.object(dictation.os, "makedirs"), mock.patch.object(dictation.time, "sleep"):
            d.start()
            self.assertTrue(d.add(np.zeros(16000, dtype="float32"), heard))
            return d.finish()

    def test_writes_it_down_without_the_stop_phrase(self):
        self.assertEqual(self.dictate("Buy some milk. Stop describing.")[0], "Buy some milk")

    def test_leaves_the_dictation_itself_alone(self):
        self.assertEqual(self.dictate("I told Sam to stop describing it. Stop describing.")[0], "I told Sam to stop describing it")

    def test_failing_stays_offline(self):
        self.assertEqual(self.dictate(*[RuntimeError("no")] * 3)[1], 1)

    def test_blank_stays_offline(self):
        self.assertEqual(self.dictate("", heard="buy some milk please stop transcribing")[1], 1)

    def switch(self, before, *after):
        d = dictation.Dictation(assistant.NAMES, lambda: ("fish", "", ""), 16000, before)
        with mock.patch.object(local, "write_down", return_value="hello there"), mock.patch.object(dictation, "save_dictation"), \
                mock.patch.object(dictation, "ask_fish", return_value="from fish") as fish:
            d.start()
            d.add(np.zeros(16000, dtype="float32"), "hello there")
            for name in after:
                d.model = name
            return d.finish()[0], fish.called

    def test_changing_the_setting_halfway_never_uploads_local(self):
        self.assertEqual(self.switch("tiny", "fish"), ("hello there", False))
        self.assertEqual(self.switch("fish", "tiny"), ("hello there", False))
        self.assertEqual(self.switch("fish", "tiny", "fish"), ("hello there", False))
        self.assertEqual(self.switch("fish", "openai"), ("from fish", True))

    def test_a_typo_in_the_words_file_only_affects_local(self):
        path = os.path.join(tempfile.mkdtemp(), "words.json")
        with open(path, "w") as f:
            f.write("{oops")
        local.load_words.cache_clear()
        self.addCleanup(local.load_words.cache_clear)
        with mock.patch.object(local, "WORDS", path), mock.patch.object(local, "find"):
            with mock.patch.object(local, "on", True):
                self.assertIn("mistake", assistant.ready_text(True))
            self.assertIn("Hey Core", assistant.ready_text(True))

    def test_missing_tiny_talk_never_loads_whisper(self):
        with mock.patch.object(local, "FOLDERS", []), mock.patch.object(assistant, "load_whisper", side_effect=AssertionError("whisper")):
            self.assertEqual(assistant.load_ears("tiny"), "tiny")
            self.assertEqual(local.problem(), local.MISSING)

    def test_a_failed_listen_then_nothing_back_is_reported(self):
        d = dictation.Dictation(assistant.NAMES, lambda: ("", "", ""), 16000, "tiny")
        with mock.patch.object(local, "write_down", return_value=""), mock.patch.object(dictation.sf, "write") as kept, \
                mock.patch.object(dictation.os, "makedirs"), mock.patch.object(dictation, "save_dictation"):
            d.start()
            d.add(np.zeros(16000, dtype="float32"), None)
            self.assertEqual(d.finish()[1], 1)
        self.assertTrue(any("failed" in str(c.args[0]) for c in kept.call_args_list))

    def test_a_typo_still_reports_the_failed_part(self):
        with mock.patch.object(local, "load_words", side_effect=ValueError("typo")):
            self.assertEqual(self.dictate(*[ValueError("typo")] * 3)[1], 1)

    def test_curly_quotes_survive_in_the_app(self):
        """The Mac app runs without a language set, where Python would read the answer as ascii."""
        folder = tempfile.mkdtemp()
        program = os.path.join(folder, "transcribe")
        with open(program, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho '{\"text\": \"\u201chi\u201d\u2026\"}'\n")
        os.chmod(program, 0o755)
        code = f"import local, numpy as np; local.find = lambda: ({program!r}, '.'); print(ascii(local.write_down(np.zeros(1600), 16000)))"
        done = subprocess.run([sys.executable, "-X", "utf8=0", "-c", code], cwd=local.HERE, capture_output=True, text=True,
                              env={"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PATH": os.environ["PATH"]})
        self.assertEqual(done.stdout.strip(), ascii("\u201chi\u201d\u2026"), done.stderr[-300:])

    def test_misheard_calls(self):
        for t in ("Hey, core chunch.", "Hey, coranscribe.", "A cool transcribed", "A core transcribe.", "I hate core transcribed."):
            self.assertRegex(local.fix_phrases(t), assistant.DICTATE_CALL, t)
        self.assertRegex(local.fix_phrases("Hey, corn. Open Spotify."), assistant.WAKE)


if __name__ == "__main__":
    unittest.main()
