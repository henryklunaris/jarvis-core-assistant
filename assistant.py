"""Runs Core: the microphone, "Hey Core", and taking each request from what was heard to the spoken reply."""
import argparse
import collections
import os
import queue
import re
import subprocess
import sys
import threading
import time

import numpy as np
import requests
import sounddevice as sd
import soundfile as sf
from pynput import keyboard

import keys
import memory
import linked
import personality
import selection
import voice
from brains import LLM_MODEL, quick_llm
from conversation import START as CHAT_START, VOICES as CHAT_VOICES, Conversation
from decisions import GATE, about_highlighted, ask, decide, needs_hands, song_wanted, split_actions
from dictation import PASTE_AGAIN, PASTE_WORDS, SCRIBE, START as DICTATE_START, STT_MODELS, WHISPERS, Dictation, key_terms, last_dictation, paste
from errand import STOP, Errand
from hands import Hands
import local
from mac import ACTIONS, fix_names, run_browser, spotify_find
from paths import CLIPS_DIR
from timers import run_timer, start_timer_loop, timer_done_line
from voice import say_line, speak, warm_cache

PTT_KEY = keyboard.Key.alt_r
SAMPLE_RATE = 16000
COMMAND_PROMPT = "Open Spotify. Set a timer for five minutes. Play. Pause. Next track. Turn Spotify down. Turn the Mac volume down. Mute. Dark mode on. Lock the screen."
# No prompt in wake mode: on noise Whisper echoes the prompt back, which looked like a real wake phrase
WAKE_PROMPT = None
NO_SPEECH_MAX = 0.6  # Whisper's own "this probably isn't speech" score, above this the segment is dropped
WAKE_CHIME = "/System/Library/Sounds/Tink.aiff"
SAVE_CLIPS = CLIPS_DIR  # set to None to stop saving ignored phrases
# What Whisper writes for "Core", measured with lots of voices and accents
NAMES = "core|cores|cor|corr|corps|cora|corah|coro|kor|kore|cord|chord|kaur|gore"
# It also writes these real words, so they only count at the very start and with a command straight after ("Hey Paul, open Spotify")
SOUNDALIKES = "gord|gaw|paul|poor|pour|thor|tour|cool|cooler|call|cole|coal|co|go|four|for|per|car|quarter|corner"
JOINED = r"(?:hey|hay|hei|pay|high|hi|a|k)(?:core|cor|kor|kore|corps)|h[ae]i?[ck]or[ea]?|heiko|hiko"  # run together into one word
COMMAND = (r"(?:(?:can|could|would) you|please|start|stop|open|close|quit|launch|hide|show|switch|go to|play|pause|resume|skip|next|previous|"
           r"mute|unmute|turn|set|cancel|lower|raise|louder|quieter|maximi[sz]e|minimi[sz]e|lock|sleep|dark|light|remind|let'?s (?:talk|chat)|"
           r"make|create|write|add|find|search|click|type|send|scroll|press|put on|"
           r"tran\w*|trench\w*|dictate|record)\b")
WAKE = re.compile(rf"(?:\b(?:hey|hi|hay|okay|ok)\W+(?:{NAMES})\b|^\W*(?:{JOINED})\b|^\W*(?:core|cor|cora)\s*,"
                  rf"|^\W*(?:(?:hey|hi|hay|high|pay)\W+(?:{NAMES}|{SOUNDALIKES})|a\W+core)\W+(?={COMMAND}|{PASTE_WORDS}))\W*", re.I)
# Dictation can start with the whole phrase being just the command ("start recording", "transcribe"), bare "record" is too common
HEYISH = rf"(?:(?:hey|hi|hay|high|pay|a|at|so|okay|ok|take|hate)\W+)?(?:{NAMES}|{SOUNDALIKES}|all|or)|{JOINED}"
DICTATE_CALL = re.compile(
    rf"^\W*(?:(?:{HEYISH})\W+(?:(?:can you|could you|please)\s+)?(?:start\s+)?{SCRIBE}"  # misheard "Hey Core, record"
    rf"|(?:please\s+)?(?:start|begin)\s+{SCRIBE}|(?!rec){SCRIBE}|take notes)\W*$", re.I)  # no name at all
WAKE_WINDOW = 15.0
# "Hey Core" and nothing else, so what it was misheard as can be looser
JUST_NAME = re.compile(rf"^\W*(?:(?:hey|hi|hay)\W+(?:{NAMES}|cool|cole|call|coal|gord|gaw)\W*)+$", re.I)
DICTATE_CHIME = "/System/Library/Sounds/Pop.aiff"
MIC_LEVELS = collections.deque(maxlen=40)  # mic loudness while dictating, the bubble draws it
SPEAK_FIRST = {"volume_mute", "system_lock", "system_sleep"}


# --------------------------------------------------------------------------- What came before
recent = collections.deque(maxlen=5)  # (when, what they asked, what he said back)
RECENT_SECS = 600


def earlier():
    """The last few commands, for working out what "it" or "that" means."""
    got = [(asked, said) for when, asked, said in recent if time.time() - when < RECENT_SECS]
    return "\n".join(f"They said: {asked}\nCore replied: {re.sub(r'\[.*?\]\s*', '', said)}" for asked, said in got)


