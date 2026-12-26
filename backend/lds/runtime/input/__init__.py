"""Standard input events sent through the browser runtime: instant (plain_events) or with a person's timing
(natural_events, the agent tools' default: human input)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import random
import secrets
import string
from dataclasses import asdict, dataclass
from typing import Any, Literal, Protocol

from lds.core.errors import LdsError
from lds.runtime.browser import emulation, isolated
from lds.runtime.browser.cdp import CdpError
from lds.services import chrome_ranges

Event = dict[str, Any]
Action = dict[str, Any]

MOUSE_EVENTS = {"mouseMoved", "mousePressed", "mouseReleased", "mouseWheel"}
KEY_EVENTS = {"keyDown", "keyUp", "char"}
TOUCH_EVENTS = {"touchStart", "touchMove", "touchEnd"}
# When a new page takes input: at its first paint on the screen (the paint timing entry comes with the frame's
# presentation) or, for a page that paints nothing, after 600 ms of frames: Chromium holds a page's commits back for at
# most 500 ms but ends that only in a frame, and there is none while its GPU process still starts. 10 s at most; a
# hidden page draws nothing. In LDS's isolated world, which the page cannot see.
FIRST_PAINT_S = 10
FIRST_PAINT_JS = (
    "document.hidden ? 0 : globalThis.ldsFirstPaint ??= new Promise((done) => { let start, over; "
    "const end = (painted) => { over = true; done(painted); }; "
    "const frame = (t) => { if (over) return; start ??= t; t - start > 600 ? end(0) : requestAnimationFrame(frame); }; "
    "requestAnimationFrame(frame); new PerformanceObserver(() => end(1)).observe({type: 'paint', buffered: true}); "
    "document.addEventListener('visibilitychange', () => end(0), {once: true}); "
    f"setTimeout(() => end(0), {FIRST_PAINT_S * 1000}); }})"
)
MOUSE_FORCE = 0.5  # a real mouse's pressure with a button down; CDP's default force 0 gives pointerdown.pressure 0
MODIFIERS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}  # CDP's modifiers bits
SWIPE_STEPS = 10
SWIPE_MS = 250
BUTTONS = {"left": 1, "right": 2, "middle": 4}  # MouseEvent.buttons of the pressed button
Mode = Literal["natural", "instant"]


class Sink(Protocol):
    async def play(self, target_id: str | None, events: list[Event]) -> dict[str, Any]: ...


# The US layout: character -> (KeyboardEvent.code, windowsVirtualKeyCode, with Shift)
US: dict[str, tuple[str, int, bool]] = {" ": ("Space", 32, False)}
for _c in string.ascii_lowercase:
    US[_c], US[_c.upper()] = (f"Key{_c.upper()}", ord(_c.upper()), False), (f"Key{_c.upper()}", ord(_c.upper()), True)
for _i, _s in enumerate(")!@#$%^&*("):
    US[str(_i)], US[_s] = (f"Digit{_i}", 48 + _i, False), (f"Digit{_i}", 48 + _i, True)
for _c, _s, _code, _vk in (
    ("-", "_", "Minus", 189),
    ("=", "+", "Equal", 187),
    ("[", "{", "BracketLeft", 219),
    ("]", "}", "BracketRight", 221),
    ("\\", "|", "Backslash", 220),
    (";", ":", "Semicolon", 186),
    ("'", '"', "Quote", 222),
    (",", "<", "Comma", 188),
    (".", ">", "Period", 190),
    ("/", "?", "Slash", 191),
    ("`", "~", "Backquote", 192),
):
    US[_c], US[_s] = (_code, _vk, False), (_code, _vk, True)
# Named keys: key -> (code, windowsVirtualKeyCode, text)
NAMED: dict[str, tuple[str, int, str]] = {
    "Enter": ("Enter", 13, "\r"),
    "Tab": ("Tab", 9, ""),
    "Backspace": ("Backspace", 8, ""),
    "Escape": ("Escape", 27, ""),
    "Delete": ("Delete", 46, ""),
    "Home": ("Home", 36, ""),
    "End": ("End", 35, ""),
    "PageUp": ("PageUp", 33, ""),
    "PageDown": ("PageDown", 34, ""),
    "ArrowLeft": ("ArrowLeft", 37, ""),
    "ArrowUp": ("ArrowUp", 38, ""),
    "ArrowRight": ("ArrowRight", 39, ""),
    "ArrowDown": ("ArrowDown", 40, ""),
    **{m: (f"{m}Left", vk, "") for m, vk in (("Alt", 18), ("Control", 17), ("Meta", 91), ("Shift", 16))},
}


def touch_profile(host: Any) -> bool:
    """The one rule of a touch profile: a phone (env mobile) with touch, as emulation._touch decides for launch. There
    patch 0042 turns mouse events into the profile's finger."""
    return bool(host.env.mobile and host.env.touch is not False)


