"""Open fonts for the font library (`lds fonts fetch`, POST /device-lab/fonts/open): every file Android's fonts.xml
names (AOSP's, as the device has them), Noto CJK and Color Emoji, and the Linux desktop preset's open families
(Liberation, DejaVu, Noto), each from its official source and pinned by SHA-256 in open_fonts.json
(scripts/open_fonts_manifest.py), its licence (OFL, Apache) beside it in the library's licenses/. A host whose OS
has none of them (Windows, macOS) gets an Android profile's fonts.xml and an identity preset's CJK and emoji this
way. No Apple or Microsoft font. A file the library holds byte for byte is not fetched again; a download whose
SHA-256 is not the pinned one is refused. A fetched file replaces a file of its name LDS put there itself (the
library's provenance record, fonts.lds_made), never a user's upload of that name ("kept": a device's own file)."""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import io
import json
import tarfile
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from lds.core.errors import LdsError
from lds.core.paths import ensure_private_dir
from lds.devicelab.fonts import ANDROID_EMOJI_3D, MAX_IMPORT_FONT, platforms

MANIFEST = Path(__file__).with_name("open_fonts.json")
SETS = {
    "android": "Android's fonts.xml files (AOSP), with Noto Color Emoji and Noto 3D Emoji",
    "cjk": "Noto Sans and Noto Serif CJK (Chinese, Japanese, Korean)",
    "emoji": "Noto Color Emoji",
    "desktop": "the Linux desktop preset's open families: Liberation, DejaVu, Noto Sans, Sans Mono and Serif",
    "scripts": "Noto Sans Armenian, Myanmar, Syriac, Thaana, NKo, Javanese and Tifinagh: the open families macOS and "
    "Windows draw those scripts with",
}
HOSTS = ("android.googlesource.com", "raw.githubusercontent.com", "media.githubusercontent.com", "github.com")
CONCURRENCY = 3  # AOSP's gitiles answers 429 to more
Progress = Callable[[float, str], Awaitable[None]]


@functools.cache
def manifest() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return doc


def emoji_3d_sha256() -> str:
    return next(str(f["sha256"]) for f in manifest()["fonts"] if f["name"] == ANDROID_EMOJI_3D)


def emoji_3d_path(directory: Path) -> Path:
    """Recheck just this file at launch. A user's different file of that name stays untouched."""
    path = directory / ANDROID_EMOJI_3D
    if path.is_file() and not path.is_symlink():
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == emoji_3d_sha256():
                return path
    raise LdsError("android_fonts_missing", "Noto 3D Emoji is missing or changed",
                   hint="Run `lds fonts fetch android` to install the pinned font.")  # fmt: skip


def selected(sets: list[str]) -> list[dict[str, Any]]:
    """The manifest's fonts of `sets` (each once)."""
    if unknown := sorted(set(sets) - set(SETS)):
        raise LdsError("unknown_font_set", f"no open font set {', '.join(unknown)}", status=422,
                       hint=f"sets: {', '.join(SETS)}")  # fmt: skip
    return [f for f in manifest()["fonts"] if set(f["sets"]) & set(sets)]


def summary(hashes: dict[str, str]) -> dict[str, Any]:
    """Each set's files, bytes and how many the library holds (`hashes`: FontLibrary.hashes())."""
    out = {}
    for name, text in SETS.items():
        fonts = selected([name])
        out[name] = {"description": text, "files": len(fonts), "bytes": sum(f["size"] for f in fonts),
                     "installed": sum(f["sha256"] in hashes for f in fonts)}  # fmt: skip
    return {"sets": out, "aosp_tag": manifest()["aosp_tag"], "not_available": manifest()["not_available"]}


def checked(entry: dict[str, Any], raw: bytes) -> bytes:
    """The entry's bytes from its download: decoded (gitiles' base64), taken from its archive (whose SHA-256 is
    pinned too), and refused unless their SHA-256 is the pinned one."""
    name = entry.get("name") or entry["url"]
    data = raw
    if "member" in entry:
        if hashlib.sha256(raw).hexdigest() != entry["archive_sha256"]:
            raise LdsError("font_checksum", f"{name}: the archive {entry['url']} is not the pinned one", status=502)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tar:
            member = tar.getmember(entry["member"])
            f = tar.extractfile(member) if member.isfile() else None
            if f is None:
                raise LdsError("font_checksum", f"{name}: {entry['member']} is no file of {entry['url']}", status=502)
            data = f.read()
    elif entry.get("encoding") == "base64":
        try:
            data = base64.b64decode(b"".join(raw.split()), validate=True)
        except ValueError as e:
            raise LdsError("font_checksum", f"{name}: {entry['url']} gave no base64 file", status=502) from e
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise LdsError("font_checksum", f"{name}: SHA-256 {hashlib.sha256(data).hexdigest()} from {entry['url']}, "
                       f"not the pinned {entry['sha256']}", status=502)  # fmt: skip
    return data


