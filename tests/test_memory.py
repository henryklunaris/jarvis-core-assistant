"""Remembering, finding and really forgetting. Downloads the small model the first time."""
import contextlib
import glob
import io
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import assistant, memory
import conversation

FACTS = ("I like my coffee black", "My sister is called Anna", "My brother is called Adam", "I record my YouTube videos on Sundays", "My car is a blue Golf",
         "I'm allergic to peanuts", "My favourite band is Queen", "The bins go out on Tuesday night")


class Remembering(unittest.TestCase):
    def setUp(self):
        self.store = memory.Memory(tempfile.mkdtemp())
        self.addCleanup(self.store.close)
        self.said, quiet = [], contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        for p in (mock.patch.object(memory, "store", self.store), mock.patch.object(assistant, "say", lambda line, notify: self.said.append(line))):
            p.start()
            self.addCleanup(p.stop)
        assistant.memory_asked["kind"] = None

    def turn(self, text, follow_up=False):
        self.said.clear()
        asks = assistant.memory_turn(text, None, follow_up)
        return asks, "".join(self.said)

    def test_finds_the_right_one(self):
        for f in FACTS:
            self.assertEqual(self.store.save(f), "saved")
        for q, i in (("how do I take my coffee", 0), ("what's my sister called", 1), ("who's my brother", 2), ("when do I film", 3), ("what do I drive", 4),
                     ("can I eat this snickers bar", 5), ("play my favourite band", 6), ("when is bin day", 7)):
            self.assertEqual(self.store.recall(q)[0]["text"], FACTS[i], q)
        for q in ("what's the capital of France", "how tall is Mount Everest", "what's the weather like", "tell me a joke"):
            self.assertEqual(self.store.recall(q), [], q)
        self.assertEqual(len(self.store.recall("what do you know about me")), len(FACTS))

    def test_secrets_are_refused(self):
        for s in ("My password is hunter2", "my card is 4111 1111 1111 1111", "the api key is abc", "the PIN is 1234"):
            self.assertEqual(self.store.save(s), "secret", s)
        self.assertEqual(self.store.save("I use a password manager"), "saved")

    def test_forgotten_means_gone_from_the_file(self):
        self.store.save("My sister is called Anna")
        self.store.delete(self.store.all()[0]["id"])
        for path in glob.glob(os.path.join(self.store.folder, "**", "*.sqlite"), recursive=True):
            with open(path, "rb") as f:
                self.assertNotIn(b"called Anna", f.read())
        self.assertEqual(self.store.all(), [])

    def test_a_correction_replaces_the_old_one(self):
        self.store.save("I like my coffee black")
        self.assertEqual(self.store.save("I take milk in my coffee", replaces=self.store.all()[0]["id"][:6]), "changed")
        self.assertEqual([r["text"] for r in self.store.all()], ["I take milk in my coffee"])

    def test_by_voice(self):
        self.assertFalse(self.turn("remember that my sister is called Anna")[0])
        self.assertEqual(self.turn("forget my sister's name"), (True, "You told me: My sister is called Anna. Shall I forget it?"))
        self.assertEqual(self.turn("no, keep it", True), (False, "Alright, I'll keep it."))
        self.turn("forget my sister's name")
        self.assertEqual(self.turn("open Spotify")[0], None)
        self.assertEqual(self.turn("yes")[0], None)  # too late, he'd already moved on
        self.turn("forget my sister's name")
        self.assertEqual(self.turn("forget it", True), (False, "Done, it's forgotten."))
        self.assertEqual(self.store.all(), [])

    def test_a_yes_only_counts_for_the_memory_he_named(self):
        fact = "My sister is called Anna"
        self.assertTrue(memory.asked_to_forget("Should I forget that your sister is called Anna?", fact))
        for said in ("Should I forget your coffee?", "Your sister is called Anna.", "Is your sister called Anna?", ""):
            self.assertFalse(memory.asked_to_forget(said, fact), said)

    def test_not_about_memory(self):
        for t in ("remember to call mum at 5", "do you remember my car?", "remember when we met?", "forget it", "forget the music, open Notes", "open Spotify"):
            self.assertIsNone(self.turn(t)[0], t)

    def test_a_plan_waits_until_they_finish_talking(self):
        for finished, kept in ((True, 1), (False, 0)):
            chat = conversation.Conversation(lambda *a: None, dict, None, None)
            chat.ending, chat.plan = False, SimpleNamespace(stopped=lambda: False)
            turn = chat.current = conversation.Turn(1, "remember I like my coffee black")
            did = []
            t = threading.Thread(target=lambda: did.append(chat._plan_tool("remember", {"text": "I like my coffee black", "quote": "I like my coffee black"})))
            t.start()
            time.sleep(0.2)
            self.assertEqual((did, self.store.all()), ([], []))
            (turn.committed if finished else turn.cancelled).set()
            t.join(20)
            self.assertEqual(len(self.store.all()), kept, did)
            for r in self.store.all():
                self.store.delete(r["id"])

    def test_too_slow_means_not_saved_later(self):
        go = threading.Event()
        self.store.worker.submit(go.wait, 10)
        do = self.store._do
        with mock.patch.object(self.store, "_do", lambda *a, **k: do(*a, **{**k, "wait": 0.1})), self.assertRaisesRegex(TimeoutError, "nothing was changed"):
            self.store.save("I like tea")
        go.set()
        self.assertEqual(self.store.all(), [])

    def test_a_late_save_still_shows_up(self):
        go, shown = threading.Event(), threading.Event()
        self.store.on_change = shown.set
        with self.assertRaisesRegex(TimeoutError, "may still go through"):
            self.store._do(go.wait, 10, wait=0.1, changes=True)
        self.assertFalse(shown.is_set())
        go.set()
        self.assertTrue(shown.wait(2))

    def test_switched_off(self):
        self.store.save("My sister is called Anna")
        with mock.patch.object(memory, "ON", False):
            self.assertEqual((self.store.save("I hate jazz"), self.store.recall("what's my sister called")), ("off", []))


if __name__ == "__main__":
    unittest.main()
