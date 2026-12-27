"""The character on screen: click to talk, drag to move, right click for the menu, minimise it to a glowing dot."""
import json
import math
import os
import time

import objc
from AppKit import (
    NSBackingStoreBuffered,
    NSColor,
    NSMakePoint,
    NSEvent,
    NSMakeRect,
    NSMenu,
    NSPanel,
    NSScreen,
    NSView,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from Foundation import NSURL, NSObject, NSTimer, NSUserDefaults
from WebKit import WKWebView, WKWebViewConfiguration

from bubble import ALL_SPACES, STATUS_LEVEL

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "character.html")
WIDTH, HEIGHT, CLICK, DOT = 728, 212, 150, 46  # it stands in the middle, with room for words on both sides
MIDDLE = 106  # from the bottom of the panel to the middle of the character
PULL = 26  # how far it stretches past the edge before springing back
DRAG = 4  # moving less than this is still a click
SKINS = (("core", "Core, the ball of light"), ("valet", "Valet, the invisible butler"), ("off", "Hidden"))
POSES = {"Starting": "thinking", "Listening": "listening", "Dictating": "listening", "Transcribing": "thinking",
         "Thinking": "thinking", "Finishing": "thinking", "Doing it": "working", "Speaking": "talking", "Time's up": "talking"}
CAPTIONED = ("Listening", "Thinking", "Doing it", "Speaking", "Time's up", "Something went wrong")


class ClickView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(ClickView, self).initWithFrame_(frame)
        self.owner, self.grabbed, self.dragging = None, None, False
        return self

    def drawRect_(self, rect):
        NSColor.colorWithWhite_alpha_(0, 0.01).setFill()  # fully clear windows let clicks fall through
        objc.lookUpClass("NSBezierPath").bezierPathWithOvalInRect_(self.bounds()).fill()

    def acceptsFirstMouse_(self, _event):
        return True

    def mouseDown_(self, _event):
        self.grabbed, self.dragging = NSEvent.mouseLocation(), False
        self.grabbed_middle = self.owner.place()

    def mouseDragged_(self, _event):
        if not self.grabbed:
            return
        now = NSEvent.mouseLocation()
        dx, dy = now.x - self.grabbed.x, now.y - self.grabbed.y
        if self.dragging or abs(dx) > DRAG or abs(dy) > DRAG:
            self.dragging = True
            self.owner.move((self.grabbed_middle[0] + dx, self.grabbed_middle[1] + dy))

    def mouseUp_(self, _event):
        grabbed, dragged = self.grabbed, self.dragging
        self.grabbed, self.dragging = None, False
        if dragged:
            self.owner.dropped()
        elif grabbed:
            self.owner.clicked()

    def menuForEvent_(self, _event):
        return self.owner.menu()


class WordsView(NSView):
    """Sits over the speech bubble while something is read out, so a click there stops it."""

    def drawRect_(self, rect):
        NSColor.colorWithWhite_alpha_(0, 0.01).setFill()
        objc.lookUpClass("NSBezierPath").bezierPathWithRect_(self.bounds()).fill()

    def acceptsFirstMouse_(self, _event):
        return True

    def mouseDown_(self, _event):
        self.owner.hush()


class Ticker(NSObject):
    def tick_(self, _timer):
        try:  # an error in a timer would take the app down
            self.owner.push()
        except Exception as exc:
            print(f"  character update failed: {exc}")

    def choose_(self, item):
        self.owner.on_choose(str(item.representedObject()))


def make_panel(width, height):
    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, width, height), NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered, False)
    panel.setLevel_(STATUS_LEVEL)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(False)
    panel.setHidesOnDeactivate_(False)
    panel.setCollectionBehavior_(ALL_SPACES)
    return panel


