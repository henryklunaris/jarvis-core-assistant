"""Saves Jev's real answers for the test commands. With "haiku", compares the stand-in instead and saves nothing."""
import sys
from concurrent.futures import ThreadPoolExecutor

from helpers import ANSWERS, COMMANDS, decisions, do, load, pack, save

who = decisions.haiku if "haiku" in sys.argv else decisions.jev


def both(command):
    one, ms, cost = who(command)
    split = who(command, decisions.SPLIT_QUESTIONS) if one["compound"][0] or who is decisions.jev else ({}, 0, 0)
    return command, {"one": pack(one), "split": pack(split[0])}, ms, cost


with ThreadPoolExecutor(6) as pool:
    got = list(pool.map(both, COMMANDS))
answers = {c: a for c, a, _, _ in got}
if who is decisions.jev:
    save(ANSWERS, answers)
    print(f"saved {len(answers)}, now run tests/test_commands.py to see if anything changed")
else:
    jev, haiku = do(COMMANDS, load(ANSWERS)), do(COMMANDS, answers)
    same = [c for c in COMMANDS if jev[c] == haiku[c]]
    print(f"same result for {len(same)} of {len(COMMANDS)}, middle time {sorted(ms for _, _, ms, _ in got)[len(got) // 2]}ms, ${sum(c for *_, c in got) / len(got):.5f} each")
    for c in COMMANDS:
        if c not in same:
            print(f"  {c}\n    jev:   {jev[c]}\n    haiku: {haiku[c]}")
