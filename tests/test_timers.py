"""Adding time to a running timer."""
import contextlib
import io
import unittest
from unittest import mock

import helpers  # noqa: F401
import assistant
import timers


class AddTime(unittest.TestCase):
    def setUp(self):
        timers.TIMERS.clear()
        self.addCleanup(timers.TIMERS.clear)

    def test_how_much(self):
        for said, secs in {"add 5 minutes": 300, "five more minutes": 300, "another minute": 60, "another 10 minutes please": 600,
                           "a few more minutes": 180, "add an extra half an hour": 1800, "add an hour and a half": 5400,
                           "add 5 minutes to the 10 minute timer": 300, "add 5 minutes to the 10 minute one": 300,
                           "add 5 minutes to the 1 hour 30 minute timer": 300, "add 5 minutes to the one hour and 30 minute timer": 300, "extend the 10 minute timer by 5 minutes": 300,
                           "add to the timer 5 minutes": 300, "add some time": None,
                           "add some time to the 10 minute timer": None, "extend my ten-minute timer by a bit": None,
                           "add 0 minutes to the 10 minute timer": None}.items():
            with self.subTest(said):
                self.assertEqual(timers.parse_extra(said), secs)

    def test_soonest_gets_it(self):
        late, soon = timers.add_timer(600), timers.add_timer(60)
        end = soon["end"]
        self.assertEqual(timers.run_timer("timer_add", "add 20 minutes")[0], "timer_add")
        self.assertEqual(soon["end"], end + 1200)
        self.assertEqual(timers.TIMERS, [late, soon])  # back in order, so the right one shows on top
        timers.run_timer("timer_cancel", "cancel the timer")
        self.assertEqual(timers.TIMERS, [late])  # still knows which was set last

    def test_finished_one_still_goes_off(self):
        done = timers.add_timer(-0.1)
        self.assertEqual(timers.run_timer("timer_add", "add 5 minutes")[0], "timer_none")
        running = timers.add_timer(60)
        self.assertEqual(timers.run_timer("timer_add", "add 5 minutes")[0], "timer_add")
        self.assertEqual((done["secs"], running["secs"]), (-0.1, 360))

    def test_nothing_to_add(self):
        self.assertEqual(timers.run_timer("timer_add", "add 5 minutes")[0], "timer_none")
        t = timers.add_timer(60)
        self.assertEqual(timers.run_timer("timer_add", "add some time")[0], "timer_unclear")
        self.assertEqual(t["secs"], 60)

    def test_two_things_at_once_admits_it(self):
        ran, shown = [], []
        for other in ("media_pause", "volume_mute"):
            payload = [(1, "timer_add", None, "timer_add", {}), (1, other, None, other, {})]
            with mock.patch.multiple(assistant, ask=lambda text: {}, about_highlighted=lambda *a: False, song_wanted=lambda *a: None,
                                     needs_hands=lambda ans: False, decide=lambda ans: ("actions", payload), speak=lambda line: 0), \
                    mock.patch.dict(assistant.ACTIONS, {other: ran.append}), contextlib.redirect_stdout(io.StringIO()):
                assistant.handle("add 5 minutes and quiet please", notify=lambda state, detail="": shown.append(detail))
            self.assertIn("no timer running", shown[-1])
        self.assertEqual(len(ran), 2)  # the other half still happens
        assistant.recent.clear()


if __name__ == "__main__":
    unittest.main()
