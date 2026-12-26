"""How Core's window looks: his colours, and the buttons, cards, checkboxes and info circles made from them."""
import math
import time

import objc
from AppKit import (NSAppearance, NSBezierPath, NSBox, NSButton, NSColor, NSFont, NSGradient, NSImage, NSMakePoint, NSMakeRect, NSPopover,
                    NSPopUpButton, NSTextField, NSView, NSViewController)

DARK = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")


def colour(code, alpha=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(*(int(code[i:i + 2], 16) / 255 for i in (0, 2, 4)), alpha)


MINT, NIGHT, PLUM, TEAL = colour("9ff5ea"), colour("0f0817"), colour("3b1f4a"), colour("24504b")
CARD, EDGE = colour("ffffff", 0.045), colour("9ff5ea", 0.16)
SOFT = colour("e9e2f2", 0.62)  # quieter text


class Backdrop(NSView):
    """Near black, with a plum glow behind Core at the top left."""
    def drawRect_(self, _rect):
        try:  # an error inside drawing would crash the whole app
            size = self.bounds().size
            NIGHT.setFill()
            NSBezierPath.fillRect_(self.bounds())
            glow = NSGradient.alloc().initWithStartingColor_endingColor_(PLUM, PLUM.colorWithAlphaComponent_(0))
            at = NSMakePoint(40, size.height - 60)
            glow.drawFromCenter_radius_toCenter_radius_options_(at, 0, at, 620, 0)
        except Exception as exc:
            print(f"  backdrop draw failed: {exc}")


def box(frame, fill=CARD, edge=EDGE, corner=12):
    b = NSBox.alloc().initWithFrame_(frame)
    b.setBoxType_(4)  # custom, so it can be filled
    b.setTitlePosition_(0)
    b.setBorderWidth_(1 if edge else 0)
    if edge:
        b.setBorderColor_(edge)
    b.setCornerRadius_(corner)
    b.setFillColor_(fill)
    return b


def mint_edges(view, corner=8):
    view.setBordered_(False)
    view.setWantsLayer_(True)
    view.layer().setCornerRadius_(corner)
    view.layer().setBorderWidth_(1)
    view.layer().setBorderColor_(colour("9ff5ea", 0.28).CGColor())
    view.layer().setBackgroundColor_(colour("9ff5ea", 0.09).CGColor())
    view.setContentTintColor_(MINT)


def button(title, target, action, frame):
    b = NSButton.buttonWithTitle_target_action_(title, target, action)
    b.setFrame_(frame)
    mint_edges(b)
    return b


def menu(frame):
    m = NSPopUpButton.alloc().initWithFrame_pullsDown_(frame, False)
    mint_edges(m)
    return m


def tick_image(on):
    image = NSImage.alloc().initWithSize_((20, 20))
    image.lockFocus()
    square = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(2, 2, 16, 16), 5, 5)
    (MINT if on else colour("9ff5ea", 0.07)).setFill()
    square.fill()
    if on:
        tick = NSBezierPath.bezierPath()
        tick.moveToPoint_((6, 10))
        tick.lineToPoint_((9, 7))
        tick.lineToPoint_((14, 13.5))
        tick.setLineWidth_(2)
        NIGHT.setStroke()
        tick.stroke()
    else:
        colour("9ff5ea", 0.4).setStroke()
        square.stroke()
    image.unlockFocus()
    return image


def checkbox(title, target, action, frame, on):
    b = NSButton.checkboxWithTitle_target_action_(title, target, action)
    b.setImage_(tick_image(False))
    b.setAlternateImage_(tick_image(True))
    b.setFrame_(frame)
    b.setState_(1 if on else 0)
    return b


class Orb(NSView):
    """Core himself, drawn for this small size so he stays sharp."""
    def drawRect_(self, _rect):
        try:  # an error inside drawing would crash the whole app
            self._draw(self.bounds().size.width / 2)
        except Exception as exc:
            print(f"  orb draw failed: {exc}")

    @objc.python_method
    def _draw(self, half):
        middle = NSMakePoint(half, half)
        glow = NSGradient.alloc().initWithStartingColor_endingColor_(colour("9ff5ea", 0.42), colour("9ff5ea", 0))
        glow.drawFromCenter_radius_toCenter_radius_options_(middle, 0, middle, half, 0)
        ball, dots = half * 0.6, 74
        for i in range(dots):  # dots spread evenly over a ball, only the near side shows
            up = 1 - 2 * (i + 0.5) / dots
            turn, out = i * 2.399963, math.sqrt(1 - up * up)
            x, y, near = out * math.cos(turn), up, out * math.sin(turn)
            y, near = y * 0.9 - near * 0.436, y * 0.436 + near * 0.9  # tipped towards you a little
            if near < 0.05:
                continue
            size = half * (0.032 + 0.036 * near)
            MINT.blendedColorWithFraction_ofColor_(near ** 3 * 0.6, NSColor.whiteColor()).colorWithAlphaComponent_(0.4 + 0.6 * near).setFill()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(half + x * ball - size, half + y * ball - size, size * 2, size * 2)).fill()
        for start, end, away, thick, shade in ((125, 218, 0.8, 0.07, MINT), (-55, 30, 0.8, 0.07, NSColor.whiteColor()),
                                               (85, 150, 0.95, 0.035, colour("9ff5ea", 0.7)), (-105, -20, 0.95, 0.035, colour("9ff5ea", 0.7))):
            ring = NSBezierPath.bezierPath()
            ring.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_(middle, half * away, start, end)
            ring.setLineWidth_(half * thick)
            ring.setLineCapStyle_(1)  # round ends
            shade.setStroke()
            ring.stroke()


class InfoButton(NSButton):
    """A little circle with an i. Click it for the longer explanation, click away to close it."""
    def show_(self, _sender):
        if self.popover.isShown():
            self.popover.close()
        elif time.time() - self.closed > 0.3:  # the same click may have just closed it
            self.popover.showRelativeToRect_ofView_preferredEdge_(self.bounds(), self, 1)  # below it

    def popoverDidClose_(self, _note):
        self.closed = time.time()


def info(text, x, y, wide=380):
    b = InfoButton.alloc().initWithFrame_(NSMakeRect(x, y, 22, 22))
    b.setImage_(NSImage.imageWithSystemSymbolName_accessibilityDescription_("info.circle", "More about this"))
    b.setTitle_("")
    b.setImagePosition_(1)  # only the picture
    b.setBordered_(False)
    b.setContentTintColor_(colour("9ff5ea", 0.75))
    b.setTarget_(b)
    b.setAction_("show:")
    words = NSTextField.wrappingLabelWithString_(text)
    words.setFont_(NSFont.systemFontOfSize_(13))
    tall = words.cell().cellSizeForBounds_(NSMakeRect(0, 0, wide - 32, 2000)).height
    words.setFrame_(NSMakeRect(16, 14, wide - 32, tall))
    page = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, wide, tall + 28))
    page.addSubview_(words)
    holder = NSViewController.alloc().init()
    holder.setView_(page)
    b.popover, b.closed = NSPopover.alloc().init(), 0
    b.popover.setDelegate_(b)
    b.popover.setContentViewController_(holder)
    b.popover.setContentSize_(page.frame().size)
    b.popover.setBehavior_(1)  # closes when you click anywhere else
    b.popover.setAppearance_(DARK)
    return b
