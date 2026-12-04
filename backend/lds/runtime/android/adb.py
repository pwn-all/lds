"""adb operations for one emulator serial (argv lists; shell strings are built from validated parts)."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.runtime.android.sdk import run_tool

KEYCODES = {
    "home": 3,
    "back": 4,
    "call": 5,
    "endcall": 6,
    "volume_up": 24,
    "volume_down": 25,
    "power": 26,
    "camera": 27,
    "menu": 82,
    "enter": 66,
    "del": 67,
    "app_switch": 187,
    "wakeup": 224,
    "sleep": 223,
}
_PKG = re.compile(r"[A-Za-z]\w*(\.[A-Za-z_]\w*)+", re.ASCII)
_COMPONENT = re.compile(r"[A-Za-z]\w*(\.[A-Za-z_]\w*)+/[\w.$]+", re.ASCII)


def check_package(name: str) -> str:
    if not _PKG.fullmatch(name) or len(name) > 255:
        raise LdsError("bad_package", f"invalid package name {name!r}")
    return name


def input_text_args(text: str) -> list[str]:
    """Shell-quoted arguments for Android's input command, which reserves %s for a space."""
    if not text or len(text) > 1000 or not (text.isascii() and text.isprintable()):
        raise LdsError("bad_text", "text: 1-1000 printable ASCII characters (adb input text types no other)")
    # Put a literal '%' and 's' in separate input commands so Android never sees them as an escape.
    return [shlex.quote(part.replace(" ", "%s")) for part in re.split(r"(?<=%)(?=s)", text)]


class Adb:
    def __init__(self, adb: Path, serial: str, env: dict[str, str]) -> None:
        self.adb = adb
        self.serial = serial
        self.env = env

    async def run(self, *args: str, timeout: float = 60, input_: bytes | None = None) -> bytes:
        code, out, err = await run_tool(
            self.adb, "-s", self.serial, *args, timeout=timeout, env=self.env, input_=input_
        )
        if code != 0:
            raise LdsError("adb_failed", f"adb {args[0]}: {(err or out).decode(errors='replace').strip()[:300]}")
        return out

    async def shell(self, cmd: str, timeout: float = 60) -> str:
        return (await self.run("shell", cmd, timeout=timeout)).decode(errors="replace")

    async def boot_completed(self) -> bool:
        """Booted and user 0 unlocked: until then apps that are not direct-boot aware cannot be resolved or started."""
        try:
            # `; true`: an `am` without the command (before API 24) must not fail the whole line
            out = await self.shell("getprop sys.boot_completed; am get-started-user-state 0 2>&1; true", timeout=30)
        except LdsError:
            return False
        return out.split()[:1] == ["1"] and ("RUNNING_UNLOCKED" in out or "unknown command" in out.lower())

    async def screencap(self) -> bytes:
        png = await self.run("exec-out", "screencap", "-p", timeout=20)
        if not png.startswith(b"\x89PNG"):
            raise LdsError("screencap_failed", "device did not return a PNG")
        return png

    async def tap(self, x: int, y: int) -> None:
        await self.shell(f"input tap {int(x)} {int(y)}")

    async def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        await self.shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {max(1, min(int(ms), 10000))}")

    async def text(self, text: str) -> None:
        commands = [f"input text {arg}" for arg in input_text_args(text)]
        await self.shell(" && ".join(commands))

    async def key(self, key: str | int) -> None:
        code = KEYCODES.get(str(key).lower()) if not isinstance(key, int) else key
        if code is None or not 0 < int(code) < 400:
            raise LdsError("bad_key", f"unknown key {key}")
        await self.shell(f"input keyevent {int(code)}")

    async def install(self, apk: Path) -> str:
        # -t: debug builds from Android Studio are marked testOnly and are refused without it
        return (await self.run("install", "-r", "-t", "-g", str(apk), timeout=300)).decode(errors="replace").strip()

    async def packages(self, third_party: bool = True) -> list[str]:
        out = await self.shell("pm list packages" + (" -3" if third_party else ""))
        return sorted(line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("package:"))

    async def uninstall(self, pkg: str) -> str:
        return (await self.run("uninstall", check_package(pkg))).decode(errors="replace").strip()

    async def clear(self, pkg: str) -> str:
        return (await self.shell(f"pm clear {check_package(pkg)}")).strip()

    async def launch(self, pkg: str) -> str:
        """Start the package's launcher activity (resolve it, then `am start -n`; lighter than monkey)."""
        intent = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        out = (await self.shell(f"cmd package resolve-activity --brief {intent} -p {check_package(pkg)}")).strip()
        component = out.splitlines()[-1].strip() if out else ""
        if _COMPONENT.fullmatch(component):  # MAIN/LAUNCHER as well: resume the app's task like the launcher does
            return (await self.shell(f"am start {intent} -n {shlex.quote(component)}")).strip()
        if "No activity found" in out:
            raise LdsError("no_launcher_activity", f"{pkg} has no launcher activity", status=409)
        # no `cmd` (before API 24) or several launcher activities (the chooser): let monkey pick one
        return (await self.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1")).strip()

    async def logcat(self, lines: int = 300) -> str:
        return (await self.run("logcat", "-d", "-t", str(max(1, min(lines, 5000))), timeout=30)).decode(
            errors="replace"
        )

    async def props(self) -> dict[str, Any]:
        out = await self.shell("getprop")
        keep = {
            "ro.product.model",
            "ro.build.version.release",
            "ro.build.version.sdk",
            "ro.product.cpu.abi",
            "sys.boot_completed",
            "ro.kernel.qemu",
            "gsm.operator.alpha",
        }
        props = dict(re.findall(r"^\[([^\]]+)\]: \[([^\]]*)\]$", out, re.M))
        return {k: v for k, v in props.items() if k in keep}
