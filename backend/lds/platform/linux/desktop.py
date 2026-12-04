"""This user's X11 or Wayland login on Linux (lds.platform.desktop): systemd-logind's sessions of this uid only, and the
display variables a process needs to show a window there."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from pathlib import Path

from lds.platform.desktop import Desktop, linux_env, pick_linux


def _props(*args: str) -> dict[str, str]:
    out = subprocess.run(["loginctl", *args], capture_output=True, text=True, timeout=10).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def _environ(text: str, sep: str) -> dict[str, str]:
    return dict(x.split("=", 1) for x in text.split(sep) if "=" in x)


def session() -> Desktop | None:
    if not shutil.which("loginctl"):
        return None
    uid = os.getuid()
    ids = _props("show-user", str(uid), "-p", "Sessions").get("Sessions", "").split()
    found = [{"Id": i, **_props("show-session", i, "-p", "Type", "-p", "Class", "-p", "State", "-p", "Leader",
                                "-p", "Display")} for i in ids]  # fmt: skip
    chosen = pick_linux(found)
    if chosen is None:
        return None
    environs = []
    with contextlib.suppress(OSError):  # the leader's: readable when it runs as this user (not a root DM worker)
        environs.append(_environ(Path(f"/proc/{chosen.get('Leader')}/environ").read_text("utf-8", "replace"), "\0"))
    if shutil.which("systemctl"):  # GNOME and KDE import theirs into the user's systemd manager
        manager = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True,
                                 timeout=10)  # fmt: skip
        environs.append(_environ(manager.stdout, "\n"))
    env = linux_env(environs, chosen, uid)
    if env.get("DISPLAY") and not env.get("XAUTHORITY") and (auth := Path.home() / ".Xauthority").is_file():
        env["XAUTHORITY"] = str(auth)  # libX11's default, which the profile's own HOME would hide
    return Desktop(chosen["Id"], env) if env else None
