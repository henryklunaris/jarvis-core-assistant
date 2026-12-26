"""Mac voice assistant: hold right Option or say "Hey Core", then speak. Jev decides, Fish speaks."""
import os, re, sys, json, time, queue, random, argparse, subprocess, tempfile, threading, hashlib, collections
import numpy as np, requests, sounddevice as sd, soundfile as sf
from dotenv import load_dotenv
from pynput import keyboard
from paths import CLIPS_DIR
from secrets_store import get_secret
import memory
import personality
from errand import STOP, Errand
from hands import Hands
from dictation import Dictation, START as DICTATE_START, SCRIBE, STT_MODELS, WHISPERS, paste
from conversation import LEVELS as VOICE_LEVELS, Conversation, START as CHAT_START, VOICES as CHAT_VOICES

load_dotenv()
TS_KEY = get_secret("TYPESAFE_API_KEY")
FISH_KEY = get_secret("FISH_AUDIO_API_KEY")
OR_KEY = get_secret("OPENROUTER_API_KEY")
OA_KEY = get_secret("OPENAI_API_KEY")
VOICE_ID = "05b36da8574341d0803391491850db20"  # Jarvis
PTT_KEY = keyboard.Key.alt_r
SAMPLE_RATE = 16000
TTS_MODEL = "s3-pro-free"  # the voice for quick command replies, Settings can change it
GATE = 0.65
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
                  rf"|^\W*(?:(?:hey|hi|hay|high|pay)\W+(?:{NAMES}|{SOUNDALIKES})|a\W+core)\W+(?={COMMAND}))\W*", re.I)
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

# Add an app with a line in apps.json: "name": "App Name", or {"app", "say", "heard_as"} for extras
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps.json")) as f:
    _apps = json.load(f)
APPS = {k: v if isinstance(v, str) else v["app"] for k, v in _apps.items()}
APP_SAY = {k: v if isinstance(v, str) else v.get("say", v["app"]) for k, v in _apps.items()}
# "heard_as" in apps.json: things Whisper writes instead of the app name, swapped back before Jev sees the text
HEARD_AS = [(re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(v["heard_as"], key=len, reverse=True))) + r")\b", re.I), APP_SAY[k])
            for k, v in _apps.items() if isinstance(v, dict) and v.get("heard_as")]
BROWSERS = ("chrome", "brave", "safari")
DEFAULT_BROWSER = "chrome"  # used for "new tab" when no browser is named or in front


def reload_keys():
    global TS_KEY, FISH_KEY, OR_KEY, OA_KEY
    TS_KEY = get_secret("TYPESAFE_API_KEY")
    FISH_KEY = get_secret("FISH_AUDIO_API_KEY")
    OR_KEY = get_secret("OPENROUTER_API_KEY")
    OA_KEY = get_secret("OPENAI_API_KEY")

# --------------------------------------------------------------------------- Jev
QUESTIONS = {
    "category": {"type": "choice", "instructions": "What kind of request is this?",
                 "criteria": {"mac_command": "asks the computer to do something",
                              "information_request": "asks a general knowledge or factual question",
                              "chit_chat": "just talking, greeting, or thanking",
                              "unclear": "garbled, empty, or makes no sense"}},
    "compound": {"type": "noul", "instructions": "Does the request contain more than one distinct action?"},
    "target": {"type": "choice", "instructions": "What is the primary thing being controlled?",
               "criteria": {"app": "an application", "volume": "sound level", "display": "screen appearance or dark mode",
                            "media": "music playback", "system": "locking or sleeping the computer",
                            "timer": "setting, checking, or cancelling a timer or reminder",
                            "browser": "opening a website or a new browser tab"}},
    "app": {"type": "choice", "instructions": "Which app, if any, is named?",
            "criteria": {**{k: None for k in APPS}, "none": None}},
    "app_action": {"type": "choice", "instructions": "What should happen to the app? Every name in the app list is an application, so open or close with one of those names is about the app itself.",
                   "criteria": {"open": "open, launch, or start the app itself", "quit": "quit, close, or kill the app",
                                "hide": "hide the app", "minimise": "minimise the app's windows",
                                "focus": "switch to, show, or bring the app to the front",
                                "none": "the request is about playback, volume, a website, a tab, or something inside the app"}},
    "browser_action": {"type": "choice", "instructions": "What should happen in the web browser, if anything?",
                       "criteria": {"new_tab": "open a new empty tab", "open_site": "go to or open a specific website",
                                    "none": None}},
    "volume_action": {"type": "choice", "instructions": "What should happen to the volume, if anything?",
                      "criteria": {"up": None, "down": None, "mute": None, "unmute": None,
                                   "set": "set to a specific level", "none": None}},
    "volume_scope": {"type": "choice", "instructions": "Which volume should change?",
                     "criteria": {"spotify": "Spotify's own in-app volume when Spotify is explicitly named",
                                  "system": "the Mac's overall output volume, including unqualified volume requests"}},
    "volume_level": {"type": "score", "instructions": "If a volume level is asked for, how loud?",
                     "criteria": ["silent", "quiet", "medium", "loud", "max"]},
    "display_action": {"type": "choice", "instructions": "What should happen to dark mode?",
                       "criteria": {"dark_on": None, "dark_off": None, "toggle": None, "none": None}},
    "media_action": {"type": "choice", "instructions": "What should happen to music playback?",
                     "criteria": {"play": None, "pause": None, "next": None, "previous": None, "none": None}},
    "timer_action": {"type": "choice", "instructions": "What should happen with a timer or reminder?",
                     "criteria": {"set": "start a timer or set a reminder", "check": "ask how much time is left",
                                  "cancel": "stop or cancel a timer", "none": None}},
    "system_action": {"type": "choice", "instructions": "What should happen to the computer?",
                      "criteria": {"lock": None, "sleep": None, "none": None}},
    "reach": {"type": "choice", "instructions": "Which kind of control covers everything the request asks for?",
              "criteria": {"simple": "only basic controls: open, quit, hide, minimise or switch to an app, open a website or a new tab, play, pause, resume, skip or "
                                     "go back in music without naming what to play, volume, dark mode, timers, reminders, lock, sleep",
                           "inside": "needs steps inside an app, a page or a folder: play a named song, artist, playlist or kind of music, search or find something, "
                                     "write a note, type or send a message, open a certain folder, file or chat, click, scroll, press a key, close a tab"}},
}


