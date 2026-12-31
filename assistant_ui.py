"""Core's window: status on top, sidebar tabs for the dictionary, apps, history and keys."""
import json
import os
import re
import queue
import sys
import threading
import time

import objc
from AppKit import (
    NSApp,
    NSApplication,
    NSApplicationActivationPolicyRegular,
    NSBackingStoreBuffered,
    NSButton,
    NSColor,
    NSEvent,
    NSEventMaskFlagsChanged,
    NSEventModifierFlagOption,
    NSFont,
    NSMakeRect,
    NSMenu,
    NSMenuItem,
    NSPasteboard,
    NSPasteboardTypeString,
    NSScrollView,
    NSSearchField,
    NSSecureTextField,
    NSSegmentedControl,
    NSSound,
    NSTableColumn,
    NSTableView,
    NSTextField,
    NSTextView,
    NSView,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskFullSizeContentView,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskTitled,
)
from Foundation import NSIndexSet, NSObject, NSTimer, NSUserDefaults
from bubble import Bubble
from brains import BRAINS, PLANS, connect, plan_status
from character import SKINS, Character
from conversation import LIVE, VOICES
from halo import Halo
import linked
import logbook
import memory
import personality
from dictation import HISTORY, STT_MODELS, WHISPERS, read_vocab, save_vocab
from paths import tidy
from theme import DARK, EDGE, MINT, NIGHT, SOFT, TEAL, Backdrop, Orb, box, button, checkbox, colour, info, menu
from secrets_store import KEY_NAMES, OPTIONAL, get_secret, missing_secrets, save_secret


W, H, SIDEBAR, HEADER = 900, 600, 210, 72
PAGE_W, PAGE_H = W - SIDEBAR, H - HEADER
NORMAL, FLOATING = 0, 3  # NSNormalWindowLevel, NSFloatingWindowLevel
HINTS = {"ptt": "Hold right Option to talk", "wake": "Say “Hey Core”, then your command"}
MODES = ("ptt", "wake")
TABS = (("home", "Home"), ("dict", "Dictionary"), ("apps", "Apps"), ("hist", "Dictation history"), ("priv", "Privacy"), ("settings", "Settings"), ("persona", "Personality"), ("memory", "Memory"), ("brain", "Brain"), ("keys", "Keys"))
TYPING_WPM, SPEAKING_WPM = 40, 150  # average typing vs talking speed, for "time saved"
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
APPS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps.json")
TTS_MODELS = (("S3 Pro, slow to start (free)", "s3-pro-free"), ("S3 Pro, quick (paid)", "s3-pro"), ("S2.1 Pro (free)", "s2.1-pro-free"))
HOW_TO = ("Have a chat: click Core, or say \u201cHey Core, let\u2019s talk\u201d. Click again to stop.\n\n"
          "Cut him off: click Core or his speech bubble while he\u2019s reading something out.\n\n"
          "Give a command: \u201cHey Core, open Spotify\u201d. In Hold Option mode, hold right Option and just say it.\n\n"
          "Dictate: \u201cHey Core, transcribe\u201d, then \u201cstop transcribing\u201d. It\u2019s pasted at your cursor.\n\n"
          "Talk to Claude Code: open it with \u201cclaude tmux\u201d, click \u201cLink to Core\u201d at the top of the terminal, and what you dictate goes there.\n\n"
          f"Time saved is compared with typing {TYPING_WPM} words a minute.")
BRAIN_INFO = ("Core runs the official Claude Code or Codex app on your Mac with your own login, and never sees your password.\n\n"
              "If a plan stops answering, Core tells you and uses OpenRouter for the rest of that chat.")
KEEP_FOR = (("1 day", 1), ("7 days", 7), ("30 days", 30), ("Forever", 0))  # how long recordings stay on the Mac
PRIVACY = (
    ("Your Mac", "Listening for \u201cHey Core\u201d, and keeping your memories and history.", "Everything the mic hears. Whisper, or TinyASR if you pick Local, listens for \u201cHey Core\u201d on your Mac and ignores anything that isn't for Core, keeping a recording for as long as you choose below. The log of what you say to him is cleared on the same timer. Your dictations, memories and log are in Library/Application Support/Core, and aren't encrypted."),
    ("Jev", "The words in your commands.", "Only the words after \u201cHey Core\u201d, like \u201copen Spotify\u201d, to work out what to do. If Jev doesn't answer, Claude Haiku on OpenRouter gets them instead."),
    ("OpenRouter, or your Claude or ChatGPT plan", "Questions, chats and summaries, with what\u2019s needed to answer them.", "Questions go to Claude Haiku on OpenRouter, and so do live chats unless you pick a plan in Brain. Your last 5 commands go too when they're needed to follow you. Claude's replies in a linked chat go too, to be summed up. What you write in Personality goes with them, and so do any memories that fit what you asked, the text you've highlighted when you ask about it, and the names and text on screen when you ask Core to do something inside an app. Dictation audio only goes to OpenAI, directly or through OpenRouter, if you choose it in Settings or Fish can't answer, and never with Local."),
    ("Fish Audio", "Your voice in live chats and dictation, and the words Core says.", "Everything your mic hears during a live chat. Dictation audio, only between \u201ctranscribe\u201d and \u201cstop transcribing\u201d, with your dictionary words so it spells them right, and none of it if you pick Local. Otherwise only the text of its replies, to turn into its voice."),
)
PRIVACY_LOCAL = {  # the lines that change when Transcribing is on Local
    "Your Mac": "Listening for \u201cHey Core\u201d, writing up your dictation, and keeping your memories and history.",
    "Fish Audio": "Your voice in live chats, and the words Core says. Not your dictation.",
}
KEY_ROWS = (
    ("TypeSafe", "TYPESAFE_API_KEY", "Jev, decides what each command means"),
    ("Fish Audio", "FISH_AUDIO_API_KEY", "His voice, live chats and dictation"),
    ("OpenRouter", "OPENROUTER_API_KEY", "Questions and chats, and backup for dictation"),
    ("OpenAI", "OPENAI_API_KEY", "Optional, backup dictation straight to OpenAI"),
)

STATUS_COLORS = {
    "Starting": NSColor.systemOrangeColor(),
    "Ready": MINT,
    "Listening": NSColor.systemRedColor(),
    "Transcribing": NSColor.systemBlueColor(),
    "Thinking": NSColor.systemPurpleColor(),
    "Doing it": NSColor.systemOrangeColor(),
    "Speaking": MINT,
    "Something went wrong": NSColor.systemRedColor(),
    "Time's up": NSColor.systemYellowColor(),
    "Dictating": NSColor.systemRedColor(),
    "Finishing": NSColor.systemBlueColor(),
}


def label(text, frame, size, color=None, weight=0.5):
    view = NSTextField.labelWithString_(text)
    view.setFrame_(frame)
    view.setFont_(NSFont.systemFontOfSize_weight_(size, weight))
    view.setTextColor_(color or NSColor.labelColor())
    view.setLineBreakMode_(4)  # truncate the end
    return view


def text_field(frame, placeholder, secure=False):
    field = (NSSecureTextField if secure else NSTextField).alloc().initWithFrame_(frame)
    field.setBezelStyle_(1)  # rounded
    field.setPlaceholderString_(placeholder)
    return field


