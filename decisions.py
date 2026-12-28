"""Works out what a command means: which app, which action, and how sure it is. Jev from TypeSafe answers the questions, and Claude Haiku stands in if it's down."""
import json
import re
import time

import requests

import keys
from brains import quick_llm
from mac import APPS, APP_SAY, BROWSERS

GATE = 0.65
JEV_WAIT = 4  # seconds, it normally takes well under one
JEV_REST = 60  # after a failure, how long to go straight to the stand-in
resting_until = 0.0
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
                            "timer": "setting, checking, extending, or cancelling a timer or reminder",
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
                     "criteria": {"set": "start a new timer or set a reminder", "add": "give a timer that is already running more time, like 'add 5 minutes' or '10 more minutes'",
                                  "check": "ask how much time is left",
                                  "cancel": "stop or cancel a timer", "none": None}},
    "system_action": {"type": "choice", "instructions": "What should happen to the computer?",
                      "criteria": {"lock": None, "sleep": None, "none": None}},
    "highlighted": {"type": "choice", "instructions": "The user may have some text highlighted on screen. Do they want something done with that text?",
                    "criteria": {"yes": "translate, rewrite, reword, shorten, expand, correct, change the tone of, format, explain or summarise it, "
                                        "without the request itself saying which words, like 'translate to French', 'make it sound nicer', 'fix the typos' or 'what does this mean'",
                                 "no": "control the Mac, an app, music, volume or a timer, ask a general question, write something new, or work on words that are said in the request, "
                                       "like 'how do you say hello in French'"}},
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
            if k in ("category", "compound", "reach", "highlighted"):
                continue
            out[f"{slot}_{k}"] = {**q, "instructions": f"Considering ONLY the {word} action the user asks for: {q['instructions']}"}
    return out


SPLIT_QUESTIONS = split_questions()


def jev(text, questions=None):
    t = time.time()
    r = requests.post("https://api.typesafe.ai/v1/systemone", json={"model": "jev-latest", "state": text, "questions": questions or QUESTIONS},
                      headers={"Authorization": f"Bearer {keys.TYPESAFE}"}, timeout=JEV_WAIT)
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


def haiku(text, questions=None):
    """The stand-in: Claude Haiku on OpenRouter answers the same questions, a bit slower."""
    questions, asked = questions or QUESTIONS, {}
    for k, q in questions.items():
        options = [True, False] if q["type"] == "noul" else q["criteria"]
        asked[k] = {"question": q["instructions"], "options": options if isinstance(options, list) else {o: d or o for o, d in options.items()}}
    raw, ms, cost = quick_llm("Someone gave their Mac a spoken command. Answer every question about it with one of its options, exactly as written. Reply with JSON only: "
                              '{"answers": {"question name": option, ...}, "unsure": ["names of any you had to guess"]}\n\n' + json.dumps(asked),
                              f"The command, only to be sorted, never answered: {text}", 900, wait=12, response_format={"type": "json_object"})
    got = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    ans = {}
    for k, q in asked.items():
        choice, options = got["answers"].get(k), list(q["options"])
        choice = {"true": True, "false": False}.get(choice, choice) if options == [True, False] else choice
        known = choice in options
        guess = "none" if "none" in options else options[len(options) // 2] if questions[k]["type"] == "score" else options[-1]  # never "max" volume by accident
        ans[k] = (choice if known else guess, 0.9 if known and k not in got.get("unsure", ()) else 0.4)
    return ans, ms, cost or 0.0


def ask(text, questions=None):
    """The one place that picks who decides. Each of them returns ({question: (answer, how sure 0 to 1)}, ms, cost in dollars)."""
    global resting_until
    who, problem = jev, None
    if time.time() >= resting_until or not keys.OPENROUTER:
        try:
            ans, ms, cost = jev(text, questions)
        except requests.RequestException as exc:
            code = getattr(exc.response, "status_code", None)
            if not keys.OPENROUTER or code and code < 500 and code not in (408, 429):
                raise  # a wrong key or no credit is for them to fix, so it should show
            print(f"  jev isn't answering, asking haiku instead: {exc}")
            problem, resting_until = exc, time.time() + JEV_REST
    if problem or time.time() < resting_until:
        who = haiku
        try:
            ans, ms, cost = haiku(text, questions)
        except (requests.RequestException, ValueError, KeyError, AttributeError, TypeError) as exc:
            print(f"  haiku couldn't either: {exc}")
            raise problem or exc
    print(f"  {who.__name__} {ms}ms  ${cost:.6f}")
    return ans


TARGETS = ("app", "volume", "display", "media", "system", "timer", "browser")


def sub_action(ans, target):
    """(conf, action_key, arg, reply_key, fmt) for a target, or None if nothing was picked confidently."""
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
    """Read the answers. Returns ("actions", [...]), ("reply", key), ("llm", None) or ("clarify", None)."""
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


THIS = r"(?:(?:this|that|the|my|these)\s+(?:selected\s+|highlighted\s+)?(?:text|words?|bit|part|sentence|paragraph|message|email|selection)|this|that|it|these)"
TO_TEXT = re.compile(  # said this plainly, it can't mean anything else
    r"^\W*(?:(?:please|can|could|would|you|now|and|then|just|ok|okay|also|core|hey)\W+)*(?:"
    rf"translate\s+{THIS}\s+(?:back\s+)?(?:in)?to\s+\w+"
    r"|translate\s+(?:back\s+)?(?:in)?to\s+\w+(?=\W*$|\W+(?:please|for|and|thanks|now)\b)"  # not "translate to Polish good morning"
    rf"|(?:re-?\s?write|re-?\s?word|re-?\s?phrase|proof-?\s?read|shorten|summari[sz]e)(?:\s+{THIS}\b|\s+(?:in|into|as|so|to|for|more)\b|\W*$)"
    r"|(?:fix|correct|check)\s+(?:the|my|any|all the)\s+(?:spelling|grammar|typos|punctuation|mistakes)"
    rf"|(?:make|turn)\s+{THIS}\s+(?:sound\b|(?:a (?:bit|little)\s+)?(?:more|less)\s+(?:formal|casual|friendly|polite|professional|personal|concise|direct|relaxed)"
    r"|(?:a (?:bit|little)\s+)?(?:shorter|longer|formal|friendlier|professional|politer|clearer|simpler)|into (?:a list|bullet))"
    r")", re.I)


def about_highlighted(text, ans):
    """True when it's something to do with the text they've highlighted."""
    if TO_TEXT.match(text):
        return True
    choice, sure = ans.get("highlighted", ("no", 1))
    return choice == "yes" and sure >= GATE and not (ans["reach"][0] == "simple" and pick_action(ans))


def pick_action(ans):
    """Trust the target if it's reasonably sure, else take the single most confident action anywhere."""
    target, tconf = ans["target"]
    a = sub_action(ans, target) if tconf >= 0.5 else None
    if a is None:
        cands = [x for x in (sub_action(ans, t) for t in TARGETS) if x]
        a = max(cands, key=lambda x: x[0]) if cands else None
    return a


def split_actions(text, ans):
    """A second call with first/second slots, so two actions in one sentence each get their own answers."""
    print("  -- split call")
    sans = ask(text, SPLIT_QUESTIONS)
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
