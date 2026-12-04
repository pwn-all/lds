"""Android SDK discovery: tools, installed system images, emulator version and acceleration."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError

DEFAULT_ROOTS = ("/opt/android-sdk", "/usr/lib/android-sdk", str(Path.home() / "Android" / "Sdk"))


@dataclass
class Sdk:
    root: Path

    @property
    def adb(self) -> Path:
        return self.root / "platform-tools" / "adb"

    @property
    def emulator(self) -> Path:
        return self.root / "emulator" / "emulator"

    @property
    def avdmanager(self) -> Path:
        return self.root / "cmdline-tools" / "latest" / "bin" / "avdmanager"

    def has(self, tool: str) -> bool:
        p = getattr(self, tool)
        return bool(p.is_file() and os.access(p, os.X_OK))

    def system_images(self) -> list[dict[str, Any]]:
        out = []
        base = self.root / "system-images"
        for props in sorted(base.glob("android-*/*/*/source.properties")):
            api_dir, variant, abi = props.parents[2].name, props.parents[1].name, props.parent.name
            info = dict(re.findall(r"^([\w.]+)=(.*)$", props.read_text(errors="replace", encoding="utf-8"), re.M))
            out.append(
                {
                    "package": f"system-images;{api_dir};{variant};{abi}",
                    "api": api_dir.split("-", 1)[1],
                    "variant": variant,
                    "abi": abi,
                    "path": str(props.parent),
                    "description": info.get("Pkg.Desc", ""),
                    "revision": info.get("Pkg.Revision", ""),
                }
            )
        return out


def find_sdk(configured: Path | None) -> Sdk | None:
    candidates = [str(configured)] if configured else []
    candidates += [os.environ.get("ANDROID_SDK_ROOT", ""), os.environ.get("ANDROID_HOME", ""), *DEFAULT_ROOTS]
    for c in candidates:
        if c and (Path(c) / "platform-tools").is_dir():
            return Sdk(Path(c))
    adb = shutil.which("adb")
    if adb:
        return Sdk(Path(adb).resolve().parents[1])
    return None


async def run_tool(
    *argv: str | Path, timeout: float = 120, env: dict[str, str] | None = None, input_: bytes | None = None
) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *map(str, argv),
        stdin=asyncio.subprocess.PIPE if input_ is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(input_), timeout)
    except TimeoutError as e:
        proc.kill()
        raise LdsError("tool_timeout", f"{Path(str(argv[0])).name} timed out after {timeout:g}s") from e
    except asyncio.CancelledError:  # e.g. a closed screen socket: do not leave adb (and its guest command) running
        with contextlib.suppress(ProcessLookupError):  # it may have exited just now
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err


async def emulator_info(sdk: Sdk, env: dict[str, str]) -> dict[str, Any]:
    if not sdk.has("emulator"):
        return {"installed": False}
    _c, out, _e = await run_tool(sdk.emulator, "-version", timeout=30, env=env)
    m = re.search(r"version ([\d.]+)", out.decode(errors="replace"))
    code, aout, aerr = await run_tool(sdk.emulator, "-accel-check", timeout=30, env=env)
    text = (aout + aerr).decode(errors="replace").strip()
    return {
        "installed": True,
        "version": m.group(1) if m else None,
        "accel_ok": code == 0,
        # output: "accel:" / <code> / <message> / "accel"
        "accel": " ".join(ln for ln in text.splitlines() if ln.strip() not in {"accel", "accel:"} and not ln.isdigit()),
        "webcams": await webcam_list(sdk, env),
    }


async def webcam_list(sdk: Sdk, env: dict[str, str]) -> list[dict[str, str]]:
    """`emulator -webcam-list`: host cameras the emulator can map to webcamN."""
    try:
        _c, out, err = await run_tool(sdk.emulator, "-webcam-list", timeout=30, env=env)
    except LdsError:
        return []
    cams = []
    # e.g. "Camera 'LDS Cam' can be specified by label as 'webcam0' or by id as '/dev/video0' and will use
    # pixel format 'YU12'" (emulator 37)
    pattern = re.compile(
        r"Camera '(?P<label>[^']*)' can be specified by label as '(?P<name>webcam\d+)' or by id "
        r"as '(?P<device>[^']+)' and will use pixel format '(?P<fmt>\w+)'"
    )
    for line in (out + err).decode(errors="replace").splitlines():
        m = pattern.search(line)
        if m:
            cams.append({"name": m["name"], "label": m["label"], "device": m["device"], "pixel_format": m["fmt"]})
    return cams