async def _get(client: httpx.AsyncClient, url: str) -> bytes:
    """The URL's body, from an official source only; gitiles' 429 (and a 5xx) waits as it says, then again."""
    if httpx.URL(url).host not in HOSTS or not url.startswith("https://"):
        raise LdsError("font_source", f"{url} is not an official font source", status=502)
    for attempt in range(10):
        try:
            r = await client.get(url)
        except httpx.TransportError as e:
            if attempt == 9:
                raise LdsError("font_download", f"{url}: {e}", status=502) from e
        else:
            if r.status_code == 200:
                return r.content
            if r.status_code not in (429, 500, 502, 503, 504) or attempt == 9:
                raise LdsError("font_download", f"{url}: HTTP {r.status_code}", status=502)
            wait = r.headers.get("Retry-After", "")
            await asyncio.sleep(min(float(wait), 120.0) if wait.isdigit() else 5.0 * (attempt + 1))
            continue
        await asyncio.sleep(5.0 * (attempt + 1))
    raise AssertionError("unreachable")


async def fetch(library: Any, sets: list[str], progress: Progress | None = None,
                client: httpx.AsyncClient | None = None) -> dict[str, Any]:  # fmt: skip
    """Download the fonts of `sets` the library does not hold into it (FontLibrary.add: its checks and names) and
    their licences into its licenses/; {added, present, licenses}."""
    fonts = selected(sets)
    have = await library.hashes()
    mine = await asyncio.to_thread(library.origins)

    def held(name: str) -> str | None:  # the SHA-256 of the library's file of that name
        p = library.dir / name
        if not p.is_file():
            return None
        with p.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    named = {f["name"]: await asyncio.to_thread(held, f["name"]) for f in fonts}
    tagged = await asyncio.to_thread(platforms, library.dir)
    todo = [f for f in fonts if named[f["name"]] != f["sha256"]]
    # a user's file of a pinned name (a device's own adb pull) stays and is used: no copy beside it as "X (1)". One a
    # user imported as macOS' or Windows' (a Mac's own NotoSansNKo-Regular.ttf, `lds fonts import --platform macos`)
    # is that OS's, never an Android or Linux identity's (fonts.foreign_files): the pinned file goes beside it, once
    other_os = {n for n in named if named[n] and n not in mine and tagged.get(n, (None,))[0] in ("macos", "windows")}
    kept = sorted(f["name"] for f in todo if named[f["name"]] and f["name"] not in mine and f["name"] not in other_os)
    todo = [f for f in todo if f["name"] not in kept and not (f["name"] in other_os and f["sha256"] in have)]
    licenses = manifest()["licenses"]
    keys = sorted({f["license"] for f in fonts})
    uses = Counter(e["url"] for e in [*(f for f in todo if f["sha256"] not in have), *(licenses[k] for k in keys)])
    shared: dict[str, asyncio.Task[bytes]] = {}  # one download of an archive several entries come from
    gate = asyncio.Semaphore(CONCURRENCY)
    added: list[str] = []
    own = client is None
    http = client or httpx.AsyncClient(follow_redirects=True, timeout=600, headers={"User-Agent": "lds"})

    async def raw(url: str) -> bytes:
        if uses[url] < 2:
            async with gate:
                return await _get(http, url)
        if url not in shared:

            async def once() -> bytes:
                async with gate:
                    return await _get(http, url)

            shared[url] = asyncio.ensure_future(once())
        return await shared[url]

    async def one(entry: dict[str, Any]) -> None:
        # the pinned bytes the library holds under another name (an earlier fetch's "X (1)") move to fonts.xml's name
        copy = have.get(entry["sha256"])
        data = (library.dir / copy).read_bytes() if copy else checked(entry, await raw(entry["url"]))
        # a file of this name LDS put here itself (an earlier pin, another release's copy) gives the name to this one
        if entry["name"] in mine:
            library.delete(entry["name"])
        # Pinned downloads can be as large as imported files (Noto 3D Emoji), unlike individual uploads.
        name = (await library.add(entry["name"], data, limit=MAX_IMPORT_FONT))["name"]
        await asyncio.to_thread(library.mark, name, "fetched")
        if copy and copy in mine and copy not in named:
            library.delete(copy)
        added.append(name)
        if progress:
            await progress(0.95 * len(added) / max(len(todo), 1), f"{len(added)}/{len(todo)} {entry['name']}")

    try:
        await asyncio.gather(*(one(f) for f in todo))
        folder = ensure_private_dir(library.dir / "licenses")
        for key in keys:
            target = folder / key
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == licenses[key]["sha256"]:
                continue
            target.write_bytes(checked(licenses[key], await raw(licenses[key]["url"])))
    finally:
        for task in shared.values():
            task.cancel()
        if own:
            await http.aclose()
    return {"added": sorted(added), "present": len(fonts) - len(todo) - len(kept), "kept": kept, "licenses": len(keys)}


async def run_job(lab: Any, ctx: Any) -> dict[str, Any]:
    """Job device_lab.open_fonts: fetch() into the Device Lab's font library, audited as a font change."""
    from lds.devicelab.registry import changed  # not at the top: the registry imports the lab's modules

    result = await fetch(lab.fonts, list(ctx.params["sets"]), ctx.progress)
    await changed(lab.c, "font", "fetch", ",".join(ctx.params["sets"]), ctx.params.get("actor") or "system",
                  {"added": len(result["added"]), "present": result["present"]})  # fmt: skip
    return result