CODE_VK = {code: vk for code, vk, _shift in US.values()}


def _key(key: str, layout: dict[str, tuple[str, bool]] | None = None) -> tuple[str, list[str], str, int, str, bool]:
    """(name, modifiers, code, windowsVirtualKeyCode, text, Shift) of a key, a character or a NAMED key, with modifiers
    ("Control+a", "Shift+Tab"). layout: {character: (code, Shift)} of the profile's keyboard, before the US
    layout; a capital it lacks is its small letter's key with Shift."""
    name = "+" if key == "+" or key.endswith("++") else key.rsplit("+", 1)[-1]
    mods = [m for m in key[: len(key) - len(name)].split("+") if m]
    if any(m not in MODIFIERS for m in mods) or not (name in NAMED or len(name) == 1):
        raise LdsError("bad_key", f"{key!r}: a key name or one character, modifiers Alt, Control, Meta, Shift and +")
    if name in NAMED:
        code, vk, text = NAMED[name]
        return name, mods, code, vk, text, False
    if layout and (name in layout or name.lower() in layout):
        code, shift = layout[name] if name in layout else (layout[name.lower()][0], True)
        vk = ord(name.upper()) if name.isascii() and name.isalnum() else CODE_VK.get(code, 0)
        return name, mods, code, vk, name, shift
    if name in US:
        code, vk, shift = US[name]
        return name, mods, code, vk, name, shift
    return name, mods, "", 0, name, False  # beyond the US layout: the character only


def _keys(key: str, at: float) -> list[Event]:
    """keyDown and keyUp of one key (_key), its modifiers held in the events' modifiers bits."""
    name, mods, code, vk, text, shift = _key(key)
    bits = sum(MODIFIERS[m] for m in mods) | (MODIFIERS["Shift"] if shift else 0)
    up: Event = {"type": "keyUp", "at": at, "key": name, "modifiers": bits}
    if code:
        up |= {"code": code, "windowsVirtualKeyCode": vk}
    if bits & (MODIFIERS["Alt"] | MODIFIERS["Control"] | MODIFIERS["Meta"]):
        text = ""  # a shortcut types nothing
    return [{**up, "type": "keyDown", **({"text": text, "unmodifiedText": text} if text else {})}, up]


def _xy(a: Action) -> tuple[float, float]:
    return float(a.get("x", 0)), float(a.get("y", 0))


def _count(a: Action) -> int:
    """Clicks of a click action: count (1-3; dblclick 2) of button (left, middle, right)."""
    n = 2 if a.get("do") == "dblclick" else int(a.get("count", 1))
    if not 1 <= n <= 3 or a.get("button", "left") not in BUTTONS:
        raise LdsError("bad_action", "a click is 1-3 clicks of the left, middle or right button")
    return n


