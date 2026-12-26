"""The text you've highlighted, in whatever app is in front: reading it, and swapping in a new version."""
import re
import subprocess
import time

import ApplicationServices as AX
import Quartz
from AppKit import NSPasteboard, NSPasteboardItem, NSPasteboardTypeString

from hands import KINDS, NOTE, TYPEABLE, Hands, attribute, attributes, frame_of

LONGEST = 6000  # letters
TRANSIENT = "org.nspasteboard.TransientType"  # asks clipboard apps not to keep it
C, V = 8, 9  # the keys

TOOLS = [
    {"type": "function", "function": {
        "name": "read_selection",
        "description": "Read the text the user has highlighted in the app in front. Use it whenever they want something done to 'this', 'this text' or what they've selected: "
                       "translate, rewrite, shorten, fix, explain or summarise it.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "replace_selection",
        "description": "Swap the highlighted text for a new version. Only when they asked for it to be changed, never for a question about it.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The whole new version and nothing else: no quotes around it, no notes, and no markdown unless it was there before. Keep the line breaks"}},
            "required": ["text"]}}},
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
ABOUT_IT = re.compile(r"\b(?:highlighted|selected|my (?:highlight|selection))\b|\bthis (?:text|sentence|paragraph|message|email|word)\b"
                      r"|\bwhat (?:does|do) (?:this|these) (?:\w+ )?(?:mean|say)\b", re.I)  # plainly about what's highlighted
_IT = r"(?:it|this|that|anything|(?:the|my|this) (?:text|original|sentence|paragraph|message|email|selection))"
LEAVE_IT = re.compile(rf"\b(?:don'?t|do not|never|without|not|no need to)\s+(?:actually\s+|really\s+)?(?:edit|chang|replac|swap|touch|alter|modify|rewrit|overwrit|correct|fix)\w*"
                      rf"(?:\s+{_IT}\b(?!\s+(?:too|much|a lot|word|part|bit|name))|\W*$)|\bleave {_IT} (?:alone|as|how|the way)\b", re.I)  # "don't change the names" still means edit it
LEAVE = "They don't want this text changed, so only tell them."
CHANGE = "They want this text changed, so call replace_selection now with the whole new version. Don't ask first, and don't say the new version out loud."
HINT = ("If they want it changed, call replace_selection with the whole new version, without asking or saying it first. "
        "If they only asked about it, answer. If their request isn't about this text, ignore it.")


def hands_on(since):
    """True if they've really pressed a key or clicked since then. Core's own key presses don't count."""
    kinds = (Quartz.kCGEventKeyDown, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown)
    return min(Quartz.CGEventSourceSecondsSinceLastEventType(Quartz.kCGEventSourceStateHIDSystemState, k) for k in kinds) <= time.time() - since


def in_front(hands, app):
    try:
        return hands._front().processIdentifier() == app.processIdentifier()
    except RuntimeError:
        return False


class Problem(RuntimeError):
    """Something they need to hear about, in words they'd understand."""


class Clipboard:
    """Borrows the clipboard, and puts back what was on it unless they've copied something else meanwhile."""

    def __enter__(self):
        self.board = NSPasteboard.generalPasteboard()
        self.before = [{kind: item.dataForType_(kind) for kind in item.types()} for item in self.board.pasteboardItems() or []]
        self.ours = self.board.changeCount()
        return self

    def put(self, text):
        self.board.clearContents()
        item = NSPasteboardItem.alloc().init()
        item.setString_forType_(text, NSPasteboardTypeString)
        item.setString_forType_("", TRANSIENT)
        self.board.writeObjects_([item])
        self.ours = self.board.changeCount()

    def copied(self, wait=0.7, mine=lambda: True):
        """What the app put there after Cmd+C, or None. If it could be something they copied themselves, it's left alone."""
        began = time.time()
        end, start = time.time() + wait, self.ours
        while self.board.changeCount() == start:
            if time.time() > end:
                return None
            time.sleep(0.02)
        time.sleep(0.05)  # some apps write it in two goes
        if hands_on(began) or not mine():
            return None
        self.ours = self.board.changeCount()
        editor = self.board.stringForType_("vscode-editor-data") or ""
        web = self.board.dataForType_("org.chromium.web-custom-data")
        hints = editor.encode() + (bytes(web).replace(b"\0", b"") if web else b"")
        if b'"isFromEmptySelection":true' in hints:
            return None  # code editors copy the whole line when nothing is highlighted
        return self.board.stringForType_(NSPasteboardTypeString)

    def __exit__(self, *_):
        if self.board.changeCount() != self.ours:
            return
        self.board.clearContents()
        items = []
        for kinds in self.before:
            item = NSPasteboardItem.alloc().init()
            for kind, data in kinds.items():
                if data is not None:
                    item.setData_forType_(data, kind)
            items.append(item)
        if items:
            self.board.writeObjects_(items)


class Selection:
    def __init__(self, app, element, text, where, editable, one_line, asked):
        self.app, self.element, self.text, self.where = app, element, text, where
        self.editable, self.one_line, self.asked = editable, one_line, asked  # asked is True when the app only shared it through a copy

    def as_notes(self):
        place = "It's in a text box, so replace_selection can swap in a new version." if self.editable else \
            "It can't be edited there, so replace_selection puts the new version on their clipboard instead."
        return f"The text they've highlighted in {self.app.localizedName()}. {NOTE} {place}\n<<<\n{self.text}\n>>>"