def split_questions():
    """The same branch questions twice, one set scoped to the first action asked for, one to the second."""
    out = {}
    for slot, word in (("first", "FIRST"), ("second", "SECOND")):
        for k, q in QUESTIONS.items():
            if k in ("category", "compound", "reach"):
                continue
            out[f"{slot}_{k}"] = {**q, "instructions": f"Considering ONLY the {word} action the user asks for: {q['instructions']}"}
    return out


SPLIT_QUESTIONS = split_questions()


def jev(text, questions=None):
    t = time.time()
    r = requests.post("https://api.typesafe.ai/v1/systemone", json={"model": "jev-latest", "state": text, "questions": questions or QUESTIONS},
                      headers={"Authorization": f"Bearer {TS_KEY}"}, timeout=30)
    r.raise_for_status()
    j = r.json()
    ans = {}
    for k, a in j["answers"].items():
        if a["type"] == "noul":  # probability, confidence is distance from 0.5
            ans[k] = (a["noul"] >= 0.5, max(a["noul"], 1 - a["noul"]))
        elif a["type"] == "score":  # index into the rubric, legend maps it back to the label
            ans[k] = (a["legend"][str(int(round(a["score"])))], a.get("confidence", 0))
        else:
            ans[k] = (a["choice"], a.get("confidence", 0))
    cost = j.get("usage", {}).get("input_tokens", 0) * 0.042 / 1e6 
    return ans, int((time.time() - t) * 1000), cost


# --------------------------------------------------------------------------- Mac actions
LEVELS = {"silent": 0, "quiet": 25, "medium": 50, "loud": 75, "max": 100}


def osa(script):
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "AppleScript failed")
    return result.stdout.strip()


def sh(*cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"command failed: {' '.join(cmd)}")


def volume():
    return int(osa("output volume of (get volume settings)"))


def spotify_volume():
    return int(osa('tell application "Spotify" to get sound volume'))


def open_app(name, wait=5.0):
    """Launch and wait until the app reports running, so a follow up action doesn't land too early."""
    sh("open", "-a", name)
    t = time.time()
    while time.time() - t < wait and osa(f'application "{name}" is running') != "true":
        time.sleep(0.2)


def spotify_play(tries=12):
    """Spotify ignores play while it's still loading, so keep asking until it says it's playing."""
    for _ in range(tries):
        osa('tell application "Spotify" to play')
        time.sleep(0.5)
        if osa('tell application "Spotify" to player state') == "playing":
            return
    raise RuntimeError("Spotify never started playing")


def spotify_now():
    """(track id, name, artist, seconds in, playing)"""
    got = osa('tell application "Spotify" to return (id of current track) & linefeed & (name of current track) & linefeed & (artist of current track) '
              '& linefeed & (player position as string) & linefeed & (player state as string)').split("\n")
    return got[0], got[1], got[2], float(got[3].replace(",", ".")), got[4] == "playing"


def spotify_find(wanted):
    """Plays the top result with Spotify's own quick search. Its window can't be read, so what's playing afterwards is the proof."""
    import Quartz
    from AppKit import NSWorkspace

    def running():
        return next((a for a in NSWorkspace.sharedWorkspace().runningApplications() if a.bundleIdentifier() == "com.spotify.client"), None)

    def key(code, flags=0, text=""):
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
            Quartz.CGEventSetFlags(event, flags)
            if text:
                Quartz.CGEventKeyboardSetUnicodeString(event, len(text.encode("utf-16-le")) // 2, text)
            Quartz.CGEventPostToPid(app.processIdentifier(), event)  # only ever goes to Spotify, whatever is in front
            time.sleep(0.02)

    app = running()
    if not app:
        sh("open", "-g", "-a", "Spotify")
        deadline = time.time() + 10
        while not app and time.time() < deadline:
            time.sleep(0.3)
            app = running()
        if not app:
            raise RuntimeError("Spotify didn't open")
        time.sleep(4)  # it takes a moment before it listens to the keyboard
    for attempt in range(3):
        try:
            before = spotify_now()
        except (RuntimeError, IndexError, ValueError, subprocess.CalledProcessError):
            before = ("", "", "", 0, False)  # nothing loaded yet
        if attempt == 2:  # a hidden or closed window doesn't hear the keys, so bring it up
            open_app("Spotify")
            time.sleep(1)
        key(53)
        time.sleep(0.2)
        key(40, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.7)
        for letter in wanted[:100]:
            key(0, text=letter)
        time.sleep(2)  # results come from the internet
        if attempt:
            key(125)  # the first result can be a suggestion that doesn't play
            time.sleep(0.12)
        key(36, Quartz.kCGEventFlagMaskShift)
        deadline = time.time() + 4
        while time.time() < deadline:
            time.sleep(0.3)
            try:
                now = spotify_now()
            except (RuntimeError, IndexError, ValueError, subprocess.CalledProcessError):
                continue
            if now[4] and (now[0] != before[0] or now[3] < min(before[3], 6)):
                return re.sub(r"\s+(?:-|\().*", "", now[1]) or now[1], now[2]
        key(53)
    raise RuntimeError(f"Spotify didn't start playing {wanted}")


def song_wanted(text, ans):
    """'can you play something by Queen on Spotify' -> 'Queen'. None if it isn't one clear thing to play on Spotify."""
    if ans["reach"][0] != "inside" or ans["media_action"][0] != "play" or min(ans["reach"][1], ans["media_action"][1]) < GATE or ans["compound"][0]:
        return None
    polite = r"(?:(?:hey|ok|okay|so|uh|um|well|yeah|and|then|now|please|can|could|would|will|you|just|i|i'd|want|like|to|go|ahead|let's|we)\W+)*"
    m = re.match(rf"\W*{polite}(?:play|put on|stick on|listen to)\s+(?:me\s+)?(.+)$", text.strip(" .,!?"), re.I)
    if not m or re.search(r"\b(?:youtube|video|film|movie|netflix|brave|chrome|safari|browser)\b", m[1], re.I):
        return None
    wanted, last = m[1], None
    while wanted != last:
        last = wanted
        wanted = re.sub(r"\W+(?:(?:on|in|from|using|with|through)\s+(?:my\s+)?spotify|please|for me|right now|now)$", "", wanted, flags=re.I)
        wanted = re.sub(r"^(?:(?:something|anything|some|a|any)\s+(?:(?:songs?|music|tracks?)\s+)?(?:by|from)|(?:songs?|music) by|the (?:song|artist|band|album|playlist)|"
                        r"some|something|my)\s+", "", wanted, flags=re.I)
    wanted = wanted.strip(" .,!?")
    if re.match(r"(?:the\s+)?(?:it|them|this|that|these|first|second|next|last)(?:\s+(?:one|song|track|playlist|album|result|again))?$", wanted, re.I):
        return None  # that's something on screen, not a name
    return wanted or None


def app_process(key):
    """System Events handle for a running app, found by bundle id since process names differ (VS Code runs as "Code")."""
    bid = osa(f'id of application "{APPS[key]}"')
    return f'(first application process whose bundle identifier is "{bid}")'


def front_browser():
    front = osa('tell application "System Events" to get name of first application process whose frontmost is true')
    return next((k for k in BROWSERS if APPS[k] == front), None)


def find_url(text):
    """'open youtube dot com' -> https://youtube.com. Falls back to the LLM for things like 'open the BBC'."""
    t = re.sub(r"\s+dot\s+", ".", text, flags=re.I)
    m = re.search(r"\b((?:[\w-]+\.)+(?:com|co\.uk|org|net|io|ai|dev|tv|app|me|uk|gov|edu)(?:/\S*)?)", t, re.I)
    if m:
        return "https://" + m[1].lower().rstrip(".,!?")
    r = requests.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {OR_KEY}"},
                      json={"model": LLM_MODEL, "max_tokens": 40,
                            "messages": [{"role": "system", "content": "Reply with only the full https URL the user wants to open, or NONE. If they want to search or find something, give that site's search results URL, or Google's if no site is named."},
                                         {"role": "user", "content": text}]}, timeout=15)
    r.raise_for_status()
    url = r.json()["choices"][0]["message"]["content"].strip()
    return url if url.startswith("http") else None


