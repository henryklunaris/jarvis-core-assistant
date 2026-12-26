"""Every test command still does what it used to."""
import sys
import unittest

from helpers import ANSWERS, COMMANDS, EXPECTED, do, load, save


class Commands(unittest.TestCase):
    maxDiff = None

    def test_same_as_before(self):
        did, expected = do(COMMANDS, load(ANSWERS)), load(EXPECTED)
        for command in COMMANDS:
            with self.subTest(command):
                self.assertEqual(did[command], expected[command])


if __name__ == "__main__":
    if "--update" in sys.argv:
        save(EXPECTED, do(COMMANDS, load(ANSWERS)))
        print("updated, now read the difference in git")
    else:
        unittest.main()
