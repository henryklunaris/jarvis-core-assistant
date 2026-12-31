"""Dictation from Tatoscription: "Hey Core, transcribe" records until "stop transcribing", then pastes the text at your cursor."""
import io, os, re, json, time, base64, subprocess
from concurrent.futures import ThreadPoolExecutor
import numpy as np, requests, soundfile as sf
import local
from paths import FAILED_DIR, HISTORY

WHISPERS = (("Large, best with names", "large-v3-turbo"), ("Small, less memory", "small.en"))  # about 2.1 GB and 0.9 GB while running
STT_MODELS = (("Fish Transcribe 2", "fish"), ("GPT-4o mini Transcribe", "openai"), ("Local, TinyASR", "tiny"))  # the first is the default. The first two back each other up, Local never goes online
FISH_MODEL, MODEL = "transcribe-2-pro", "openai/gpt-4o-mini-transcribe"
PROMPT = ("The following is a transcript of a person talking, you can remove and duplicated words and any fillers words. "
          "If its a longer transcript put into paragraphs for better readability.")
CHUNK_SECS = 30  # audio goes off in chunks this long while you talk, so stopping is quick
LOST_WORDS = 3  # Whisper heard at least this many words, so an empty answer means something went missing
PAUSE_SECS, PARAGRAPH_WORDS = 2.0, 30  # with Fish, a pause this long starts a new paragraph, once the last one has this many words
MAX_SECS = 2 * 60 * 60  # stops by itself after this, in case the stop phrase gets missed
HERE = os.path.dirname(os.path.abspath(__file__))
# Whisper often writes "transcribe" as Trenchcribe, Trend Scribe, Changecribe or Trench Club, so accept those too
SCRIBE = r"(?:transcri\w*|(?:tran\w*|trench\w*|trend|change)\s?(?:s?crib\w*|club)|dictat\w*|record\w*)"
START = re.compile(rf"^\W*(?:(?:please|can you|could you)\s+)?(?:start\s+)?(?:{SCRIBE}|take notes)"
                   r"(?:\s+(?:this|this meeting|this call|notes|mode|now|please|for me))?\W*$", re.I)
PASTE_WORDS = (r"(?:(?:please|can you|could you)\s+)?(?:repaste\s+(?:that|it|this)|(?:re)?paste\s+(?:(?:that|it|this)\s+again|"
               r"(?:(?:my|the|that)\s+)?(?:last|previous)\s+(?:dictation|transcription|transcript)(?:\s+again)?))(?:\s+(?:here|please|for me))*\W*$")
PASTE_AGAIN = re.compile(rf"^\W*{PASTE_WORDS}", re.I)

USER_VOCAB = os.path.join(HERE, "vocabulary.json")  # your own words, gitignored
VOCAB = []