def run_browser(action, key, text):
    """New tab or open a site in the named browser, else the one in front. Returns (reply_key, fmt)."""
    if action == "browser_new_tab":
        name = APPS[key or front_browser() or DEFAULT_BROWSER]
        open_app(name)
        osa(f'tell application "{name}" to activate')
        time.sleep(0.3)
        osa('tell application "System Events" to keystroke "t" using command down')
        return "browser_new_tab", {}
    url = find_url(text)
    if not url:
        return "browser_no_site", {}
    sh("open", "-a", APPS[key], url) if key else sh("open", url)
    return "browser_open_site", {"site": re.sub(r"^https?://(www\.)?", "", url).split("/")[0], "url": url}


ACTIONS = {
    "app_open": lambda a: open_app(APPS[a]),
    "app_quit": lambda a: osa(f'tell application "{APPS[a]}" to quit'),
    "app_hide": lambda a: osa(f'tell application "System Events" to set visible of {app_process(a)} to false'),
    "app_minimise": lambda a: osa(f'tell application "System Events" to set value of attribute "AXMinimized" of every window of {app_process(a)} to true'),
    "app_focus": lambda a: osa(f'tell application "{APPS[a]}" to activate'),
    "volume_up": lambda _: osa(f"set volume output volume {min(100, volume() + 20)}"),
    "volume_down": lambda _: osa(f"set volume output volume {max(0, volume() - 20)}"),
    "volume_mute": lambda _: osa("set volume output muted true"),
    "volume_unmute": lambda _: osa("set volume output muted false"),
    "volume_set": lambda lvl: osa(f"set volume output volume {LEVELS.get(lvl, 50)}"),
    "spotify_volume_up": lambda _: osa(f'tell application "Spotify" to set sound volume to {min(100, spotify_volume() + 20)}'),
    "spotify_volume_down": lambda _: osa(f'tell application "Spotify" to set sound volume to {max(0, spotify_volume() - 20)}'),
    "spotify_volume_mute": lambda _: osa('tell application "Spotify" to set sound volume to 0'),
    "spotify_volume_unmute": lambda _: osa('tell application "Spotify" to set sound volume to 50'),
    "spotify_volume_set": lambda lvl: osa(f'tell application "Spotify" to set sound volume to {LEVELS.get(lvl, 50)}'),
    "display_dark_on": lambda _: osa('tell application "System Events" to tell appearance preferences to set dark mode to true'),
    "display_dark_off": lambda _: osa('tell application "System Events" to tell appearance preferences to set dark mode to false'),
    "display_toggle": lambda _: osa('tell application "System Events" to tell appearance preferences to set dark mode to not dark mode'),
    "media_play": lambda _: spotify_play(),
    "media_pause": lambda _: osa('tell application "Spotify" to pause'),
    "media_next": lambda _: osa('tell application "Spotify" to next track'),
    # mid-song, one "previous" only restarts it, so press twice unless we're in the first 3 seconds
    "media_previous": lambda _: osa('tell application "Spotify"\nif player position > 3 then\nprevious track\ndelay 0.3\nend if\nprevious track\nend tell'),
    "system_lock": lambda _: osa('tell application "System Events" to keystroke "q" using {control down, command down}'),
    "system_sleep": lambda _: sh("pmset", "sleepnow"),
}

