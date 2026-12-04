"""An LDS-managed Xvfb for one profile run on a machine without a display: Chromium runs headed on it
instead of headless, like the WebKit sessions do. Only holders of its cookie (Xauthority, 0600) may connect."""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import shutil
import struct
import sys
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig

DESKTOP = (1920, 1080)  # the screen of a profile that sets none: the most common desktop size
WINDOW_MIN_WIDTH = 500  # DIP: Chrome 157's narrowest browser window on Linux (a phone's 411 DIP window opens this wide)
WINDOW_ORIGIN = 10  # DIP: where Chrome places a window without --window-position, from the screen's left and top


def xvfb_path() -> str | None:
    return shutil.which("Xvfb")


def window_extent(env: BrowserEnvironmentConfig) -> tuple[int, int]:
    """Where the profile's browser window ends, in device pixels: --window-position plus --window-size as
    emulation.chromium_flags gives them (a phone's window: its viewport or screen); (0, 0): Chromium's own size."""
    d = env.device_scale_factor or 1
    if w := emulation.desktop_window(env):
        return round((w.x + w.width) * d), round((w.y + w.height) * d)
    size = env.viewport or env.screen
    return (round(size.width * d), round(size.height * d)) if size else (0, 0)


def screen_here() -> tuple[float, float]:
    """This session's screen as its windows are placed: Windows' primary screen in pixels, the Mac's main display in
    points; (0, 0) elsewhere or without one (a Mac outside its window server session)."""
    if sys.platform == "win32":
        from lds.platform import windows

        return windows.screen_pixels()
    if sys.platform == "darwin":
        from lds.platform import macos

        return macos.screen_points()
    return (0, 0)


def host_screen(env: BrowserEnvironmentConfig, screen: tuple[float, float] | None = None) -> tuple[int, int] | None:
    """The screen a headed window opens on here, in window_extent's device pixels: Windows' primary screen in pixels,
    the Mac's main display in points at the profile's scale (macOS places windows in points, Chromium's DIPs); None
    elsewhere or without one (0x0: a Mac outside its window server session). `screen`: screen_here's as read in the
    session the window opens in (window_screen), default this process'. shortcut: an X display's window manager
    may keep a window within its screen too; not read there."""
    w, h = screen_here() if screen is None else screen
    if sys.platform == "darwin":
        d = env.device_scale_factor or 1
        w, h = w * d, h * d
    return (round(w), round(h)) if w and h else None


async def window_screen(env: BrowserEnvironmentConfig, desktop_session: bool) -> tuple[int, int] | None:
    """host_screen where this server's headed window for `env` opens: a server outside the desktop (a service, an SSH
    login) whose sessions open in this user's desktop session through its relay (manager.display_mode "desktop",
    Windows and macOS) reads that session's screen there, not its own (a Windows service's is 1024x768, which made
    every Device Lab session that fits the person's 1920x1080 desktop headless); None for a headless or headed choice
    the profile made itself (no fallback to decide) and when the session's screen cannot be read."""
    from lds.platform import desktop
    from lds.runtime.browser import manager

    if env.headless is not None:
        return None
    if not desktop_session or sys.platform not in ("win32", "darwin") or manager.display_available():
        return host_screen(env)
    desk = desktop.find()
    if desk is None or not desk.relayed:
        return host_screen(env)  # no desktop session: a window station of its own on this session's screen
    argv = [sys.executable, "-c", "from lds.runtime import display; print(*display.screen_here())"]
    line = b""
    try:
        proc = await desktop.open_pipes(desk.session, argv, dict(os.environ), desktop.BACKEND)
    except OSError:
        return None
    try:
        with contextlib.suppress(TimeoutError):
            line = await asyncio.wait_for(proc.stdout.readline(), 30)
            await asyncio.wait_for(proc.wait(), 15)
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    try:
        w, h = map(float, line.split())
    except ValueError:
        return None
    return host_screen(env, (w, h))


