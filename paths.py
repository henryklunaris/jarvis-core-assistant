"""Where Core keeps your dictations, recordings and log: ~/Library/Application Support/Core."""
import os
import time

DATA = os.path.expanduser("~/Library/Application Support/Core")
HISTORY = os.path.join(DATA, "dictations.jsonl")
FAILED_DIR = os.path.join(DATA, "failed dictations")  # audio of any part that couldn't be written down
CLIPS_DIR = os.path.join(DATA, "ignored phrases")  # what it heard that wasn't for Core, to improve "Hey Core"
CHATS_DIR = os.path.join(DATA, "chat recordings")  # from when Core's side of live chats was recorded for testing
MEMORY_DIR = os.path.join(DATA, "memory")  # what you asked Core to remember, a small Qdrant database
MODELS_DIR = os.path.join(DATA, "models")  # the small model that searches it
LOG_FILE = os.path.join(DATA, "core.log")
os.makedirs(DATA, exist_ok=True)


def tidy(days, folders=(CLIPS_DIR, FAILED_DIR, CHATS_DIR)):
    """Deletes Core's own recordings older than this many days, 0 keeps them all. Never touches your text or Hey Jev's folders."""
    if days <= 0:
        return 0
    gone, oldest = 0, time.time() - days * 86400
    for folder in folders:
        for entry in os.scandir(folder) if os.path.isdir(folder) else ():
            try:
                if entry.name.endswith((".wav", ".txt") if folder == CHATS_DIR else ".wav") and entry.is_file(follow_symlinks=False) and entry.stat().st_mtime < oldest:
                    os.remove(entry.path)
                    gone += 1
            except OSError as exc:
                print(f"  couldn't delete an old recording: {exc}")
    if gone:
        print(f"  deleted {gone} recordings older than {days} days")
    return gone