def plain_events(actions: list[Action], touch: bool) -> list[Event]:
    """The events of actions without human timing: a click is a move, a press and a release (no move on a touch
    profile, where a finger does not hover); typing is keyDown/keyUp per character with key, text and the US code,
    never Input.insertText (it would bypass patch 0043's soft keyboard). On a touch profile taps and swipes are mouse
    events too: patch 0042 makes them the profile's finger, with its radius and force (Input.dispatchTouchEvent would
    give radius and force 1)."""
    out: list[Event] = []
    t = 0.0

    def mouse(kind: str, x: float, y: float, **kw: Any) -> None:
        out.append({"type": kind, "at": t, "x": x, "y": y, **kw})

    for a in actions:
        do = a.get("do")
        if do in {"move", "click", "dblclick", "tap"} and not touch:
            mouse("mouseMoved", *_xy(a), button="none", buttons=0)
        if do in {"click", "tap", "dblclick"}:
            button = str(a.get("button", "left"))
            for n in range(1, _count(a) + 1):
                mouse("mousePressed", *_xy(a), button=button, buttons=BUTTONS[button], clickCount=n)
                mouse("mouseReleased", *_xy(a), button=button, buttons=0, clickCount=n)
        elif do == "type":
            for ch in str(a.get("text", "")):
                out.extend(_keys("Enter" if ch == "\n" else ch, t))
        elif do == "key":
            out.extend(_keys(str(a.get("key", "")), t))
        elif do == "scroll":
            mouse("mouseWheel", *_xy(a), deltaX=float(a.get("dx", 0)), deltaY=float(a.get("dy", 0)))
        elif do == "swipe":
            if not isinstance(to := a.get("to"), list | tuple) or len(to) != 2:
                raise LdsError("bad_action", "a swipe needs to: [x, y]")
            (x0, y0), (x1, y1) = _xy(a), (float(to[0]), float(to[1]))
            ms = float(a.get("ms", SWIPE_MS))
            mouse("mousePressed", x0, y0, button="left", buttons=1, clickCount=1)
            for i in range(1, SWIPE_STEPS + 1):
                t += ms / 1000 / SWIPE_STEPS
                f = i / SWIPE_STEPS
                mouse("mouseMoved", x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, button="left", buttons=1)
            mouse("mouseReleased", x1, y1, button="left", buttons=0, clickCount=1)
        elif do == "wait":
            t += float(a.get("ms", 0)) / 1000
        elif do != "move":
            raise LdsError("bad_action", f"unknown input action {do!r}")
    return out


# ---- natural input: a person's motor profile per device class --------------------------------------------------------
# Each value of a class is drawn per profile from (low, high) by its seed (motor_profile). Sources:
# wpm: Dhakal et al., CHI 2018 (136 million keystrokes on physical keyboards: mean 51.6 WPM, SD 20.2) and Palin et al.,
# MobileHCI 2019 (37,000 volunteers on phones: mean 36.2 WPM, SD 13.2), about the mean +- 0.8 SD.
# fitts_a (s), fitts_b (s/bit) of MT = a + b log2(D/W + 1) (Shannon form, MacKenzie 1992), b = 1 / throughput: a mouse
# 3.7-4.9 bit/s (Soukoreff & MacKenzie 2004), a touchpad 2.9 bit/s (MacKenzie, Kauppinen & Silfverberg 2001), a finger
# on a touch screen 6-9 bit/s (MacKenzie 2015). hz: a USB mouse's 125 Hz reports; macOS and Chrome on Android deliver
# trackpad and touch moves once a frame (60 Hz). press_ms, key_hold_ms, dbl_gap_ms (release to the next press of a
# double click) and curve (a path's sideways bend per px of its length): plausible class values, not measurements.
MOTOR_RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "pc": {"wpm": (35, 70), "fitts_a": (0.05, 0.15), "fitts_b": (0.2, 0.27), "hz": (125, 125), "press_ms": (70, 130),
           "key_hold_ms": (80, 125), "dbl_gap_ms": (70, 150), "curve": (0.03, 0.1)},
    "mac": {"wpm": (35, 70), "fitts_a": (0.05, 0.15), "fitts_b": (0.3, 0.4), "hz": (60, 60), "press_ms": (80, 150),
            "key_hold_ms": (80, 125), "dbl_gap_ms": (80, 160), "curve": (0.01, 0.04)},
    "phone": {"wpm": (25, 45), "fitts_a": (0.08, 0.16), "fitts_b": (0.11, 0.16), "hz": (60, 60),
              "press_ms": (60, 130), "key_hold_ms": (55, 100), "dbl_gap_ms": (80, 160), "curve": (0, 0)},
}  # fmt: skip
MOTOR_RANGES["tablet"] = MOTOR_RANGES["phone"]
NATURAL_MAX_S = 90.0  # the longest natural plan of one call: the server waits 45 s more (agent_tools.call_timeout)
SMALL_TARGET = 24.0  # px: a narrower target gets an undershoot and a corrective submovement (Meyer et al. 1988)
DEFAULT_W = 24.0  # px: Fitts' target width of an xy target
SWIPE_MAX = 300.0  # px a finger drags at most per swipe of a scroll, as the live view's (screencast.Swipe)
KEY_SIGMA = 0.35  # spread of the log-normal intervals between keys
LEFT_HAND = {"Backquote", *(f"Digit{i}" for i in range(1, 6)), *(f"Key{c}" for c in "QWERTASDFGZXCVB")}


