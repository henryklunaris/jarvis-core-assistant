"""What Core can do on the Mac: apps, browser tabs and websites, volume, dark mode, and Spotify."""
import json
import os
import re
import subprocess
import time

import requests

import keys
from brains import LLM_MODEL

# Add an app with a line in apps.json: "name": "App Name", or {"app", "say", "heard_as"} for extras
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps.json")) as f:
    _apps = json.load(f)
APPS = {k: v if isinstance(v, str) else v["app"] for k, v in _apps.items()}
APP_SAY = {k: v if isinstance(v, str) else v.get("say", v["app"]) for k, v in _apps.items()}
# "heard_as" in apps.json: things Whisper writes instead of the app name, swapped back before anything else reads it
HEARD_AS = [(re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(v["heard_as"], key=len, reverse=True))) + r")\b", re.I), APP_SAY[k])
            for k, v in _apps.items() if isinstance(v, dict) and v.get("heard_as")]
BROWSERS = ("chrome", "brave", "safari")
DEFAULT_BROWSER = "chrome"  # used for "new tab" when no browser is named or in front


def fix_names(text):
    for rx, name in HEARD_AS:
        text = rx.sub(name, text)
    return text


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
    r = requests.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {keys.OPENROUTER}"},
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