# --------------------------------------------------------------------------- Scripted replies with Fish tags
REPLIES = {
    "app_open": ["[chuckling] There you go.", "Opening it up.", "[cheerful] Here you go."],
    "app_quit": ["{app}'s gone.", "[sighing] Closing {app}. Good riddance.", "Done, {app} is closed."],
    "app_hide": ["{app}'s hidden.", "[chuckling] Out of sight, {app}."],
    "app_minimise": ["Minimised {app}.", "{app}'s tucked away."],
    "app_focus": ["Here's {app}.", "[cheerful] Switching to {app}."],
    "browser_new_tab": ["New tab's open.", "[cheerful] Fresh tab for you."],
    "browser_open_site": ["Opening {site}.", "[cheerful] Here's {site}."],
    "browser_no_site": ["[clear throat] Which website?"],
    "volume_up": ["Louder it is.", "[cheerful] Turning it up.", "Up we go."],
    "volume_down": ["Bringing it down.", "[sighing] A little quieter.", "Turning it down."],
    "volume_mute": ["[sighing] Muting. Finally some quiet.", "Muted.", "Shh. Muted."],
    "volume_unmute": ["Sound's back.", "[cheerful] Unmuted.", "And we're back."],
    "volume_set": ["Set to {level}.", "Volume's {level} now."],
    "spotify_volume_up": ["Turning Spotify up.", "[cheerful] Spotify's louder."],
    "spotify_volume_down": ["Turning Spotify down.", "Spotify's a little quieter."],
    "spotify_volume_mute": ["Spotify's muted.", "[sighing] Muting Spotify."],
    "spotify_volume_unmute": ["Spotify's sound is back.", "[cheerful] Spotify's unmuted."],
    "spotify_volume_set": ["Spotify's set to {level}.", "Set Spotify to {level}."],
    "display_dark_on": ["[chuckling] Lights off.", "Dark mode on.", "Going dark."],
    "display_dark_off": ["[cheerful] Let there be light.", "Dark mode off.", "Back to light."],
    "display_toggle": ["Flipped it.", "There, switched."],
    "media_play": ["[cheerful] Playing.", "Putting the music on.", "Here we go."],
    "media_pause": ["Paused.", "[sighing] Pausing. Take your time.", "Holding it there."],
    "media_next": ["Skipping.", "[chuckling] Not a fan? Next one.", "Next track."],
    "media_previous": ["Going back one.", "Previous track.", "[chuckling] Again? Sure."],
    "system_lock": ["Locking up. See you soon.", "Locked.", "Screen's locked."],
    "system_sleep": ["Good night.", "Sleeping now.", "[sighing] Finally, a nap."],
    "info": ["[chuckling] That's a question, not a command. I'll get a brain for that soon.",
             "[sighing] I can't answer that one yet."],
    "chit_chat": ["[chuckling] Hi. Give me something to do.", "[cheerful] Hey. I'm listening."],
    "compound_done": ["[chuckling] Done, both of them.", "[cheerful] All done.", "Both sorted."],
    "media_named": ["Here's {track}, by {artist}.", "{track}, by {artist}. Enjoy."],
    "media_lost": ["Sorry, Spotify wouldn't play that for me."],
    "on_it": ["On it.", "Right away.", "Of course."],
    "wake": ["Yes?", "[cheerful] Mm-hm?", "I'm listening."],
    "clarify": ["[clear throat] Sorry, say that again?", "Hm, one more time?"],
    "give_up": ["[sighing] I'm not sure what you mean. Try saying it differently?"],
    "timer_set": ["[cheerful] Timer's set.", "On it. I'll let you know.", "Done, counting down."],
    "reminder_set": ["Got it, I'll remind you.", "[cheerful] Sure, I'll give you a shout."],
    "timer_check": ["{left} left.", "You've got {left} to go."],
    "timer_cancel": ["Timer cancelled.", "[sighing] Fine, no timer then."],
    "timers_cancel": ["All timers cancelled.", "Cleared them all."],
    "timer_none": ["[chuckling] There's no timer running."],
    "timer_unclear": ["[clear throat] How long for?"],
    "timer_done": ["[cheerful] Time's up!", "[chuckling] Ding ding, time's up."],
    "reminder_done": ["[cheerful] Hey, just a reminder: {label}.", "Reminder: {label}."],
    "mem_saved": ["I'll remember that.", "[cheerful] Got it, I'll remember.", "Noted, I won't forget."],
    "mem_same": ["I've already got that one."],
    "mem_off": ["My memory's switched off. You can turn it on in the Memory tab."],
    "mem_secret": ["I don't keep passwords, keys or card numbers, sorry."],
    "mem_long": ["That's a bit long for me. Can you give me the short version?"],
    "mem_what": ["What should I remember?"],
    "mem_none": ["I don't have anything like that saved."],
    "mem_ask": ["You told me: {text}. Shall I forget it?"],
    "mem_forgotten": ["Done, it's forgotten."],
    "mem_kept": ["Alright, I'll keep it."],
    "mem_never": ["No problem."],
    "mem_all": ["You can clear all of it in the Memory tab. I won't do that by voice."],
    "unsupported": ["[chuckling] I know what you want, I just can't do that one yet."],
}


TARGETS = ("app", "volume", "display", "media", "system", "timer", "browser")
SPEAK_FIRST = {"volume_mute", "system_lock", "system_sleep"}


def say_line(key, **fmt):
    return random.choice(REPLIES[key]).format(**fmt)


# --------------------------------------------------------------------------- Timers and reminders
NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
                "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
                "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90, "couple": 2, "few": 3}
UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60,
         "minute": 60, "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}
DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b(\s+and\s+a\s+half)?")


def _digits(text):
    """'twenty five minutes' -> '25 minutes', 'half an hour' -> '30 minutes'."""
    t = re.sub(r"\bhalf an? hour\b", "30 minutes", text.lower())
    t = re.sub(r"\ba couple of\b", "couple", t)
    t = re.sub(r"\b(an?|few|couple)\s+(hours?|minutes?|seconds?)\b", lambda m: f"{NUMBER_WORDS[m[1]]} {m[2]}", t)
    words = t.replace("-", " ").split()
    out, i = [], 0
    while i < len(words):
        w = words[i].strip(",.!?")
        if w in NUMBER_WORDS and w not in ("a", "an", "few", "couple"):
            n = NUMBER_WORDS[w]
            nxt = words[i + 1].strip(",.!?") if i + 1 < len(words) else ""
            if n >= 20 and nxt in NUMBER_WORDS and NUMBER_WORDS[nxt] < 10 and nxt not in ("a", "an"):
                n, i = n + NUMBER_WORDS[nxt], i + 1
            out.append(str(n))
        else:
            out.append(words[i])
        i += 1
    return " ".join(out)