def press(app, code):
    """Cmd and a key, only ever sent to this app."""
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand)
        Quartz.CGEventPostToPid(app.processIdentifier(), event)
        time.sleep(0.02)


def span(element):
    value = attribute(element, "AXSelectedTextRange")
    ok, got = AX.AXValueGetValue(value, AX.kAXValueCFRangeType, None) if value is not None else (False, None)
    return tuple(got) if ok else None


def bounds(element):
    """Where the highlighted text is on screen, or where the box is."""
    value = attribute(element, "AXSelectedTextRange")
    if value is not None:
        error, box = AX.AXUIElementCopyParameterizedAttributeValue(element, "AXBoundsForRange", value, None)
        frame = frame_of(box) if not error else None
        if frame and frame[2] > 1 and frame[3] > 1:
            return frame
    return frame_of(attribute(element, "AXFrame"))


def can_edit(element, kind):
    if kind not in TYPEABLE:
        return False
    return any(AX.AXUIElementIsAttributeSettable(element, name, None) == (0, True) for name in ("AXValue", "AXSelectedText"))


def focus(hands, app):
    """(the thing with the cursor or None, what kind it is, whether it's a password box)"""
    root = AX.AXUIElementCreateApplication(app.processIdentifier())
    AX.AXUIElementSetMessagingTimeout(root, 1.0)
    hands._window(app, root)  # also asks web apps to start describing themselves
    element = attribute(root, "AXFocusedUIElement")
    got = attributes(element) if element is not None else {}
    kind = "text field" if got.get("AXSubrole") == "AXSearchField" else KINDS.get(got.get("AXRole"), "other")
    return element, kind, bool(got) and Hands._item(element, kind, got, None).secret


def grab(hands):
    """The highlighted text, or None if there isn't any. Raises a Problem if it's somewhere off limits."""
    try:
        app = hands._front()
    except RuntimeError as exc:
        raise Problem(str(exc))
    element, kind, secret = focus(hands, app)
    if secret:
        raise Problem("password boxes are off limits")
    text = attribute(element, "AXSelectedText") if element is not None else None
    text, asked = text if isinstance(text, str) else "", False
    if not text.strip():
        if app.bundleIdentifier().startswith("com.apple.") and kind in TYPEABLE:
            return None  # Apple's own boxes always say, so there really isn't any
        with Clipboard() as board:
            press(app, C)
            text, asked = board.copied(mine=lambda: in_front(hands, app)) or "", True
    if not text.strip():
        return None
    if len(text) > LONGEST:
        raise Problem(f"that's {len(text):,} letters, and I can only do {LONGEST:,} at a time")
    return Selection(app, element, text, span(element) if element is not None else None, element is not None and can_edit(element, kind), kind == "text field", asked)


def still_there(hands, sel):
    """True when the same words are still highlighted in the same place."""
    try:
        if hands._front().processIdentifier() != sel.app.processIdentifier():
            return False
    except RuntimeError:
        return False
    element, _, secret = focus(hands, sel.app)
    if secret or element is None or element != sel.element or span(element) != sel.where:
        return False
    if not sel.asked:
        return attribute(element, "AXSelectedText") == sel.text
    with Clipboard() as board:
        press(sel.app, C)
        return board.copied(mine=lambda: in_front(hands, sel.app)) == sel.text


def fit(new, old, one_line):
    """Keeps the spaces and new lines that were around the old text."""
    new = new.replace("\r\n", "\n").strip()
    new = " ".join(new.split()) if one_line else new
    return old[:len(old) - len(old.lstrip())] + new + old[len(old.rstrip()):]


def squash(text):
    return "".join(str(text or "").split())


def replace(hands, sel, new, cancelled=lambda: False):
    """Returns what happened in words, for the brain."""
    if not new.strip():
        raise Problem("there's no new text")
    new = fit(new, sel.text, sel.one_line)

    def onto_clipboard(why):
        subprocess.run(["pbcopy"], input=new.encode(), check=True, env={"LANG": "en_GB.UTF-8"})
        return f"{why} so nothing was changed there. The new version is on their clipboard, ready to paste. Tell them that."
    if cancelled():
        return "Cancelled, don't do it."
    if not sel.editable:
        return onto_clipboard("That text can't be edited,")
    if not still_there(hands, sel):
        return onto_clipboard("They've moved on or the text has changed,")
    hands.point(bounds(sel.element), False)
    time.sleep(0.35)  # long enough to see what's about to change
    if cancelled():
        return "Cancelled, don't do it."
    if not still_there(hands, sel):
        return onto_clipboard("They've moved on or the text has changed,")
    before = attribute(sel.element, "AXValue")
    hands.point(bounds(sel.element), True)
    with Clipboard() as board:
        board.put(new)
        press(sel.app, V)
        started, landed = time.time(), False
        while time.time() - started < 1.5 and not landed:
            time.sleep(0.05)
            now = attribute(sel.element, "AXValue")
            landed = now != before and squash(new) in squash(now)
        time.sleep(0.3)  # never swap the clipboard back while a slow app is still reading it
    if not landed:
        return onto_clipboard("I couldn't tell if it went in,").replace("so nothing was changed there. ", "so ask them to check. ")
    if sel.where:  # highlight the new text, so "make it shorter" can follow
        length = len(new.encode("utf-16-le")) // 2
        Hands._select(sel.element, sel.where[0], length)
        if attribute(sel.element, "AXSelectedText") == new:
            sel.text, sel.where = new, span(sel.element)
    return "Swapped in, and the new text is highlighted. Cmd+Z brings the old one back. Tell them it's done in a few words, don't read it out."