def screen_size(env: BrowserEnvironmentConfig, native_screen: bool = False) -> tuple[int, int]:
    """X screen in device pixels: the profile's screen (CSS px) times its scale, at least as large as its window (a
    desktop's `window` where it is placed). A window exactly the X screen's size gets one pixel more of screen:
    Chromium's X11 window shrinks such a window by a pixel (X11Window::AdjustSizeForDisplay), outerWidth with it."""
    w, h = (env.screen.width, env.screen.height) if env.screen else DESKTOP
    if env.viewport:
        w, h = max(w, env.viewport.width), max(h, env.viewport.height)
    win = emulation.desktop_window(env)
    if win:
        w, h = max(w, win.x + win.width), max(h, win.y + win.height)
    elif native_screen and env.screen:
        viewport = env.viewport or env.screen
        w = max(w, max(viewport.width, WINDOW_MIN_WIDTH) + 2 * WINDOW_ORIGIN)
        h = max(h, viewport.height + 2 * WINDOW_ORIGIN)
    scale = env.device_scale_factor or 1
    size = round(w * scale), round(h * scale)
    if win and (round(win.width * scale), round(win.height * scale)) == size:
        return size[0], size[1] + 1
    return size


def _xauth_entry(cookie: bytes) -> bytes:
    """One Xauthority record: FamilyWild with no address and no display number matches whatever display Xvfb picks."""

    def field(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b

    return struct.pack(">H", 0xFFFF) + field(b"") + field(b"") + field(b"MIT-MAGIC-COOKIE-1") + field(cookie)


def _read_line(fd: int) -> str:
    """Up to the newline: Xvfb writes the number and the newline separately and exits if the pipe closes between."""
    data = b""
    while not data.endswith(b"\n") and (chunk := os.read(fd, 32)):
        data += chunk
    return data.decode(errors="replace")


class VirtualDisplay:
    def __init__(self, xvfb: str, width: int, height: int, workdir: Path) -> None:
        self.xvfb, self.width, self.height = xvfb, width, height
        self.auth = workdir / "Xauthority"
        self.name: str | None = None
        self.proc: asyncio.subprocess.Process | None = None

    def snapshot(self) -> dict[str, Any]:
        return {"display": self.name, "size": f"{self.width}x{self.height}"}

    async def start(self) -> dict[str, str]:
        """Start Xvfb; returns the environment Chromium needs (DISPLAY, XAUTHORITY)."""
        fd = os.open(self.auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(_xauth_entry(secrets.token_bytes(16)))
        r, w = os.pipe()  # -displayfd: Xvfb picks a free display and writes "<number>\n" once it accepts clients
        # setpriv (util-linux) execs Xvfb with a parent-death signal: it ends with the runtime host even when that is
        # killed, and no Python runs in the forked child of a threaded host; without setpriv only stop() ends it
        pdeathsig = [setpriv, "--pdeathsig", "TERM", "--"] if (setpriv := shutil.which("setpriv")) else []
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *pdeathsig, self.xvfb, "-displayfd", str(w), "-screen", "0", f"{self.width}x{self.height}x24",
                # only the abstract socket of this network namespace: no /tmp/.X11-unix entry another namespace's
                # Xvfb (same display number, -displayfd takes no lock file) could replace or remove
                "-nolisten", "tcp", "-nolisten", "unix", "-auth", str(self.auth), "-noreset",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                pass_fds=(w,), start_new_session=True,
            )  # fmt: skip
        finally:
            os.close(w)
        reader = asyncio.ensure_future(asyncio.to_thread(_read_line, r))  # EOF when Xvfb exits
        try:
            if not (await asyncio.wait({reader}, timeout=20))[0]:
                await self._end()  # a hung start: ending Xvfb closes its end of the pipe, so the read returns
            number = (await reader).strip()
        finally:
            os.close(r)
        if not number.isdigit():
            await self.stop()
            raise LdsError(
                "xvfb_failed",
                f"the profile's virtual display (Xvfb {self.width}x{self.height}) did not start",
                hint="run `lds doctor`; set headless in the profile to run without a display",
            )
        self.name = f":{number}"
        return {"DISPLAY": self.name, "XAUTHORITY": str(self.auth)}

    async def _end(self) -> None:
        """End and reap the Xvfb process (it may have exited already)."""
        if self.proc is None:
            return
        with contextlib.suppress(ProcessLookupError):
            self.proc.terminate()
        try:
            await asyncio.wait_for(self.proc.wait(), 5)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()

    async def stop(self) -> None:
        await self._end()
        with contextlib.suppress(OSError):
            self.auth.unlink()
