"""The glowing ring that flies from Core to whatever he's about to click."""
from AppKit import NSColor, NSMakeRect, NSScreen, NSView
from Quartz import (
    CABasicAnimation,
    CAKeyframeAnimation,
    CAMediaTimingFunction,
    CAShapeLayer,
    CATransaction,
    CGPathCreateWithRoundedRect,
    CGRectMake,
)

from character import make_panel

FLY, PAD = 0.45, 6
GLOW = NSColor.colorWithSRGBRed_green_blue_alpha_(0.62, 0.96, 0.92, 1)


def outline(x, y, w, h):
    corner = min(10, w / 2, h / 2)
    return CGPathCreateWithRoundedRect(CGRectMake(x, y, w, h), corner, corner, None)


class Halo:
    def __init__(self, home):
        """home() is the middle of Core on screen, where the ring sets off from."""
        self.home, self.panel, self.ring, self.at = home, None, None, None

    def _open(self, screen):
        frame = screen.frame()
        if not self.panel:
            self.panel = make_panel(frame.size.width, frame.size.height)
            self.panel.setIgnoresMouseEvents_(True)
            view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, frame.size.width, frame.size.height))
            view.setWantsLayer_(True)
            self.panel.setContentView_(view)
            self.ring = CAShapeLayer.layer()
            self.ring.setFillColor_(GLOW.colorWithAlphaComponent_(0.10).CGColor())
            self.ring.setStrokeColor_(GLOW.CGColor())
            self.ring.setLineWidth_(3)
            self.ring.setShadowColor_(GLOW.CGColor())
            self.ring.setShadowOpacity_(0.95)
            self.ring.setShadowRadius_(9)
            self.ring.setShadowOffset_((0, 0))
            self.ring.setOpacity_(0)
            view.layer().addSublayer_(self.ring)
        self.panel.setFrame_display_(frame, True)  # one whole screen, macOS moves windows that cross onto another
        self.panel.orderFrontRegardless()
        return frame.origin.x, frame.origin.y

    def point(self, rect, pressed):
        """rect is x, y, width, height measured from the top left of the main screen, or None to fade away. Main thread only."""
        if not rect:
            if self.at:
                self.at = None
                self._set("opacity", 0, 0.35)
            return
        x, y, w, h = rect
        y = NSScreen.screens()[0].frame().size.height - y - h
        middle = (x + w / 2, y + h / 2)
        inside = lambda f: f.origin.x <= middle[0] < f.origin.x + f.size.width and f.origin.y <= middle[1] < f.origin.y + f.size.height
        screen = next((s for s in NSScreen.screens() if inside(s.frame())), None)
        if not screen:
            return
        left, bottom = self._open(screen)
        box = (x - left - PAD, y - bottom - PAD, w + 2 * PAD, h + 2 * PAD)
        if pressed:
            pulse = CAKeyframeAnimation.animationWithKeyPath_("lineWidth")
            pulse.setValues_([3, 9, 3])
            pulse.setDuration_(0.3)
            self.ring.addAnimation_forKey_(pulse, "pulse")
            return
        if not self.at:
            hx, hy = self.home() or middle
            self._place(outline(hx - left - 26, hy - bottom - 26, 52, 52))
        self.at = box
        self._set("path", outline(*box), FLY)
        self._set("opacity", 1, 0.12)

    def _place(self, path):
        CATransaction.begin()
        CATransaction.setDisableActions_(True)
        self.ring.setPath_(path)
        CATransaction.commit()

    def _set(self, key, value, seconds):
        shown = self.ring.presentationLayer() or self.ring  # carry on from wherever it is now
        move = CABasicAnimation.animationWithKeyPath_(key)
        move.setFromValue_(self.ring.path() if key == "path" and self.ring.opacity() == 0 else shown.valueForKey_(key))
        move.setToValue_(value)
        move.setDuration_(seconds)
        move.setTimingFunction_(CAMediaTimingFunction.functionWithControlPoints____(0.3, 0, 0.15, 1))
        CATransaction.begin()
        CATransaction.setDisableActions_(True)
        self.ring.setValue_forKey_(value, key)
        CATransaction.commit()
        self.ring.addAnimation_forKey_(move, key)