def remember(asked, said):
    recent.append((time.time(), asked, said or "(stopped)"))


DANGLING = re.compile(r"\b(?:it|that|this|them|those|these|there|another|again|same|one)\b", re.I)


def needs_earlier(text, ans, kind, payload):
    """True when it can't be done without knowing what came before, like "close it"."""
    if kind == "clarify":
        return True
    if kind != "actions" or not DANGLING.search(text) or payload[0][1] == "timer_add":  # "another 5 minutes" is clear enough
        return False
    return payload[0][1].startswith(("timer_", "app_", "system_")) and ans["app"][0] == "none"


def last_place():
    """Where they were last playing or watching things, if they said."""
    for when, asked, _ in reversed(recent):
        m = re.search(r"\b(spotify|youtube|netflix)\b", asked, re.I)
        if m and time.time() - when < RECENT_SECS:
            return m[1].lower()
    return None


def spell_out(text):
    """'close it' -> 'close Slack', using the last few commands. None if they don't help."""
    before = earlier()
    if not before or not keys.OPENROUTER:
        return None
    full, _, _ = quick_llm("Someone is giving a computer spoken commands. If their new words only make sense because of an earlier "
                           "command, reply with the new command written out in full, short and plain, like 'close Slack'. Only fill in what words like it, that, "
                           "there, again or another stand for, never add anything else. If it already makes sense by itself, is garbled, or has nothing to do "
                           "with the earlier ones, reply NONE.", f"Earlier:\n{before}\n\nNew words: {text}", 60, wait=8)
    full = full.strip("'\"")
    return None if re.match(r"none\b", full, re.I) or len(full) > 200 or full.lower().strip(".") == text.lower().strip(".") else full


def ask_llm(text):
    before, notes = earlier(), memory.as_notes(memory.store.recall(text))
    asked = f"(Their last few commands, in case this follows on from them:\n{before})\n\n{text}" if before else text
    return quick_llm("\n\n".join(filter(None, [personality.prompt(personality.ANSWER_RULES), notes])), asked, 80)


# --------------------------------------------------------------------------- One turn
SAID_WORDS = re.compile(r"^\W*(?:(?:please|can|could|would|you)\W+)*translate\s+.+\s(?:in)?to\s+\w+\W*$", re.I)  # "translate good morning to Polish"
misses = 0
memory_asked = {"kind": None, "id": None, "at": 0.0}  # "What should I remember?" or "Shall I forget it?", waiting for an answer


def memory_waiting():
    return memory_asked["kind"] and time.time() - memory_asked["at"] < 30


def memory_turn(text, notify, follow_up=False):
    """"Remember that..." and "forget that...", without an LLM. Returns None if it isn't about memory, else whether he asked something back."""
    kind = memory_asked["kind"] if memory_waiting() else None
    id_, memory_asked["kind"] = memory_asked["id"], None
    fact, gone = memory.fact_in(text), memory.forget_in(text)
    if kind == "forget" and memory.agreed(text):
        memory.store.delete(id_)
        key, fmt = "mem_forgotten", {}
    elif kind and STOP.match(text):
        key, fmt = "mem_kept" if kind == "forget" else "mem_never", {}
    elif kind == "forget" and re.match(r"\W*(?:no|nope|don'?t|keep)\b", text, re.I):
        key, fmt = "mem_kept", {}
    elif kind == "what" and follow_up and fact is None and gone is None:
        fact = text
    elif fact is None and gone is None:
        return None
    if fact or fact == "" or gone is not None:
        fmt = {}
        if not memory.ON:
            key = "mem_off"
        elif gone is not None:
            found = memory.store.to_forget(gone) if gone != "everything" else None
            key, fmt = ("mem_ask", {"text": found["text"]}) if found else ("mem_all" if gone == "everything" else "mem_none", {})
            memory_asked.update(kind="forget" if found else None, id=found and found["id"])
        elif fact:
            key = "mem_" + memory.store.save(fact, text)
        else:
            key = "mem_what"
            memory_asked.update(kind="what", id=None)
    line = say_line(key, **fmt)
    say(line, notify)
    memory_asked["at"] = time.time()  # the clock starts once he's finished asking
    emit(notify, "Ready", line)
    return key in ("mem_ask", "mem_what")


def only_mentioned(text, wake):
    """"Never say hey Core, paste that again" isn't asking for it, and pasting can't be taken back."""
    return bool(text[:wake.start()].strip(" .,!?") and PASTE_AGAIN.match(text[wake.end():]))


def paste_again(notify):
    """Pastes the last dictation at the cursor, without pressing Enter."""
    text = last_dictation()
    words = len(text.replace("[missing part]", "").split()) if text else 0
    if words:
        paste(text)
        emit(notify, "Ready", f"Pasted {words} words again" + (", but part of it is missing" if "[missing part]" in text else ""))
    else:
        line = say_line("paste_failed" if text else "paste_none")
        say(line, notify)
        emit(notify, "Ready", line)


def emit(notify, state, detail=""):
    if notify:
        notify(state, detail)


