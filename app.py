"""Entry point for the app bundle: same as `python assistant.py --ui`, with output saved to core.log."""
import sys

from logbook import Log

sys.stdout = sys.stderr = Log()

from assistant_ui import run_app  # noqa: E402

run_app()