@dataclass(frozen=True)
class Motor:
    """A profile's motor parameters (MOTOR_RANGES); seed keys the random draws of every action."""

    seed: str
    wpm: float
    fitts_a: float
    fitts_b: float
    hz: float
    press_ms: float
    key_hold_ms: float
    dbl_gap_ms: float
    curve: float
    notch: float  # px a wheel notch scrolls (patch 0049's rule: 100 on Windows, else this host's 120)


def device_class(env: Any) -> str:
    """phone, tablet (a phone OS on a screen of 600 CSS px or more on its short side: Android's sw600dp), mac (a Mac
    and its trackpad) or pc (a mouse)."""
    os_name = chrome_ranges.target_os(env)
    if env.mobile or os_name in {"android", "ios"}:
        return "tablet" if env.screen and min(env.screen.width, env.screen.height) >= 600 else "phone"
    return "mac" if os_name == "macos" else "pc"


def motor_profile(env: Any, speed: float | None = None) -> Motor:
    """The profile's motor parameters: drawn from its noise seed (salt "motor", as emulation's sensor tilt), the same at
    every launch and different between profiles; speed (automation.input_speed) scales typing and pointing."""
    digest = hashlib.sha256(f"{env.noise_seed or ''}:motor".encode()).hexdigest()
    rng = random.Random(digest)
    v = {k: rng.uniform(lo, hi) for k, (lo, hi) in MOTOR_RANGES[device_class(env)].items()}
    s = speed or 1.0
    v.update(wpm=v["wpm"] * s, fitts_a=v["fitts_a"] / s, fitts_b=v["fitts_b"] / s)
    wheel = emulation.wheel_delta(env)
    return Motor(seed=digest[:32], notch=float(wheel) if isinstance(wheel, int) else 120.0, **v)


def motor_summary(env: Any, speed: float | None = None) -> dict[str, Any]:
    """The motor profile as the profile editor shows it, without its seed."""
    m = {k: round(v, 3) for k, v in asdict(motor_profile(env, speed)).items() if k != "seed"}
    return {"device": device_class(env), "speed": speed or 1.0, **m}


def _ln(rng: random.Random, median: float, sigma: float, lo: float, hi: float) -> float:
    """A log-normal draw around median, kept within [lo, hi]."""
    return min(hi, max(lo, median * math.exp(rng.gauss(0, sigma))))


def _mj(tau: float) -> float:
    """The minimum-jerk position profile (Flash & Hogan 1985): 0 at 0, 1 at 1, still at both ends."""
    return tau**3 * (10 - 15 * tau + 6 * tau**2)


def fitts_s(motor: Motor, distance: float, width: float) -> float:
    return motor.fitts_a + motor.fitts_b * math.log2(distance / max(width, 1.0) + 1)