TIMER_TROUBLE = ("timer_none", "timer_unclear")


def perform(payload, text):
    """Run the chosen actions. Returns (how many worked, a timer or browser reply or None)."""
    done, reply, trouble = 0, None, None
    for _, action, arg, _, _ in payload:
        try:
            if action.startswith("timer_"):
                reply = run_timer(action, text)
                trouble = reply if reply[0] in TIMER_TROUBLE else trouble
            elif action.startswith("browser_"):
                reply = run_browser(action, arg, text)
            elif action == "media_named":
                track, artist = spotify_find(arg)
                reply = "media_named", {"track": track, "artist": artist}
            else:
                ACTIONS[action](arg)
            print(f"  action: {action} {arg or ''}")
            done += 1
        except Exception as e:
            print(f"  action failed: {action} {e}")
    return done, trouble or reply


def run_command(text):
    """One command from the live chat. Returns what happened in words, for the LLM to read."""
    text = fix_names(text)
    if DICTATE_START.match(text.strip()):
        return "Dictation can't run during a chat. They need to end the chat first, then ask for it."
    ans = ask(text)
    song = song_wanted(text, ans)
    if not song and needs_hands(ans):
        return ("Nothing happened: that takes steps inside an app. Open or switch to the app with mac_command first if it isn't in front, "
                "then use look_at_app and the other app tools for the rest.")
    kind, payload = ("actions", [(1, "media_named", song, "media_named", {})]) if song else decide(ans)
    if kind == "split":
        payload = split_actions(text, ans)
        kind = "actions" if payload else "clarify"
    if kind != "actions":
        return "Nothing happened: that isn't one of the things you can do yet."
    done, reply = perform(payload, text)
    names = ", ".join(a[1] + (f" {a[2]}" if a[2] else "") for a in payload)
    if not done:
        return f"It failed: {names}"
    said = re.sub(r"\[.*?\]\s*", "", say_line(reply[0], **reply[1])) if reply else ""
    return f"{done} of {len(payload)} done: {names}. {said} {reply[1].get('url', '') if reply else ''}".strip()


def handle(text, stt_ms=None, notify=None, quiet=False, errand=None, spelled=False):
    """errand(text) does the ones that need clicking inside an app. Returns True if he asked them to say it again."""
    global misses
    print(f"\n> heard: {text!r}" + (f"  (stt {stt_ms}ms)" if stt_ms is not None else ""))
    fixed = fix_names(text)
    if fixed != text:
        print(f"  fixed: {fixed!r}")
        text = fixed
    if not text.strip():
        emit(notify, "Ready", "Didn't catch anything")
        return
    emit(notify, "Thinking", text)
    ans = ask(text)
    for k, (v, c) in ans.items():
        flag = "" if c >= GATE else "  <- below gate"
        print(f"  {k:15} {str(v):22} {c:.2f}{flag}")
    if errand and about_highlighted(text, ans):
        try:
            picked = selection.grab(Hands())
        except selection.Problem as exc:
            picked, line = None, f"Sorry, {exc}."
        else:
            line = say_line("highlight_first")
        if picked:
            print(f"  highlighted: {len(picked.text)} letters in {picked.app.localizedName()}, {'can' if picked.editable else 'can not'} be edited")
            misses = 0
            errand(text, picked)
            return
        if not needs_hands(ans):
            remember(text, line)
            say(line, notify)
            emit(notify, "Ready", line)
            return
    song = song_wanted(text, ans)
    elsewhere = song and "spotify" not in text.lower() and last_place() in ("youtube", "netflix")  # "open YouTube", then "play me X"
    if elsewhere:
        text = f"{text} on {'YouTube' if last_place() == 'youtube' else 'Netflix'}"
    if errand and (elsewhere or not song and needs_hands(ans)):
        misses = 0
        errand(text)
        return
    kind, payload = ("actions", [(1, "media_named", song, "media_named", {})]) if song else decide(ans)
    if memory.ABOUT_ME.search(text) or not song and SAID_WORDS.match(text):
        kind = "llm"
    if kind == "split":
        payload = split_actions(text, ans)
        kind = "actions" if payload else "clarify"
    if not spelled and needs_earlier(text, ans, kind, payload) and (not quiet or len(text.split()) <= 7):
        try:
            full = spell_out(text)
        except (requests.RequestException, KeyError, ValueError) as exc:
            print(f"  couldn't look back: {exc}")
            full = None
        if full:
            print(f"  looking back: {full!r}")
            return handle(full, None, notify, quiet, errand, spelled=True)
    if kind == "actions" and payload[0][1] == "timer_cancel" and not re.search(r"\b(?:timers?|alarms?|reminders?|countdown|minutes?|hours?)\b", text, re.I):
        kind = "clarify"  # "close it" can sound like cancelling a timer
    if kind == "clarify" and quiet:
        print("  (unclear follow up, staying quiet)")
        emit(notify, "Ready", "Didn't catch that")
        return
    if kind == "clarify":
        misses += 1
        line = say_line("give_up") if misses >= 2 else say_line("clarify")
        if misses >= 2:
            misses = 0
    else:
        misses = 0
        if kind == "reply":
            line = say_line(payload)
        elif kind == "llm":
            line, llm_ms, llm_cost = ask_llm(text)
            print(f"  llm {LLM_MODEL} {llm_ms}ms  ${llm_cost}")
        else:
            default_line = lambda: say_line(payload[0][3], **payload[0][4]) if len(payload) == 1 else say_line("compound_done")
            # anything that kills the sound or the screen gets the reply first, or she'd mute herself
            speak_first = any(a[1] in SPEAK_FIRST or (a[1].endswith("volume_set") and a[2] == "silent") for a in payload)
            if speak_first:
                line = default_line()
                say(line, notify)
            emit(notify, "Doing it", text)
            done, timer_reply = perform(payload, text)
            trouble = timer_reply and timer_reply[0] in TIMER_TROUBLE
            if speak_first:
                line = say_line(timer_reply[0]) if trouble else line  # shown, the sound may be off by now
                remember(text, line)
                emit(notify, "Ready", line)
                return
            if not done:
                line = say_line("media_lost" if song else "unsupported")
            elif timer_reply and (trouble or len(payload) == 1):
                line = say_line(timer_reply[0], **timer_reply[1])
            else:
                line = default_line()
    if kind != "clarify":
        remember(text, line)
    say(line, notify)
    emit(notify, "Ready", line)
    return kind == "clarify"