def parse_duration(text):
    """Total seconds mentioned in the sentence, or None."""
    total = 0
    for num, unit, half in DURATION.findall(_digits(text)):
        secs = UNITS[unit]
        total += float(num) * secs + (secs / 2 if half else 0)
    return int(total) or None


def parse_reminder(text):
    """What to remind about: the part after 'to', minus any duration. 'remind me in 5 min to call mum' -> 'call mum'."""
    m = re.search(r"\bto\s+(.+)$", _digits(text))
    if not m:
        return None
    what = DURATION.sub("", m[1])
    what = re.sub(r"\bplease\b", "", what).strip(" .,!?")
    what = re.sub(r"\s*\b(in|for|after)$", "", what).strip(" .,!?")
    return what or None


def say_duration(secs):
    secs = max(0, int(round(secs)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    parts = [f"{n} {u}{'' if n == 1 else 's'}" for n, u in ((h, "hour"), (m, "minute"), (s, "second")) if n]
    if h or m >= 10:  # skip seconds once it's a long wait
        parts = parts[:2] if h else parts[:1]
    return " and ".join(parts) or "no time"


TIMERS, TIMERS_LOCK = [], threading.Lock()


def add_timer(secs, label=None):
    t = {"end": time.time() + secs, "secs": secs, "label": label, "line": None}
    with TIMERS_LOCK:
        TIMERS.append(t)
        TIMERS.sort(key=lambda x: x["end"])
    return t


def prepare_reminder(t, said):
    """While the timer runs, have the LLM write the alert and a short name, and render the audio, so it plays instantly."""
    try:
        r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                          headers={"Authorization": f"Bearer {OR_KEY}"},
                          json={"model": LLM_MODEL, "max_tokens": 120, "response_format": {"type": "json_object"},
                                "messages": [{"role": "system", "content":
                                    "The user set a reminder with a voice assistant. Reply with JSON only: "
                                    '{"label": "2 to 4 word name for the task, e.g. Call Sam", '
                                    '"alert": "one short friendly sentence the assistant says out loud when the time is up, '
                                    'speaking to the user, e.g. Hey, it\'s time to give Sam a call."}. '
                                    "The alert may start with one tag from [cheerful] [chuckling] [sighing], or none. No markdown."},
                                    {"role": "user", "content": said}]}, timeout=30)
        r.raise_for_status()
        raw = r.json()["choices"][0]["message"]["content"]
        data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        t["label"] = data.get("label") or t["label"]
        fetch_tts(data["alert"])  # cache the audio now
        t["line"] = data["alert"]
        print(f"\n  reminder ready: {t['label']!r} -> {t['line']!r}")
    except Exception as e:
        print(f"\n  reminder prep failed, using the plain line: {e}")


def timer_snapshot():
    """(name, seconds left) for each running timer, soonest first."""
    now = time.time()
    with TIMERS_LOCK:
        return [((t["label"] or "").capitalize() or short_duration(t["secs"]) + " timer", max(0, t["end"] - now))
                for t in TIMERS]


def short_duration(secs):
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    return " ".join(f"{n} {u}" for n, u in ((h, "hr"), (m, "min"), (s, "sec")) if n) or "0 sec"


def run_timer(action, text):
    """Returns (reply_key, fmt)."""
    if action == "timer_set":
        secs = parse_duration(text)
        if not secs:
            return ("timer_unclear", {})
        label = parse_reminder(text)
        t = add_timer(secs, label)
        if label and OR_KEY:
            threading.Thread(target=prepare_reminder, args=(t, text), daemon=True).start()
        print(f"  timer: {secs}s" + (f" -> {label!r}" if label else ""))
        return ("reminder_set" if label else "timer_set", {})
    with TIMERS_LOCK:
        if not TIMERS:
            return ("timer_none", {})
        if action == "timer_check":
            return ("timer_check", {"left": say_duration(TIMERS[0]["end"] - time.time())})
        if re.search(r"\ball\b", text.lower()):
            TIMERS.clear()
            return ("timers_cancel", {})
        TIMERS.remove(max(TIMERS, key=lambda t: t["end"] - t["secs"]))  # the one set most recently
        return ("timer_cancel", {})


def start_timer_loop(on_done):
    """Fires on_done(timer) when a timer runs out."""
    def loop():
        while True:
            time.sleep(0.25)
            with TIMERS_LOCK:
                due = [t for t in TIMERS if t["end"] <= time.time()]
                for t in due:
                    TIMERS.remove(t)
            for t in due:
                try:
                    on_done(t)
                except Exception as e:
                    print(f"  timer alert failed: {e}")
    threading.Thread(target=loop, daemon=True).start()


def timer_done_line(t):
    if t["line"]:
        return t["line"]
    return say_line("reminder_done", label=t["label"]) if t["label"] else say_line("timer_done")


# --------------------------------------------------------------------------- LLM fallback (questions only)
LLM_MODEL = "anthropic/claude-haiku-4.5"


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
    if kind != "actions" or not DANGLING.search(text):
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
    if not before or not OR_KEY:
        return None
    r = requests.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {OR_KEY}"}, timeout=8,
                      json={"model": LLM_MODEL, "max_tokens": 60, "messages": [
                          {"role": "system", "content": "Someone is giving a computer spoken commands. If their new words only make sense because of an earlier "
                           "command, reply with the new command written out in full, short and plain, like 'close Slack'. Only fill in what words like it, that, "
                           "there, again or another stand for, never add anything else. If it already makes sense by itself, is garbled, or has nothing to do "
                           "with the earlier ones, reply NONE."},
                          {"role": "user", "content": f"Earlier:\n{before}\n\nNew words: {text}"}]})
    r.raise_for_status()
    full = r.json()["choices"][0]["message"]["content"].strip().strip("'\"")
    return None if re.match(r"none\b", full, re.I) or len(full) > 200 or full.lower().strip(".") == text.lower().strip(".") else full