class _Plan:
    """natural_events' state: the events so far, the time t (s) and the pointer's position."""

    def __init__(
        self,
        device: str,
        motor: Motor,
        touch: bool,
        start: tuple[float, float] | None,
        where: dict[str, tuple[str, bool]],
    ) -> None:
        self.motor, self.touch, self.pos, self.where = motor, touch, start, where
        self.finger = device in {"phone", "tablet"}
        self.glide = not self.finger and not touch  # a cursor travels on screen; a finger lifts
        self.trackpad = device == "mac"
        self.out: list[Event] = []
        self.t = 0.0
        self.rng = random.Random(0)

    def ev(self, kind: str, at: float | None = None, **kw: Any) -> None:
        self.out.append({"type": kind, "at": round(self.t if at is None else at, 4), **kw})

    def path(self, end: tuple[float, float], dur: float, buttons: int = 0, fling: bool = False) -> None:
        """A minimum-jerk movement from pos to end in dur s, bent sideways by up to motor.curve of its length and
        sampled at motor.hz: inner samples on whole pixels, the last exactly at end. fling: it ends moving."""
        assert self.pos is not None
        (x0, y0), (x1, y1) = self.pos, end
        dx, dy = x1 - x0, y1 - y0
        bend = self.rng.uniform(-1, 1) * self.motor.curve
        n = max(3 if fling else 2, math.ceil(dur * self.motor.hz))
        last: tuple[float, float] | None = None
        for k in range(1, n + 1):
            s = _mj(0.8 * k / n) / _mj(0.8) if fling else _mj(k / n)
            off = bend * math.sin(math.pi * s)
            p = (x1, y1) if k == n else (round(x0 + dx * s - dy * off), round(y0 + dy * s + dx * off))
            if p != last:  # a mouse reports no move of zero pixels
                button = "left" if buttons else "none"
                self.ev("mouseMoved", self.t + dur * k / n, x=p[0], y=p[1], button=button, buttons=buttons)
            last = p
        self.t += dur
        self.pos = end

    def travel(self, x: float, y: float, w: float = DEFAULT_W) -> None:
        """The pointer to (x, y) in Fitts' time: a cursor's path, a finger's unseen travel (a pause)."""
        if self.pos is None:  # the run's first input: the pointer rests 200-500 px away
            angle, d = self.rng.uniform(0, 2 * math.pi), self.rng.uniform(200, 500)
            self.pos = (abs(x + d * math.cos(angle)), abs(y + d * math.sin(angle)))  # mirrored into the page
        x0, y0 = self.pos
        d = math.hypot(x - x0, y - y0)
        mt = fitts_s(self.motor, d, w) * _ln(self.rng, 1, 0.1, 0.8, 1.25)
        if not self.glide:
            self.t += mt
            if not self.touch:  # a tablet without patch 0042's finger: a mouse that only hovers where it presses
                self.ev("mouseMoved", x=x, y=y, button="none", buttons=0)
        elif d >= 1 and w < SMALL_TARGET and d > 3 * w:
            ux, uy = (x - x0) / d, (y - y0) / d
            short, side = self.rng.uniform(0.02, 0.07) * d, self.rng.gauss(0, w / 3)
            self.path((x - ux * short - uy * side, y - uy * short + ux * side), 0.8 * mt)
            self.t += self.rng.uniform(0.03, 0.08)
            self.path((x, y), max(0.08, 0.2 * mt))
        elif d >= 1:
            self.path((x, y), mt)
        self.pos = (x, y)

    def settle(self) -> None:
        """The pause between arriving and pressing."""
        self.t += self.rng.uniform(0.05, 0.15) if self.glide else self.rng.uniform(0.02, 0.06)

    def click(self, a: Action) -> None:
        x, y = _xy(a)
        button, count = str(a.get("button", "left")), _count(a)
        self.travel(x, y, float(a.get("w") or DEFAULT_W))
        self.settle()
        for n in range(1, count + 1):
            self.ev("mousePressed", x=x, y=y, button=button, buttons=BUTTONS[button], clickCount=n)
            self.t += _ln(self.rng, self.motor.press_ms / 1000, 0.25, 0.03, 0.3)
            self.ev("mouseReleased", x=x, y=y, button=button, buttons=0, clickCount=n)
            if n < count:
                self.t += _ln(self.rng, self.motor.dbl_gap_ms / 1000, 0.2, 0.04, 0.3)

    def key(self, kind: str, at: float, name: str, code: str, vk: int, bits: int, text: str = "", **kw: Any) -> None:
        extra = {"code": code, "windowsVirtualKeyCode": vk} if code else {}
        if text and kind == "keyDown":
            extra |= {"text": text, "unmodifiedText": text}
        self.ev(kind, at, key=name, modifiers=bits, **extra, **kw)

    def shift(self, kind: str, at: float, side: str) -> None:
        bits = MODIFIERS["Shift"] if kind == "keyDown" else 0
        self.key(kind, at, "Shift", side, 16, bits, location=2 if side == "ShiftRight" else 1)

    def hold(self) -> float:
        return _ln(self.rng, self.motor.key_hold_ms / 1000, 0.25, 0.03, 0.3)

    def typing(self, names: list[str]) -> None:
        """Keys one after another: log-normal intervals around motor.wpm, longer before a word and after a sentence or a
        line; holds may overlap (rollover), a key is never down twice; Shift held around capitals and symbols, on the
        other hand's side; a soft keyboard (finger) takes its Shift or symbols key's time instead."""
        iki = 60 / (self.motor.wpm * 5) / 1.1  # mean interval inside a word: word starts take longer
        median = iki * math.exp(-(KEY_SIGMA**2) / 2)
        up: dict[str, float] = {}
        shift: str | None = None
        down = last_up = self.t
        for j, raw in enumerate(names):
            name, _mods, code, vk, text, caps = _key(raw, self.where)
            if j:
                gap = _ln(self.rng, median, KEY_SIGMA, 0.3 * median, 4 * median)
                prev = names[j - 1]
                if prev in {" ", "Enter"}:
                    gap *= self.rng.uniform(1.2, 1.8)
                if prev == "Enter" or (prev == " " and j > 1 and names[j - 2] in {".", "!", "?"}):
                    gap += self.rng.uniform(0.3, 0.9)
                self.t = down + gap
            if caps and self.finger:
                self.t += self.rng.uniform(0.6, 1.0) * iki
            elif shift and not caps:
                at = last_up + self.rng.uniform(0.01, 0.05)
                self.shift("keyUp", at, shift)
                self.t, shift = max(self.t, at + self.rng.uniform(0.01, 0.04)), None
            elif caps and not shift:
                shift = "ShiftRight" if code in LEFT_HAND else "ShiftLeft"
                self.shift("keyDown", self.t, shift)
                self.t += self.rng.uniform(0.04, 0.11)
            if code:
                self.t = max(self.t, up.get(code, -1.0) + 0.02)
            bits = MODIFIERS["Shift"] if caps else 0
            self.key("keyDown", self.t, name, code, vk, bits, text)
            down, up[code] = self.t, self.t + self.hold()
            self.key("keyUp", up[code], name, code, vk, bits)
            last_up = max(last_up, up[code])
        end = last_up
        if shift:
            end = last_up + self.rng.uniform(0.01, 0.05)
            self.shift("keyUp", end, shift)
        self.t = max(self.t, end)

    def press(self, key: str) -> None:
        """One key: its modifiers pressed first, in order, and released after it, in reverse."""
        name, mods, code, vk, text, caps = _key(key, self.where)
        if not mods:
            self.typing([key])
            return
        bits = 0
        for m in mods:
            bits |= MODIFIERS[m]
            self.key("keyDown", self.t, m, NAMED[m][0], NAMED[m][1], bits, location=1)
            self.t += self.rng.uniform(0.04, 0.1)
        bits |= MODIFIERS["Shift"] if caps else 0
        if bits & (MODIFIERS["Alt"] | MODIFIERS["Control"] | MODIFIERS["Meta"]):
            text = ""  # a shortcut types nothing
        self.key("keyDown", self.t, name, code, vk, bits, text)
        self.t += self.hold()
        self.key("keyUp", self.t, name, code, vk, bits)
        for m in reversed(mods):
            self.t += self.rng.uniform(0.02, 0.08)
            bits &= ~MODIFIERS[m]
            self.key("keyUp", self.t, m, NAMED[m][0], NAMED[m][1], bits, location=1)

    def scroll(self, a: Action) -> None:
        """A finger's drags on a touch profile; else the pointer goes there and scrolls: a Mac's trackpad, a wheel."""
        (x, y), dx, dy = _xy(a), float(a.get("dx", 0)), float(a.get("dy", 0))
        if self.touch:
            while abs(dx) >= 0.5 or abs(dy) >= 0.5:  # drags against the scroll, at most SWIPE_MAX each
                sx, sy = (max(-SWIPE_MAX, min(SWIPE_MAX, v)) for v in (dx, dy))
                x0, y0 = max(0.0, x + sx / 2), max(0.0, y + sy / 2)
                self.travel(x0, y0)
                self.ev("mousePressed", x=x0, y=y0, button="left", buttons=1, clickCount=1)
                self.path((max(0.0, x0 - sx), max(0.0, y0 - sy)), self.rng.uniform(0.25, 0.45), buttons=1)
                self.t += self.rng.uniform(0.06, 0.12)  # the finger rests before it lifts: no fling
                assert self.pos is not None
                self.ev("mouseReleased", x=self.pos[0], y=self.pos[1], button="left", buttons=0, clickCount=1)
                dx, dy = dx - sx, dy - sy
            return
        self.travel(x, y)
        self.settle()
        if self.trackpad:  # two-finger swipes of 500-900 px: deltas rise, then decay (macOS's momentum)
            parts = math.ceil(math.hypot(dx, dy) / self.rng.uniform(500, 900))
            done = 0.0
            for p in range(parts):
                if p:
                    self.t += self.rng.uniform(0.1, 0.25)
                r = self.rng.uniform(2.5, 4.5)
                w = [(k / r) * math.exp(1 - k / r) for k in range(1, round(self.rng.uniform(0.5, 0.9) * self.motor.hz))]
                acc = 0.0
                for k, wk in enumerate(w, 1):
                    acc += wk
                    f = 1.0 if (p == parts - 1 and k == len(w)) else (p + acc / sum(w)) / parts
                    self.ev("mouseWheel", self.t + k / self.motor.hz, x=x, y=y, deltaX=dx * (f - done),
                            deltaY=dy * (f - done))  # fmt: skip
                    done = f
                self.t += len(w) / self.motor.hz
            return
        for field, delta in (("deltaY", dy), ("deltaX", dx)):  # whole notches, in rolls of 3-6 of the finger
            n, roll = round(abs(delta) / self.motor.notch) or (1 if delta else 0), 0
            for i in range(n):
                if roll == 0:
                    self.t += self.rng.uniform(0.15, 0.35) if i else 0.0
                    roll = self.rng.randint(3, 6)
                else:
                    self.t += _ln(self.rng, 0.04, 0.35, 0.015, 0.12)
                roll -= 1
                self.ev(
                    "mouseWheel",
                    x=x,
                    y=y,
                    **{"deltaX": 0.0, "deltaY": 0.0, field: math.copysign(self.motor.notch, delta)},
                )

    def swipe(self, a: Action) -> None:
        """A flick from (x, y) to `to`: the finger lifts while it moves, so the page flings on."""
        if not isinstance(to := a.get("to"), list | tuple) or len(to) != 2:
            raise LdsError("bad_action", "a swipe needs to: [x, y]")
        (x0, y0), end = _xy(a), (float(to[0]), float(to[1]))
        self.travel(x0, y0)
        self.settle()
        self.ev("mousePressed", x=x0, y=y0, button="left", buttons=1, clickCount=1)
        self.path(end, float(a["ms"]) / 1000 if "ms" in a else self.rng.uniform(0.12, 0.25), buttons=1, fling=True)
        self.ev("mouseReleased", x=end[0], y=end[1], button="left", buttons=0, clickCount=1)


