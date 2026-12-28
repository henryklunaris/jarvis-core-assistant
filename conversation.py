"""Live conversation: Fish Live 3 listens and speaks, the LLM writes the replies and runs commands on the Mac."""
import collections
import json
import queue
import re
import threading
import time

import numpy as np
import requests
import sounddevice as sd

import hands
import memory
import personality
import selection
from brains import LLM_URL, BrainError, make_brain
from decisions import TO_TEXT

MIC_RATE, VOICE_RATE = 16000, 24000
MIC_BLOCK = 640  # 40ms, Fish wants 20 to 100ms at a time
IDLE_SECS = 60  # hangs up by itself, since silence is billed too
KEEP_TURNS = 20
LIVE = {"on": False, "errand": False}  # a live chat, or a "Hey Core" job inside an app
LEVELS = {"in": 0.0, "out": 0.0}  # loudness 0 to 1, the character moves with these
START = re.compile(r"^\W*(?:(?:can|could)\s+(?:we|i)\s+|let'?s\s+|i\s+want\s+to\s+|please\s+)*(?:just\s+)?"
                   r"(?:talk|chat|have\s+a\s+(?:chat|conversation|talk)|start\s+(?:a\s+)?(?:chat|conversation|talking))"
                   r"(?:\s+(?:to|with)\s+(?:me|you))?(?:\s+(?:now|please|for\s+a\s+bit))*\W*$", re.I)
VOICES = (("Jarvis", "05b36da8574341d0803391491850db20"), ("Owen", "a47bfeff3bc1493cb92a04c8fe4eb762"), ("Clara", "1c8ce946e6c847e6a3b32a88cce2a1e4"),
          ("Nora", "ea43bb2019214265a675f69fe4bcc14e"), ("Marco", "b905eff67d954eb7bbe0754e6e62b3ea"),
          ("Milo", "f022291776c7474eb71403c454142ba6"), ("Jonah", "c2bc3b0c9c7943f3a49e5b7cdb730792"),
          ("Harper", "95df3b76803249da8b36795a55e9a535"), ("Ethan", "283c705d24334216964ff9ec67c6b987"),
          ("The original voice", "9a9cf47702da476aa4629e2506d4a857"))
TOOLS = [
    {"type": "function", "function": {
        "name": "mac_command",
        "description": "Do one thing on the Mac: open, quit, hide, minimise or switch to an app, open a website or new tab, change Mac or "
                       "Spotify volume, play, pause or skip music, play a named song, artist or playlist on Spotify, dark mode, set, check, add time to or cancel a timer or reminder, lock or sleep the Mac, start transcribing what they say.",
        "parameters": {"type": "object", "properties": {"command": {
            "type": "string", "description": "A short plain command, e.g. 'open Spotify', 'play Queen on Spotify' or 'set a timer for 5 minutes'"}},
            "required": ["command"]}}},
    {"type": "function", "function": {"name": "end_chat", "description": "End the conversation when the user is finished.",
                                      "parameters": {"type": "object", "properties": {}}}},
]


class Turn:
    def __init__(self, number, text, eager_id=None):
        self.reply_id, self.eager_id = f"r-{number}", eager_id
        self.messages = [{"role": "user", "content": text}]
        self.words = text  # only what they said themselves, nothing added
        self.text, self.spoken, self.replied = text, "", False
        self.committed, self.cancelled = threading.Event(), threading.Event()
        self.done = []  # what a plan did on the Mac for this turn, in case another brain has to take over


