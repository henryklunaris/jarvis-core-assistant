"""A "Hey Core" request that needs clicking or typing inside an app. Same brain, tools and safety checks as a live chat, without the call."""
import re
import threading
import time

import personality
from conversation import LIVE, Conversation

REMEMBER_SECS = 120  # how long "now open the first one" still makes sense
LONGEST_SECS = 180
STOP = re.compile(r"^\W*(?:(?:hey|hi|okay|ok)\W+\w+\W+)?(?:(?:no|please|just|wait|core)\W+)*(?:stop|cancel|never ?mind|forget it|leave it)"
                  r"(?:\W+(?:it|that|this|now|please|looking|core))*\W*$", re.I)


class Errand(Conversation):
    def __init__(self, notify, get_settings, run_command, reach):
        super().__init__(notify, get_settings, run_command, lambda problem: None, reach=reach)
        self.tools = [t for t in self.tools if t["function"]["name"] != "end_chat"]
        self.settings, self.current, self.count, self.call, self.notes = {}, None, 0, None, []
        self.speaking = self.hanging_up = self.paused = self.ending = False
        self.said, self.finished, self.last_heard = "", 0.0, 0.0
        self.asked = False  # his last reply was a question, so the next words are the answer
        self.forgetting = None

    @staticmethod
    def _persona():
        return personality.prompt(personality.ERRAND_RULES)

    def _send(self, turn, text, last=False):
        if not turn.cancelled.is_set():
            turn.spoken += text  # said out loud once it's finished, not as it's written

    def waiting(self):
        return self.asked and time.time() - self.finished < 30

    def begin(self, text, earlier="", picked=None):
        """earlier is their last few commands, so "that" and "there" make sense. picked is the text they've highlighted."""
        if self.forgetting:
            self.forgetting.cancel()
        settings = self.get_settings()
        if time.time() - self.finished > REMEMBER_SECS or settings["brain"] != self.settings.get("brain"):
            self._forget()
        self.settings, self.active, LIVE["errand"] = settings, True, True
        self.reach.heard(text, self.said if self.waiting() else "")  # only their own words can give the OK
        self.asked = False
        before = f"(Their last few commands, only for working out what they mean now, don't do these again:\n{earlier})\n\n" if earlier else ""
        if picked:
            self.picked = picked
            before += f"({picked.as_notes()})\n\n"
        self.current = turn = self._new_turn(before + text)
        turn.words = text
        turn.committed.set()
        self.over = threading.Event()
        threading.Thread(target=self._work, args=(turn, self.over), daemon=True).start()

    def _work(self, turn, over):
        try:
            if not self.plan:
                self.notes = []
                self._open_plan()
            self.turns.append(turn)
            self._think(turn)
        except Exception as exc:
            if not turn.cancelled.is_set():
                print(f"  errand failed: {exc}")
                turn.spoken = "Sorry, I couldn't reach my brain just then. Try me again?"
        finally:
            over.set()

    def wait(self):
        """Returns what to say, or None if it was stopped."""
        turn, deadline = self.current, time.time() + LONGEST_SECS
        while not self.over.wait(0.05) and not turn.cancelled.is_set():
            if time.time() > deadline:
                turn.cancelled.set()
                turn.spoken = "That was taking too long, so I've stopped."
                break
        stopped = turn.cancelled.is_set()
        if stopped:
            with self.lock:
                turn.messages.append({"role": "assistant", "content": "(they stopped you part way through)"})
            self.notes.append("They stopped you part way through the last request")
        self.active = LIVE["errand"] = False
        self.finished = time.time()
        self.said = "" if stopped else self._last_words(turn)
        self.asked = bool(self.said) and (self.said.endswith("?") or self.reach.pending is not None)
        self.forgetting = threading.Timer(REMEMBER_SECS, self._forget)
        self.forgetting.daemon = True
        self.forgetting.start()
        return self.said or (turn.spoken if turn.spoken.startswith("That was taking") else None)

    @staticmethod
    def _last_words(turn):
        """Only how it went, not anything it muttered between steps."""
        last = turn.messages[-1]
        if last["role"] == "assistant" and last.get("content") and not last.get("tool_calls"):
            words = last["content"]
        elif last["role"] == "tool" and turn.spoken.strip() != "Done.":  # it ran out of steps
            words = "Sorry, I couldn't finish that one."
        else:
            words = turn.spoken
        switched = "Your plan isn't answering, so I've switched to OpenRouter. "
        return (switched if turn.spoken.startswith(switched) and not words.startswith(switched) else "") + words.strip()

    def stop(self):
        if self.current:
            self.current.cancelled.set()

    def _forget(self):
        if not self.active:
            self.turns.clear()
            self._drop_plan()