def natural_events(
    actions: list[Action],
    device_class: str,
    motor: Motor,
    *,
    touch: bool = False,
    start: tuple[float, float] | None = None,
    nonce: int | str = 0,
    layout: dict[str, str] | None = None,
    shifted: dict[str, str] | None = None,
) -> list[Event]:
    """The events of actions with a person's timing (`at`: s from the start), the same for the same (motor.seed,
    nonce, action and its index). The device class sets the motor: a cursor (pc, mac) travels a minimum-jerk path in
    Fitts' time to the target (w: its width in px), a finger (phone, tablet) has no path, only its travel's time; then
    press and release with the profile's hold (_Plan). Event types are plain_events': touch (patch 0042) gets mouse
    events that become the profile's finger. layout: the profile's {code: key} for KeyboardEvent.code, shifted
    its {code: key with Shift} (AZERTY's digits); a character on neither is typed as on a US keyboard."""
    # shortcut: no AltGr level (AZERTY's @ goes as US Shift+Digit2), add it with AltGr's events on each OS
    where = {k: (c, True) for c, k in (shifted or {}).items()} | {
        k: (c, False) for c, k in (layout or {}).items() if len(k) == 1
    }
    plan = _Plan(device_class, motor, touch, start, where)
    for i, a in enumerate(actions):
        key = f"{motor.seed}:{nonce}:{i}:{json.dumps(a, sort_keys=True, default=str)}"
        plan.rng = random.Random(hashlib.sha256(key.encode()).digest())
        do = a.get("do")
        if do in {"click", "dblclick", "tap"}:
            plan.click(a)
        elif do == "move":
            plan.travel(*_xy(a), float(a.get("w") or DEFAULT_W))
        elif do == "type":
            plan.typing(["Enter" if ch == "\n" else ch for ch in str(a.get("text", ""))])
        elif do == "key":
            plan.press(str(a.get("key", "")))
        elif do == "scroll":
            plan.scroll(a)
        elif do == "swipe":
            plan.swipe(a)
        elif do == "wait":
            plan.t += float(a.get("ms", 0)) / 1000
        else:
            raise LdsError("bad_action", f"unknown input action {do!r}")
    return sorted(plan.out, key=lambda e: float(e["at"]))  # stable: rollover puts a key down before the last one's up