def ask_llm(text):
    before, notes = earlier(), memory.as_notes(memory.store.recall(text))
    asked = f"(Their last few commands, in case this follows on from them:\n{before})\n\n{text}" if before else text
    t = time.time()
    r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                      headers={"Authorization": f"Bearer {OR_KEY}"},
                      json={"model": LLM_MODEL, "max_tokens": 80, "usage": {"include": True},
                            "messages": [{"role": "system", "content": "\n\n".join(filter(None, [personality.prompt(personality.ANSWER_RULES), notes]))},
                                         {"role": "user", "content": asked}]}, timeout=30)
    r.raise_for_status()
    j = r.json()
    return j["choices"][0]["message"]["content"].strip(), int((time.time() - t) * 1000), j.get("usage", {}).get("cost")


# --------------------------------------------------------------------------- Decision
def sub_action(ans, target):
    """(conf, action_key, arg, reply_key, fmt) for a target, or None if Jev didn't pick anything confident."""
    if target == "app":
        (app, ac), (action, aac) = ans["app"], ans["app_action"]
        if app == "none" or action == "none" or min(ac, aac) < GATE:
            return None
        return (min(ac, aac), f"app_{action}", app, f"app_{action}", {"app": APP_SAY[app]})
    if target == "browser":
        action, conf = ans["browser_action"]
        if action == "none" or conf < GATE:
            return None
        app = ans["app"][0] if ans["app"][0] in BROWSERS and ans["app"][1] >= GATE else None
        return (conf, f"browser_{action}", app, f"browser_{action}", {})
    key = {"volume": "volume_action", "display": "display_action", "media": "media_action",
           "system": "system_action", "timer": "timer_action"}[target]
    action, conf = ans[key]
    if action == "none" or conf < GATE:
        return None
    lvl = ans["volume_level"][0] if target == "volume" else None
    prefix = target
    if target == "volume":
        scope, scope_conf = ans["volume_scope"]
        named_spotify = ans["app"][0] == "spotify"
        if scope == "spotify" and (scope_conf >= 0.5 or named_spotify):
            prefix = "spotify_volume"
    return (conf, f"{prefix}_{action}", lvl, f"{prefix}_{action}", {"level": lvl})


def decide(ans):
    """Read the Jev fan-out. Returns ("actions", [...]), ("reply", key), ("llm", None) or ("clarify", None)."""
    cat, cconf = ans["category"]
    if ans["target"][0] == "timer" and ans["target"][1] >= GATE and not ans["compound"][0]:
        t = sub_action(ans, "timer")  # "how long is left?" reads like a question but it's a timer command
        if t:
            return ("actions", [t])
    if cat == "chit_chat" and cconf >= GATE:
        return ("reply", "chit_chat")
    if cat == "information_request" and cconf >= GATE:
        return ("llm", None)
    if cat == "unclear" and cconf >= GATE:
        return ("clarify", None)
    if ans["compound"][0] and ans["compound"][1] >= GATE:
        return ("split", None)
    a = pick_action(ans)
    if a:
        return ("actions", [a])
    return ("llm", None) if cat == "information_request" else ("clarify", None)


def needs_hands(ans):
    """True when it takes clicking or typing inside an app. A plain web search doesn't, its results page opens directly."""
    if ans["reach"][0] != "inside" or ans["category"][0] != "mac_command" or min(ans["reach"][1], ans["category"][1]) < GATE:
        return False
    a = pick_action(ans)
    return ans["compound"][0] or not a or not a[1].startswith(("browser_", "timer_"))


def pick_action(ans):
    """Trust Jev's target if it's reasonably sure, else take the single most confident action anywhere."""
    target, tconf = ans["target"]
    a = sub_action(ans, target) if tconf >= 0.5 else None
    if a is None:
        cands = [x for x in (sub_action(ans, t) for t in TARGETS) if x]
        a = max(cands, key=lambda x: x[0]) if cands else None
    return a


def split_actions(text, ans):
    """Second Jev call with first/second slots, so two actions in one sentence each get their own answers."""
    sans, ms, cost = jev(text, SPLIT_QUESTIONS)
    print(f"  -- split call: jev {ms}ms  ${cost:.6f}")
    acts = []
    for slot in ("first", "second"):
        half = {k[len(slot) + 1:]: v for k, v in sans.items() if k.startswith(slot + "_")}
        a = pick_action(half)
        print(f"  {slot:15} {a[1] if a else 'nothing confident'}" + (f" {a[2]}" if a and a[2] else ""))
        if a and (a[1], a[2]) not in [(x[1], x[2]) for x in acts]:
            acts.append(a)
    if len(acts) < 2:  # split didn't separate them, fall back to whatever the first fan-out was sure about
        acts = [a for a in (sub_action(ans, t) for t in TARGETS) if a]
    return acts


# --------------------------------------------------------------------------- Fish TTS
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "tts")


TTS_RATE = 44100
fish_line = requests.Session()  # stays connected, so each reply starts a bit sooner


def tts_path(text):
    """Where this line is saved. The free and paid versions are the same voice, so either one's copy will do."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    twin = TTS_MODEL.removesuffix("-free") if TTS_MODEL.endswith("-free") else TTS_MODEL + "-free"
    paths = [os.path.join(CACHE_DIR, hashlib.sha1(f"{m}|{VOICE_ID}|{text}".encode()).hexdigest() + ".wav") for m in (TTS_MODEL, twin)]
    return next((p for p in paths if os.path.exists(p)), paths[0])


def ask_voice(text):
    """The audio as it's being made: 16 bit, one channel."""
    r = fish_line.post("https://api.fish.audio/v1/tts", headers={"Authorization": f"Bearer {FISH_KEY}", "model": TTS_MODEL}, stream=True, timeout=60,
                       json={"text": text, "reference_id": VOICE_ID, "format": "pcm", "sample_rate": TTS_RATE, "latency": "low"})
    r.raise_for_status()
    return r