def read_vocab():
    path = USER_VOCAB if os.path.exists(USER_VOCAB) else os.path.join(HERE, "vocabulary.example.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_vocab():
    global VOCAB
    VOCAB = [(re.compile(r"\b" + re.escape(alt) + r"\b", re.I), word) for word, alts in read_vocab().items() for alt in alts]


def save_vocab(words):
    """words is {"Word": ["heard as", ...]}, saved to vocabulary.json and used straight away."""
    with open(USER_VOCAB, "w", encoding="utf-8") as f:
        json.dump(words, f, indent=2, ensure_ascii=False)
        f.write("\n")
    load_vocab()


load_vocab()


def fix_vocab(text):
    for rx, word in VOCAB:
        text = rx.sub(word, text)
    return text


def strip_prompt(text):
    # gpt-4o transcribers sometimes echo the prompt back, same filter as Tatoscription
    cleaned = text
    for part in (PROMPT, *PROMPT.split(", "), *PROMPT.split(". ")):
        cleaned = re.sub(re.escape(part.strip(" .")), "", cleaned, flags=re.I)
    cleaned = re.sub(r"[ \t]+", " ", cleaned).strip(" ,.")
    return cleaned if cleaned else text


def paste(text, enter=False):
    subprocess.run(["pbcopy"], input=text.encode(), check=True)  # stays on the clipboard too, in case the paste misses
    time.sleep(0.2)
    # System Events, not pynput: pynput reads the keyboard layout, which crashes the app off the main thread
    subprocess.run(["osascript", "-e", 'tell application "System Events" to keystroke "v" using command down'], check=True)
    if enter:
        time.sleep(0.3)  # let the paste land before sending it
        subprocess.run(["osascript", "-e", 'tell application "System Events" to key code 36'], check=True)


def save_dictation(entry):
    with open(HISTORY, "ab+") as f:
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")  # the last save was cut short, so don't join onto it
        f.write((json.dumps(entry) + "\n").encode())


def last_dictation():
    """The newest saved dictation, or None."""
    last = None
    if os.path.exists(HISTORY):
        with open(HISTORY, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue  # skip a half-written line
                text = item.get("text") if isinstance(item, dict) else None
                if isinstance(text, str) and text.strip():
                    last = text
    return last


def key_terms():
    """Dictionary words for Fish to spell right, skipping any its rules don't allow."""
    terms = {}
    for word in read_vocab():
        word = " ".join(word.split())
        if word and len(word) <= 50 and len(word.split()) <= 8 and word.isprintable() and not re.search(r"[,\\<>\[\]{}]|^(?:style|format|verbatim|tags|language hint|glossary):", word, re.I):
            terms.setdefault(word.casefold(), word)
    return list(terms.values())[:100]


def ask_fish(wav, key):
    fields = [("language", "en"), ("verbatim", "false"), ("tag_audio_events", "false"), ("diarize", "false")]
    for terms in (key_terms(), []):
        r = requests.post("https://api.fish.audio/v1/asr", headers={"Authorization": f"Bearer {key}", "model": FISH_MODEL},
                          data=fields + [("keyterms", t) for t in terms], files={"audio": ("dictation.wav", wav, "audio/wav")}, timeout=45)
        if r.status_code != 400 or not terms:
            break  # a 400 can mean it didn't like a dictionary word, so try once without them
    if not r.ok:
        print(f"  fish said: {r.status_code} {r.text[:200]}")
    r.raise_for_status()
    return r.json()["text"].strip()


def ask_openai(wav, openai_key, openrouter_key):
    if openai_key:  # straight to OpenAI, so the audio only goes to one company
        r = requests.post("https://api.openai.com/v1/audio/transcriptions", headers={"Authorization": f"Bearer {openai_key}"},
                          data={"model": MODEL.split("/")[1], "language": "en", "prompt": PROMPT},
                          files={"file": ("dictation.wav", wav, "audio/wav")}, timeout=90)
    else:
        r = requests.post("https://openrouter.ai/api/v1/audio/transcriptions", headers={"Authorization": f"Bearer {openrouter_key}"},
                          json={"model": MODEL, "language": "en", "provider": {"options": {"openai": {"prompt": PROMPT}}},  # OpenRouter only passes the prompt on this way
                                "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}}, timeout=90)
    if not r.ok:
        print(f"  {'openai' if openai_key else 'openrouter'} said: {r.status_code} {r.text[:200]}")
    r.raise_for_status()
    return r.json()["text"].strip()


class Dictation:
    def __init__(self, names, get_key, sample_rate, model=STT_MODELS[0][1]):
        """get_key() -> (Fish, OpenAI, OpenRouter) keys, any can be missing."""
        self.active, self.using = False, model
        self.model = model
        self.stop_rx = re.compile(rf"(?:\b(?:hey|hi|hay|okay|ok)\W+(?:(?:{names})\W+)?|(?:^|(?<=[.!?]\s))core\W+)?\b(?:stop|end|finish)\W+(?:the\W+)?"
                                  rf"{SCRIBE}\W*$", re.I)
        self.get_key, self.rate = get_key, sample_rate
        self.pool = ThreadPoolExecutor(3)

    def start(self):
        self.started = time.time()
        self.using, self.active = self.model, True  # changing the setting halfway waits for the next one
        self.stamp = time.strftime("%Y-%m-%d %H-%M-%S")
        self.buffer, self.chunks, self.breaks, self.last_end = [], [], set(), None
        self.words = 0  # how many words Whisper heard in the buffer, without the stop phrase

    @property
    def model(self):
        return self._model

    @model.setter
    def model(self, name):
        """Picking Local halfway counts straight away and sticks, so nothing recorded on it goes online."""
        self._model = name
        if self.active and name == "tiny":
            self.using = "tiny"

    def timed_out(self):
        return self.active and time.time() - self.started > MAX_SECS

    def add(self, audio, heard, ended=None):
        """Keep this phrase, returns True if it was the stop command. heard is None if listening failed. ended is when they stopped talking."""
        if ended and self.last_end and ended - len(audio) / self.rate - self.last_end >= PAUSE_SECS:
            if sum(map(len, self.buffer)) >= 8 * self.rate:
                self._send()
            if not self.buffer:
                self.breaks.add(len(self.chunks))  # a long pause came before this chunk
        self.last_end = ended
        self.buffer.append(audio)
        self.words += LOST_WORDS if heard is None else len(self.stop_rx.sub("", heard).split())  # unknown, so a blank answer isn't trusted
        stop = bool(self.stop_rx.search(heard or "")) or self.timed_out()
        if stop or sum(map(len, self.buffer)) >= CHUNK_SECS * self.rate:
            self._send()
        return stop

    def _join(self, parts):
        text = ""
        for i, part in enumerate(parts):
            if part.strip(" ,."):
                paragraph = (self.using == "fish" and i in self.breaks and text.endswith((".", "!", "?"))
                             and len(text.rsplit("\n\n", 1)[-1].split()) >= PARAGRAPH_WORDS)
                text += ("\n\n" if paragraph else " ") + part.strip()
        return text.strip()

    def _send(self):
        if self.buffer:
            self.chunks.append(self.pool.submit(self._transcribe, np.concatenate(self.buffer), len(self.chunks) + 1, self.words, self.using))
            self.buffer, self.words = [], 0

    def finish(self):
        """Wait for every chunk, returns (text, failed chunks, total chunks)."""
        self._send()
        self.active = False
        parts, failed = [], 0
        for i, chunk in enumerate(self.chunks):
            try:
                parts.append(chunk.result())
            except Exception as exc:
                failed += 1
                parts.append("[missing part]")  # marks the gap, so it's obvious something is missing
                print(f"  dictation chunk {i + 1} of {len(self.chunks)} failed: {exc}")
        if parts:
            if self.using == "tiny" and parts[-1] != "[missing part]":
                parts[-1] = self._fix_ending(parts[-1])
            parts[-1] = self.stop_rx.sub("", parts[-1])  # before joining, a new paragraph would hide the start of the stop phrase
        text = self._join(parts)
        text = self.stop_rx.sub("", text).strip(" ,")
        text = fix_vocab(strip_prompt(text)) if text else ""
        if text:
            save_dictation({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text, **({"failed_parts": failed} if failed else {})})
        return text, failed, len(self.chunks)

    def _fix_ending(self, text):
        """Only touches the last words, and only if that makes them the stop phrase."""
        for rx, right in local.load_words()[1]:
            for m in rx.finditer(text):
                fixed = text[:m.start()] + right
                if not re.search(r"\w", text[m.end():]) and self.stop_rx.search(fixed):
                    return fixed
        return text

    def _transcribe(self, audio, part, words, model):
        wav = io.BytesIO()
        sf.write(wav, audio, self.rate, format="WAV")
        fish_key, openai_key, openrouter_key = self.get_key()
        engines = {"fish": fish_key and (lambda: ask_fish(wav.getvalue(), fish_key)),
                   "openai": (openai_key or openrouter_key) and (lambda: ask_openai(wav.getvalue(), openai_key, openrouter_key))}
        order = [name for name in sorted(engines, key=lambda n: n != model) if engines[name]]  # the chosen one first, then the backup
        if model == "tiny":  # nothing online, not even as a backup
            engines, order = {"tiny": lambda: local.write_down(audio, self.rate, key_terms())}, ["tiny"]
        problem, silent = RuntimeError("no key for transcribing"), False
        for name in order:
            for attempt in range(3):
                try:
                    t = time.time()
                    text = engines[name]()
                    print(f"  dictation chunk {len(audio) / self.rate:.0f}s -> {len(text.split())} words  {name} {int((time.time() - t) * 1000)}ms")
                    if text.strip(" ,.") or not words:
                        return text
                    problem, silent = RuntimeError(f"{name} sent nothing back, but {words} words were heard"), True
                    print(f"  {problem}")
                    break  # see if the backup hears them
                except Exception as exc:
                    problem = exc
                    print(f"  {name} transcribing failed: {exc}")
                    code = exc.response.status_code if isinstance(exc, requests.HTTPError) else 500
                    if code < 500 and code != 429 or attempt == 1 and name != order[-1]:
                        break  # asking again won't help, or the backup is quicker
                    if attempt < 2:
                        time.sleep(2 ** attempt)
        if silent and words < LOST_WORDS:
            return ""  # a cough or a noise that Whisper took for a word
        os.makedirs(FAILED_DIR, exist_ok=True)  # keep the audio so nothing is lost
        sf.write(os.path.join(FAILED_DIR, f"{self.stamp} part {part}.wav"), audio, self.rate)  # one file per part, none overwritten
        raise problem