class CdpSink:
    """Plays events at their deadlines through CDP Input on LDS's own page session. A desktop mouse event without force
    gets MOUSE_FORCE; never on a touch profile, where patch 0042 sets the finger's force. Events at 0 go one after the
    other's answer (instant input, as before); a timed event does not wait for the last one's: Chromium answers a
    mouse move at its next frame, so waiting would push every later event (a press's release) behind its time. The
    pipe keeps their order; play returns when all are answered."""

    def __init__(self, host: Any) -> None:
        self.host = host

    async def play(self, target_id: str | None, events: list[Event]) -> dict[str, Any]:
        found = self.host.supervisor.page_session(target_id) if self.host.supervisor else None
        if found is None:
            raise LdsError("no_page", "no page to send input to", status=404)
        _target, session = found
        touch = touch_profile(self.host)
        # Until the page's first frame Chromium drops every input but mouse moves; a tap loses its touches (Windows:
        # most taps right after a load).
        if any(ev.get("type") != "mouseMoved" for ev in events):
            with contextlib.suppress(LdsError, CdpError, TimeoutError):
                await isolated.evaluate(self.host.cdp, session, FIRST_PAINT_JS, timeout=FIRST_PAINT_S + 2)
        loop = asyncio.get_running_loop()
        start = loop.time()
        timed: list[asyncio.Task[dict[str, Any]]] = []
        for ev in events:
            if (delay := start + float(ev.get("at", 0)) - loop.time()) > 0:
                await asyncio.sleep(delay)
            params = {k: v for k, v in ev.items() if k != "at"}
            kind = params.get("type")
            if kind in MOUSE_EVENTS:
                method = "Input.dispatchMouseEvent"
                if not touch:
                    params.setdefault("force", MOUSE_FORCE)
            elif kind in KEY_EVENTS:
                method = "Input.dispatchKeyEvent"
                if kind == "keyDown" and not params.get("text"):
                    params["type"] = "rawKeyDown"  # CDP's keydown of a key that types nothing (Tab, arrows, shortcuts)
            elif kind in TOUCH_EVENTS:
                method = "Input.dispatchTouchEvent"
            else:
                raise LdsError("bad_event", f"unknown input event {kind!r}")
            sent = self.host.cdp.send(method, params, session)
            if float(ev.get("at", 0)):
                timed.append(loop.create_task(sent))
            else:
                await sent
        await asyncio.gather(*timed)
        return {"path": "cdp"}


