"""LDS as the desktop's default browser (decision Q12, kept here in one place).

Only on the person's command `lds default-browser enable` does LDS register lds-open.desktop with the XDG tools for
http and https links and HTML files; every link then runs `lds open <URL>`, which opens it in the profile set for links
(Settings → Links) or, without one, asks in the LDS UI which profile to use, starting the profile if needed. `disable`
puts back the handlers LDS replaced. Nothing registers itself, and no link opens anywhere without the person's choice.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError

DESKTOP_FILE = "lds-open.desktop"
MIME_TYPES = ("x-scheme-handler/http", "x-scheme-handler/https", "text/html")
# xdg-settings set default-web-browser also takes these: disable restores them too
BROWSER_KEYS = (*MIME_TYPES, "x-scheme-handler/about", "x-scheme-handler/unknown")
STATE_FILE = "default-browser.json"  # in the data dir: the person's handlers before enable
LINKS_SETTING = "links"  # settings row: {"default_profile_id": id or null}; null asks in the UI
SECTION = "[Default Applications]"


def _home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def applications_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local" / "share") / "applications"


def mimeapps() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or _home() / ".config") / "mimeapps.list"


def quote(arg: str) -> str:
    """One argument of a desktop entry's Exec (Desktop Entry Specification, "The Exec key")."""
    arg = arg.replace("%", "%%")
    if arg and not any(c in arg for c in " \t\n\"'\\><~|&;$*?#()`"):
        return arg
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'


def desktop_entry(command: list[str]) -> str:
    return (
        "[Desktop Entry]\nType=Application\nName=LDS (open in a profile)\n"
        "Comment=Open the link in a Local Device Studio profile\n"
        f"Exec={' '.join(quote(a) for a in command)} open %u\n"
        f"MimeType={';'.join(MIME_TYPES)};\nNoDisplay=true\nTerminal=false\nCategories=Network;WebBrowser;\n"
    )


def _defaults() -> dict[str, str]:
    """The [Default Applications] of the person's mimeapps.list."""
    out: dict[str, str] = {}
    section = False
    path = mimeapps()
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        if line.startswith("["):
            section = line.strip() == SECTION
        elif section and "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def _restore(previous: dict[str, str | None]) -> None:
    """Every [Default Applications] line naming lds-open.desktop: back to the earlier handler, or gone."""
    path = mimeapps()
    if not path.exists():
        return
    lines, section = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            section = line.strip() == SECTION
        elif section and "=" in line:
            key, value = (p.strip() for p in line.split("=", 1))
            if DESKTOP_FILE in value.split(";"):
                if earlier := previous.get(key):
                    lines.append(f"{key}={earlier}")
                continue
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _xdg(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)


def status() -> dict[str, Any]:
    entry = applications_dir() / DESKTOP_FILE
    handlers = {m: _defaults().get(m) for m in MIME_TYPES}
    enabled = entry.exists() and DESKTOP_FILE in (handlers.get(MIME_TYPES[1]) or "")
    return {"enabled": enabled, "desktop_file": str(entry), "handlers": handlers}


def enable(data_dir: Path, command: list[str]) -> dict[str, Any]:
    """Register `command open %u` for links and HTML files (the person ran `lds default-browser enable`)."""
    if not shutil.which("xdg-mime"):
        raise LdsError("no_xdg_utils", "xdg-mime is missing", hint="install xdg-utils (apt install xdg-utils)")
    state = data_dir / STATE_FILE
    if not state.exists():  # enable twice: the first one's record of the person's handlers stays
        before = _defaults()
        previous = {k: before.get(k) for k in BROWSER_KEYS if DESKTOP_FILE not in (before.get(k) or "")}
        state.write_text(json.dumps({"previous": previous}), encoding="utf-8")
        state.chmod(0o600)
    apps = applications_dir()
    apps.mkdir(parents=True, exist_ok=True)
    mimeapps().parent.mkdir(parents=True, exist_ok=True)  # xdg-mime cannot create it
    (apps / DESKTOP_FILE).write_text(desktop_entry(command), encoding="utf-8")
    r = _xdg("xdg-mime", "default", DESKTOP_FILE, *MIME_TYPES)
    if r.returncode != 0:
        raise LdsError("xdg_failed", f"xdg-mime default failed: {(r.stderr or r.stdout).strip()[:300]}", status=500)
    browser = _xdg("xdg-settings", "set", "default-web-browser", DESKTOP_FILE) if shutil.which("xdg-settings") else None
    return {**status(), "default_web_browser": browser is not None and browser.returncode == 0}


def disable(data_dir: Path) -> dict[str, Any]:
    state = data_dir / STATE_FILE
    previous = json.loads(state.read_text(encoding="utf-8")).get("previous", {}) if state.exists() else {}
    _restore(previous)
    (applications_dir() / DESKTOP_FILE).unlink(missing_ok=True)
    state.unlink(missing_ok=True)
    return status()
