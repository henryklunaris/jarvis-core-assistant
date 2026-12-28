"""Core's quick replies: the lines he picks from, and saying them out loud with Fish Audio."""
import hashlib
import os
import random
import subprocess
import threading
import time

import numpy as np
import requests
import sounddevice as sd
import soundfile as sf

import keys
from conversation import LEVELS as VOICE_LEVELS
from mac import APP_SAY, LEVELS

VOICE_ID = "05b36da8574341d0803391491850db20"  # Jarvis
TTS_MODEL = "s3-pro-free"  # the voice for quick command replies, Settings can change it
TTS_RATE = 44100
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "tts")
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
    "timer_add": ["Added. {left} left now.", "[cheerful] Sure, that's {left} to go."],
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
    "paste_none": ["There's no dictation saved to paste yet."],
    "paste_failed": ["Your last dictation didn't get written down, so there's nothing to paste."],
    "highlight_first": ["Highlight the text first, then ask me again."],
    "unsupported": ["[chuckling] I know what you want, I just can't do that one yet."],
}


def say_line(key, **fmt):
    return random.choice(REPLIES[key]).format(**fmt)


fish_line = requests.Session()  # stays connected, so each reply starts a bit sooner


def tts_path(text):
    """Where this line is saved. The free and paid versions are the same voice, so either one's copy will do."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    twin = TTS_MODEL.removesuffix("-free") if TTS_MODEL.endswith("-free") else TTS_MODEL + "-free"
    paths = [os.path.join(CACHE_DIR, hashlib.sha1(f"{m}|{VOICE_ID}|{text}".encode()).hexdigest() + ".wav") for m in (TTS_MODEL, twin)]
    return next((p for p in paths if os.path.exists(p)), paths[0])


def ask_voice(text):
    """The audio as it's being made: 16 bit, one channel."""
    r = fish_line.post("https://api.fish.audio/v1/tts", headers={"Authorization": f"Bearer {keys.FISH}", "model": TTS_MODEL}, stream=True, timeout=60,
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


HUSH = threading.Event()  # set by a click on Core, cuts off the line being said
talking = [False, 0.0]  # saying something right now, and when the last line ended


def reading():
    return talking[0]


def hush():
    """Cuts off what's being said. True if there was something, or it ended so recently that the click was meant for it."""
    if talking[0]:
        HUSH.set()
        return True
    return time.time() - talking[1] < 0.5


def speak(text):
    """Says it. Returns the ms until the first sound, 0 when it was saved from before."""
    HUSH.clear()
    talking[0] = True
    try:
        return _speak(text)
    finally:
        talking[:] = [False, time.time()]
        if HUSH.is_set():
            print("  cut off by a click")


def _speak(text):
    path = tts_path(text)
    if not os.path.exists(path):
        try:
            speaker = speaker_now()
        except Exception:
            speaker = None
        if speaker is not None:
            return speak_live(text, path, speaker)
    path, ms, _ = fetch_tts(text)
    if HUSH.is_set():
        return ms
    player = subprocess.Popen(["afplay", path])
    while player.poll() is None:
        if HUSH.wait(0.03):
            player.terminate()
            player.wait()
    return ms


def speak_live(text, path, speaker):
    """Starts talking as soon as the first bit arrives, and keeps a copy for next time."""
    t, heard, audio, played = time.time(), 0, bytearray(), 0
    head_start = int(TTS_RATE * 0.25) * 2  # a quarter of a second in hand, so a slow moment isn't heard
    try:
        with ask_voice(text) as r, sd.OutputStream(samplerate=TTS_RATE, channels=1, dtype="int16", device=speaker) as out:
            def play():
                nonlocal played
                while len(audio) - played >= 2 and not HUSH.is_set():
                    chunk = np.frombuffer(bytes(audio[played:played + 4096])[:(len(audio) - played) // 2 * 2], dtype="<i2")
                    VOICE_LEVELS["out"] = min(1.0, (float(np.sqrt(np.mean((chunk / 32768) ** 2))) / 0.12) ** 0.5)
                    out.write(chunk.reshape(-1, 1))
                    played += len(chunk) * 2
            for piece in r.iter_content(4096):
                if HUSH.is_set():
                    break
                audio += piece
                if heard or len(audio) >= head_start:
                    heard = heard or int((time.time() - t) * 1000)
                    play()
            play()
            heard = heard or int((time.time() - t) * 1000)
            if HUSH.is_set():
                out.abort()  # drops what's still waiting to be played
                return heard  # half a line is never saved for next time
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