async def run_actions(
    host: Any, target_id: str | None, actions: list[Action], mode: Mode = "natural"
) -> dict[str, Any]:
    """Play actions on a page, natural (the profile's motor profile, from where the pointer is) or instant, and report
    the number of events and the plan's duration. A natural plan longer than NATURAL_MAX_S is refused before any
    input."""
    touch = touch_profile(host)
    if mode == "instant":
        events = plain_events(actions, touch)
    else:
        env = host.env
        host.input_calls = getattr(host, "input_calls", 0) + 1  # every call's draws differ, also for the same action
        if not getattr(host, "input_salt", None):  # and every run's: a flow replayed tomorrow is not today's path
            host.input_salt = secrets.token_hex(8)
        motor = motor_profile(env, host.spec.input_speed)
        start = getattr(host, "pointer", None)
        events = natural_events(
            actions,
            device_class(env),
            motor,
            touch=touch,
            start=start,
            nonce=f"{host.input_salt}:{host.input_calls}",
            layout=emulation.keyboard_layout(env),  # the map pages read: the profile's or its class's
            shifted=emulation.keyboard_layout(env, shift=True),
        )
    duration = max((float(e.get("at", 0)) for e in events), default=0.0)
    if mode == "natural" and duration > NATURAL_MAX_S:
        raise LdsError(
            "input_too_long",
            f"this input takes {duration:.0f} s at the profile's pace, more than {NATURAL_MAX_S:.0f} s in one call",
            status=422,
            hint="split the text into several type calls (later ones without a target type into the focused field), "
            'or pass input: "instant"',
        )
    played = await CdpSink(host).play(target_id, events)
    if xy := next(((e["x"], e["y"]) for e in reversed(events) if "x" in e), None):
        host.pointer = xy  # where the next natural movement starts
    return {**played, "events": len(events), "duration_ms": round(duration * 1000), "input": mode}