def save_voice(path, audio):
    part = f"{path}.{threading.get_ident()}.part"
    sf.write(part, np.frombuffer(audio[:len(audio) // 2 * 2], dtype="<i2"), TTS_RATE, format="WAV", subtype="PCM_16")
    os.replace(part, path)  # so a half finished one is never played later


def fetch_tts(text):
    """Return a wav path for this line, generating it once and caching on disk. Returns (path, ms, cached)."""
    path = tts_path(text)
    if os.path.exists(path):
        return path, 0, True
    t = time.time()
    with ask_voice(text) as r:
        save_voice(path, r.content)
    return path, int((time.time() - t) * 1000), False


def speaker_now():
    """The sound output picked on the Mac right now, as a sounddevice number. None if it was plugged in after Core started."""
    import ctypes
    audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    core.CFRelease.argtypes = [ctypes.c_void_p]

    def ask(thing, what, answer):
        where = (ctypes.c_uint32 * 3)(int.from_bytes(what, "big"), int.from_bytes(b"glob", "big"), 0)
        size = ctypes.c_uint32(ctypes.sizeof(answer))
        if audio.AudioObjectGetPropertyData(ctypes.c_uint32(thing), where, 0, None, ctypes.byref(size), ctypes.byref(answer)):
            raise RuntimeError("no sound output")
        return answer
    device = ask(1, b"dOut", ctypes.c_uint32())
    title, name = ask(device.value, b"lnam", ctypes.c_void_p()), ctypes.create_string_buffer(256)
    core.CFStringGetCString(title, name, 256, 0x08000100)
    core.CFRelease(title)
    return next((n for n, d in enumerate(sd.query_devices()) if d["max_output_channels"] and d["name"] == name.value.decode()), None)


def speak(text):
    """Says it. Returns the ms until the first sound, 0 when it was saved from before."""
    path = tts_path(text)
    if not os.path.exists(path):
        try:
            speaker = speaker_now()
        except Exception:
            speaker = None
        if speaker is not None:
            return speak_live(text, path, speaker)
    path, ms, _ = fetch_tts(text)
    subprocess.run(["afplay", path])
    return ms


def speak_live(text, path, speaker):
    """Starts talking as soon as the first bit arrives, and keeps a copy for next time."""
    t, heard, audio, played = time.time(), 0, bytearray(), 0
    head_start = int(TTS_RATE * 0.25) * 2  # a quarter of a second in hand, so a slow moment isn't heard
    try:
        with ask_voice(text) as r, sd.OutputStream(samplerate=TTS_RATE, channels=1, dtype="int16", device=speaker) as out:
            def play():
                nonlocal played
                while len(audio) - played >= 2:
                    chunk = np.frombuffer(bytes(audio[played:played + 4096])[:(len(audio) - played) // 2 * 2], dtype="<i2")
                    VOICE_LEVELS["out"] = min(1.0, (float(np.sqrt(np.mean((chunk / 32768) ** 2))) / 0.12) ** 0.5)
                    out.write(chunk.reshape(-1, 1))
                    played += len(chunk) * 2
            for piece in r.iter_content(4096):
                audio += piece
                if heard or len(audio) >= head_start:
                    heard = heard or int((time.time() - t) * 1000)
                    play()
            play()
            heard = heard or int((time.time() - t) * 1000)
            out.write(np.zeros((int(TTS_RATE * 0.1), 1), dtype="int16"))  # so the last word isn't clipped
    finally:
        VOICE_LEVELS["out"] = 0.0
    if audio:
        save_voice(path, bytes(audio))
    return heard


def all_scripted_lines():
    """Every fixed reply with placeholders expanded, so the whole set can be pre-rendered."""
    for key, lines in REPLIES.items():
        for line in lines:
            if "{app}" in line:
                yield from (line.format(app=a) for a in APP_SAY.values())
            elif "{level}" in line:
                yield from (line.format(level=l) for l in LEVELS)
            elif "{" not in line:  # lines with a live value like {left} are generated when needed
                yield line


def warm_cache():
    """Pre-render all scripted lines in the background so replies play instantly ($0 on the free string)."""
    made = 0
    for line in all_scripted_lines():
        try:
            _, _, cached = fetch_tts(line)
            made += 0 if cached else 1
        except Exception as e:
            print(f"  cache miss for {line!r}: {e}")
    if made:
        print(f"  cached {made} new reply lines")


# --------------------------------------------------------------------------- One turn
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


def emit(notify, state, detail=""):
    if notify:
        notify(state, detail)


def fix_names(text):
    for rx, name in HEARD_AS:
        text = rx.sub(name, text)
    return text


def perform(payload, text):
    """Run the chosen actions. Returns (how many worked, a timer or browser reply or None)."""
    done, reply = 0, None
    for _, action, arg, _, _ in payload:
        try:
            if action.startswith("timer_"):
                reply = run_timer(action, text)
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
    return done, reply


def run_command(text):
    """One command from the live chat. Returns what happened in words, for the LLM to read."""
    text = fix_names(text)
    if DICTATE_START.match(text.strip()):
        return "Dictation can't run during a chat. They need to end the chat first, then ask for it."
    ans, jev_ms, cost = jev(text)
    print(f"  jev {jev_ms}ms  ${cost:.6f}")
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
    ans, jev_ms, cost = jev(text)
    for k, (v, c) in ans.items():
        flag = "" if c >= GATE else "  <- below gate"
        print(f"  {k:15} {str(v):22} {c:.2f}{flag}")
    print(f"  jev {jev_ms}ms  ${cost:.6f}")
    song = song_wanted(text, ans)
    elsewhere = song and "spotify" not in text.lower() and last_place() in ("youtube", "netflix")  # "open YouTube", then "play me X"
    if elsewhere:
        text = f"{text} on {'YouTube' if last_place() == 'youtube' else 'Netflix'}"
    if errand and (elsewhere or not song and needs_hands(ans)):
        misses = 0
        errand(text)
        return
    kind, payload = ("actions", [(1, "media_named", song, "media_named", {})]) if song else decide(ans)
    if memory.ABOUT_ME.search(text):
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
            if speak_first:
                remember(text, line)
                emit(notify, "Ready", line)
                return
            if not done:
                line = say_line("media_lost" if song else "unsupported")
            elif timer_reply and len(payload) == 1:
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


# --------------------------------------------------------------------------- Mic + push to talk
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


def ready_text(wake):
    return "Say \u201cHey Core\u201d and your command" if wake else "Ready when you are"


def run_voice_assistant(notify=None, controls=None, mode="ptt", mic="", auto_enter=False, chat_voice=CHAT_VOICES[0][1], tts_model=TTS_MODEL,
                        brain="openrouter", stt_model=STT_MODELS[0][1], point=None, whisper=WHISPERS[0][1]):
    global TTS_MODEL
    TTS_MODEL = tts_model
    print("loading whisper...")
    emit(notify, "Starting", "Loading Whisper\u2026")
    try:
        ears = [load_whisper(whisper)]
    except Exception as exc:  # most likely offline before the big one was ever downloaded
        print(f"  whisper {whisper} won't load: {exc}")
        whisper = WHISPERS[1][1]
        ears = [load_whisper(whisper)]
    wanted_ears, hearing, swapping = [whisper], threading.Lock(), threading.Lock()
    rec = Recorder(mic)
    busy = threading.Lock()
    armed_until = [0.0]
    enter_after = [auto_enter]
    dictation = Dictation(NAMES, lambda: (FISH_KEY, OA_KEY, OR_KEY), SAMPLE_RATE, stt_model)
    chat_options = {"mic": mic, "voice": chat_voice, "brain": brain}
    resume_chat, stop_asked, talk_again = [False], [False], [False]

    def chat_settings():
        return {"fish_key": FISH_KEY, "llm_key": OR_KEY, "llm_model": LLM_MODEL, **chat_options}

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

    def run_errand(text):
        """Works inside an app for them. The mic stays open meanwhile, only to hear "stop"."""
        answering = errand.waiting()
        errand.begin(text, "" if answering else earlier())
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
        return OR_KEY or chat_options["brain"] != "openrouter"

    def start_chat(resume=False):
        if chat.active or rec.dictating or rec.on:
            return
        if not FISH_KEY or not OR_KEY and chat_options["brain"] == "openrouter":
            emit(notify, "Something went wrong", "Talking needs a Fish Audio key, and an OpenRouter key or a plan in Brain")
            return
        armed_until[0] = 0
        rec.paused = True  # the chat has its own ears
        chat.start(resume=resume)

    late_timers = []  # timers that went off mid-dictation, announced once it stops

    def transcribe(audio, prompt, drop_noise=False):
        t = time.time()
        with hearing:  # one at a time on the graphics chip
            segs, _ = ears[0].transcribe(audio, language="en", beam_size=1, vad_filter=True, initial_prompt=prompt)
            segs = [s for s in segs if not drop_noise or s.no_speech_prob <= NO_SPEECH_MAX]
        return " ".join(s.text.strip() for s in segs).strip(), int((time.time() - t) * 1000)

    def swap_whisper(name):
        """Loads the other one while the current one keeps listening."""
        with swapping:
            if name != wanted_ears[0]:
                return  # they've already picked again
            try:
                new = load_whisper(name)
            except Exception as exc:
                print(f"  whisper {name} won't load: {exc}")
                if not busy.locked() and not chat.active and not rec.dictating:
                    emit(notify, "Something went wrong", "Couldn't get that Whisper, so I'm keeping the one I had")
                    time.sleep(4)
                    emit(notify, "Ready", ready_text(rec.wake))
                return
            with hearing:
                ears[0] = new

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

    def start_dictation():
        print(f"\n> dictation started")
        if not (FISH_KEY or OA_KEY or OR_KEY):
            emit(notify, "Something went wrong", "Dictation needs a Fish Audio, OpenRouter or OpenAI key")
            return
        MIC_LEVELS.clear()
        emit(notify, "Dictating", "Say \u201cstop transcribing\u201d when you\u2019re done")  # bubble shows with the pop
        subprocess.run(["afplay", DICTATE_CHIME])
        dictation.start()
        stop_asked[0], rec.flush = False, False
        rec.dictating = True
        rec.sync_mic()

    def dictate_turn(audio, ended):
        heard, _ = transcribe(audio, None, drop_noise=True)  # local Whisper only listens for the stop phrase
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
        if m:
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
        if rec.dictating:  # dictation carries on in either mode, so keep the bubble up until it's stopped
            emit(notify, "Dictating", "Say \u201cstop transcribing\u201d when you\u2019re done")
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
            emit(notify, "Dictating", "Say \u201cstop transcribing\u201d when you\u2019re done")
        else:
            emit(notify, "Ready", ready_text(rec.wake))

    start_timer_loop(timer_done)
    threading.Thread(target=warm_cache, daemon=True).start()
    threading.Thread(target=memory.store.warm, daemon=True).start()
    threading.Thread(target=wake_loop, daemon=True).start()
    set_mode(mode)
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
                TTS_MODEL = command[1]
            elif isinstance(command, tuple) and command[0] == "brain":
                chat_options["brain"] = command[1]
            elif isinstance(command, tuple) and command[0] == "whisper":
                wanted_ears[0] = command[1]
                threading.Thread(target=swap_whisper, args=(command[1],), daemon=True).start()
            elif isinstance(command, tuple) and command[0] == "stt_model":
                dictation.model = command[1]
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
    if not TS_KEY or not FISH_KEY:
        sys.exit("need TYPESAFE_API_KEY and FISH_AUDIO_API_KEY in Keychain or .env")
    if args.text:
        handle(args.text)
        return
    run_voice_assistant(mode="wake" if args.wake else "ptt")


if __name__ == "__main__":
    main()
