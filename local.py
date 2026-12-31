"""The Local setting: TinyASR writes down everything Core hears, on your Mac, using the transcriber that comes with Tiny Talk."""
import functools, json, os, re, subprocess, tempfile
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
WORDS = os.path.join(HERE, "local_words.json")  # what TinyASR writes instead of Core's own phrases
FOLDERS = [f for f in (os.environ.get("TINY_TALK"), *(os.path.join(HERE, "..", n) for n in ("tiny-talk", "tiny-talk-main", "tiny-dictation"))) if f]
on = False  # picked in Settings
MISSING = "Local needs Tiny Talk set up in the folder next to Core's"


def find():
    """(the transcriber, its model folder), or an error saying what's missing."""
    for folder in FOLDERS:
        program, model = os.path.join(folder, "transcribe/target/release/transcribe"), os.path.join(folder, "models/en")
        if os.access(program, os.X_OK) and all(os.path.exists(os.path.join(model, f)) for f in ("en-es-it-pt.tzf", "silero_vad.onnx", "tinypar.tpar")):
            return program, model
    raise RuntimeError(MISSING)


@functools.cache
def load_words():
    """Only read when Local is used, so a typo in the file can't stop the rest of Core."""
    with open(WORDS, encoding="utf-8") as f:
        words = json.load(f)
    swaps = [(alt, right) for right, alts in words.items() for alt in alts]
    swaps.sort(key=lambda s: -len(s[0]))  # longest first, so "hey core chunch" beats "hey core"
    return list(words), [(re.compile(r"\b" + r"\W+".join(map(re.escape, alt.split())) + r"\b", re.I), right) for alt, right in swaps]


def problem():
    """What's stopping Local from working, or None."""
    try:
        find()
        load_words()
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        return f"local_words.json has a mistake in it: {exc}"
    except RuntimeError as exc:
        return str(exc)


def fix_phrases(text):
    """Puts Core's own phrases right. Only for spotting commands, never for the text of a dictation."""
    for rx, right in load_words()[1]:
        text = rx.sub(right, text)
    return text


def write_down(audio, rate, words=()):
    """The words in this audio. The recording only exists as a temporary file while it's being read."""
    program, model = find()
    hints = ",".join(dict.fromkeys(w.replace(",", "") for w in (*load_words()[0], *words)))
    with tempfile.TemporaryDirectory() as folder:
        clip = os.path.join(folder, "clip.wav")
        sf.write(clip, audio, rate)
        done = subprocess.run([program, model, "--hints", hints, clip], capture_output=True, encoding="utf-8", errors="replace", timeout=60)  # the app's own default is ascii, which chokes on curly quotes
    if done.returncode:
        raise RuntimeError(f"TinyASR stopped: {done.stderr.strip()[-200:]}")
    return json.loads(done.stdout)["text"].strip()
