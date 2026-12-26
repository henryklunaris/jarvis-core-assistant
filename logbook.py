"""Core's log: a date before each day's lines, so old days can be cleared, with the Home page's totals kept separately."""
import json
import os
import re
import sys
import threading
import time

from paths import DATA, LOG_FILE

STATS_FILE = os.path.join(DATA, "totals.json")  # what the cleared days added up to
DAY = re.compile(r"^=== (\d{4}-\d\d-\d\d) ===$")


def today():
    return time.strftime("%Y-%m-%d")


def count(lines, so_far=None):
    """Adds these log lines to the Home page's totals."""
    t = {"heard": 0, "cost": 0.0, "actions": {}, "opened": {}, **(so_far or {})}
    for line in lines:
        if line.startswith("> heard:"):
            t["heard"] += 1
        elif line.startswith("  action: "):
            parts = line.split()
            t["actions"][parts[1]] = t["actions"].get(parts[1], 0) + 1
            if parts[1] == "app_open" and len(parts) > 2:
                t["opened"][parts[2]] = t["opened"].get(parts[2], 0) + 1
        elif line.startswith(("  jev ", "  -- split call: jev ")) and "$" in line:
            try:
                t["cost"] += float(line.rsplit("$", 1)[1])
            except ValueError:
                pass  # a half written line
    return t


def saved_totals(file=STATS_FILE):
    try:
        with open(file, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def totals(log=LOG_FILE, file=STATS_FILE):
    saved = saved_totals(file)
    if not os.path.exists(log):
        return count((), saved)
    with open(log, encoding="utf-8", errors="replace") as f:
        return count(f, saved)


def replace(path, text):
    with open(path + ".new", "w", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        f.write(text)
    os.replace(path + ".new", path)


class Log:
    """Stands in for the terminal, so everything printed lands in the file."""

    def __init__(self, path=LOG_FILE, stats=STATS_FILE):
        self.path, self.stats, self.lock = path, stats, threading.RLock()
        self.day, self.new_line = None, True
        self._date_old_lines()
        self._open()

    def __getattr__(self, name):
        return getattr(self.__dict__["file"], name)  # anything else a library asks of a real file

    def _open(self):
        self.file = open(self.path, "a", buffering=1, encoding="utf-8")

    def _date_old_lines(self):
        """A log from before there were dates counts as today's, so it goes once that's old enough."""
        if os.path.exists(self.path) and os.path.getsize(self.path):
            with open(self.path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            if not DAY.match(text.split("\n", 1)[0]):
                replace(self.path, f"=== {today()} ===\n{text}")

    def write(self, text):
        with self.lock:
            if text and self.new_line and self.day != today():
                self.day = today()
                self.file.write(f"=== {self.day} ===\n")
            if text:
                self.new_line = text.endswith("\n")
            return self.file.write(text)

    def trim(self, days):
        """Clears whole days older than this, 0 keeps them all. Their totals are added up first."""
        if days <= 0:
            return
        oldest = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
        with self.lock:
            self.file.flush()
            kept, old, day = [], [], oldest
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = DAY.match(line.rstrip("\n"))
                    day = m[1] if m else day
                    (old if day < oldest else kept).append(line)
            if not old:
                return
            replace(self.stats, json.dumps(count(old, saved_totals(self.stats)), indent=2))  # if this fails, nothing is cleared
            replace(self.path, "".join(kept))
            self.file.close()
            self._open()
        print(f"  cleared {len(old)} log lines older than {days} days")


def trim(days):
    if isinstance(sys.stdout, Log):  # only the app writes the file, a terminal run leaves it alone
        try:
            sys.stdout.trim(days)
        except (OSError, ValueError) as exc:
            print(f"  couldn't clear old log lines: {exc}")