def say(line, notify):
    print(f"  say: {line}")
    emit(notify, "Speaking", re.sub(r"\[.*?\]\s*", "", line))  # the [cheerful] tags are only for the voice
    tts_ms = speak(line)
    print(f"  fish {'cached' if tts_ms == 0 else str(tts_ms) + 'ms'}")


# --------------------------------------------------------------------------- Microphone and hearing
class Recorder:
    BLOCK = 1600  # 100ms at 16kHz

    def __init__(self, mic=""):
        self.frames, self.on = [], False
        self.wake, self.paused, self.dictating = False, False, False
        self.flush = False  # hand over what's been said so far without waiting for a pause
        self.segments = queue.Queue()
        self.noise = 0.005
        self._reset_segment()
        self.stream = self._open(mic)
        self.mic_lock = threading.Lock()

    def _open(self, mic):
        if mic:
            try:
                return sd.InputStream(device=mic, samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                      blocksize=self.BLOCK, callback=self._cb)
            except Exception as exc:
                print(f"\n[mic {mic!r} not available, using the default: {exc}]")
        return sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                              blocksize=self.BLOCK, callback=self._cb)

    def set_device(self, mic):
        """Swap to another microphone, carrying on listening if it was."""
        with self.mic_lock:
            was_active = self.stream.active
            self.stream.close()
            self.stream = self._open(mic)
            if was_active:
                self._reset_segment()
                self.stream.start()
        print(f"\n[mic: {mic or 'system default'}]")

    def sync_mic(self):
        """Mic only runs when something needs it, so Hold Option mode doesn't keep the orange dot on."""
        with self.mic_lock:
            needed = self.wake or self.dictating or self.on
            if needed and not self.stream.active:
                self._reset_segment()
                self.stream.start()
            elif not needed and self.stream.active:
                self.stream.stop()

    def _reset_segment(self):
        self.speech, self.silent = [], 0
        self.preroll = collections.deque(maxlen=3)

    def _cb(self, indata, *_):
        if self.on:
            self.frames.append(indata.copy())
        if not (self.wake or self.dictating) or self.paused:
            if self.speech:
                self._reset_segment()
            return
        block = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(block ** 2)))
        if self.dictating:
            MIC_LEVELS.append(rms)
            if self.flush:
                self.flush = False
                if self.speech:
                    self.segments.put((np.concatenate(self.speech + [block]), time.time()))
                    self._reset_segment()
                return
        loud = rms > max(self.noise * 3, 0.01)
        if not self.speech:
            if loud:
                self.speech, self.silent = list(self.preroll) + [block], 0
            else:
                self.noise = 0.95 * self.noise + 0.05 * rms  # track the room's background level
                self.preroll.append(block)
            return
        self.speech.append(block)
        self.silent = 0 if loud else self.silent + 1
        if self.silent >= 8 or len(self.speech) >= (300 if self.dictating else 150):  # 0.8s pause ends a phrase, 15s max (30s dictating)
            if len(self.speech) - self.silent >= 4:
                self.segments.put((np.concatenate(self.speech), time.time()))
            self._reset_segment()

    def start(self):
        self.frames, self.on = [], True
        self.sync_mic()

    def stop(self):
        self.on = False
        audio = np.concatenate(self.frames)[:, 0] if self.frames else np.zeros(0, dtype="float32")
        self.sync_mic()
        return audio


def load_whisper(name):
    """On the graphics chip if it can, which is several times quicker, otherwise on the processor."""
    from faster_whisper import WhisperModel, download_model
    try:
        path = download_model(name, local_files_only=True)
    except Exception:
        print(f"downloading whisper {name}...")
        path = download_model(name)
    try:
        model = WhisperModel(path, device="mps", compute_type="float16")
        list(model.transcribe(np.zeros(SAMPLE_RATE, dtype="float32"), language="en", beam_size=1)[0])  # the first go is slow, so get it over with
        where = "graphics chip"
    except Exception as exc:
        print(f"  whisper can't use the graphics chip: {exc}")
        model, where = WhisperModel(path, device="cpu", compute_type="int8"), "processor"
    print(f"whisper {name} on the {where}")
    return model


