"""Old days leave the log, and the Home page's totals stay the same."""
import contextlib
import io
import os
import tempfile
import time
import unittest
from unittest import mock

import helpers  # noqa: F401
import logbook
import paths


def day(ago):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - ago * 86400))


class LogBook(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path, self.stats = os.path.join(self.folder, "core.log"), os.path.join(self.folder, "totals.json")

    def text(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def trim(self, days):
        log = logbook.Log(self.path, self.stats)
        self.addCleanup(lambda: log.file.close())
        with contextlib.redirect_stdout(io.StringIO()):
            log.trim(days)
        return log

    def test_old_days_go_and_totals_stay(self):
        lines = "> heard: 'secret'\n  jev 200ms  $0.000040\n  -- split call: jev 300ms  $0.000060\n  action: app_open spotify\n"
        self.write(f"=== {day(9)} ===\n{lines}=== {day(8)} ===\n{lines}=== {day(7)} ===\nkept\n{lines}=== {day(0)} ===\n{lines}")
        before = logbook.totals(self.path, self.stats)
        self.assertEqual((before["heard"], before["actions"], before["opened"], round(before["cost"], 6)), (4, {"app_open": 4}, {"spotify": 4}, 0.0004))
        log = self.trim(7)
        self.assertTrue(self.text().startswith(f"=== {day(7)} ===\nkept"))
        self.assertEqual(self.text().count("secret"), 2)
        log.write("after\n")
        self.assertTrue(self.text().endswith("after\n"))
        self.trim(7)
        after = logbook.totals(self.path, self.stats)
        self.assertAlmostEqual(after.pop("cost"), before.pop("cost"))
        self.assertEqual(after, before)

    def test_forever_keeps_all(self):
        self.write(f"=== {day(900)} ===\nold\n")
        self.trim(0)
        self.assertIn("old", self.text())

    def test_a_log_without_dates_counts_as_today(self):
        self.write("first\nsecond\n")
        self.trim(1)
        self.assertEqual(self.text(), f"=== {day(0)} ===\nfirst\nsecond\n")

    def test_a_new_day_gets_its_date(self):
        log = logbook.Log(self.path, self.stats)
        self.addCleanup(lambda: log.file.close())
        with mock.patch.object(logbook, "today", return_value="2026-01-01"):
            print("half", end=" ", file=log)
            print("line", file=log)
        with mock.patch.object(logbook, "today", return_value="2026-01-02"):
            print("next", file=log)
        self.assertEqual(self.text(), "=== 2026-01-01 ===\nhalf line\n=== 2026-01-02 ===\nnext\n")

    def test_nothing_is_cleared_if_totals_cant_be_saved(self):
        self.write(f"=== {day(9)} ===\nold\n")
        with open(self.stats, "w") as f:
            f.write("not json")
        with self.assertRaises(ValueError):
            self.trim(7)
        self.assertIn("old", self.text())

    def test_only_cores_own_old_recordings_go(self):
        old = time.time() - 9 * 86400
        for name in ("a.wav", "notes.txt", "new.wav"):
            path = os.path.join(self.folder, name)
            open(path, "w").close()
            if name != "new.wav":
                os.utime(path, (old, old))
        with contextlib.redirect_stdout(io.StringIO()):
            paths.tidy(7, (self.folder,))
        self.assertEqual(sorted(os.listdir(self.folder)), ["new.wav", "notes.txt"])


if __name__ == "__main__":
    unittest.main()
