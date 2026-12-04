"""Find Chromium builds on this machine and read their versions."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lds.services.archive import sha256_file

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)\.(\d+)")
_SHA: dict[Path, tuple[int, int, str]] = {}  # binary -> (size, mtime_ns, sha256): ~500 MB is hashed once per change
CANDIDATE_SUFFIX = "-candidate"  # packaging/chromium_autobuild.py installs /opt/lds-chromium-<version>-candidate
AUTOBUILD_STATUSES = {"building", "accepted", "acceptance_failed", "rebase_needed", "build_failed"}
WIN_OPT = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "LDS"  # as the LDS WebKit's prefixes
MAC_OPT = Path.home() / "Library" / "Application Support" / "LDS"  # native/chromium/mac/manifest.py's, this user's
BUILD_LIMIT = timedelta(hours=36)  # TimeoutStartSec of packaging/systemd/lds-chromium-autobuild.service


@dataclass
class FoundBuild:
    path: Path
    source: str  # configured (chromium_path / LDS_CHROMIUM) or lds (/opt/lds-chromium-*)


def candidate_paths(extra: list[Path] | None = None, opt: Path = Path("/opt")) -> list[FoundBuild]:
    """The configured build and the builds native/chromium/build.sh installs in /opt/lds-chromium-*. Stock Chromium
    (a system Chrome, Playwright's) is not supported and not looked for; a build found here runs only when its
    lds-build.json verifies (`refusal`). An autobuild candidate (/opt/lds-chromium-<version>-candidate) is not
    discovered, so it never becomes the default by itself: the switch is the manual mv out of that name
    (native/chromium/README.md, Updates); chromium_path must never name a -candidate path."""
    found = [FoundBuild(p, "configured") for p in extra or []]
    if sys.platform.startswith("linux"):
        installed = sorted(opt.glob("lds-chromium-*/chrome"))
    elif sys.platform == "win32":  # native/chromium/win/build.cmd's: %ProgramData%\LDS\lds-chromium-<version>
        installed = sorted(WIN_OPT.glob("lds-chromium-*/chrome.exe"))
    elif sys.platform == "darwin":  # native/chromium/mac/manifest.py's: <MAC_OPT>/lds-chromium-<version>/Chromium.app
        installed = sorted(MAC_OPT.glob("lds-chromium-*/Chromium.app/Contents/MacOS/Chromium"))
    else:
        installed = []
    found += [FoundBuild(p, "lds") for p in installed if not p.parent.name.endswith(CANDIDATE_SUFFIX)]
    seen: set[Path] = set()
    out = []
    for f in found:
        try:
            real = f.path.resolve()
        except OSError:
            continue
        if real in seen or not real.is_file() or not os.access(real, os.X_OK):
            continue
        seen.add(real)
        out.append(FoundBuild(real, f.source))
    return out


def build_name(path: Path, version: str, info: dict[str, Any] | None, configured: bool) -> str:
    """The registry's label: the install directory's name (else the version and directory) and whether it is the
    configured build, e.g. "LDS Chromium 157.0.8103.78-wv (configured)". Every refresh sets it again, so a build that
    stops being the configured one loses the mark."""
    folder = path.parent.name
    label = folder.removeprefix("lds-chromium-") if folder.startswith("lds-chromium-") else f"{version} ({path.parent})"
    return f"LDS Chromium {label}{' (configured)' if configured else ''}"[:128]


async def read_version(path: Path, timeout: float = 15) -> str | None:
    proc = await asyncio.create_subprocess_exec(
        str(path),
        "--version",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home())},
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return None
    m = _VERSION.search(out.decode(errors="replace"))
    return m.group(0) if m else None


def binary_sha256(path: Path) -> str | None:
    """SHA-256 of the file, cached while its size and mtime stay the same; None when it cannot be read."""
    try:
        st = path.stat()
        hit = _SHA.get(path)
        if hit is None or hit[:2] != (st.st_size, st.st_mtime_ns):
            hit = _SHA[path] = (st.st_size, st.st_mtime_ns, sha256_file(path))
    except OSError:
        return None
    return hit[2]


def lds_patch_info(path: Path) -> dict[str, Any] | None:
    """An LDS-patched build ships lds-build.json next to the binary. Its features are trusted only when its
    chrome_sha256 is this binary's SHA-256; otherwise `features` is empty (every native-feature check reads it), the
    manifest's list moves to `claimed_features` and `unverified` says why."""
    meta = manifest_path(path)
    if not meta.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data.get("patches"), list):
        return None
    want, got = data.get("chrome_sha256"), binary_sha256(path)
    if not isinstance(want, str) or not want:
        why = "lds-build.json has no chrome_sha256"
    elif got is None:
        why = f"{path} cannot be read to check its SHA-256"
    elif got != want.lower():
        why = f"{path} has SHA-256 {got}, its lds-build.json says {want}"
    elif path.suffix.lower() == ".exe" and (dll_why := _dll_refusal(path, data)):
        why = dll_why
    elif _app(path) and (macho_why := _macho_refusal(path, data)):
        why = macho_why
    elif sys.platform == "win32" and (writer := _others_may_write(path.parent)):
        why = f"{path.parent}: {writer} (another user could plant a DLL chrome.exe loads)"
    else:
        return data
    return {**data, "features": [], "claimed_features": data.get("features", []), "unverified": why}