class Conversation:
    def __init__(self, notify, get_settings, run_command, on_end, take_over=lambda text: False, reach=None):
        """get_settings() -> dict with fish_key, llm_key, llm_model, brain, voice and mic.
        take_over(text) -> True when what was said means the chat should step aside, like "transcribe".
        reach is a hands.Hands, for clicking and typing inside apps."""
        self.reach, self.tools = reach, TOOLS + memory.TOOLS + (hands.TOOLS + selection.TOOLS if reach else [])
        self.take_over, self.plan, self.turns = take_over, None, collections.deque(maxlen=KEEP_TURNS)
        self.notify, self.get_settings, self.run_command, self.on_end = notify, get_settings, run_command, on_end
        self.active = False
        self.told, self.to_forget = set(), None  # memories the plan already has, and the one waiting for a yes
        self.picked = None  # the text they've highlighted
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ start and stop
    def start(self, audio_source=None, play=True, resume=False):
        """resume carries on the last chat. audio_source replaces the microphone in tests, play=False keeps it silent."""
        if self.active:
            return
        self.active, self.ending, self.hanging_up, self.paused = True, False, False, False
        LIVE["on"] = True
        self.settings = self.get_settings()
        self.current, self.count, self.call = None, 0, None
        if not resume:
            self.turns.clear()
            self._drop_plan()
        if not self.plan:
            self.notes = []
            self._open_plan()
        self.speaking, self.last_heard = False, time.time()
        self.mic_queue, self.playback = queue.Queue(maxsize=50), bytearray()
        threading.Thread(target=self._run, args=(audio_source, play), daemon=True).start()

    def pause(self):
        """Hang up for now, start(resume=True) picks the chat up again."""
        self.paused = True
        self.stop()

    def _open_plan(self):
        self.told = set()
        try:
            self.plan = make_brain(self.settings["brain"], self._persona(), self.tools, self._plan_tool)
            if self.plan:
                self.plan.on_draft = lambda name, raw: self._draft(self.current, name, raw, self.plan.stopped if self.plan else lambda: True)
        except BrainError as exc:
            print(f"  {self.settings['brain']} can't start: {exc}")
            self.notes.append("fallback")
        self.caught_up = not self.turns  # a new one hasn't heard the chat so far

    def _drop_plan(self):
        if self.plan:
            self.plan.close()
        self.plan = None

    @staticmethod
    def _persona():
        return personality.prompt(personality.CHAT_RULES)

    def stop(self):
        self.ending = True
        with self.lock:
            self.playback.clear()  # go quiet straight away
        call = self.call
        if call:
            call.close()

    def announce(self, text, about="a timer or reminder just finished"):
        """Say something that isn't an answer, like a finished timer, once the current reply is over."""
        def later():
            deadline = time.time() + 15
            while self.active and self.speaking and time.time() < deadline:
                time.sleep(0.1)
            if self.active and self.call:
                turn = self._new_turn(f"({about})")
                turn.committed.set()
                self.turns.append(turn)
                line = re.sub(r"\[.*?\]\s*", "", text)
                self.notes.append(f"You just told them: {line}")
                self._send(turn, line, last=True)
        threading.Thread(target=later, daemon=True).start()

    # ------------------------------------------------------------------ audio
    def _mic_cb(self, indata, *_):
        block = indata[:, 0]
        LEVELS["in"] = min(1.0, (float(np.sqrt(np.mean(block ** 2))) / 0.08) ** 0.5)
        try:
            self.mic_queue.put_nowait((np.clip(block, -1, 1) * 32767).astype("<i2").tobytes())
        except queue.Full:
            pass  # still connecting, or the network is behind

    def _mic_audio(self):
        while not self.mic_queue.empty():
            self.mic_queue.get_nowait()  # drop what was heard before the call was ready
        while not self.ending:
            try:
                yield self.mic_queue.get(timeout=0.2)
            except queue.Empty:
                pass

    def _speaker_cb(self, outdata, frames, *_):
        need = frames * 2
        with self.lock:
            chunk = bytes(self.playback[:need])
            del self.playback[:need]
        samples = np.frombuffer(chunk.ljust(need, b"\0"), dtype="<i2")
        LEVELS["out"] = min(1.0, (float(np.sqrt(np.mean((samples / 32768) ** 2))) / 0.12) ** 0.5)
        outdata[:, 0] = samples

    def _open_mic(self):
        options = dict(samplerate=MIC_RATE, channels=1, dtype="float32", blocksize=MIC_BLOCK, callback=self._mic_cb)
        if self.settings["mic"]:
            try:
                return sd.InputStream(device=self.settings["mic"], **options)
            except Exception as exc:
                print(f"\n[mic {self.settings['mic']!r} not available, using the default: {exc}]")
        return sd.InputStream(**options)

    # ------------------------------------------------------------------ the call
    def _run(self, audio_source, play):
        streams, problem = [], None
        started = time.time()
        try:
            from fishaudio import DuplexAudioConfig, DuplexTurns, FishAudio
            from fishaudio.types.duplex import DuplexVoice
            print("\n[chat: connecting]")
            self.notify("Thinking", "Connecting\u2026")
            if audio_source is None:
                streams.append(self._open_mic())
            if play:
                streams.append(sd.OutputStream(samplerate=VOICE_RATE, channels=1, dtype="int16", callback=self._speaker_cb))
            for stream in streams:
                stream.start()
            client = FishAudio(api_key=self.settings["fish_key"])
            with client.duplex.converse(
                audio_source or self._mic_audio(),
                audio=DuplexAudioConfig(encoding="pcm_s16le", sample_rate=MIC_RATE, output_sample_rate=VOICE_RATE, noise_cancellation=True),
                voice=DuplexVoice(reference_id=self.settings["voice"]),
                turns=DuplexTurns(eager=not self.plan),  # a plan only thinks once you've finished, so nothing is wasted
                own_speech="quiet",  # no "yeah" or "alright" of its own, "natural" brings them back
                session_ending=True,
            ) as call:
                self.call = call
                for event in call:
                    self._handle(event, play)
                    if self.ending or self.hanging_up and not self.speaking:
                        break
                    if not self.speaking and time.time() - self.last_heard > IDLE_SECS:
                        print("  chat: nobody spoke for a while, hanging up")
                        break
                self._drain()
        except Exception as exc:
            if not self.ending:
                problem = self._explain(exc)
                print(f"\n  chat failed: {exc}")
        finally:
            self.ending = True
            if self.current:
                self.current.cancelled.set()
            for stream in streams:
                stream.close()
            if not self.paused:
                self._drop_plan()
            self.call, self.active, LIVE["on"] = None, False, False
            LEVELS["in"] = LEVELS["out"] = 0.0
            print(f"[chat: ended after {time.time() - started:.0f}s]")
            self.on_end(problem)

    def _drain(self):
        deadline = time.time() + 3
        while self.playback and time.time() < deadline:  # let the goodbye finish
            time.sleep(0.05)

    @staticmethod
    def _explain(exc):
        text, code = str(exc), getattr(exc, "status", None) or getattr(exc, "status_code", None)
        if code == 401 or "401" in text:
            return "Fish Audio didn't accept the API key, check it in Keys"
        if code == 402 or "402" in text:
            return "Fish Audio is out of API credit"
        return text or "The conversation dropped"

    def _handle(self, event, play):
        kind = event.type
        if kind == "audio":
            if play and self.speaking:  # outside a reply it's only Fish adding "yeah" or "alright" by itself
                with self.lock:
                    self.playback += event.data
        elif kind == "session.started":
            print("[chat: live]")
            self.last_heard = time.time()
            self.notify("Listening", "I'm listening")
        elif kind == "turn.eager":
            self._begin(event.text, event.eager_id)
        elif kind == "turn.resumed":
            if self.current and self.current.eager_id == event.eager_id and not self.current.committed.is_set():
                self._cancel(self.current)
        elif kind == "turn.committed":
            self.last_heard = time.time()
            if event.kind != "turn" or not (event.text or "").strip():
                return
            print(f"\n> chat heard: {event.text!r}")
            if self.take_over(event.text):
                self.paused = self.ending = True
                return
            if self.reach:
                before = next((m["content"] for t in reversed(self.turns) for m in reversed(t.messages) if m["role"] == "assistant" and m.get("content")), "")
                self.reach.heard(event.text, before)  # only their own words can give the OK
            turn = self.current
            early = turn and event.approved_eager_id and turn.eager_id == event.approved_eager_id and not turn.cancelled.is_set()
            if not early:
                turn = self._begin(event.text, committed=True)
            else:
                turn.committed.set()
            self.turns.append(turn)
            if not self.speaking:
                self.notify("Thinking", event.text)
        elif kind == "reply.started":
            self.speaking = True
            turn = self._find(event.reply_id)
            self.notify("Speaking", turn.spoken if turn else "")
        elif kind == "reply.interrupted":
            with self.lock:
                self.playback.clear()
            turn = self._find(event.reply_id)
            if turn:
                turn.cancelled.set()
        elif kind == "reply.done":
            self._reply_done(event)
        elif kind == "session.ending":
            print(f"  chat: Fish ends this session in {event.in_s}s")
        elif kind == "error":
            print(f"  chat error: {event.code} {event.message}")

    def _reply_done(self, event):
        self.speaking, self.last_heard = False, time.time()
        turn = self._find(event.reply_id)
        if turn:
            print(f"  chat said ({event.status}): {event.heard_text}")
            if self.plan and event.status != "completed":
                self.notes.append(f"They cut in, and only heard you say: {event.heard_text or 'nothing'}")
            with self.lock:
                if turn.replied and event.status != "completed":
                    turn.messages[-1]["content"] = event.heard_text or "(interrupted)"  # only remember what was really heard
                elif not turn.replied and event.heard_text:
                    turn.messages.append({"role": "assistant", "content": event.heard_text})
                    turn.replied = True
        if not self.ending and (not self.current or self.current is turn):
            self.notify("Listening", "")

    # ------------------------------------------------------------------ replies
    def _new_turn(self, text, eager_id=None):
        self.count += 1
        return Turn(self.count, text, eager_id)

    def _find(self, reply_id):
        return next((t for t in (self.current, *reversed(self.turns)) if t and t.reply_id == reply_id), None)

    def _cancel(self, turn):
        turn.cancelled.set()
        if turn.spoken and self.call:
            self.call.cancel_reply(turn.reply_id)

    def _begin(self, text, eager_id=None, committed=False):
        if self.current and not self.current.committed.is_set():
            self._cancel(self.current)
        elif self.current:
            self.current.cancelled.set()  # the new reply takes over
        turn = self.current = self._new_turn(text or "", eager_id)
        if committed:
            turn.committed.set()
        threading.Thread(target=self._answer, args=(turn,), daemon=True).start()
        return turn

    def _send(self, turn, text, last=False):
        if turn.cancelled.is_set() or not self.call:
            return
        eager = turn.eager_id if turn.eager_id and not turn.committed.is_set() else None
        if not hasattr(turn, "for_id"):
            turn.for_id = eager  # only the first frame may name the turn it answers
        self.call.reply_text(turn.reply_id, text, for_=turn.for_id, last=last)
        turn.spoken += text

    def _answer(self, turn):
        try:
            self._think(turn)
        except Exception as exc:
            if turn.cancelled.is_set() or self.ending:
                return
            print(f"  chat reply failed: {exc}")
            try:
                self._send(turn, "" if turn.spoken else "Sorry, I couldn't reach my brain just then. Try me again?", last=True)
            except Exception as again:
                print(f"  and couldn't say so: {again}")

    def _think_with_plan(self, turn):
        """Returns False if the plan can't answer, so OpenRouter can."""
        with self.lock:
            notes, self.notes = self.notes, []
            if not self.caught_up:
                past = [f"{'Them' if m['role'] == 'user' else 'You'}: {m['content']}" for t in list(self.turns) if t is not turn
                        for m in t.messages if m["role"] in ("user", "assistant") and m.get("content")]
                notes = ["The chat so far:\n" + "\n".join(past)] if past else []
                self.caught_up = True
        new = [r for r in self._recall(turn) if (r["id"], r["updated"]) not in self.told]  # a plan keeps what it was told before
        self.told |= {(r["id"], r["updated"]) for r in new}
        text = "\n".join([f"({n})" for n in notes + ([memory.as_notes(new)] if new else []) + self._highlighted(turn)] + [turn.text])
        t, first = time.time(), []

        def say(piece):
            if piece.strip():
                first.append(time.time())
            if piece.strip() or turn.spoken and not turn.spoken.endswith(" "):
                self._send(turn, piece)
        try:
            reply = self.plan.ask(text, say, turn.cancelled).strip()
        except BrainError as exc:
            self._dropped(turn)
            if turn.cancelled.is_set() or self.ending:
                return True
            print(f"  {self.settings['brain']} failed: {exc}")
            self._drop_plan()
            self._hand_over(turn)
            if turn.spoken:  # it got part way, so finish there and use OpenRouter from the next one
                self._finish(turn, turn.spoken)
                return True
            self.notes.append("fallback")
            return False
        print(f"  chat {self.settings['brain']} first word {int(((first or [time.time()])[0] - t) * 1000)}ms")
        if turn.cancelled.is_set():
            self._dropped(turn)
        else:
            self._finish(turn, reply)
        return True

    def _hand_over(self, turn):
        """Put what the plan already did into the turn, so OpenRouter carries on from there and doesn't do it twice."""
        deadline = time.time() + 8
        while any(a["result"] is None for a in turn.done) and time.time() < deadline:
            time.sleep(0.05)
        for i, a in enumerate(turn.done):
            call = {"id": f"plan_{turn.reply_id}_{i}".replace("-", "_"), "type": "function", "function": {"name": a["name"], "arguments": json.dumps(a["arguments"])}}
            result = a["result"] or "This was started, but it isn't known if it finished. Don't do it again without checking with them."
            with self.lock:
                turn.messages += [{"role": "assistant", "content": None, "tool_calls": [call]}, {"role": "tool", "tool_call_id": call["id"], "content": result}]

    def _finish(self, turn, text):
        with self.lock:
            if text and not turn.replied:
                turn.messages.append({"role": "assistant", "content": text})
                turn.replied = True
        self._send(turn, "" if turn.spoken else "Done.", last=True)
        if self.speaking and self.current is turn:
            self.notify("Speaking", turn.spoken)

    def _draft(self, turn, name, raw, stopped):
        """Starts typing a note while it's still being written."""
        if name != "type_in_app" or not self.reach or not turn or not turn.committed.is_set() or self.ending or turn.cancelled.is_set() or stopped():
            return
        started = self.reach.live is None
        if self.reach.draft(raw, lambda: self.ending or turn.cancelled.is_set() or stopped()) and started:
            self.last_heard = time.time()
            self.notify("Doing it", "Typing")

    def _dropped(self, turn):
        """If the brain stopped half way through typing, whoever takes over has to know what's already there."""
        typed = self.reach.drop_draft() if self.reach else ""
        if typed:
            print(f"  half a note was typed: {len(typed)} letters")
            turn.done.append({"name": "type_in_app", "arguments": {"text": typed}, "result": "Only this much was typed before it was cut off. Carry on from there."})

    def _plan_tool(self, name, arguments):
        stopped = self.plan.stopped if self.plan else lambda: True
        turn = self.current
        while turn and not turn.committed.wait(0.05):  # nothing is done or remembered until they've really finished talking
            if self.ending or turn.cancelled.is_set() or stopped():
                break
        if self.ending or not turn or turn is not self.current or turn.cancelled.is_set() or stopped():
            return "Cancelled, don't do it."  # they changed their mind while it was thinking
        action = {"name": name, "arguments": arguments, "result": None}
        turn.done.append(action)  # noted before it starts, so a crash can't hide it
        action["result"] = self._use_tool({"function": {"name": name, "arguments": json.dumps(arguments)}}, stopped) or "Done."
        return action["result"]

    def _think(self, turn):
        if self.plan and self._think_with_plan(turn):
            return
        if "fallback" in self.notes:
            self.notes.remove("fallback")
            if not self.settings["llm_key"]:
                self._send(turn, "I can't reach your plan. Check it in the Brain tab.", last=True)
                return
            self._send(turn, "Your plan isn't answering, so I've switched to OpenRouter. ")
        system = {"role": "system", "content": "\n\n".join(filter(None, [self._persona(), memory.as_notes(self._recall(turn))]))}
        picked = self._highlighted(turn)
        if picked:  # right beside what they asked, which is where it works best
            with self.lock:
                turn.messages[0]["content"] = f"({picked[0]})\n\n{turn.text}"
        with self.lock:
            past = [{**m, "content": "(an old look at the screen)"} if m["role"] == "tool" and len(m["content"]) > 500 else dict(m)
                    for t in list(self.turns) if t is not turn for m in t.messages]

        def repeat(name, arguments):
            try:
                return name == "mac_command" and any(a["name"] == name and a["arguments"] == json.loads(arguments or "{}") for a in turn.done)
            except ValueError:
                return False
        for _ in range(12):  # a job inside an app takes a few steps, endless loops aren't fine
            try:
                text, calls = self._stream([system, *past, *turn.messages], turn)
            except Exception:
                self._dropped(turn)
                raise
            if turn.cancelled.is_set():
                self._dropped(turn)
            if turn.cancelled.is_set():
                return
            if not calls:
                break
            while not turn.committed.wait(0.1):  # nothing happens on the Mac until they've really finished talking
                if turn.cancelled.is_set() or self.ending:
                    return
            results = [{"role": "tool", "tool_call_id": c["id"], "content": self._use_tool(c, turn.cancelled.is_set, repeat)} for c in calls]
            with self.lock:
                turn.messages += [{"role": "assistant", "content": text or None, "tool_calls": calls}, *results]
            if turn.spoken and not turn.spoken.endswith(" "):
                self._send(turn, " ")
        else:
            text = ""
        if turn.cancelled.is_set():
            return
        self._finish(turn, text)

    def _highlighted(self, turn):
        """The text they've highlighted, fetched for the brain when it sounds like that's what they mean. [] if not."""
        if not self.reach or turn.text != turn.words or not (TO_TEXT.match(turn.words) or selection.ABOUT_IT.search(turn.words)):
            return []
        while not turn.committed.wait(0.05):  # only once they've really finished talking
            if turn.cancelled.is_set() or self.ending:
                return []
        try:
            with self.reach.lock:
                found = selection.grab(self.reach)
        except Exception as exc:
            return [f"Highlighted text couldn't be read: {exc}."]
        print(f"  highlighted: {len(found.text) if found else 0} letters")
        if not found:
            return ["Nothing is highlighted right now. If they mean some text, ask them to highlight it first."]
        self.picked = found
        hint = selection.LEAVE if selection.LEAVE_IT.search(turn.words) else selection.CHANGE if TO_TEXT.match(turn.words) else selection.HINT
        return [f"{found.as_notes()}\n{hint}"]

    def _recall(self, turn):
        words = turn.words
        if len(words.split()) < 4:  # "and my brother?" needs what came before it
            words = " ".join([*(t.words for t in list(self.turns)[-2:] if t is not turn), words])
        return memory.store.recall(words)

    def _selection_tool(self, name, arguments, cancelled):
        if name == "replace_selection" and self.current and selection.LEAVE_IT.search(self.current.words):
            return "Nothing was changed, because they asked you not to change it. Tell them your answer instead."
        self.notify("Doing it", "Reading what you highlighted" if name == "read_selection" else "Swapping it in")
        with self.reach.lock:
            try:
                if name == "read_selection":
                    self.picked = selection.grab(self.reach)
                    return self.picked.as_notes() if self.picked else "Nothing is highlighted. If they meant some text, ask them to highlight it first."
                if not self.picked:
                    return "Use read_selection first."
                return selection.replace(self.reach, self.picked, str(arguments.get("text") or ""), cancelled)
            finally:
                self.reach.point(None, False)

    def _memory_tool(self, name, arguments):
        turn = self.current
        if not memory.ON:
            return "Your memory is switched off. They can turn it on in the Memory tab."
        if name == "forget_memory":
            asked, self.to_forget = self.to_forget, None
            before = next((t for t in reversed(self.turns) if t is not turn), None)
            if asked and before is asked[1] and memory.agreed(turn.words):
                memory.store.delete(asked[0]["id"])
                return f"Forgotten for good: {asked[0]['text']!r}. Don't use it again."
            found = memory.store.to_forget(str(arguments.get("about") or ""))
            if not found:
                return "Nothing like that is saved."
            if before and memory.asked_to_forget(before.spoken, found["text"]) and memory.agreed(turn.words):  # it asked by itself, so don't ask twice
                memory.store.delete(found["id"])
                return f"Forgotten for good: {found['text']!r}. Don't use it again."
            self.to_forget = found, turn
            return f"Not deleted yet. Ask them exactly this and stop: You told me, {found['text']}. Shall I forget it?"
        text, quote = str(arguments.get("text") or ""), str(arguments.get("quote") or "")
        said = " | ".join(memory.plain(t.words) for t in [*list(self.turns)[-6:], turn])
        if len(text) > 200 or len(quote.split()) < 2 or memory.plain(quote) not in said:
            return "Not saved. The quote has to be the user's own words from this chat, copied exactly."
        if re.search(r"\b(?:you|your|yours|the user|they|their)\b", text, re.I) and not re.search(r"\b(?:you|your|yours|the user|they|their)\b", quote, re.I):
            return "Not saved yet. Write it the way they'd say it, with I and my, then call this again."
        replaces = str(arguments.get("replaces") or "").strip("[] ").lower()
        old = next((r["text"] for r in memory.store.all() if len(replaces) >= 6 and r["id"].startswith(replaces)), "")
        return {"saved": "Saved.", "changed": f"Saved. This one is gone now: {old!r}. If it held anything else that's still true, save that part again with the same quote as before.", "same": "You already had that one.",
                "secret": "Not saved. Passwords, keys, card and account numbers are never kept. Tell them that."}.get(
                    memory.store.save(text, quote, "asked", replaces), "Not saved.")

    def _use_tool(self, call, stopped=lambda: False, again=lambda name, arguments: False):
        name = call["function"]["name"]
        if self.ending or stopped():
            return "Cancelled, don't do it."
        if again(name, call["function"]["arguments"]):
            return "That was already done for this request, so it wasn't done again."
        self.last_heard = time.time()  # busy counts as talking, so it doesn't hang up on itself
        if name == "end_chat":
            threading.Thread(target=self._hang_up_after_reply, daemon=True).start()
            return "The chat will end after your goodbye."
        if self.reach and name in [t["function"]["name"] for t in hands.TOOLS]:
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                self.reach.drop_draft()
                return "That wasn't readable, try again."
            self.notify("Doing it", {"look_at_app": "Having a look", "type_in_app": "Typing", "change_text": "Changing it", "scroll_app": "Scrolling"}.get(name, "Clicking"))
            t = time.time()
            try:
                result = self.reach.use(name, arguments, lambda: self.ending or stopped())
            except Exception as exc:
                result = f"It failed: {exc}"
            print(f"  hands: {name} {[k for k in arguments]} -> {result.split(chr(10))[0][:60]!r}  {int((time.time() - t) * 1000)}ms")
            self.last_heard = time.time()
            return result
        if self.reach and name in selection.TOOL_NAMES:
            try:
                result = self._selection_tool(name, json.loads(call["function"]["arguments"] or "{}"), lambda: self.ending or stopped())
            except ValueError:
                result = "Nothing was changed: that came through incomplete, so it may be too long. Tell them to try a shorter piece."
            except Exception as exc:
                result = f"Not done: {exc}."
            print(f"  selection: {name} -> {result.split(chr(10))[0][:70]!r}")
            self.last_heard = time.time()
            return result
        if name in memory.TOOL_NAMES:
            try:
                result = self._memory_tool(name, json.loads(call["function"]["arguments"] or "{}"))
            except Exception as exc:
                result = f"It failed: {exc or type(exc).__name__}"
            print(f"  memory: {name} -> {result[:60]!r}")
            return result
        if name != "mac_command":
            return "No such tool."
        try:
            command = json.loads(call["function"]["arguments"] or "{}").get("command", "")
            self.notify("Doing it", command)
            result = self.run_command(command)
        except Exception as exc:
            result = f"It failed: {exc}"
        print(f"  chat command: {result}")
        return result

    def _hang_up_after_reply(self):
        deadline = time.time() + 12
        while self.active and not self.speaking and time.time() < deadline:
            time.sleep(0.05)
        self.hanging_up = True  # the event loop leaves once the goodbye has been spoken

    def _stream(self, messages, turn):
        """Send the reply to Fish as it's written. Returns (text, tool calls)."""
        t, first = time.time(), None
        text, calls = "", {}
        with requests.post(LLM_URL, headers={"Authorization": f"Bearer {self.settings['llm_key']}"}, stream=True, timeout=(5, 30),
                           json={"model": self.settings["llm_model"], "messages": messages, "tools": self.tools, "max_tokens": 4000,
                                 "stream": True}) as r:
            if not r.ok:
                raise RuntimeError(f"OpenRouter said {r.status_code}: {r.text[:200]}")
            for line in r.iter_lines():
                if turn.cancelled.is_set() or self.ending:
                    return text, []
                if not line.startswith(b"data: ") or line == b"data: [DONE]":
                    continue
                data = json.loads(line[6:])
                if data.get("error"):
                    raise RuntimeError(data["error"].get("message", "the LLM stopped"))
                delta = (data.get("choices") or [{}])[0].get("delta") or {}
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(part.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    call["id"] = part.get("id") or call["id"]
                    for key in ("name", "arguments"):
                        call["function"][key] += (part.get("function") or {}).get(key) or ""
                    if part.get("index", 0) == 0:
                        self._draft(turn, call["function"]["name"], call["function"]["arguments"], lambda: False)
                piece = delta.get("content") or ""
                if piece:
                    first = first or time.time()
                    text += piece
                    self._send(turn, piece)
        print(f"  chat llm first word {int(((first or time.time()) - t) * 1000)}ms")
        return text, [calls[i] for i in sorted(calls)]
