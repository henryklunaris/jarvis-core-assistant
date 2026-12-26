# Tests

Nothing here clicks, types, plays anything or touches your saved memories, log or settings.

```bash
.venv/bin/python -W ignore -m unittest discover tests              # everything free and offline, a few seconds
.venv/bin/python tests/live_brains.py openrouter          # a real brain with a pretend screen, uses a little credit
.venv/bin/python tests/live_brains.py claude-sonnet       # the same on your Claude plan, codex-luna for ChatGPT
.venv/bin/python tests/record_answers.py                  # asks Jev the commands again, after changing the questions
.venv/bin/python tests/record_answers.py haiku            # how often the stand-in would do the same thing as Jev
```

`jev_answers.json` holds Jev's real answers, and `expected.json` what Core should do with them.
If you meant to change what a command does, run `tests/test_commands.py --update` and read the difference before keeping it.