def app_key(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")  # "Claude Code" -> claude_code, what the decisions match on


class ClickAwayView(NSView):
    def mouseDown_(self, event):
        self.window().makeFirstResponder_(None)  # clicking empty space takes focus out of the search and text boxes
        objc.super(ClickAwayView, self).mouseDown_(event)


class AppDelegate(NSObject):
    def applicationDidFinishLaunching_(self, _notification):
        self.controls = queue.Queue()
        self.option_down = False
        self.worker_started = False
        defaults = NSUserDefaults.standardUserDefaults()
        self.mode = defaults.stringForKey_("mode") or "ptt"
        if self.mode not in MODES:
            self.mode = "ptt"
        self.mic = defaults.stringForKey_("mic") or ""
        self.auto_enter = bool(defaults.boolForKey_("auto_enter"))
        self.skin = self._saved(defaults, "skin", [k for k, _ in SKINS])
        self.chat_voice = self._saved(defaults, "chat_voice", [v for _, v in VOICES])
        self.brain = self._saved(defaults, "brain", [b[0] for b in BRAINS])
        self.stt_model = self._saved(defaults, "stt_model", [m for _, m in STT_MODELS])
        self.whisper = self._saved(defaults, "whisper", [m for _, m in WHISPERS])
        memory.ON = defaults.objectForKey_("memory") is None or bool(defaults.boolForKey_("memory"))
        memory.store.on_change = lambda: self.performSelectorOnMainThread_withObject_waitUntilDone_("memoryChanged:", None, False)
        linked.READ_OUT = defaults.objectForKey_("read_out") is None or bool(defaults.boolForKey_("read_out"))
        self.chime = defaults.objectForKey_("chime") is None or bool(defaults.boolForKey_("chime"))
        self.keep_days = defaults.integerForKey_("keep_days") if defaults.objectForKey_("keep_days") is not None else 7
        if self.keep_days not in [d for _, d in KEEP_FOR]:
            self.keep_days = 7
        self.chimes = {on: NSSound.alloc().initWithContentsOfFile_byReference_(os.path.join(ASSETS, f"{name}.aiff"), True)
                       for on, name in ((True, "on"), (False, "off"))}
        self.chimed = False  # whether the last chime was for a chat starting
        self.last_state = "Starting"
        self.tts_model = self._saved(defaults, "tts_model", [m for _, m in TTS_MODELS])
        style = (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
                 | NSWindowStyleMaskFullSizeContentView)
        self.panel = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), style, NSBackingStoreBuffered, False
        )
        self.panel.setTitle_("Core")
        self.panel.setTitleVisibility_(1)  # hidden, the sidebar says it
        self.panel.setTitlebarAppearsTransparent_(True)
        self.panel.setMovableByWindowBackground_(True)
        self.panel.setAppearance_(DARK)  # always dark, like Core
        self.panel.setBackgroundColor_(NIGHT)
        self.panel.setReleasedWhenClosed_(False)  # closing just hides it, the Dock icon brings it back
        self.on_top = defaults.boolForKey_("keep_on_top")
        self.panel.setLevel_(FLOATING if self.on_top else NORMAL)
        self._add_window_menu()
        root = ClickAwayView.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        self.panel.setContentView_(root)
        root.addSubview_(Backdrop.alloc().initWithFrame_(NSMakeRect(0, 0, W, H)))
        self.bubble = Bubble()
        self.character = Character(self.skin, self._character_chose, self._level, self._character_menu, self._reading, self._hush)

        self.halo = Halo(lambda: None if self.skin == "off" else self.character.place())

        self._build_sidebar(root)
        self._build_header(root)
        self.pages = {"home": self._build_home(), "dict": self._build_dictionary(), "apps": self._build_apps(), "hist": self._build_history(),
                      "priv": self._build_privacy(), "settings": self._build_settings(), "persona": self._build_persona(), "memory": self._build_memory(), "brain": self._build_brain(), "keys": self._build_keys()}
        for page in self.pages.values():
            root.addSubview_(page)
        self._select_tab("keys" if missing_secrets() else "home")
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.5, self, "tick:", None, True)
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(3600, self, "tidyUp:", None, True)
        self.tidyUp_(None)

        self.panel.center()
        self.panel.makeKeyAndOrderFront_(None)
        NSApp.activateIgnoringOtherApps_(True)
        self.global_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged, self._global_flags_changed
        )
        self.local_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged, self._local_flags_changed
        )
        if missing_secrets():
            self.updateStatus_({"state": "Starting", "detail": "Add your API keys to begin"})
        else:
            self._start_worker()

    # ------------------------------------------------------------------ layout
    @objc.python_method
    def _build_sidebar(self, root):
        side = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, SIDEBAR, H))
        root.addSubview_(side)
        side.addSubview_(box(NSMakeRect(SIDEBAR - 1, 0, 1, H), EDGE, None, 0))
        side.addSubview_(Orb.alloc().initWithFrame_(NSMakeRect(14, H - 98, 52, 52)))
        side.addSubview_(label("Core", NSMakeRect(76, H - 84, 120, 24), 17, weight=0.6))
        self.tab_rows = {}
        for i, (key, title) in enumerate(TABS):
            y = H - 142 - i * 34
            back = box(NSMakeRect(10, y, SIDEBAR - 20, 30), NSColor.clearColor(), NSColor.clearColor(), 8)
            side.addSubview_(back)
            tab = NSButton.buttonWithTitle_target_action_(title, self, "tabClicked:")
            tab.setFrame_(NSMakeRect(20, y + 3, SIDEBAR - 40, 24))
            tab.setBordered_(False)
            tab.setAlignment_(0)  # left
            tab.setTag_(i)
            side.addSubview_(tab)
            self.tab_rows[key] = (back, tab)
        self.timer_rows = []
        for i in range(3):  # up to 3 timers, soonest on top
            y = 52 + (2 - i) * 22
            name_view = label("", NSMakeRect(20, y, 110, 20), 12, SOFT)
            time_view = label("", NSMakeRect(126, y, 64, 20), 13, MINT)
            time_view.setFont_(NSFont.monospacedDigitSystemFontOfSize_weight_(13, 0.4))
            time_view.setAlignment_(2)  # right
            for v in (name_view, time_view):
                v.setHidden_(True)
                side.addSubview_(v)
            self.timer_rows.append((name_view, time_view))
        self.hint = NSTextField.wrappingLabelWithString_(HINTS[self.mode])
        self.hint.setFrame_(NSMakeRect(20, 10, SIDEBAR - 36, 32))
        self.hint.setFont_(NSFont.systemFontOfSize_(11))
        self.hint.setTextColor_(NSColor.tertiaryLabelColor())
        side.addSubview_(self.hint)

    @objc.python_method
    def _build_header(self, root):
        x = SIDEBAR + 24
        self.dot = label("●", NSMakeRect(x, H - 42, 20, 24), 15, NSColor.systemOrangeColor())
        self.status = label("Starting", NSMakeRect(x + 22, H - 42, 300, 24), 17, weight=0.6)
        self.detail = label("Loading Whisper…", NSMakeRect(x, H - 64, 440, 20), 13, SOFT, 0.0)
        for v in (self.dot, self.status, self.detail):
            root.addSubview_(v)
        self.mode_switch = NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            ["Hold Option", "Hey Core"], 0, self, "modeChanged:"
        )
        self.mode_switch.setSelectedSegmentBezelColor_(TEAL)
        self.mode_switch.setFrame_(NSMakeRect(W - 196, H - 46, 172, 26))
        self.mode_switch.setSelectedSegment_(MODES.index(self.mode))
        root.addSubview_(self.mode_switch)
        root.addSubview_(box(NSMakeRect(SIDEBAR, H - HEADER, W - SIDEBAR, 1), EDGE, None, 0))

    @objc.python_method
    def _page(self, title, subtitle="", more=""):
        page = NSView.alloc().initWithFrame_(NSMakeRect(SIDEBAR, 0, PAGE_W, PAGE_H))
        name = label(title, NSMakeRect(24, PAGE_H - 50, 400, 30), 22, weight=0.6)
        page.addSubview_(name)
        if more:
            page.addSubview_(info(more, 32 + name.cell().cellSize().width, PAGE_H - 45))
        page.addSubview_(label(subtitle, NSMakeRect(24, PAGE_H - 74, PAGE_W - 48, 20), 13, SOFT, 0.0))
        return page

    @objc.python_method
    def _table(self, page, frame, columns, editable=True):
        scroll = NSScrollView.alloc().initWithFrame_(frame)
        table = NSTableView.alloc().initWithFrame_(scroll.bounds())
        for ident, title, width in columns:
            col = NSTableColumn.alloc().initWithIdentifier_(ident)
            col.setWidth_(width)
            col.headerCell().setStringValue_(title)
            col.setEditable_(editable)
            table.addTableColumn_(col)
        table.setRowHeight_(24)
        table.setBackgroundColor_(NSColor.clearColor())
        table.setCornerView_(None)
        table.setDataSource_(self)
        table.setDelegate_(self)
        scroll.setDocumentView_(table)
        scroll.setHasVerticalScroller_(True)
        scroll.setBorderType_(0)
        scroll.setDrawsBackground_(False)
        page.addSubview_(box(NSMakeRect(frame.origin.x - 1, frame.origin.y - 1, frame.size.width + 2, frame.size.height + 2), corner=8))
        page.addSubview_(scroll)
        return table

    @objc.python_method
    def _build_home(self):
        page = self._page("Your stats", "All time", HOW_TO)
        self.stat_cards = []
        card_w, card_h, gap = (PAGE_W - 48 - 32) / 3, 140, 16
        for i in range(6):
            x = 24 + (i % 3) * (card_w + gap)
            y = PAGE_H - 106 - card_h - (i // 3) * (card_h + gap)
            page.addSubview_(box(NSMakeRect(x, y, card_w, card_h), corner=14))
            value = label("", NSMakeRect(x + 18, y + 66, card_w - 30, 42), 30, MINT, 0.5)
            title = label("", NSMakeRect(x + 18, y + 42, card_w - 30, 20), 13, NSColor.labelColor(), 0.2)
            sub = label("", NSMakeRect(x + 18, y + 22, card_w - 30, 18), 11, SOFT, 0.0)
            for v in (value, title, sub):
                page.addSubview_(v)
            self.stat_cards.append((value, title, sub))
        return page

    @objc.python_method
    def _load_stats(self):
        words = dictations = words_today = dictations_today = 0
        today = time.strftime("%Y-%m-%d")
        if os.path.exists(HISTORY):
            with open(HISTORY, encoding="utf-8") as f:
                for line in f:
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    n = len(item.get("text", "").split())
                    words += n
                    dictations += 1
                    if item.get("time", "").startswith(today):
                        words_today += n
                        dictations_today += 1
        t = logbook.totals()
        actions, cost, opened = t["actions"], t["cost"], t["opened"]
        saved = words / TYPING_WPM - words / SPEAKING_WPM
        saved_text = f"{int(saved // 60)}h {int(saved % 60)}m" if saved >= 60 else f"{saved:.0f} min" if saved >= 1 else f"{saved * 60:.0f} sec"
        names = {row[0]: row[1] for row in getattr(self, "apps", [])}
        fav = max(opened, key=opened.get) if opened else None
        cards = (
            (saved_text, "Time saved", ""),
            (f"{words:,}", "Words dictated", f"{words_today:,} today"),
            (f"{dictations:,}", "Dictations", f"{dictations_today:,} today"),
            (f"{sum(actions.values()):,}", "Commands done", ""),
            (names.get(fav, fav or "None yet"), "Favourite app", f"{opened[fav]:,} times" if fav else ""),
            (f"${cost:.4f}", "Spent on Jev", ""),
        )
        for (value, title, sub), (v, t, s) in zip(self.stat_cards, cards):
            value.setStringValue_(v)
            title.setStringValue_(t)
            sub.setStringValue_(s)

    @objc.python_method
    def _build_dictionary(self):
        page = self._page("Dictionary", "Fixes for words Core gets wrong.", "Anything under \u201cheard as\u201d is swapped for the word on the left. Double-click one to change it.")
        self.search = NSSearchField.alloc().initWithFrame_(NSMakeRect(PAGE_W - 224, PAGE_H - 48, 200, 26))
        self.search.setPlaceholderString_("Search")
        self.search.setTarget_(self)
        self.search.setAction_("searchChanged:")
        page.addSubview_(self.search)

        top = PAGE_H - 118
        self.new_word = text_field(NSMakeRect(24, top, 170, 26), "Correct word")
        self.new_alts = text_field(NSMakeRect(202, top, 340, 26), "Heard as, comma separated")
        self.new_alts.setTarget_(self)
        self.new_alts.setAction_("addWord:")  # Return in the second box adds it
        for v in (self.new_word, self.new_alts):
            page.addSubview_(v)
        page.addSubview_(button("Add word", self, "addWord:", NSMakeRect(550, top - 2, 116, 30)))

        self.table = self._table(page, NSMakeRect(24, 56, PAGE_W - 48, top - 70),
                                 (("word", "Word", 170), ("heard", "Heard as", 440)))

        page.addSubview_(button("Remove", self, "removeWord:", NSMakeRect(24, 14, 96, 30)))
        self.dict_message = label("", NSMakeRect(130, 20, 400, 20), 12, SOFT, 0.0)
        page.addSubview_(self.dict_message)
        self.vocab = [[w, list(alts)] for w, alts in read_vocab().items()]
        self._filter_vocab()
        return page

    @objc.python_method
    def _build_apps(self):
        page = self._page("Apps", "What Core can open and control.", "Core can open, quit, hide, minimise or switch to these.\n\nAfter a change, press Cmd+Q and open Core again. Double-click a row to edit it.")
        top = PAGE_H - 118
        self.new_say = text_field(NSMakeRect(24, top, 140, 26), "Name you say")
        self.new_app = text_field(NSMakeRect(172, top, 170, 26), "App name")
        self.new_heard = text_field(NSMakeRect(350, top, 192, 26), "Heard as (optional)")
        self.new_heard.setTarget_(self)
        self.new_heard.setAction_("addApp:")
        for v in (self.new_say, self.new_app, self.new_heard):
            page.addSubview_(v)
        page.addSubview_(button("Add app", self, "addApp:", NSMakeRect(550, top - 2, 116, 30)))
        self.apps_table = self._table(page, NSMakeRect(24, 56, PAGE_W - 48, top - 70),
                                      (("say", "Name you say", 130), ("app", "App", 170), ("heard", "Heard as", 310)))
        page.addSubview_(button("Remove", self, "removeApp:", NSMakeRect(24, 14, 96, 30)))
        self.apps_message = label("", NSMakeRect(130, 20, 500, 20), 12, SOFT, 0.0)
        page.addSubview_(self.apps_message)
        with open(APPS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        # each row is [name you say (the key), app, heard as, spoken name in replies or None]
        self.apps = [[k, v, [], None] if isinstance(v, str) else [k, v["app"], list(v.get("heard_as", [])), v.get("say")]
                     for k, v in raw.items()]
        return page

    @objc.python_method
    def _build_history(self):
        page = self._page("Dictation history", "Newest first, kept on this Mac.")
        self.hist_table = self._table(page, NSMakeRect(24, 56, PAGE_W - 48, PAGE_H - 146),
                                      (("time", "When", 130), ("text", "Text", 480)), editable=False)
        page.addSubview_(button("Copy", self, "copyHistory:", NSMakeRect(24, 14, 96, 30)))
        self.hist_message = label("", NSMakeRect(130, 20, 500, 20), 12, SOFT, 0.0)
        page.addSubview_(self.hist_message)
        self.history = []
        return page

    @objc.python_method
    def _build_privacy(self):
        page = self._page("Privacy", "What stays here, and what gets sent where.",
                          "In Hey Core mode the mic is always on, but it\u2019s heard on your Mac first. Only what\u2019s listed here ever leaves it.")
        self.privacy_lines = {}
        for i, (title, short, full) in enumerate(PRIVACY):
            y = PAGE_H - 160 - i * 76
            page.addSubview_(box(NSMakeRect(24, y, PAGE_W - 48, 64)))
            page.addSubview_(label(title, NSMakeRect(40, y + 33, PAGE_W - 130, 20), 14, weight=0.5))
            self.privacy_lines[title] = label(short, NSMakeRect(40, y + 12, PAGE_W - 130, 18), 12, SOFT, 0.0)
            page.addSubview_(self.privacy_lines[title])
            page.addSubview_(info(full, PAGE_W - 62, y + 21, 420))
        self.keep_menu = self._choice(page, 14, "Keep recordings and log for", "Dictation history and memories always stay.",
                                      [n for n, _ in KEEP_FOR], [d for _, d in KEEP_FOR].index(self.keep_days), "keepChanged:")
        self._show_privacy()
        return page

    @objc.python_method
    def _show_privacy(self):
        for title, short, _ in PRIVACY:
            self.privacy_lines[title].setStringValue_(PRIVACY_LOCAL.get(title, short) if self.stt_model == "tiny" else short)

    @objc.python_method
    def _build_settings(self):
        page = self._page("Settings", "Saved as you change them.")
        y = PAGE_H - 134
        self.mic_menu = self._choice(page, y, "Microphone", "Restart Core to see a new one.", [], -1, "micChanged:")
        self.mic_message = label("", NSMakeRect(24, y - 20, PAGE_W - 48, 18), 11, SOFT, 0.0)
        page.addSubview_(self.mic_message)
        self.enter_box = self._switch(page, y - 62, "Press Enter after pasting", "Sends your dictation straight away.",
                                      self.auto_enter, "autoEnterChanged:")
        self.whisper_menu = self._choice(page, y - 102, "Hearing you", "", [], -1, "whisperChanged:")
        self.whisper_note = label("", NSMakeRect(24, y - 104, 330, 18), 11, SOFT, 0.0)
        page.addSubview_(self.whisper_note)
        self._show_ears()
        self.stt_menu = self._choice(page, y - 142, "Transcribing", "Local stays on your Mac, and hears \u201cHey Core\u201d too.",
                                     [n for n, _ in STT_MODELS], [m for _, m in STT_MODELS].index(self.stt_model), "sttModelChanged:")
        self.voice_menu = self._choice(page, y - 182, "Conversation voice", "From the next chat.",
                                       [n for n, _ in VOICES], [v for _, v in VOICES].index(self.chat_voice), "chatVoiceChanged:")
        self.tts_menu = self._choice(page, y - 222, "Quick reply model", "For answering commands.",
                                     [n for n, _ in TTS_MODELS], [m for _, m in TTS_MODELS].index(self.tts_model), "ttsModelChanged:")
        self.skin_menu = self._choice(page, y - 262, "Character", "Right click him for more.",
                                      [n for _, n in SKINS], [k for k, _ in SKINS].index(self.skin), "skinChanged:")
        self.words_box = self._switch(page, y - 302, "Show words", "Beside Core while you talk.",
                                      self.character.words, "wordsChanged:")
        self.chime_box = self._switch(page, y - 342, "Soft chime", "When a chat starts and ends.", self.chime, "chimeChanged:")
        self.read_box = self._switch(page, y - 382, "Read out Claude\u2019s replies", "A short summary from your linked chat.",
                                     linked.READ_OUT, "readOutChanged:")
        return page

    @objc.python_method
    def _build_persona(self):
        page = self._page("Personality", "Used from the next chat or question.")
        self.persona_boxes = []
        for title, note, text, y, height in (
                ("How he talks", "Manner, humour and how long his answers are.", personality.load()[0], 232, 158),
                ("About you", "Name, work, what you like. It\u2019s sent with your chats, so nothing private.", personality.load()[1], 62, 112)):
            page.addSubview_(label(title, NSMakeRect(24, y + height + 22, 300, 20), 14, weight=0.6))
            page.addSubview_(label(note, NSMakeRect(24, y + height + 5, PAGE_W - 48, 18), 11, SOFT, 0.0))
            scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(24, y, PAGE_W - 48, height))
            scroll.setHasVerticalScroller_(True)
            scroll.setBorderType_(0)
            scroll.setDrawsBackground_(False)
            page.addSubview_(box(NSMakeRect(23, y - 1, PAGE_W - 46, height + 2), corner=8))
            size = scroll.contentSize()
            words = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, size.width, size.height))
            words.setDrawsBackground_(False)
            words.setRichText_(False)
            words.setAllowsUndo_(True)
            words.setFont_(NSFont.systemFontOfSize_(13))
            words.setTextContainerInset_((6, 8))
            words.setAutoresizingMask_(2)  # follows the width
            words.setString_(text)
            scroll.setDocumentView_(words)
            page.addSubview_(scroll)
            self.persona_boxes.append(words)
        page.addSubview_(button("Save", self, "savePersona:", NSMakeRect(PAGE_W - 120, 16, 96, 30)))
        page.addSubview_(button("Use original manner", self, "resetPersona:", NSMakeRect(PAGE_W - 292, 16, 164, 30)))
        self.persona_message = label("", NSMakeRect(24, 23, 370, 20), 12, SOFT, 0.0)
        page.addSubview_(self.persona_message)
        return page

    @objc.python_method
    def _build_memory(self):
        page = self._page("Memory", "Say \u201cHey Core, remember that\u2026\u201d", "Double-click a memory to change it. Pin the ones he should always keep in mind.")
        self.memory_box = checkbox("Remember things", self, "memorySwitched:", NSMakeRect(PAGE_W - 154, PAGE_H - 46, 134, 24), memory.ON)
        page.addSubview_(self.memory_box)
        top = PAGE_H - 118
        self.new_memory = text_field(NSMakeRect(24, top, 518, 26), "Something to remember, like \u201cI like my coffee black\u201d")
        self.new_memory.setTarget_(self)
        self.new_memory.setAction_("addMemory:")
        page.addSubview_(self.new_memory)
        page.addSubview_(button("Remember", self, "addMemory:", NSMakeRect(550, top - 2, 116, 30)))
        self.memory_table = self._table(page, NSMakeRect(24, 56, PAGE_W - 48, top - 70),
                                        (("text", "What he remembers", 410), ("when", "Since", 95), ("pinned", "Pinned", 76)))
        for ident in ("when", "pinned"):
            self.memory_table.tableColumnWithIdentifier_(ident).setEditable_(False)
        page.addSubview_(button("Forget", self, "forgetMemory:", NSMakeRect(24, 14, 86, 30)))
        self.pin_button = button("Pin", self, "pinMemory:", NSMakeRect(118, 14, 76, 30))
        page.addSubview_(self.pin_button)
        self.memory_message = label("", NSMakeRect(202, 20, PAGE_W - 226, 20), 12, SOFT, 0.0)
        page.addSubview_(self.memory_message)
        self.memories = []
        return page

    @objc.python_method
    def _with_memory(self, work):
        """Runs work off the main thread, then shows the new list and whatever it returned."""
        def go():
            try:
                said = work()  # None leaves the message as it is
                rows = memory.store.all()
            except Exception as exc:
                said, rows = f"Memory isn't working: {exc or type(exc).__name__}", None
            self.performSelectorOnMainThread_withObject_waitUntilDone_("showMemories:", {"said": said, "rows": rows}, False)
        threading.Thread(target=go, daemon=True).start()

    def showMemories_(self, found):
        if found["rows"] is not None:
            row = self.memory_table.selectedRow()
            chosen = self.memories[row]["id"] if 0 <= row < len(self.memories) else None
            self.memories = [dict(r) for r in found["rows"]]
            self.memory_table.reloadData()
            at = next((i for i, r in enumerate(self.memories) if r["id"] == chosen), None)
            if at is None:
                self.memory_table.deselectAll_(None)
            else:
                self.memory_table.selectRowIndexes_byExtendingSelection_(NSIndexSet.indexSetWithIndex_(at), False)
        if found["said"] is not None:
            self.memory_message.setStringValue_(found["said"] or ("" if memory.ON else "Switched off: nothing new is saved, and he won't use these."))

    def memoryChanged_(self, _):
        if not self.pages["memory"].isHidden():
            self._with_memory(lambda: None)

    def memorySwitched_(self, sender):
        memory.ON = sender.state() == 1
        NSUserDefaults.standardUserDefaults().setBool_forKey_(memory.ON, "memory")
        self._with_memory(lambda: "He'll remember things again" if memory.ON else "")

    def addMemory_(self, _sender):
        text = self.new_memory.stringValue().strip()
        if not text:
            self.memory_message.setStringValue_("Write something first")
            return
        said = {"saved": "Saved", "same": "He already has that one", "secret": "Passwords, keys and card numbers aren't kept", "off": "Switch on \u201cRemember things\u201d first",
                "long": f"Too long, keep it under {memory.LONGEST} letters"}
        self.new_memory.setStringValue_("")
        self._with_memory(lambda: said[memory.store.save(text, source="typed")])

    @objc.python_method
    def _chosen_memory(self):
        row = self.memory_table.selectedRow()
        if not 0 <= row < len(self.memories):
            self.memory_message.setStringValue_("Pick one in the list first")
            return None
        return self.memories[row]

    def forgetMemory_(self, _sender):
        chosen = self._chosen_memory()
        if chosen:
            self._with_memory(lambda: memory.store.delete(chosen["id"]) or "Forgotten for good")

    def pinMemory_(self, _sender):
        chosen = self._chosen_memory()
        if chosen:
            self._with_memory(lambda: memory.store.pin(chosen["id"], not chosen["pinned"]) or ("Unpinned" if chosen["pinned"] else "Pinned, so he always keeps it in mind"))

    def tableViewSelectionDidChange_(self, note):
        if note.object() != getattr(self, "memory_table", None):
            return
        row = self.memory_table.selectedRow()
        chosen = self.memories[row] if 0 <= row < len(self.memories) else None
        self.pin_button.setTitle_("Unpin" if chosen and chosen["pinned"] else "Pin")
        if chosen:
            self.memory_message.setStringValue_("You typed this one here" if chosen["source"] == "typed" else f"You said: \u201c{chosen['quote']}\u201d")

    def savePersona_(self, _sender):
        try:
            personality.save(*(str(box.string()) for box in self.persona_boxes))
            self.persona_message.setStringValue_("Saved, used from the next chat")
            if not str(self.persona_boxes[0].string()).strip():
                self.persona_boxes[0].setString_(personality.STYLE)  # an empty box means the original
        except (OSError, ValueError) as exc:
            self.persona_message.setStringValue_(str(exc))

    def resetPersona_(self, _sender):
        box = self.persona_boxes[0]
        if box.shouldChangeTextInRange_replacementString_((0, box.textStorage().length()), personality.STYLE):  # so Cmd+Z works
            box.setString_(personality.STYLE)
            box.didChangeText()
        self.persona_message.setStringValue_("Original manner is back, press Save to keep it")

    @objc.python_method
    def _show_ears(self):
        """Local hears with TinyASR, so there's no Whisper to pick. Their choice comes back when Local is off."""
        tiny = self.stt_model == "tiny"
        self.whisper_menu.removeAllItems()
        self.whisper_menu.addItemsWithTitles_(["TinyASR"] if tiny else [n for n, _ in WHISPERS])
        self.whisper_menu.selectItemAtIndex_(0 if tiny else [m for _, m in WHISPERS].index(self.whisper))
        self.whisper_menu.setEnabled_(not tiny)
        self.whisper_menu.setAlphaValue_(0.45 if tiny else 1.0)
        self.whisper_note.setStringValue_("Local uses TinyASR for this too." if tiny else "Runs on your Mac. Small saves about 1 GB of memory.")

    def sttModelChanged_(self, sender):
        self.stt_model = STT_MODELS[sender.indexOfSelectedItem()][1]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.stt_model, "stt_model")
        self.controls.put(("stt_model", self.stt_model))
        self._show_ears()
        self._show_privacy()

    def whisperChanged_(self, sender):
        self.whisper = WHISPERS[sender.indexOfSelectedItem()][1]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.whisper, "whisper")
        self.controls.put(("whisper", self.whisper))

    def chimeChanged_(self, sender):
        self.chime = sender.state() == 1
        NSUserDefaults.standardUserDefaults().setBool_forKey_(self.chime, "chime")

    def readOutChanged_(self, sender):
        linked.READ_OUT = sender.state() == 1
        NSUserDefaults.standardUserDefaults().setBool_forKey_(linked.READ_OUT, "read_out")

    def keepChanged_(self, sender):
        self.keep_days = KEEP_FOR[sender.indexOfSelectedItem()][1]
        NSUserDefaults.standardUserDefaults().setInteger_forKey_(self.keep_days, "keep_days")
        self.tidyUp_(None)

    def tidyUp_(self, _timer):
        days = self.keep_days
        threading.Thread(target=lambda: (tidy(days), logbook.trim(days)), daemon=True).start()

    def wordsChanged_(self, sender):
        self.character.set_words(sender.state() == 1)

    @objc.python_method
    def _saved(self, defaults, key, allowed):
        value = defaults.stringForKey_(key)
        return value if value in allowed else allowed[0]

    @objc.python_method
    def _switch(self, page, y, title, note, on, action):
        page.addSubview_(label(title, NSMakeRect(24, y + 16, 300, 20), 14, weight=0.6))
        page.addSubview_(label(note, NSMakeRect(24, y - 2, PAGE_W - 120, 18), 11, SOFT, 0.0))
        tick = checkbox("", self, action, NSMakeRect(PAGE_W - 44, y + 9, 24, 24), on)
        page.addSubview_(tick)
        return tick

    @objc.python_method
    def _choice(self, page, y, title, note, names, selected, action):
        page.addSubview_(label(title, NSMakeRect(24, y + 16, 300, 20), 14, weight=0.6))
        page.addSubview_(label(note, NSMakeRect(24, y - 2, 330, 18), 11, SOFT, 0.0))
        picker = menu(NSMakeRect(360, y + 4, 306, 28))
        picker.addItemsWithTitles_(names)
        picker.selectItemAtIndex_(selected)
        picker.setTarget_(self)
        picker.setAction_(action)
        page.addSubview_(picker)
        return picker

    @objc.python_method
    def _level(self, pose):
        """How loud it is right now, 0 to 1, or -1 when there's nothing to follow."""
        chat, assistant = sys.modules.get("conversation"), sys.modules.get("assistant")
        if chat and max(chat.LEVELS.values()) > 0:
            return chat.LEVELS["out" if pose == "talking" else "in"]
        mic = getattr(assistant, "MIC_LEVELS", None)
        if pose == "listening" and mic:
            return min(1.0, (mic[-1] / 0.08) ** 0.5)
        return -1

    @objc.python_method
    def _reading(self):
        """True while a line is being read out, not in a live chat or while working in an app, where a click ends those."""
        voice = sys.modules.get("voice")
        return bool(voice and voice.reading() and not LIVE["on"] and not LIVE["errand"])

    @objc.python_method
    def _hush(self):
        voice = sys.modules.get("voice")
        return bool(voice and not LIVE["on"] and not LIVE["errand"] and voice.hush())

    @objc.python_method
    def _character_menu(self):
        dictating = self.last_state == "Dictating"
        other = next((k, n) for k, n in SKINS if k not in (self.skin, "off"))
        return [("talk", "Stop" if LIVE["errand"] or self._reading() else "Stop talking" if LIVE["on"] else "Start talking"), ("dictate", "Stop transcribing" if dictating else "Start transcribing"),
                None, ("restore", "Show full size") if self.character.mini else ("minimise", "Minimise"),
                ("words", "Hide words" if self.character.words else "Show words"),
                (other[0], f"Switch to {other[1].split(',')[0]}"), None, ("settings", "Settings\u2026")]

    @objc.python_method
    def _character_chose(self, key):
        if key == "talk" and self._reading() and self._hush():
            return
        if key in ("talk", "dictate"):
            if self.worker_started:
                if key == "talk" and not LIVE["errand"] and self.last_state not in ("Starting", "Dictating", "Finishing"):
                    talking = LIVE["on"] if self.character.expect is None else self.character.expect
                    self.character.expect_talk(not talking)
                    self._play_chime(not talking)
                self.controls.put(key)
            else:
                self.showSettings_(None)  # no keys yet, so nothing is running
        elif key in ("minimise", "restore"):
            self.character.set_mini(key == "minimise")
        elif key == "words":
            self.character.set_words(not self.character.words)
            self.words_box.setState_(1 if self.character.words else 0)
        elif key == "settings":
            self.showMain_(None)
            self._select_tab("settings")
        else:
            self.skin_menu.selectItemAtIndex_([k for k, _ in SKINS].index(key))
            self.skinChanged_(self.skin_menu)

    @objc.python_method
    def _build_brain(self):
        page = self._page("Brain", "Who thinks up Core\u2019s replies in a chat.", BRAIN_INFO)
        y = PAGE_H - 140
        self.brain_menu = self._choice(page, y, "Use", "From the next chat.", [b[1] for b in BRAINS],
                                       [b[0] for b in BRAINS].index(self.brain), "brainChanged:")
        self.plan_rows = {}
        for i, (kind, plan) in enumerate(PLANS.items()):
            row = y - 80 - i * 64
            page.addSubview_(label(plan["name"], NSMakeRect(24, row + 16, 300, 20), 14, weight=0.6))
            status = label("Checking\u2026", NSMakeRect(24, row - 2, 430, 18), 11, SOFT, 0.0)
            page.addSubview_(status)
            connector = button("Connect", self, "connectPlan:", NSMakeRect(PAGE_W - 160, row + 4, 136, 30))
            connector.setTag_(i)
            page.addSubview_(connector)
            self.plan_rows[kind] = (status, connector)
        page.addSubview_(label("Uses your own login and your plan\u2019s limits.", NSMakeRect(24, y - 200, PAGE_W - 48, 18), 12, SOFT, 0.0))
        return page

    def brainChanged_(self, sender):
        self.brain = BRAINS[sender.indexOfSelectedItem()][0]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.brain, "brain")
        self.controls.put(("brain", self.brain))

    @objc.python_method
    def _check_plans(self, waiting_for=None):
        """Look up both sign ins without freezing the window. After Connect, keep looking for five minutes."""
        def look():
            for kind in PLANS:
                self._show_plan(kind, plan_status(kind))
            tries = 0
            while waiting_for and tries < 100 and plan_status(waiting_for) != "in":
                tries += 1
                threading.Event().wait(3)
            if waiting_for:
                self._show_plan(waiting_for, plan_status(waiting_for))
        threading.Thread(target=look, daemon=True).start()

    @objc.python_method
    def _show_plan(self, kind, status):
        self.performSelectorOnMainThread_withObject_waitUntilDone_("planChecked:", {"kind": kind, "status": status}, False)

    def planChecked_(self, found):
        kind, status = str(found["kind"]), str(found["status"])
        text, connector = self.plan_rows[kind]
        app = PLANS[kind]["app"]
        text.setStringValue_({"in": f"Connected through {app}", "out": f"{app} is installed, but not signed in to a plan",
                              "missing": f"Needs {app}. Install it, then come back here"}[status])
        text.setTextColor_(MINT if status == "in" else SOFT)
        connector.setTitle_({"in": "Change account", "out": "Connect", "missing": f"Get {app}"}[status])

    def connectPlan_(self, sender):
        kind = list(PLANS)[sender.tag()]
        try:
            opened = connect(kind)
        except Exception as exc:
            self.plan_rows[kind][0].setStringValue_(f"Couldn't open the sign in: {exc}")
            return
        self.plan_rows[kind][0].setStringValue_("Finish signing in, this updates by itself" if opened == "opened" else "Opened the install page in your browser")
        self._check_plans(kind)

    def skinChanged_(self, sender):
        self.skin = SKINS[sender.indexOfSelectedItem()][0]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.skin, "skin")
        self.character.set_skin(self.skin)

    def chatVoiceChanged_(self, sender):
        self.chat_voice = VOICES[sender.indexOfSelectedItem()][1]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.chat_voice, "chat_voice")
        self.controls.put(("chat_voice", self.chat_voice))

    def ttsModelChanged_(self, sender):
        self.tts_model = TTS_MODELS[sender.indexOfSelectedItem()][1]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.tts_model, "tts_model")
        self.controls.put(("tts_model", self.tts_model))

    def autoEnterChanged_(self, sender):
        self.auto_enter = sender.state() == 1
        NSUserDefaults.standardUserDefaults().setBool_forKey_(self.auto_enter, "auto_enter")
        self.controls.put(("auto_enter", self.auto_enter))

    @objc.python_method
    def _load_mics(self):
        try:
            import sounddevice as sd
            names = list(dict.fromkeys(d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0))
            default = sd.query_devices(kind="input")["name"]
        except Exception:
            names, default = [], "none found"
        self.mic_menu.removeAllItems()
        self.mic_menu.addItemWithTitle_(f"System default ({default})")
        self.mic_menu.addItemsWithTitles_(names)
        if self.mic in names:
            self.mic_menu.selectItemWithTitle_(self.mic)
            self.mic_message.setStringValue_(f"Now using: {self.mic}")
        else:
            self.mic_menu.selectItemAtIndex_(0)
            gone = f"{self.mic} isn’t plugged in, so " if self.mic else ""
            self.mic_message.setStringValue_(f"{gone}Now using: {default}")

    def micChanged_(self, sender):
        self.mic = "" if sender.indexOfSelectedItem() == 0 else str(sender.titleOfSelectedItem())
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.mic, "mic")
        self.controls.put(("mic", self.mic))
        self._load_mics()

    @objc.python_method
    def _build_keys(self):
        page = self._page("Keys", "Kept in your Mac\u2019s Keychain.", "Keys you\u2019ve already saved stay hidden. If the same key is in a .env file, that one is used.")
        self.key_fields = {}
        for i, (title, key_name, use) in enumerate(KEY_ROWS):
            y = PAGE_H - 140 - i * 64
            page.addSubview_(label(title, NSMakeRect(24, y + 16, 160, 20), 14, weight=0.6))
            page.addSubview_(label(use, NSMakeRect(24, y - 2, 330, 18), 11, SOFT, 0.0))
            placeholder = "Already configured" if get_secret(key_name) else ("Optional" if key_name in OPTIONAL else "Paste key")
            field = text_field(NSMakeRect(360, y + 4, 306, 26), placeholder, secure=True)
            page.addSubview_(field)
            self.key_fields[key_name] = field
        y = PAGE_H - 140 - len(KEY_ROWS) * 64
        page.addSubview_(button("Save keys", self, "saveSettings:", NSMakeRect(PAGE_W - 140, y + 8, 116, 30)))
        self.settings_message = label("", NSMakeRect(24, y + 14, 480, 20), 12, NSColor.systemRedColor(), 0.0)
        page.addSubview_(self.settings_message)
        return page

    # ------------------------------------------------------------------ tabs
    def tabClicked_(self, sender):
        self._select_tab(TABS[sender.tag()][0])

    @objc.python_method
    def _select_tab(self, key):
        if key == "hist":
            self._load_history()
        if key == "home":
            self._load_stats()
        if key == "memory":
            self._with_memory(lambda: "")
        if key == "settings":
            self._load_mics()
        if key == "brain":
            self._check_plans()
        for name, page in self.pages.items():
            page.setHidden_(name != key)
        for name, (back, tab) in self.tab_rows.items():
            on = name == key
            back.setFillColor_(colour("9ff5ea", 0.1) if on else NSColor.clearColor())
            back.setBorderColor_(colour("9ff5ea", 0.28) if on else NSColor.clearColor())
            tab.setContentTintColor_(MINT if on else SOFT)
            tab.setFont_(NSFont.systemFontOfSize_weight_(13, 0.5 if on else 0.0))

    def showSettings_(self, _sender):
        self.showMain_(None)
        self._select_tab("keys")

    # ------------------------------------------------------------------ dictionary
    @objc.python_method
    def _filter_vocab(self):
        q = self.search.stringValue().strip().lower()
        self.visible = [i for i, (w, alts) in enumerate(self.vocab)
                        if not q or q in w.lower() or any(q in a.lower() for a in alts)]
        self.table.reloadData()

    @objc.python_method
    def _save_vocab(self, message):
        try:
            save_vocab({w: alts for w, alts in self.vocab})
            self.dict_message.setStringValue_(message)
        except Exception as exc:
            self.dict_message.setStringValue_(f"Couldn't save: {exc}")
        self._filter_vocab()

    def numberOfRowsInTableView_(self, table):
        if table == getattr(self, "apps_table", None):
            return len(self.apps)
        if table == getattr(self, "hist_table", None):
            return len(self.history)
        if table == getattr(self, "memory_table", None):
            return len(self.memories)
        return len(getattr(self, "visible", []))

    def tableView_objectValueForTableColumn_row_(self, table, column, row):
        ident = column.identifier()
        if table == getattr(self, "apps_table", None):
            key, app, heard, _ = self.apps[row]
            return {"say": key.replace("_", " "), "app": app}.get(ident, ", ".join(heard))
        if table == getattr(self, "hist_table", None):
            return self.history[row][ident]
        if table == getattr(self, "memory_table", None):
            entry = self.memories[row]
            return {"when": time.strftime("%-d %b %Y", time.localtime(entry["created"])), "pinned": "Yes" if entry["pinned"] else ""}.get(ident, entry["text"])
        word, alts = self.vocab[self.visible[row]]
        return word if ident == "word" else ", ".join(alts)

    def tableView_setObjectValue_forTableColumn_row_(self, table, value, column, row):
        value = str(value or "").strip()
        if table == getattr(self, "memory_table", None):
            entry = self.memories[row]
            if value and value != entry["text"]:
                said = {"changed": "Changed", "gone": "That one was already forgotten", "secret": "Passwords, keys and card numbers aren't kept", "long": f"Too long, keep it under {memory.LONGEST} letters"}
                self._with_memory(lambda: said[memory.store.edit(entry["id"], value)])
            return
        if table == getattr(self, "apps_table", None):
            entry, ident = self.apps[row], column.identifier()
            if ident == "heard":
                entry[2] = [a.strip() for a in value.split(",") if a.strip()]
            elif ident == "say" and app_key(value):
                entry[0] = app_key(value)
            elif ident == "app" and value:
                entry[1] = value
            self._save_apps("Saved, restart Core to use it")
            return
        entry = self.vocab[self.visible[row]]
        if column.identifier() == "word":
            if value:
                entry[0] = value
        else:
            entry[1] = [a.strip() for a in value.split(",") if a.strip()]
        self._save_vocab("Saved, used straight away")

    def searchChanged_(self, _sender):
        self._filter_vocab()

    def addWord_(self, _sender):
        word = self.new_word.stringValue().strip()
        alts = [a.strip() for a in self.new_alts.stringValue().split(",") if a.strip()]
        if not word or not alts:
            self.dict_message.setStringValue_("Add the word and at least one way it gets misheard")
            return
        for entry in self.vocab:
            if entry[0].lower() == word.lower():  # already there, just add the new spellings
                entry[1] += [a for a in alts if a.lower() not in (x.lower() for x in entry[1])]
                break
        else:
            self.vocab.insert(0, [word, alts])
        self.new_word.setStringValue_("")
        self.new_alts.setStringValue_("")
        self.search.setStringValue_("")
        self._save_vocab(f"Added {word}, used straight away")
        self.panel.makeFirstResponder_(self.new_word)

    def removeWord_(self, _sender):
        row = self.table.selectedRow()
        if row < 0:
            self.dict_message.setStringValue_("Pick a word in the list first")
            return
        word = self.vocab.pop(self.visible[row])[0]
        self._save_vocab(f"Removed {word}")

    # ------------------------------------------------------------------ apps
    @objc.python_method
    def _save_apps(self, message):
        lines = []
        for key, app, heard, say in self.apps:
            if heard or say:
                value = {"app": app, **({"say": say} if say else {}), **({"heard_as": heard} if heard else {})}
            else:
                value = app
            lines.append(f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}")
        try:
            with open(APPS_FILE, "w", encoding="utf-8") as f:
                f.write("{\n" + ",\n".join(lines) + "\n}\n")  # one app per line, like the file you'd write by hand
            self.apps_message.setStringValue_(message)
        except Exception as exc:
            self.apps_message.setStringValue_(f"Couldn't save: {exc}")
        self.apps_table.reloadData()

    def addApp_(self, _sender):
        say, app = self.new_say.stringValue().strip(), self.new_app.stringValue().strip()
        heard = [a.strip() for a in self.new_heard.stringValue().split(",") if a.strip()]
        if not say or not app:
            self.apps_message.setStringValue_("Add the name you say and the app\u2019s name")
            return
        key = app_key(say)
        if any(row[0] == key for row in self.apps):
            self.apps_message.setStringValue_(f"{say} is already in the list")
            return
        self.apps.append([key, app, heard, None])
        for v in (self.new_say, self.new_app, self.new_heard):
            v.setStringValue_("")
        self._save_apps(f"Added {say}, restart Core to use it")
        self.panel.makeFirstResponder_(self.new_say)

    def removeApp_(self, _sender):
        row = self.apps_table.selectedRow()
        if row < 0:
            self.apps_message.setStringValue_("Pick an app in the list first")
            return
        name = self.apps.pop(row)[0].replace("_", " ")
        self._save_apps(f"Removed {name}, restart Core to finish")

    # ------------------------------------------------------------------ history
    @objc.python_method
    def _load_history(self):
        self.history = []
        if os.path.exists(HISTORY):
            with open(HISTORY, encoding="utf-8") as f:
                for line in f:
                    try:
                        item = json.loads(line)
                        self.history.append({"time": item["time"][:16], "text": item["text"]})
                    except (ValueError, KeyError):
                        continue  # skip a half-written line
        self.history.reverse()
        self.hist_table.reloadData()
        self.hist_message.setStringValue_("" if self.history else "Nothing yet. Say \u201cHey Core, transcribe\u201d to start.")

    def copyHistory_(self, _sender):
        row = self.hist_table.selectedRow()
        if row < 0:
            self.hist_message.setStringValue_("Pick one in the list first")
            return
        board = NSPasteboard.generalPasteboard()
        board.clearContents()
        board.setString_forType_(self.history[row]["text"], NSPasteboardTypeString)
        self.hist_message.setStringValue_("Copied")

    # ------------------------------------------------------------------ keys
    def saveSettings_(self, _sender):
        try:
            for key_name in KEY_NAMES:
                value = self.key_fields[key_name].stringValue()
                if value:
                    save_secret(key_name, value)
                    self.key_fields[key_name].setStringValue_("")
                    self.key_fields[key_name].setPlaceholderString_("Already configured")
            still_missing = missing_secrets()
            if still_missing:
                names = ", ".join(name.replace("_API_KEY", "").replace("_", " ").title() for name in still_missing)
                self.settings_message.setTextColor_(NSColor.systemRedColor())
                self.settings_message.setStringValue_(f"Still needed: {names}")
                return
            import keys
            keys.reload()
            self.settings_message.setTextColor_(SOFT)
            self.settings_message.setStringValue_("Saved")
            self._start_worker()
        except Exception as exc:
            self.settings_message.setTextColor_(NSColor.systemRedColor())
            self.settings_message.setStringValue_(str(exc))

    # ------------------------------------------------------------------ assistant
    @objc.python_method
    def _global_flags_changed(self, event):
        self._handle_flags(event)

    @objc.python_method
    def _local_flags_changed(self, event):
        self._handle_flags(event)
        return event

    @objc.python_method
    def _handle_flags(self, event):
        if event.keyCode() != 61:
            return
        is_down = bool(event.modifierFlags() & NSEventModifierFlagOption)
        if is_down != self.option_down:
            self.option_down = is_down
            self.controls.put("press" if is_down else "release")

    @objc.python_method
    def _start_worker(self):
        if self.worker_started:
            return
        self.worker_started = True
        threading.Thread(target=self._run_assistant, daemon=True).start()

    @objc.python_method
    def _run_assistant(self):
        from assistant import run_voice_assistant
        try:
            run_voice_assistant(self.notify, self.controls, self.mode, self.mic, self.auto_enter, self.chat_voice, self.tts_model,
                                self.brain, self.stt_model, self.point, self.whisper)
        except Exception as exc:
            self.notify("Something went wrong", str(exc))

    @objc.python_method
    def _add_window_menu(self):
        item = NSMenuItem.alloc().init()
        NSApp.mainMenu().addItem_(item)
        menu = NSMenu.alloc().initWithTitle_("Window")
        menu.addItemWithTitle_action_keyEquivalent_("Minimize", "performMiniaturize:", "m")
        self.on_top_item = menu.addItemWithTitle_action_keyEquivalent_("Keep on Top", "toggleOnTop:", "t")
        self.on_top_item.setTarget_(self)
        self.on_top_item.setState_(1 if self.on_top else 0)
        menu.addItemWithTitle_action_keyEquivalent_("Show Core", "showMain:", "1").setTarget_(self)
        item.setSubmenu_(menu)
        NSApp.setWindowsMenu_(menu)

    def toggleOnTop_(self, _sender):
        self.on_top = not self.on_top
        NSUserDefaults.standardUserDefaults().setBool_forKey_(self.on_top, "keep_on_top")
        self.panel.setLevel_(FLOATING if self.on_top else NORMAL)
        self.on_top_item.setState_(1 if self.on_top else 0)

    def showMain_(self, _sender):
        self.panel.deminiaturize_(None)
        self.panel.makeKeyAndOrderFront_(None)
        NSApp.activateIgnoringOtherApps_(True)

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
        self.showMain_(None)
        return True

    def modeChanged_(self, sender):
        self.mode = MODES[sender.selectedSegment()]
        NSUserDefaults.standardUserDefaults().setObject_forKey_(self.mode, "mode")
        self.hint.setStringValue_(HINTS[self.mode])
        self.controls.put(("mode", self.mode))

    @objc.python_method
    def point(self, rect, pressed=False):
        """Called from the chat's thread, before and as it clicks something."""
        self.performSelectorOnMainThread_withObject_waitUntilDone_("showPoint:", {"rect": list(rect) if rect else [], "pressed": pressed}, False)

    def showPoint_(self, spot):
        try:
            self.halo.point([float(n) for n in spot["rect"]] or None, bool(spot["pressed"]))
        except Exception as exc:  # it's only decoration, so it must never stop the app
            print(f"  ring failed: {exc}")

    @objc.python_method
    def notify(self, state, detail=""):
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            "updateStatus:", {"state": state, "detail": detail}, False
        )

    def tick_(self, _timer):
        self._show_bubble()  # Core may have been minimised or brought back since
        clock = sys.modules.get("timers")
        timers = clock.timer_snapshot()[:3] if hasattr(clock, "timer_snapshot") else []  # it may still be loading
        for i, (name_view, time_view) in enumerate(self.timer_rows):
            name_view.setHidden_(i >= len(timers))
            time_view.setHidden_(i >= len(timers))
            if i < len(timers):
                name, left = timers[i]
                m, sec = divmod(int(left + 0.999), 60)
                h, m = divmod(m, 60)
                name_view.setStringValue_(name)
                time_view.setStringValue_(f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}")

    def updateStatus_(self, payload):
        state = str(payload["state"])
        detail = str(payload.get("detail", ""))
        self.status.setStringValue_(state)
        self.detail.setStringValue_(detail)
        self.dot.setTextColor_(STATUS_COLORS.get(state, NSColor.labelColor()))
        self.last_state = state
        self._show_bubble()
        self.character.show_state(state, detail)
        if state == "Dictating":
            self.chimed = False  # stepping aside to transcribe has its own sound
        elif self.character.expect is None:
            self._play_chime(LIVE["on"])

    @objc.python_method
    def _show_bubble(self):
        """The little waveform, only when Core is off or minimised and can't light up instead."""
        if self.last_state in ("Dictating", "Finishing") and (self.skin == "off" or self.character.mini):
            self.bubble.show(working=self.last_state == "Finishing")
        else:
            self.bubble.hide()

    @objc.python_method
    def _play_chime(self, on):
        """Soft sound when a chat starts or ends, however it was started."""
        if on == self.chimed:
            return
        self.chimed = on
        sound = self.chimes[on]
        if self.chime and sound:
            self.chimes[not on].stop()
            sound.stop()
            sound.play()

    def applicationShouldTerminateAfterLastWindowClosed_(self, _application):
        return False  # keep listening with the window closed, the Dock icon reopens it

    def applicationWillTerminate_(self, _notification):
        if getattr(self, "global_monitor", None):
            NSEvent.removeMonitor_(self.global_monitor)
        if getattr(self, "local_monitor", None):
            NSEvent.removeMonitor_(self.local_monitor)
        memory.store.close()


def build_menu():
    """App and Edit menus, so Cmd+Q works and Cmd+V pastes into the key fields."""
    bar = NSMenu.alloc().init()
    app_item = NSMenuItem.alloc().init()
    bar.addItem_(app_item)
    app_menu = NSMenu.alloc().init()
    app_menu.addItemWithTitle_action_keyEquivalent_("Quit Core", "terminate:", "q")
    app_item.setSubmenu_(app_menu)
    edit_item = NSMenuItem.alloc().init()
    bar.addItem_(edit_item)
    edit = NSMenu.alloc().initWithTitle_("Edit")
    for title, action, key in (("Undo", "undo:", "z"), ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                               ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")):
        edit.addItemWithTitle_action_keyEquivalent_(title, action, key)
    edit_item.setSubmenu_(edit)
    NSApp.setMainMenu_(bar)


def run_app():
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)  # shows in the Dock with a menu bar
    build_menu()
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    app.run()
