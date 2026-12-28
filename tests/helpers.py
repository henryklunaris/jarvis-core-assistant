"""Shared by the tests: Core with its hands tied, so nothing really happens on the Mac."""
import contextlib
import io
import json
import os
import random
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory  # noqa: E402

memory.store = memory.Memory(tempfile.mkdtemp())  # never the real one

import assistant, decisions, mac, timers, voice  # noqa: E401, E402

ANSWERS, EXPECTED = os.path.join(HERE, "jev_answers.json"), os.path.join(HERE, "expected.json")
COMMANDS = [c.strip() for c in """open Spotify|close Spotify|hide Brave|minimise Notes|switch to Chrome|open youtube.com|open github dot com in Brave|open a new tab
turn it up|turn the volume down|mute|unmute|set the volume to loud|turn Spotify down|mute Spotify|dark mode on|turn off dark mode|play|pause the music|next song
go back a song|set a timer for five minutes|set a timer for two and a half hours|remind me in 20 minutes to call Sam|how long is left|add 5 minutes|give me ten more minutes|another five minutes please|add 5 minutes to the timer|set another timer for 5 minutes|cancel the timer
cancel all timers|lock the screen|put the Mac to sleep|open Spotify and turn it down|pause the music and turn on dark mode|play Bohemian Rhapsody
play something by Queen on Spotify|play some jazz|write a note about chickens|send Anna a message saying hi|search YouTube for cats|what's the capital of France
how tall is Everest|tell me a joke|hello there|thank you|blah fork the|close it|do that again|open it|what do you remember about me|close the tab|scroll down
play the first one|open my downloads folder|remind me to stretch|lower the volume a bit|skip this|resume
translate this to Polish|rewrite this into formal language for my email to Sam|make this shorter|fix the spelling|what does this mean|translate good morning to Polish""".replace("\n", "|").split("|")]


PICKED = SimpleNamespace(text="hey sam", editable=True, app=SimpleNamespace(localizedName=lambda: "Notes"))


def pack(ans):
    return {k: list(v) for k, v in ans.items()}


def unpack(ans):
    return {k: tuple(v) for k, v in ans.items()}


def do(commands, answers, highlighted=False):
    """What Core would do and say for each, using saved answers. Returns {command: [what happened]}."""
    did, out, states = [], {}, []

    def osa(script):
        did.append(script)
        return "40" if "volume" in script else "com.x.y" if script.startswith("id of") else "true"

    def llm(system, text, *_, **__):
        did.append("asks the LLM")
        return "NONE", 1, 0.0
    fakes = [(memory.store, "recall", lambda text: []), (mac, "osa", osa), (mac, "sh", lambda *c: did.append(" ".join(c))), (mac, "quick_llm", llm), (assistant, "quick_llm", llm),
             (assistant, "spotify_find", lambda wanted: (did.append(f"finds {wanted} on Spotify"), ("Track", "Artist"))[1]),
             (assistant.selection, "grab", lambda hands: PICKED if highlighted else None),
             (assistant, "speak", lambda line: 0), (timers, "prepare_reminder", lambda *a: None), (timers.time, "sleep", lambda s: None),
             (assistant, "ask", lambda text, questions=None: unpack(answers[text]["one"])),
             (decisions, "ask", lambda text, questions=None: unpack(answers[text]["split"]))]
    with contextlib.ExitStack() as stack:
        for where, name, fake in fakes:
            stack.enter_context(mock.patch.object(where, name, fake))
        stack.enter_context(mock.patch.object(assistant.keys, "OPENROUTER", "test"))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        assistant.recent.clear()
        timers.TIMERS.clear()
        random.seed(1)
        for c in commands:
            did.clear()
            assistant.misses = 0
            again = assistant.handle(c, None, lambda state, detail="": states.append(detail), False, lambda text, picked=None: did.append(f"{'changes the highlighted text' if picked else 'works inside an app'}: {text}"))
            said = ["asks them to highlight it first"] if states[-1:] == [assistant.say_line("highlight_first")] else [] if any(d.startswith("works inside") for d in did) else ["asks them to repeat it"] if again else []
            out[c] = list(did) + [f"timers: {len(timers.TIMERS)}"] * bool(timers.TIMERS) + said
        timers.TIMERS.clear()
        assistant.recent.clear()
    return out


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")
