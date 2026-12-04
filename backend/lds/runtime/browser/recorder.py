"""The live view's recorder: a person's input as flow steps (lds.automation.tools
.Step, the contract with ai-flows), made in the runtime host from the live view's own messages.

- a press and release in one place (a tap on a phone) is a click on the element there (targets.pick, resolved at the
  press, before the page reacts);
- printable keys merge into one type step (Backspace edits it); Enter, Tab, Escape and the arrows are press steps, a
  shortcut too ("Control+a");
- wheel ticks merge into one scroll step ("dx,dy" in CSS px);
- the address bar's navigate is a goto.

Typing into a password input (the last click's element, or the focused element when a typing run starts: after a
key, a goto, a page's own focus move or autofocus, or a field focused before Record) is recorded as {{password}}: its
characters are counted, never kept, so the plain text never leaves the runtime host."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from lds.automation.tools import Step

PRESS_KEYS = {"Enter", "Tab", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Delete", "Home", "End",
              "PageUp", "PageDown", "Backspace"}  # fmt: skip
MODIFIER_KEYS = {"Shift", "Control", "Alt", "Meta", "CapsLock", "AltGraph"}
SHORTCUT = 1 | 2 | 4  # CDP modifier bits Alt, Control, Meta: a key with one of them types nothing
CLICK_SLOP = 8.0  # CSS px between press and release that are still a click (a drag is no step)
PASSWORD = "{{password}}"  # noqa: S105  # the placeholder a flow fills from its variables, no secret

Pick = Callable[[float, float], Awaitable[tuple[dict[str, Any], bool]]]


def _shortcut(key: str, mods: int) -> str:
    names = [n for bit, n in ((2, "Control"), (1, "Alt"), (4, "Meta"), (8, "Shift")) if mods & bit]
    return "+".join([*names, key])


class Recorder:
    """Messages in, steps out (emit). on: recording; off: everything is ignored, nothing is kept."""

    def __init__(self, pick: Pick, focused_password: Callable[[], Awaitable[bool]],
                 emit: Callable[[dict[str, Any]], Awaitable[None]]) -> None:  # fmt: skip
        self.pick, self.focused_password, self.emit = pick, focused_password, emit
        self.on = False
        self.text = ""  # the type step being merged (never a password's)
        self.secret = 0  # characters typed into a password input in this run
        self.in_password = False  # True: the last click was on a password input; else the page is asked per run
        self.scroll = [0.0, 0.0]
        self.down: tuple[float, float, dict[str, Any], bool] | None = None

    async def feed(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "record":
            await self.flush()
            self.on, self.text, self.secret, self.down, self.in_password = bool(msg.get("on")), "", 0, None, False
            return
        if not self.on:
            return
        event = msg.get("event")
        if kind in {"mouse", "touch"} and event in {"mousePressed", "touchStart"}:
            x, y = float(msg.get("x") or 0), float(msg.get("y") or 0)
            target, password = await self.pick(x, y)
            self.down = (x, y, target, password)
        elif kind in {"mouse", "touch"} and event in {"mouseReleased", "touchEnd"} and self.down is not None:
            x0, y0, target, password = self.down
            self.down = None
            x, y = float(msg.get("x", x0) or 0), float(msg.get("y", y0) or 0)
            if kind == "touch" or abs(x - x0) + abs(y - y0) <= CLICK_SLOP:
                await self.flush()
                await self._step({"type": "click", "target": target})
                self.in_password = password
        elif kind == "key" and event in {"keyDown", "rawKeyDown"}:
            await self._key(str(msg.get("key") or ""), int(msg.get("modifiers") or 0))
        elif kind == "wheel":
            if self.text or self.secret:
                await self._flush_text()
            self.scroll[0] += float(msg.get("deltaX") or 0)
            self.scroll[1] += float(msg.get("deltaY") or 0)
        elif kind == "navigate" and isinstance(msg.get("url"), str):
            await self.flush()
            await self._step({"type": "goto", "value": msg["url"]})
            self.in_password = False

    async def _key(self, key: str, mods: int) -> None:
        if key in MODIFIER_KEYS or not key:
            return
        if len(key) == 1 and not mods & SHORTCUT:
            await self._flush_scroll()
            in_password = self.in_password or await self.focused_password()
            if in_password and self.text:
                await self._flush_text()
            if not in_password and self.secret:
                await self._flush_text()
            self.in_password = in_password
            if self.in_password:
                self.secret += 1  # counted only: the character is not kept
            else:
                self.text += key
                if len(self.text) >= 4096:
                    await self._flush_text()
            return
        if key == "Backspace" and (self.text or self.secret):
            self.text, self.secret = self.text[:-1], max(0, self.secret - 1)
            return
        if key in PRESS_KEYS or mods & SHORTCUT:
            await self.flush()
            await self._step({"type": "press", "key": _shortcut(key, mods) if mods & SHORTCUT else key})
            self.in_password = False  # a key may move the focus (Tab, Enter's next field): the next run asks the page

    async def _flush_text(self) -> None:
        if self.secret:
            await self._step({"type": "type", "value": PASSWORD})
        elif self.text:
            await self._step({"type": "type", "value": self.text})
        self.text, self.secret = "", 0

    async def _flush_scroll(self) -> None:
        if self.scroll != [0.0, 0.0]:
            await self._step({"type": "scroll", "value": f"{self.scroll[0]:g},{self.scroll[1]:g}"})
        self.scroll = [0.0, 0.0]

    async def flush(self) -> None:
        await self._flush_text()
        await self._flush_scroll()

    async def _step(self, step: dict[str, Any]) -> None:
        """One step in the shared contract's form (validated: a step ai-flows cannot run is never sent)."""
        await self.emit(Step.model_validate(step).model_dump(exclude_none=True, exclude_defaults=True))