def _others_may_write(directory: Path) -> str | None:
    from lds.platform import windows

    return windows.others_may_write(str(directory))


def _dll_refusal(exe: Path, data: dict[str, Any]) -> str | None:
    """Windows: chrome.exe is a loader, the browser is its DLLs (chrome.dll, chrome_child.dll, ...): each one the
    manifest lists in binaries_sha256 (manifest.py: every .dll and .exe it installs) must be that file."""
    files = data.get("binaries_sha256")
    if not isinstance(files, dict) or "chrome.dll" not in files:
        return "lds-build.json has no binaries_sha256 with chrome.dll (a Windows build is chrome.exe and its DLLs)"
    for name, want in files.items():
        if not isinstance(name, str) or Path(name).name != name or name in {".", ".."}:
            return f"lds-build.json binaries_sha256 names {name!r}, not a file next to chrome.exe"
        got = binary_sha256(exe.with_name(name))
        if not isinstance(want, str) or got != want.lower():
            return f"{exe.with_name(name)} has SHA-256 {got}, its lds-build.json says {want}"
    return None


def _app(path: Path) -> Path | None:
    """The macOS app bundle whose executable `path` is (X.app/Contents/MacOS/X), else None."""
    if path.parent.name == "MacOS" and path.parent.parent.name == "Contents" and path.parents[2].suffix == ".app":
        return path.parents[2]
    return None


def manifest_path(path: Path) -> Path:
    """Where a build's lds-build.json is: next to the binary; beside a macOS app (its bundle stays as it is signed)."""
    app = _app(path)
    return (app.parent if app else path.parent) / "lds-build.json"


def _macho_refusal(exe: Path, data: dict[str, Any]) -> str | None:
    """macOS: Contents/MacOS/Chromium is a launcher, the browser is the Chromium Framework and its helper apps: every
    Mach-O file the manifest lists in binaries_sha256 (mac/manifest.py: all of the bundle's, and mac-0033's
    liblds_fontconfig.dylib beside it) must be that file."""
    app = _app(exe)
    files = data.get("binaries_sha256")
    if app is None or not isinstance(files, dict) or len(files) < 2:
        return "lds-build.json has no binaries_sha256 of the app's Mach-O files (a macOS build is an app bundle)"
    root = app.parent.resolve()
    for name, want in files.items():
        target = (root / name).resolve() if isinstance(name, str) else root
        if not isinstance(name, str) or (app.resolve() not in target.parents and target.parent != root):
            return f"lds-build.json binaries_sha256 names {name!r}, not a file in {app.name} or beside it"
        got = binary_sha256(target)
        if not isinstance(want, str) or got != want.lower():
            return f"{target} has SHA-256 {got}, its lds-build.json says {want}"
    return None


NOT_LDS = "no lds-build.json next to the binary: not an LDS build (stock Chromium is not supported)"