def load_ears(name):
    """Whisper, or "tiny" for the Local setting, which needs no loading."""
    if name == "tiny":
        print(f"local: {local.problem() or 'TinyASR hears everything, no whisper'}")
        return name
    return load_whisper(name)


def ready_text(wake):
    if local.on and (wrong := local.problem()):
        return wrong
    return "Say \u201cHey Core\u201d and your command" if wake else "Ready when you are"


# --------------------------------------------------------------------------- Everything running together
def run_voice_assistant(notify=None, controls=None, mode="ptt", mic="", auto_enter=False, chat_voice=CHAT_VOICES[0][1], tts_model=voice.TTS_MODEL,
                        brain="openrouter", stt_model=STT_MODELS[0][1], point=None, whisper=WHISPERS[0][1]):
    voice.TTS_MODEL = tts_model
    local.on = stt_model == "tiny"
    hears = "tiny" if local.on else whisper
    print("loading what hears you...")
    emit(notify, "Starting", "Getting ready\u2026" if hears == "tiny" else "Loading Whisper\u2026")
    try:
        ears = [load_ears(hears)]
    except Exception as exc:  # most likely offline before the big one was ever downloaded
        print(f"  {hears} won't load: {exc}")
        hears = WHISPERS[1][1]
        ears = [load_whisper(hears)]
    whisper_pick, wanted_ears, hearing, swapping = [whisper], [hears], threading.Lock(), threading.Lock()
    rec = Recorder(mic)
    busy = threading.Lock()
    armed_until = [0.0]
    enter_after = [auto_enter]
    dictation = Dictation(NAMES, lambda: (keys.FISH, keys.OPENAI, keys.OPENROUTER), SAMPLE_RATE, stt_model)
    chat_options = {"mic": mic, "voice": chat_voice, "brain": brain}
    resume_chat, stop_asked, talk_again = [False], [False], [False]

    def chat_settings():
        return {"fish_key": keys.FISH, "llm_key": keys.OPENROUTER, "llm_model": LLM_MODEL, **chat_options}

    def wants_dictation(text):
        return bool(DICTATE_START.match(text.strip()) or DICTATE_CALL.match(text.strip()))

    def chat_command(text):
        if wants_dictation(text):
            chat.pause()
            return "Switching to transcribing now."
        return run_command(text)

    def dictate_now():
        with busy:
            start_dictation()

    def chat_ended(problem):
        rec.paused = False
        if chat.paused and not problem:  # the chat stepped aside for a dictation
            resume_chat[0] = True
            dictate_now()
            resume_chat[0] = rec.dictating
            return
        if talk_again[0] and not problem:  # clicked back on while it was still hanging up
            talk_again[0] = False
            start_chat()
            return
        talk_again[0] = False
        if problem:
            emit(notify, "Something went wrong", problem)
            time.sleep(4)
        if not chat.active and not rec.dictating and not busy.locked():
            emit(notify, "Ready", ready_text(rec.wake))

    chat = Conversation(lambda state, detail="": emit(notify, state, detail), chat_settings, chat_command, chat_ended, wants_dictation, Hands(point))

    errand = Errand(lambda state, detail="": emit(notify, state, detail), chat_settings, run_command, Hands(point))

    def run_errand(text, picked=None):
        """Works inside an app for them. The mic stays open meanwhile, only to hear "stop"."""
        answering = errand.waiting()
        errand.begin(text, "" if answering else earlier(), picked)
        if not answering:
            say(say_line("on_it"), notify)
        emit(notify, "Doing it", text)
        rec.paused = False
        try:
            line = errand.wait()
        finally:
            rec.paused = True
        remember(text, line)
        if not line:
            print("  errand stopped")
            emit(notify, "Ready", "Stopped")
            return
        say(line, notify)
        if errand.asked:
            errand.finished = time.time()  # the clock starts once he's finished asking
            armed_until[0] = time.time() + WAKE_WINDOW if rec.wake else 0
            emit(notify, "Listening" if rec.wake else "Ready", line)
        else:
            emit(notify, "Ready", line)

    def can_reach():
        return keys.OPENROUTER or chat_options["brain"] != "openrouter"

    def start_chat(resume=False):
        if chat.active or rec.dictating or rec.on:
            return
        if not keys.FISH or not keys.OPENROUTER and chat_options["brain"] == "openrouter":
            emit(notify, "Something went wrong", "Talking needs a Fish Audio key, and an OpenRouter key or a plan in Brain")
            return
        armed_until[0] = 0
        rec.paused = True  # the chat has its own ears
        chat.start(resume=resume)

    late_timers = []  # timers that went off mid-dictation, announced once it stops
    late_lines = []  # the same for news from the linked Claude chat
    going_to = [None]  # the linked chat this dictation is for, as (socket, project name)

    def transcribe(audio, prompt, drop_noise=False):
        t = time.time()
        with hearing:  # one at a time on the graphics chip
            if ears[0] == "tiny":
                return local.fix_phrases(local.write_down(audio, SAMPLE_RATE, key_terms())), int((time.time() - t) * 1000)
            segs, _ = ears[0].transcribe(audio, language="en", beam_size=1, vad_filter=True, initial_prompt=prompt)
            segs = [s for s in segs if not drop_noise or s.no_speech_prob <= NO_SPEECH_MAX]
        return " ".join(s.text.strip() for s in segs).strip(), int((time.time() - t) * 1000)

    def pick_ears():
        """Local hears everything with TinyASR, anything else uses the Whisper they picked."""
        local.on = dictation.model == "tiny"
        name = "tiny" if local.on else whisper_pick[0]
        if name != wanted_ears[0]:
            wanted_ears[0] = name
            threading.Thread(target=swap_ears, args=(name,), daemon=True).start()

    def swap_ears(name):
        """Loads the other one while the current one keeps listening."""
        with swapping:
            if name != wanted_ears[0]:
                return  # they've already picked again
            try:
                new = load_ears(name)
            except Exception as exc:
                print(f"  {name} won't load: {exc}")
                if name != wanted_ears[0]:
                    return  # they've picked something else meanwhile
                wanted_ears[0] = None  # so picking it again tries again
                if not busy.locked() and not chat.active and not rec.dictating:
                    emit(notify, "Something went wrong", "Couldn't get that Whisper, so I'm keeping the one I had")
                    time.sleep(4)
                    emit(notify, "Ready", ready_text(rec.wake))
                return
            if name != wanted_ears[0]:
                return
            with hearing:
                ears[0] = new
            if not busy.locked() and not chat.active and not rec.dictating:
                emit(notify, "Ready", ready_text(rec.wake))  # says so if Local isn't set up

    def save_clip(audio):
        if not SAVE_CLIPS:
            return
        os.makedirs(SAVE_CLIPS, exist_ok=True)
        path = os.path.join(SAVE_CLIPS, time.strftime("%H-%M-%S") + ".wav")
        sf.write(path, audio, SAMPLE_RATE)
        print(f"  clip: {path}")

    def run_turn(text, stt_ms, quiet=False):
        with busy:
            rec.paused = True  # don't hear her own reply
            try:
                if DICTATE_START.match(text.strip()):
                    start_dictation()
                elif CHAT_START.match(text.strip()):
                    start_chat()
                elif PASTE_AGAIN.match(text.strip()):
                    print(f"\n> pasting again: {text!r}")
                    paste_again(notify)
                elif errand.waiting() and text.strip():
                    print(f"\n> answered: {text!r}")
                    run_errand(text)
                else:
                    again = memory_turn(fix_names(text), notify, quiet or not rec.wake)
                    if again is None:
                        again = handle(text, stt_ms, notify, quiet, run_errand if can_reach() else None)
                    if again and rec.wake:  # he asked them to repeat it, so they don't need his name again
                        armed_until[0] = time.time() + WAKE_WINDOW
                        emit(notify, "Listening", "Go ahead\u2026")
            except Exception as exc:
                print(f"\n  turn failed: {exc}")
                emit(notify, "Something went wrong", str(exc))
                time.sleep(2)
                emit(notify, "Ready", ready_text(rec.wake))
            finally:
                time.sleep(0.3)
                rec.paused = chat.active

    def dictating_hint():
        return (f"To Claude in {going_to[0][1]}. " if going_to[0] else "") + "Say \u201cstop transcribing\u201d when you\u2019re done"

    def tell(line):
        """Says something about the linked Claude chat, once nothing else is going on."""
        if rec.dictating:
            late_lines.append(line)
            return
        if chat.active:
            chat.announce(line, "news from their linked Claude Code chat")
            return
        with busy:
            rec.paused = True
            try:
                say(line, notify)
            except Exception as exc:
                print(f"  couldn't say it: {exc}")
            finally:
                time.sleep(0.3)
                rec.paused = chat.active
        if not rec.dictating and not chat.active:
            emit(notify, "Ready", ready_text(rec.wake))

    def tell_soon(line):
        threading.Thread(target=tell, args=(line,), daemon=True).start()

    def send_linked(text):
        socket, name = going_to[0]
        try:
            linked.send(socket, text)
        except Exception as exc:
            print(f"  not sent to {name}: {exc}")
            subprocess.run(["pbcopy"], input=text.encode(), check=True)
            line = str(exc) if isinstance(exc, linked.NotSent) else "Something went wrong, so that didn't reach Claude."
            emit(notify, "Something went wrong", f"{line} It's on your clipboard")
            tell_soon(f"{line} It's on your clipboard.")
            return
        print(f"  sent to {name}")
        emit(notify, "Ready", f"Sent {len(text.split())} words to Claude in {name}")
        linked.hear_back(socket, tell)

    def start_dictation():
        print(f"\n> dictation started")
        if not (local.on or keys.FISH or keys.OPENAI or keys.OPENROUTER):
            emit(notify, "Something went wrong", "Dictation needs a Fish Audio, OpenRouter or OpenAI key")
            return
        try:
            going_to[0] = linked.current()
        except Exception as exc:  # it closed, so stop here and never type into whatever is in front instead
            print(f"  linked chat: {exc}")
            linked.forget()
            line = "Your linked Claude chat has closed. Link another one, or ask again to transcribe like normal."
            emit(notify, "Something went wrong", line)
            tell_soon(line)
            return
        MIC_LEVELS.clear()
        emit(notify, "Dictating", dictating_hint())  # shows with the pop
        subprocess.run(["afplay", DICTATE_CHIME])
        dictation.start()
        stop_asked[0], rec.flush = False, False
        rec.dictating = True
        rec.sync_mic()

    def dictate_turn(audio, ended):
        try:
            heard, _ = transcribe(audio, None, drop_noise=True)  # only to catch the stop phrase
        except Exception as exc:
            print(f"  couldn't listen for the stop phrase: {exc}")
            heard = None  # still keep what they said
        print(f"  (dictating: {heard!r})")
        if dictation.add(audio, heard, ended):
            finish_dictation()

    def finish_dictation():
        rec.dictating = False
        rec.sync_mic()
        emit(notify, "Finishing", "Writing it up\u2026")
        subprocess.run(["afplay", DICTATE_CHIME])
        try:
            text, failed, total = dictation.finish()
            print(f"  dictation: {text!r}")
            if failed:  # never paste a dictation with holes in it as if it worked
                if text.replace("[missing part]", "").strip():
                    subprocess.run(["pbcopy"], input=text.encode(), check=True)
                emit(notify, "Something went wrong", f"{failed} of {total} parts failed, not pasted. What worked is on your "
                     "clipboard, and the missing audio is in Application Support/Core/failed dictations")
                if going_to[0]:
                    tell_soon("Part of that didn't get written down, so I haven't sent it to Claude.")
            elif text and going_to[0]:
                send_linked(text)
            elif text:
                paste(text, enter=enter_after[0])
                emit(notify, "Ready", f"Pasted {len(text.split())} words" + (" and pressed Enter" if enter_after[0] else ""))
            else:
                emit(notify, "Ready", "Didn't catch anything to paste")
        except Exception as exc:
            print(f"  dictation failed: {exc}")
            emit(notify, "Something went wrong", str(exc))
        if late_timers:
            time.sleep(2)  # let the dictation result show before she talks over it
        while late_timers:
            timer_done(late_timers.pop(0))
        while late_lines:
            tell_soon(late_lines.pop(0))
        if resume_chat[0]:
            resume_chat[0] = False
            start_chat(resume=True)

    def ptt_turn(audio):
        emit(notify, "Transcribing", "Working out what you said\u2026")
        try:
            text, ms = transcribe(audio, COMMAND_PROMPT)
        except Exception as exc:
            emit(notify, "Something went wrong", str(exc))
            return
        run_turn(text, ms)

    def wake_loop():
        while True:
            try:
                audio, ended = rec.segments.get(timeout=1)
            except queue.Empty:
                if dictation.timed_out() or stop_asked[0] and rec.dictating:
                    stop_asked[0] = False
                    finish_dictation()
                if armed_until[0] and time.time() > armed_until[0] and not rec.speech:  # never while they're mid sentence
                    armed_until[0] = 0
                    emit(notify, "Ready", ready_text(rec.wake))
                continue
            try:  # one bad phrase must never kill the wake thread
                if rec.dictating:
                    dictate_turn(audio, ended)
                elif errand.active:
                    text, _ = transcribe(audio, WAKE_PROMPT, drop_noise=True)
                    if STOP.match(text):
                        print(f"\n  (stop: {text!r})")
                        errand.stop()
                elif rec.wake and not busy.locked() and not chat.active:
                    wake_turn(audio, ended)
            except Exception as exc:
                print(f"\n  wake turn failed: {exc}")

    def in_background(text, ms, quiet):
        threading.Thread(target=run_turn, args=(text, ms, quiet), daemon=True).start()  # so this thread can still hear "stop"

    def wake_turn(audio, ended):
        text, ms = transcribe(audio, WAKE_PROMPT, drop_noise=True)
        began = ended - len(audio) / SAMPLE_RATE  # they only have to start in time, not finish
        if DICTATE_CALL.match(text):
            print(f"\n  (dictate: {text!r})")
            armed_until[0] = 0
            run_turn("start transcribing", ms)
            return
        m = WAKE.search(text) or JUST_NAME.match(text)
        if m and only_mentioned(text, m):
            print(f"\n  (only mentioned: {text!r})")
        elif m:
            print(f"\n  (wake: {text!r})")
            rest = text[m.end():].strip(" .,!?")
            rest = "" if JUST_NAME.match(rest) or JUST_NAME.match(text) else rest
            if rest:
                armed_until[0] = 0
                in_background(rest, ms, bool(text[:m.start()].strip(" .,!?")))  # mid-sentence "hey Jeff" might just be chat
            else:
                with busy:
                    rec.paused = True
                    try:
                        subprocess.run(["afplay", WAKE_CHIME])
                        time.sleep(0.2)
                    finally:
                        rec.paused = False
                armed_until[0] = time.time() + WAKE_WINDOW
                emit(notify, "Listening", "Go ahead\u2026")
        elif armed_until[0] and began < armed_until[0]:
            if not text:
                return  # just a noise, so keep waiting for the words
            armed_until[0] = 0
            in_background(text, ms, True)
        elif text:
            print(f"\n  (not for me: {text!r})")
            save_clip(audio)

    def set_mode(new):
        rec.wake = new == "wake"
        rec.sync_mic()
        armed_until[0] = 0
        print(f"\n[mode: {'always listening' if rec.wake else 'hold right Option'}]")
        if rec.dictating:  # dictation carries on in either mode, so keep showing it until it's stopped
            emit(notify, "Dictating", dictating_hint())
        elif not busy.locked() and not chat.active:
            emit(notify, "Ready", ready_text(rec.wake))

    def start_recording():
        if errand.active and not rec.wake:  # there's no listening for "stop" in this mode
            errand.stop()
            return
        if not rec.wake and not rec.on and not rec.dictating and not chat.active and not busy.locked():
            rec.start()
            print("\n[listening]", end="", flush=True)
            emit(notify, "Listening", "Release right Option when you\u2019re done")

    def stop_recording():
        if rec.on:
            audio = rec.stop()
            if len(audio) > SAMPLE_RATE * 0.3:
                threading.Thread(target=ptt_turn, args=(audio,), daemon=True).start()

    def timer_done(t):
        if rec.dictating:  # don't pause the mic or talk over a dictation, just chime and tell her afterwards
            late_timers.append(t)
            emit(notify, "Dictating", f"\u23f0 {t['label'] or 'Timer finished'}, I'll tell you when you stop")
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"])
            return
        if chat.active:
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"])
            chat.announce(timer_done_line(t))
            return
        if errand.active:  # chime now, and say it once he's done
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"])
        with busy:
            rec.paused = True
            try:
                emit(notify, "Time's up", t["label"] or "Timer finished")
                subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"])
                say(timer_done_line(t), notify)
            finally:
                time.sleep(0.3)
                rec.paused = False
        if rec.dictating:
            emit(notify, "Dictating", dictating_hint())
        else:
            emit(notify, "Ready", ready_text(rec.wake))

    start_timer_loop(timer_done)
    threading.Thread(target=warm_cache, daemon=True).start()
    threading.Thread(target=memory.store.warm, daemon=True).start()
    threading.Thread(target=wake_loop, daemon=True).start()
    set_mode(mode)
    try:
        linked.current()
    except Exception:  # left over from last time
        linked.forget()
    print("ready. ctrl+c to quit.")
    if controls is not None:
        while True:
            command = controls.get()
            if isinstance(command, tuple) and command[0] == "mode":
                set_mode(command[1])
            elif isinstance(command, tuple) and command[0] == "mic":
                rec.set_device(command[1])
                chat_options["mic"] = command[1]
            elif isinstance(command, tuple) and command[0] == "chat_voice":
                chat_options["voice"] = command[1]
            elif isinstance(command, tuple) and command[0] == "tts_model":
                voice.TTS_MODEL = command[1]
            elif isinstance(command, tuple) and command[0] == "brain":
                chat_options["brain"] = command[1]
            elif isinstance(command, tuple) and command[0] == "whisper":
                whisper_pick[0] = command[1]
                pick_ears()
            elif isinstance(command, tuple) and command[0] == "stt_model":
                dictation.model = command[1]
                pick_ears()
            elif command == "dictate":  # from the character's menu
                if rec.dictating:
                    rec.flush = stop_asked[0] = True
                elif chat.active:
                    chat.pause()
                elif not busy.locked() and not rec.on:
                    threading.Thread(target=dictate_now, daemon=True).start()
            elif command == "talk":
                if errand.active:
                    errand.stop()
                elif chat.active and chat.ending:
                    talk_again[0] = not talk_again[0]
                elif chat.active:
                    chat.stop()
                else:
                    start_chat()
            elif isinstance(command, tuple) and command[0] == "auto_enter":
                enter_after[0] = command[1]
            elif command == "press":
                start_recording()
            elif command == "release":
                stop_recording()

    if rec.wake:
        threading.Event().wait()

    def on_press(key):
        if key == PTT_KEY:
            start_recording()

    def on_release(key):
        if key == PTT_KEY:
            stop_recording()

    with keyboard.Listener(on_press=on_press, on_release=on_release) as l:
        l.join()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", help="skip the mic, run one turn on this transcript")
    ap.add_argument("--ui", action="store_true", help="show the native floating status window")
    ap.add_argument("--wake", action="store_true", help="always listening, say \"Hey Core\" instead of holding Option")
    args = ap.parse_args()
    if args.ui:
        from assistant_ui import run_app
        run_app()
        return
    if not keys.TYPESAFE or not keys.FISH:
        sys.exit("need TYPESAFE_API_KEY and FISH_AUDIO_API_KEY in Keychain or .env")
    if args.text:
        handle(args.text)
        return
    run_voice_assistant(mode="wake" if args.wake else "ptt")
