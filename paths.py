"""Where Core keeps your dictations, recordings and log: ~/Library/Application Support/Core."""
import os

DATA = os.path.expanduser("~/Library/Application Support/Core")
HISTORY = os.path.join(DATA, "dictations.jsonl")
FAILED_DIR = os.path.join(DATA, "failed dictations")  # audio of any part that couldn't be written down
CLIPS_DIR = os.path.join(DATA, "ignored phrases")  # what it heard that wasn't for Core, to improve "Hey Core"
LOG_FILE = os.path.join(DATA, "core.log")
os.makedirs(DATA, exist_ok=True)
