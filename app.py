"""Entry point for the app bundle: same as `python assistant.py --ui`, with output saved to core.log."""
import sys

from paths import LOG_FILE

log = open(LOG_FILE, "a", buffering=1, encoding="utf-8")
sys.stdout = sys.stderr = log

from assistant_ui import run_app  # noqa: E402

run_app()