def refusal(info: dict[str, Any] | None) -> str | None:
    """Why LDS does not run a build with this lds_patch_info; None for a verified LDS build, the only kind it runs."""
    return NOT_LDS if not info else info.get("unverified")


def build_age_days(info: dict[str, Any] | None) -> int | None:
    """Days since the manifest's built_at (UTC when it names no zone), or None without a readable one."""
    try:
        built = datetime.fromisoformat(str((info or {})["built_at"]))
    except (KeyError, ValueError):
        return None
    return (datetime.now(UTC) - (built if built.tzinfo else built.replace(tzinfo=UTC))).days


def build_warnings(info: dict[str, Any] | None, max_age_days: int) -> list[tuple[str, str, str]]:
    """(check, message, hint) for `lds doctor`: a manifest that does not match its binary, an engine older than
    max_age_days (from built_at; offline, so the current Chromium stable is not looked up)."""
    out = []
    if why := refusal(info):
        out.append(
            (
                "chromium_build",
                f"{why}: profiles on this build do not start (build_unverified)",
                "install a build made by native/chromium/build.sh: it writes the binary's SHA-256 into lds-build.json",
            )
        )
    age = build_age_days(info)
    if age is not None and age > max_age_days:
        out.append(
            (
                "chromium_age",
                f"built {age} days ago, more than engine_max_age_days ({max_age_days})",
                "rebuild the patches on the current Chromium stable and rerun the A/B/C acceptance before switching "
                "(native/chromium/README.md, Updates)",
            )
        )
    return out


def latest_candidate(state_dir: Path, installed: Iterable[dict[str, Any] | None] = ()) -> dict[str, Any] | None:
    """The report of the newest version packaging/chromium_autobuild.py worked on (<state_dir>/<version>/report.json);
    None without a readable one, when that version's accepted candidate directory is gone (switched by hand: the mv
    to /opt/lds-chromium-<version>, or removed), or when it is not newer than a verified build in `installed` (their
    lds_patch_info: built by hand, or copied), so nothing is left to switch."""
    best: dict[str, Any] | None = None
    for path in state_dir.glob("*/report.json"):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(report, dict) or report.get("status") not in AUTOBUILD_STATUSES:
            continue
        version = report.get("version")
        if not (isinstance(version, str) and _VERSION.fullmatch(version) and isinstance(report.get("message"), str)):
            continue
        if best is None or _vkey(version) > _vkey(best["version"]):
            best = report
    if best and best["status"] == "accepted" and not Path(str(best.get("candidate"))).is_dir():
        return None
    have = [str(i.get("chromium_version")) for i in installed if i and not refusal(i)]
    if best and any(_VERSION.fullmatch(v) and _vkey(v) >= _vkey(best["version"]) for v in have):
        return None
    return best


def _vkey(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def candidate_check(report: dict[str, Any]) -> tuple[str, str, str | None]:
    """(doctor status, message, hint) of an autobuild report; a candidate is never used until it is switched by hand."""
    where = f"{report['version']} in {report.get('candidate')}"
    status = report["status"]
    if status == "accepted":
        return "ok", f"{where}: {report['message']}", "switch by hand: native/chromium/README.md, Updates"
    if status == "building":
        try:  # a SIGKILL or power loss leaves "building": no run lasts longer than the unit's limit
            started = datetime.fromisoformat(str(report.get("started_at")))
            stale = datetime.now(UTC) - (started if started.tzinfo else started.replace(tzinfo=UTC)) > BUILD_LIMIT
        except ValueError:
            stale = False
        if stale:
            why = f"{where}: {report['message']}, longer than the unit's 36 h limit: interrupted?"
            return "warning", why, "journalctl -u lds-chromium-autobuild; the next run builds it again"
        return "ok", f"{where}: {report['message']}", None
    hint = "see summary.txt and the logs next to its report.json"
    if status == "rebase_needed":
        hint = "rebase the patch on the new tarball; the next autobuild run builds again (native/chromium/README.md)"
    return "warning", f"{where}: {status}: {report['message']}", hint
