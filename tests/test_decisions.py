"""Haiku steps in when Jev is down, and only then."""
import contextlib
import io
import json
import unittest
from unittest import mock

import requests
from helpers import decisions


def failed(code):
    r = requests.Response()
    r.status_code = code
    return requests.HTTPError(str(code), response=r)


class StandIn(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(decisions, "resting_until", 0.0), mock.patch.object(decisions.keys, "OPENROUTER", "test")):
            p.start()
            self.addCleanup(p.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def ask(self, jev_does, haiku_does=None):
        jev = mock.Mock(side_effect=jev_does, __name__="jev")
        haiku = mock.Mock(side_effect=haiku_does or [({"by": "haiku"}, 1, 0)] * 3, __name__="haiku")
        for name, m in (("jev", jev), ("haiku", haiku)):
            p = mock.patch.object(decisions, name, m)
            p.start()
            self.addCleanup(p.stop)
        return jev, haiku

    def test_jev_normally(self):
        jev, haiku = self.ask([({"by": "jev"}, 1, 0)])
        self.assertEqual(decisions.ask("x"), {"by": "jev"})
        haiku.assert_not_called()

    def test_haiku_when_down_then_jev_gets_a_rest(self):
        for problem in (requests.Timeout("slow"), requests.ConnectionError("down"), failed(503), failed(429)):
            with self.subTest(problem):
                decisions.resting_until = 0.0
                jev, haiku = self.ask([problem, ({"by": "jev"}, 1, 0)])
                self.assertEqual([decisions.ask("x"), decisions.ask("y")], [{"by": "haiku"}] * 2)
                self.assertEqual(jev.call_count, 1)
                decisions.resting_until = 0.0
                self.assertEqual(decisions.ask("z"), {"by": "jev"})

    def test_wrong_key_is_shown(self):
        _, haiku = self.ask([failed(401)])
        with self.assertRaises(requests.HTTPError):
            decisions.ask("x")
        haiku.assert_not_called()

    def test_both_down(self):
        self.ask([requests.Timeout("jev")], [requests.ConnectionError("haiku")])
        with self.assertRaisesRegex(requests.Timeout, "jev"):
            decisions.ask("x")

    def test_no_openrouter_key(self):
        self.ask([requests.Timeout("jev")])
        with mock.patch.object(decisions.keys, "OPENROUTER", None), self.assertRaises(requests.Timeout):
            decisions.ask("x")

    def test_odd_answers_are_safe(self):
        reply = json.dumps({"answers": {"category": "mac_command", "compound": "true", "app": "made_up", "volume_level": "deafening"}, "unsure": ["category"]})
        with mock.patch.object(decisions, "quick_llm", return_value=(f"```json\n{reply}\n```", 5, None)):
            ans, _, _ = decisions.haiku("x")
        self.assertEqual(ans["category"], ("mac_command", 0.4))
        self.assertEqual(ans["compound"], (True, 0.9))
        self.assertEqual(ans["app"], ("none", 0.4))
        self.assertEqual(ans["volume_level"], ("medium", 0.4))
        self.assertEqual(set(ans), set(decisions.QUESTIONS))


if __name__ == "__main__":
    unittest.main()