class Character:
    def __init__(self, skin, on_choose, get_level, get_menu, reading=lambda: False, hush=lambda: False):
        """on_choose(key) for clicks and menu picks, get_menu() -> [(key, title)], None for a divider.
        reading() is True while something is read out, hush() cuts it off and says if there was anything."""
        self.reading, self.hush = reading, hush
        self.skin, self.on_choose, self.get_level, self.get_menu = skin, on_choose, get_level, get_menu
        self.saved = NSUserDefaults.standardUserDefaults()
        self.mini, self.left = bool(self.saved.boolForKey_("minimised")), False
        spot = self.saved.arrayForKey_("spot")
        self.middle = (float(spot[0]), float(spot[1])) if spot and len(spot) == 2 else None
        self.pose, self.caption, self.ticks = "thinking", "", 0
        self.expect, self.late, self.expect_until = None, None, 0  # what a click just asked for, until the assistant catches up
        self.words = self.saved.objectForKey_("words") is None or bool(self.saved.boolForKey_("words"))
        self.spot = (WIDTH / 2, MIDDLE, 0, 0, False)  # where to draw inside the panel, and how far it's stretched
        self.panel = make_panel(WIDTH, HEIGHT)
        self.panel.setIgnoresMouseEvents_(True)  # only the small click panel takes the mouse
        self.web = WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, WIDTH, HEIGHT), WKWebViewConfiguration.alloc().init())
        self.web.setValue_forKey_(False, "drawsBackground")
        page = NSURL.fileURLWithPath_(PAGE)
        self.web.loadFileURL_allowingReadAccessToURL_(page, page)
        self.panel.setContentView_(self.web)
        self.clicks = make_panel(CLICK, CLICK)
        view = ClickView.alloc().initWithFrame_(NSMakeRect(0, 0, CLICK, CLICK))
        view.owner = self
        view.setToolTip_("Click to talk, drag to move, right click for more")
        self.click_view = view
        view.setAutoresizingMask_(18)  # follows the panel when it shrinks to the dot
        self.clicks.setContentView_(view)
        self.words_clicks = make_panel(10, 10)
        words_view = WordsView.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        words_view.owner = self
        words_view.setToolTip_("Click to stop")
        words_view.setAutoresizingMask_(18)
        self.words_clicks.setContentView_(words_view)
        self.ticker = Ticker.alloc().init()
        self.ticker.owner = self
        self.timer = None
        self.set_skin(skin)

    def set_skin(self, skin):
        self.skin = skin
        if skin == "off":
            if self.timer:
                self.timer.invalidate()
                self.timer = None
            self.panel.orderOut_(None)
            self.clicks.orderOut_(None)
            self.words_clicks.orderOut_(None)
            return
        self.place()
        self.panel.orderFrontRegardless()
        self.clicks.orderFrontRegardless()
        if not self.timer:
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 20, self.ticker, "tick:", None, True)

    def place(self, pull=(0, 0)):
        """Put it where it was left, or in the corner until it's been moved. Returns where its middle ended up."""
        main = NSScreen.screens()[0].visibleFrame()  # the main display, clear of the Dock
        x, y = self._keep_on_screen(*(self.middle or (main.origin.x + main.size.width - MIDDLE, main.origin.y + MIDDLE)))
        left, bottom, right, top = self.screen
        # macOS shoves a window that pokes onto a second screen, so the windows stay inside and the drawing shifts instead
        px, py = min(max(x - WIDTH / 2, left), right - WIDTH), min(max(y - MIDDLE, bottom), top - HEIGHT)
        half = (DOT if self.mini else CLICK) / 2
        x1, y1, x2, y2 = max(x - half, left), max(y - half, bottom), min(x + half, right), min(y + half, top)
        self.panel.setFrameOrigin_(NSMakePoint(px, py))
        self.clicks.setFrame_display_(NSMakeRect(x1, y1, x2 - x1, y2 - y1), True)
        self.spot = (x - px, y - py, *pull, self.click_view.dragging)
        self._js("at", self.spot)
        return x, y

    def _keep_on_screen(self, x, y):
        areas = []
        for screen in NSScreen.screens():  # the whole screen, so it can sit beside or over the Dock, but not over the menu bar
            full, clear = screen.frame(), screen.visibleFrame()
            areas.append((full.origin.x, full.origin.y, full.origin.x + full.size.width, clear.origin.y + clear.size.height))
        self.screen = left, bottom, right, top = min(areas, key=lambda a: max(a[0] - x, 0, x - a[2]) + max(a[1] - y, 0, y - a[3]))
        edge = 18 if self.mini else 90  # snug in a corner with the whole ring showing
        x, y = min(max(x, left + edge), right - edge), min(max(y, bottom + edge), top - edge)
        self.left = x - left < WIDTH / 2  # no room for words on the left, so put them on the right
        return x, y

    def move(self, middle):
        x, y = self._keep_on_screen(*middle)
        self.middle = middle
        self.middle = self.place([math.copysign(PULL * (1 - math.exp(-abs(d) / 90)), d) for d in (middle[0] - x, middle[1] - y)])

    def _js(self, name, value):
        self.web.evaluateJavaScript_completionHandler_(f"window.{name}&&{name}({json.dumps(value)})", None)

    def dropped(self):
        self.middle = self.place()
        self.saved.setObject_forKey_(list(self.middle), "spot")
        self.push(now=True)

    def clicked(self):
        if self.hush():
            return
        if self.mini:
            self.set_mini(False)
        else:
            self.on_choose("talk")

    def set_mini(self, mini):
        self.mini = mini
        self.saved.setBool_forKey_(mini, "minimised")
        self.place()
        self.push(now=True)

    def set_words(self, words):
        self.words = words
        self.saved.setBool_forKey_(words, "words")
        if not words:
            self.caption = ""
        self.push(now=True)

    def menu(self):
        menu = NSMenu.alloc().init()
        for entry in self.get_menu():
            if entry is None:
                menu.addItem_(objc.lookUpClass("NSMenuItem").separatorItem())
                continue
            item = menu.addItemWithTitle_action_keyEquivalent_(entry[1], "choose:", "")
            item.setTarget_(self.ticker)
            item.setRepresentedObject_(entry[0])
        return menu

    def expect_talk(self, on):
        """Wake up or settle down the moment it's clicked, before the call has really started or ended."""
        self.expect, self.late, self.expect_until = on, None, time.time() + 5
        self.pose, self.caption = "thinking" if on else "asleep", ""
        self.push(now=True)

    def show_state(self, state, detail):
        pose = POSES.get(state, "asleep")
        if self.expect is not None and time.time() < self.expect_until and state != "Something went wrong":
            if (pose != "asleep") != self.expect:
                self.late = (state, detail)  # left over from before the click
                return
        self.expect, self.late = None, None
        changed, self.pose = (pose == "asleep") != (self.pose == "asleep"), pose
        text = detail if state in CAPTIONED and (self.words or state == "Something went wrong") else ""
        self.caption = "\u2026" + text[-150:].lstrip() if len(text) > 151 else text
        if changed:
            self.push(now=True)

    def push(self, now=False):
        self.ticks += 1
        if self.expect is not None and time.time() >= self.expect_until:
            self.show_state(*(self.late or ("Ready", "")))  # nothing came of the click
        if self.ticks % 100 == 0 and not self.click_view.dragging:
            self.place()  # follows the Dock or a display change
        if self.pose == "asleep" and self.ticks % 10 and not now:
            return
        state = {"skin": self.skin, "state": self.pose, "level": self.get_level(self.pose), "caption": "" if self.mini else self.caption,
                 "mini": self.mini, "left": self.left}
        self._js("sync", state)
        self._js("at", self.spot)
        self.cover_words()

    def cover_words(self):
        """Puts the click panel over the speech bubble, only while there's something to stop."""
        if not self.caption or self.mini or self.skin == "off" or not self.reading():
            self.words_clicks.orderOut_(None)
            return

        def found(spot, _error):
            if not spot or not self.reading():
                return
            x, y, w, h = (float(n) for n in spot)
            origin = self.panel.frame().origin
            self.words_clicks.setFrame_display_(NSMakeRect(origin.x + x, origin.y + HEIGHT - y - h, w, h), True)
            self.words_clicks.orderFrontRegardless()
        self.web.evaluateJavaScript_completionHandler_("(()=>{const r=box.getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()", found)
