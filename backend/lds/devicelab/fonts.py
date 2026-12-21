"""Font library: font files uploaded to <data>/fonts. Per-profile font sets (fontconfig, Linux) can use them besides
the system fonts; the runtime adds this directory as a fontconfig <dir>. Each file has a platform (PLATFORMS: the OS
whose file it is, or none: every identity's); a session leaves out the files of another OS than its identity's
(foreign_files), so a Mac identity takes a Mac's Arial and a Windows identity Windows' own."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import functools
import hashlib
import json
import lzma
import os
import re
import shutil
import struct
import sys
import tarfile
import tempfile
import threading
import unicodedata
import zipfile
import zlib
from collections.abc import Generator, Iterable
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError, NotFound
from lds.core.paths import ensure_private_dir
from lds.platform import fontconfig

FONT_EXTS = {".ttf", ".otf", ".ttc"}
MAGIC = (b"\x00\x01\x00\x00", b"OTTO", b"ttcf", b"true")  # TrueType, OpenType/CFF, collection, Apple TrueType
MAX_FONT = 64 << 20
# A profile-specific alternate with the same family and PostScript names as NotoColorEmoji.ttf.
ANDROID_EMOJI_3D = "Noto-3D-192.ttf"
# The library's files LDS put there itself (`lds fonts fetch`, `lds fonts import-system`): name -> {origin, sha256,
# size, mtime_ns}. Every other file is a user's upload, which a fetch never replaces (a device's own adb pull).
ORIGIN_FILE = ".lds-origin.json"
_ORIGIN_LOCK = threading.Lock()  # its read-modify-writes (a fetch marks its files from several threads)
# The open font files an earlier LDS setup (before `lds fonts fetch`) copied into font libraries for Android
# profiles: Google's static Roboto 2.137, Ubuntu's fonts-noto-core and fonts-noto-cjk files. Their names are not
# AOSP's, so without provenance they counted as a device's own and shadowed the release's files.
EARLIER_SETUP_SHA256 = frozenset({
    "9fd0a3d0ce84d77e3185dfbae77bd1abf3926aa49a032e354d076c4f17151f10",  # NotoColorEmoji.ttf
    "b5cbcb561b4b540ff11d7b6934577dbbbbb9e1d152d47f6f31f19176d58ff39c",  # NotoNaskhArabic-Bold.ttf
    "8c67eaa2f0086872628fc3f7f760386f83c8be5c5e9a1ba3a38891237b2ac7cb",  # NotoNaskhArabic-Regular.ttf
    "c46ee5f6447f99edf6a69e24969bcfee891e3699cff9fc45bfb98ec1b7d684fa",  # NotoSansSymbols-Bold.ttf
    "24b615ceb7d50a2c09060664ca9e24a160c9beb6bfca0563e8359369a4bc0993",  # NotoSansSymbols-Regular.ttf
    "97bbc8ea98328325285f2f552228c7aac1db39d8f38f0096a61ba7df1f1f780e",  # NotoSansThai-Bold.ttf
    "dfbd5ed0f1e68c3cbc51aa08f646d1ab0e68e7c4ceab70a69e465225ff701f93",  # NotoSansThai-Regular.ttf
    "0af0ff2be8f84910fb21ec5fe1b6b7395e3073250502a334baf6ca2f860c88fe",  # NotoSerif-Bold.ttf
    "78a6d685e5690b7dcda0f336b689193afc03b6bab5cf18fc1a9ecc3aa0600059",  # NotoSerif-BoldItalic.ttf
    "bc25600aa27cd409e1e5b3d86340df3a329bb860fcfbe57a03a95070b229e1b0",  # NotoSerif-Italic.ttf
    "9d7583b7dc9e812afd32a14280c5cac3160012efe50c8d08938f4fea266ff67f",  # NotoSerif-Regular.ttf
    "5d9c31a059600193c9d7968a998bde886ccdc77e934006ad243b41794c496a7d",  # NotoSerifCJK-Regular.ttc
    "bbd81322180b38dee7c61668970af6159f7fd180eac6bf615f3d1e06f878d3f0",  # Roboto-Black.ttf
    "923a413d6185c47543a9d6eaf517c6fb168bc745f90157d3d6092dfde3eef338",  # Roboto-BlackItalic.ttf
    "36f3709dea3e3ce3c6aedc058079e55980825f898f1e901d091c73c40de8bab1",  # Roboto-Bold.ttf
    "63d368b094a9bde61447b410b4261b30569eef1bf2094a52de9828121ba7baf7",  # Roboto-BoldItalic.ttf
    "5cd9337020d0b1593bae42dcca5cfc0fb86f5806ef469d66d09eae1e56ce346b",  # Roboto-Italic.ttf
    "e5c6b2b3cad15fd7dd820970eb859635d75bb2155b1a70f78a0668f8ba6d6eef",  # Roboto-Light.ttf
    "a9d2a1c8bbd8b4fea43d2d4027e8d71c39d821831cff4cde97a8e0a723e310bf",  # Roboto-LightItalic.ttf
    "7984aafeaf437899ce89b251d2875fc5048cb7d290152eac070239cca7ff726c",  # Roboto-Medium.ttf
    "48eefc3c8e548f21df2e9b18e06e40834a203e2ff09deed0a09a2c83536c0582",  # Roboto-MediumItalic.ttf
    "797e35f7f5d6020a5c6ea13b42ecd668bcfb3bbc4baa0e74773527e5b6cb3174",  # Roboto-Regular.ttf
    "52cab88c2fe93c21152b483763745976861be2e3cc093554155f8a3b24de5b97",  # Roboto-Thin.ttf
    "07af4624ab4233724dce0cc0a8e96e59114f754d8fdea94755fcc867445de6ac",  # Roboto-ThinItalic.ttf
})  # fmt: skip
_NAME = re.compile(r"^[\w.\- ()]{1,120}$")
# The OS a library file belongs to (lds fonts import --platform; Device Lab os names): an identity of that OS takes it,
# one of another OS never (identity_platform: iOS takes the Mac's, ChromeOS Linux's). No platform: every identity's.
PLATFORMS = ("macos", "windows", "android", "linux")
HOST_PLATFORM = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
PLATFORM_FILE = ".lds-platform.json"  # name -> {platform, how, size, mtime_ns} of each file an import tagged
# name -> {sha256, size, mtime_ns}: a library file an import rewrote (hvgl_readable) and the SHA-256 of the user's file,
# so the same file imported again is the one already there
REWRITTEN_FILE = ".lds-rewritten.json"
# A user's import (`lds fonts import`, POST /device-lab/fonts/import): font files and zip/tar archives of them. A Mac's
# font directories hold 782 MB (Apple Color Emoji alone 192 MB), Windows Server 2025's 408 MB.
MAX_IMPORT_UPLOAD = 2 << 30  # bytes of one request's files
MAX_IMPORT_FONT = 256 << 20  # bytes of one font file read from an archive: a larger member is cut off and refused
MAX_IMPORT_TOTAL = 4 << 30  # bytes read from one import's archives (a zip bomb ends here)
MAX_IMPORT_MEMBERS = 10000  # archive entries looked at
ARCHIVE_EXTS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2")
# A path's directories that say whose files they are (an archive's member names, a copied tree): a Mac's
# /System/Library and /Library/Fonts (its Monotype and Microsoft files say no Apple), Windows' Fonts folders, Android's
_PATH_HINTS = (("/system/library/", "macos"), ("/library/fonts/", "macos"), ("/windows/fonts/", "windows"),
               ("/system/fonts/", "android"), ("/product/fonts/", "android"))  # fmt: skip
# AAT tables only Apple's text stack reads (morx, kerx, trak, sbix ...): a file with one is a Mac's
_APPLE_TABLES = frozenset({b"morx", b"mort", b"feat", b"kerx", b"Zapf", b"prop", b"bsln", b"fdsc", b"just", b"fond",
                           b"ankr", b"opbd", b"lcar", b"trak", b"sbix"})  # fmt: skip


async def _run(*argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    if argv[0] in fontconfig.TOOLS and not shutil.which(argv[0]):  # Windows: the library answers (lds.platform)
        return await asyncio.to_thread(fontconfig.emulate, list(argv), env)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace")


def safe_name(name: str) -> str:
    """A library file name: NFC first (macOS names files decomposed: ヒラギノ's voiced marks became "_"), then only
    word characters, dots, dashes, blanks and parentheses."""
    return re.sub(r"[^\w.\- ()]", "_", unicodedata.normalize("NFC", name))


def _font_name(name: str, n: int = 0) -> str:
    """Keep the extension and any collision suffix within the library and filesystem limits."""
    clean = Path(safe_name(name).lstrip(".") or "font")
    suffix = (f" ({n})" if n else "") + clean.suffix
    if clean.suffix.lower() not in FONT_EXTS:
        return clean.name  # rejected before opening the file
    stem = clean.stem[: 120 - len(suffix)].encode()[: 255 - len(suffix)].decode(errors="ignore")
    return stem + suffix


def parse_families(text: str) -> set[str]:
    """fc-list/fc-query '%{family}' lines: every (localized) name of a face, comma-separated."""
    return {name.replace("\\", "").strip() for line in text.splitlines() for name in re.split(r"(?<!\\),", line)} - {""}


class FontLibrary:
    def __init__(self, data_dir: Path) -> None:
        self.dir = ensure_private_dir(data_dir / "fonts")
        self._hashes: dict[str, str] | None = None
        self._scans: dict[bool, builtins.list[tuple[Path, str]]] = {}  # library_only -> fc-list's (file, line)
        self._cache: dict[tuple[str, bool, str | None], Any] = {}  # (what, library_only, platform) -> its result

    def _forget(self) -> None:
        """The library changed (a file, a platform): every cached answer goes."""
        self._hashes, self._scans, self._cache = None, {}, {}

    def path(self, name: str) -> Path:
        # NFC for the check only: files a Mac named decomposed (ヒラギノ's voiced marks) keep their name on disk
        if not _NAME.fullmatch(unicodedata.normalize("NFC", name)) or name.startswith("."):
            raise LdsError("bad_name", f"{name!r} is not a font file name")
        p = self.dir / name
        if p.is_symlink() or not p.is_file():
            raise NotFound("font", name)
        return p

    async def faces(self, path: Path) -> builtins.list[dict[str, str]]:
        """Faces fontconfig reads from the file; refuses files it cannot parse."""
        if not fontconfig.available("fc-query"):
            raise LdsError("fontconfig_missing", "fc-query is not installed", status=503, hint="apt install fontconfig")
        rc, out = await _run("fc-query", "-f", "%{family[0]}|%{style[0]}|%{postscriptname}\n", str(path))
        faces = [
            dict(zip(("family", "style", "postscript_name"), ln.split("|", 2), strict=True))
            for ln in out.splitlines()
            if ln.count("|") >= 2 and ln.split("|", 1)[0]
        ]
        if rc != 0 or not faces:
            raise LdsError("font_unreadable", "fontconfig cannot read a font family from this file", status=415)
        return faces

    async def list(self) -> builtins.list[dict[str, Any]]:
        """Each file with its faces, families and platform (platforms(): its OS and how LDS knows it, or None)."""
        out, tagged = [], await asyncio.to_thread(platforms, self.dir)
        for p in sorted(self.dir.iterdir()):
            if not p.is_symlink() and p.is_file() and not p.name.startswith(".") and p.suffix.lower() in FONT_EXTS:
                try:
                    faces = await self.faces(p)
                except LdsError:
                    continue
                out.append(
                    {
                        "name": p.name,
                        "size": p.stat().st_size,
                        "faces": faces,
                        "families": sorted({f["family"] for f in faces}),
                        **dict(zip(("platform", "platform_source"), tagged.get(p.name, (None, None)), strict=True)),
                    }
                )
        return out

    async def add(self, filename: str, data: bytes) -> dict[str, Any]:
        safe = _font_name(Path(filename).name)
        if Path(safe).suffix.lower() not in FONT_EXTS:
            raise LdsError("font_type", f"{safe}: fonts are .ttf, .otf or .ttc files", status=415)
        if len(data) > MAX_FONT:
            raise LdsError("too_large", f"font files are limited to {MAX_FONT >> 20} MiB", status=413)
        if not data.startswith(MAGIC):
            raise LdsError("font_type", f"{safe} is not a TrueType/OpenType font", status=415)
        fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=Path(safe).suffix, dir=self.dir)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            source = await asyncio.to_thread(make_readable, tmp)
            faces = await self.faces(tmp)
            # the free name is picked after the last await: a concurrent upload of the same name cannot take it too
            target, n = self.dir / safe, 1
            while target.exists():
                target = self.dir / _font_name(safe, n)
                n += 1
            tmp.replace(target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if source:
            await asyncio.to_thread(self._rewritten, target.name, source)
        self._forget()
        return {
            "name": target.name,
            "size": len(data),
            "faces": faces,
            "families": sorted({f["family"] for f in faces}),
        }

    def origins(self) -> dict[str, str]:
        """Name -> "fetched" or "imported" of each file LDS put here itself (lds_made); blocking."""
        return lds_made(self.dir)

    def mark(self, name: str, origin: str) -> None:
        """Records library file `name` as one LDS put here itself ("fetched" or "imported"); blocking."""
        p = self.path(name)
        with p.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        st = p.stat()
        with _ORIGIN_LOCK:
            record = _read_origins(self.dir)
            record[name] = {"origin": origin, "sha256": sha, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
            _write_origins(self.dir, record)

    async def add_file(self, source: Path, name: str | None = None) -> dict[str, Any]:
        """A font file of this machine copied into the library (`lds fonts import-system`, a download of open_fonts),
        as `name` (its own without one): add()'s checks but the size limit, which guards uploads (Apple Color Emoji is
        192 MB)."""
        with source.open("rb") as f:
            head = f.read(4)
        if source.suffix.lower() not in FONT_EXTS or not head.startswith(MAGIC):
            raise LdsError("font_type", f"{source.name} is not a TrueType/OpenType font", status=415)
        safe = _font_name(name or source.name)
        fd, tmp_name = tempfile.mkstemp(prefix=".import-", suffix=Path(safe).suffix, dir=self.dir)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            await asyncio.to_thread(shutil.copyfile, source, tmp)
            original = await asyncio.to_thread(make_readable, tmp)
            faces = await self.faces(tmp)
            target, n = self.dir / safe, 1
            while target.exists():
                target = self.dir / _font_name(safe, n)
                n += 1
            tmp.replace(target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if original:
            await asyncio.to_thread(self._rewritten, target.name, original)
        self._forget()
        return {"name": target.name, "faces": faces, "families": sorted({f["family"] for f in faces})}

    def _rewritten(self, name: str, sha256: str) -> None:
        """Records that library file `name` is the user's file of `sha256` rewritten (make_readable); blocking."""
        st = (self.dir / name).stat()
        with _ORIGIN_LOCK:
            record = _read_json(self.dir / REWRITTEN_FILE)
            record[name] = {"sha256": sha256, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
            _write_json(self.dir / REWRITTEN_FILE, record)

    def set_platform(self, name: str, platform: str | None, how: str) -> None:
        """Records library file `name` as `platform`'s (PLATFORMS; None: every identity's), found by `how` (explicit,
        host, capture, aosp, path, metadata, postscript, batch); blocking."""
        st = self.path(name).stat()
        with _ORIGIN_LOCK:
            record = _read_json(self.dir / PLATFORM_FILE)
            record[name] = {"platform": platform, "how": how, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
            _write_json(self.dir / PLATFORM_FILE, record)
        self._forget()

    def delete(self, name: str) -> None:
        self.path(name).unlink()
        with _ORIGIN_LOCK:
            record = _read_origins(self.dir)
            if record.pop(name, None) is not None:
                _write_origins(self.dir, record)
            for side in (PLATFORM_FILE, REWRITTEN_FILE):
                tags = _read_json(self.dir / side)
                if tags.pop(name, None) is not None:
                    _write_json(self.dir / side, tags)
        self._forget()

    async def hashes(self) -> dict[str, str]:
        """SHA-256 -> file name of each library file (the Device Lab compares a capture's font files with them);
        cached until the library changes."""
        if self._hashes is None:
            self._hashes = await asyncio.to_thread(digests, self.dir)
        return dict(self._hashes)

    async def available_families(self, platform: str | None = None) -> set[str]:
        """System fonts (fc-list) plus the library (`platform`: its files an identity of that OS takes,
        foreign_files); cached until the library changes."""
        key = ("families", False, platform)
        if key not in self._cache:
            skip = {p.name for p in await asyncio.to_thread(foreign_files, self.dir, platform)}
            self._cache[key] = await installed_families(self.dir, skip)
        return set(self._cache[key])

    async def _scan(self, library_only: bool) -> builtins.list[tuple[Path, str]]:
        """fc-list's (file, 'families<TAB>color<TAB>charset') of the installed fonts and the library
        (`library_only`: the library's alone); cached until the library changes."""
        if library_only not in self._scans:
            out = ""
            if fontconfig.available("fc-list"):
                from lds.runtime.browser import emulation  # not at the top: the runtime imports lds.devicelab

                with tempfile.TemporaryDirectory(prefix="lds-fc-") as d:
                    conf = Path(d) / "fonts.conf"
                    fonts = self.dir if self.dir.is_dir() else None
                    text = (
                        emulation.fontconfig_conf(None, fonts, cache=Path(d) / "cache", library_only=True)
                        if library_only
                        else emulation.fontconfig_conf(None, fonts)
                    )
                    conf.write_text(text, encoding="utf-8")
                    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d, "FONTCONFIG_FILE": str(conf)}
                    fmt = "%{file}\t%{family}\t%{color}\t%{charset}\n"
                    out = (await _run("fc-list", "--format", fmt, env=env))[1]
                    out = await self._windows_names(out, env)
            self._scans[library_only] = [(Path(f), rest) for f, _, rest in (ln.partition("\t") for ln in
                                                                          out.splitlines()) if rest]  # fmt: skip
        return self._scans[library_only]

    async def _windows_names(self, out: str, env: dict[str, str]) -> str:
        """_scan's lines with the families a Windows identity's set gives the library's Windows files, as the launch
        does (manager: windows_instance_rules of the library): a named instance's DirectWrite family ("Segoe UI
        Variable Display", "Sitka Small"), a static face's WWS one ("Franklin Gothic"), never a variable font's
        typographic one ("Segoe UI Variable", "Sitka"), which Chrome on Windows 11 does not find (without
        these rules the resolver would list those names as missing from the library on Linux and macOS)."""
        windows = {n for n, (plat, _how) in (await asyncio.to_thread(platforms, self.dir)).items() if plat == "windows"}
        if not windows:
            return out
        from lds.runtime.browser import emulation  # not at the top: the runtime imports lds.devicelab

        inst = (await _run("fc-list", "--format", emulation.INSTANCE_FORMAT, env=env))[1]
        inst = "\n".join(x for x in inst.splitlines() if Path(x.split("|")[0]).name in windows)
        add: dict[str, set[str]] = {}
        for file, _style, name in emulation.windows_instances(inst):
            add.setdefault(file, set()).add(name)
        drop: dict[str, set[str]] = {}
        for file, family in emulation.windows_typographic_families(inst):
            drop.setdefault(file, set()).add(family.casefold())
        lines = []
        for line in out.splitlines():
            file, _, rest = line.partition("\t")
            families, _, more = rest.partition("\t")
            if file in add or file in drop:
                names = [x for x in re.split(r"(?<!\\),", families) if x.casefold() not in drop.get(file, set())]
                names += sorted(add.get(file, set()) - set(names))
                families = ",".join(names)
            lines.append(f"{file}\t{families}\t{more}")
        return "\n".join(lines)

    async def _lines(self, library_only: bool, platform: str | None) -> builtins.list[str]:
        """_scan's lines without the library files of another OS than `platform`'s."""
        skip = set(await asyncio.to_thread(foreign_files, self.dir, platform))
        return [rest for file, rest in await self._scan(library_only) if file not in skip]

    async def script_fonts(
        self, library_only: bool = False, platform: str | None = None
    ) -> dict[str, builtins.list[str]]:
        """The installed families (system and library; `library_only`: the library's alone; `platform`: without
        another OS's library files) that draw each script of the capture's coverage probe, the likeliest fallback
        first; cached until the library changes."""
        key = ("scripts", library_only, platform)
        if key not in self._cache:
            self._cache[key] = script_families("\n".join(await self._lines(library_only, platform)))
        return {k: list(v) for k, v in self._cache[key].items()}

    async def library_families(self, platform: str | None = None) -> set[str]:
        """The families of the library's files alone (no system font; `platform`: without another OS's files) as
        fontconfig's scan of its directory lists them: what a library-only set can show. Not each file's own query:
        Windows' fontconfig scanned no file whose name the ANSI code page cannot spell (win-0033), and the
        report said a page had those families. Cached until the library changes."""
        key = ("library_families", True, platform)
        if key not in self._cache:
            lines = await self._lines(True, platform)
            self._cache[key] = parse_families("\n".join(ln.partition("\t")[0] for ln in lines))
        return set(self._cache[key])


def system_font_files(dirs: Iterable[str] = fontconfig.SYSTEM_FONT_DIRS) -> dict[str, Path]:
    """SHA-256 -> path of each font file in this OS's font directories (lds.platform.fontconfig.SYSTEM_FONT_DIRS:
    Windows' and the user's, macOS's system, local and user ones, Linux's), subdirectories too; an entry that is a
    file is taken itself."""
    out: dict[str, Path] = {}
    for d in dirs:
        root = Path(d)
        for p in sorted(root.rglob("*")) if root.is_dir() else (root,):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in FONT_EXTS:
                with contextlib.suppress(OSError), p.open("rb") as f:
                    out.setdefault(hashlib.file_digest(f, "sha256").hexdigest(), p)
    return out


async def import_system(
    library: FontLibrary, faces: list[dict[str, Any]] | None = None, dry_run: bool = False,
    dirs: Iterable[str] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """`lds fonts import-system`: this licensed machine's own font files into the library, each copied once.
    With a snapshot's faces (fonts.faces, the device's files by SHA-256) only the files of that device are taken
    and the faces this machine has no file for are listed; LDS ships no Apple or Microsoft font. A face no file's
    SHA-256 has is found by its PostScript name: Chrome on macOS gives Local Font Access a font rebuilt from
    CoreText's tables, never the file (font_metadata.cc, SkTypeface_Mac::onOpenStream). `dirs`: the directories
    searched (default SYSTEM_FONT_DIRS plus the OS font system's own files and names, fontconfig.os_font_files)."""
    device = [f for f in faces or [] if isinstance(f, dict) and (f.get("sha256") or f.get("postscript_name"))]
    if faces is not None and not device:
        raise LdsError(
            "snapshot_without_font_files",
            "the snapshot names no font file of the device (fonts.faces: its browser gave no Local Font Access, "
            "as Safari)",
            status=422,
            hint="import without --snapshot, or capture the device in Chrome with Local Font Access",
        )
    os_files = await asyncio.to_thread(fontconfig.os_font_files) if dirs is None else {}
    # the OS's files first: a copy of one elsewhere keeps the path the OS names (one path per SHA-256)
    files = await asyncio.to_thread(
        system_font_files, [*sorted(set(os_files.values())), *(fontconfig.SYSTEM_FONT_DIRS if dirs is None else dirs)]
    )
    have = await library.hashes()
    by_name = await postscript_files(files) if any(f.get("sha256") not in files for f in device) else {}
    file_hash = {str(p): h for h, p in files.items()}
    by_name |= {n: file_hash[p] for n, p in os_files.items() if p in file_hash}  # the OS's own names come first
    found = {id(f): f.get("sha256") if f.get("sha256") in files else by_name.get(str(f.get("postscript_name")))
             for f in device}  # fmt: skip
    wanted = {h for h in found.values() if h}
    take = {h: p for h, p in files.items() if h not in have and (faces is None or h in wanted)}
    added: list[str] = []
    refused: dict[str, str] = {}
    for p in sorted(take.values(), key=lambda x: x.name):
        if dry_run:
            added.append(p.name)
            continue
        try:
            name = (await library.add_file(p))["name"]
            await asyncio.to_thread(library.mark, name, "imported")
            await asyncio.to_thread(library.set_platform, name, HOST_PLATFORM, "host")  # this machine's OS's file
            added.append(name)
        except LdsError as e:
            refused[p.name] = e.message
    missing = sorted({str(f.get("postscript_name") or f.get("family")) for f in device if not found[id(f)]})
    return {
        "added": added,
        "present": sum(h in have for h in files),
        "files": len(files),
        "refused": refused,
        "matched": len(wanted) if faces is not None else None,
        "missing": missing,
        "dry_run": dry_run,
    }


def _members(source: Path, display: str) -> Generator[tuple[str, Any], None, None]:
    """(name, opener) of each regular file of an upload: a font file itself, or each member of a zip or tar archive
    (never extracted by its name: no path leaves the import; links, devices and directories are no members). A tar's
    declared sizes count against MAX_IMPORT_TOTAL (reading past a member decompresses it)."""
    low = display.lower()
    if low.endswith((".zip",)):
        with zipfile.ZipFile(source) as zf:
            for n, info in enumerate(zf.infolist()):
                if n >= MAX_IMPORT_MEMBERS:
                    raise LdsError("too_many_members", f"{display}: more than {MAX_IMPORT_MEMBERS} entries", status=413)
                if not info.is_dir():
                    yield info.filename, functools.partial(zf.open, info)
    elif low.endswith(ARCHIVE_EXTS):
        declared = 0
        with tarfile.open(source, "r:*") as tf:
            for n, m in enumerate(tf):
                declared += m.size
                if n >= MAX_IMPORT_MEMBERS or declared > MAX_IMPORT_TOTAL:
                    raise LdsError("archive_too_large", f"{display}: more than {MAX_IMPORT_MEMBERS} entries or "
                                   f"{MAX_IMPORT_TOTAL >> 30} GiB", status=413)  # fmt: skip
                if m.isreg():
                    yield m.name, functools.partial(tf.extractfile, m)
    else:
        yield display, functools.partial(source.open, "rb")  # bytes: a font file uploaded as itself


def _copy_capped(src: Any, dest: Path, budget: list[int]) -> str:
    """Copies `src` to `dest` up to MAX_IMPORT_FONT bytes and the import's remaining `budget` ([bytes]); its
    SHA-256."""
    digest = hashlib.sha256()
    with src() as f, dest.open("wb") as out:
        size = 0
        while chunk := f.read(1 << 20):
            size += len(chunk)
            budget[0] -= len(chunk)
            if size > MAX_IMPORT_FONT:
                raise LdsError("too_large", f"font files are limited to {MAX_IMPORT_FONT >> 20} MiB", status=413)
            if budget[0] < 0:
                raise LdsError("import_too_large", f"an import reads at most {MAX_IMPORT_TOTAL >> 30} GiB", status=413)
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


async def _detect(
    path: Path, name: str, sha: str, platform: str | None, known: dict[str, str], aosp: frozenset[str]
) -> tuple[str | None, str | None]:
    """(platform, how) of an imported file before its faces are read (import_fonts' order); (None, None): unknown."""
    if platform:
        return platform, "explicit"
    if osn := known.get(sha):
        return osn, "capture"
    if sha in aosp:
        return "android", "aosp"
    if osn := path_platform(name):
        return osn, "path"
    if osn := await asyncio.to_thread(intrinsic_platform, path):
        return osn, "metadata"
    return None, None


async def import_fonts(
    library: FontLibrary, uploads: list[tuple[str, Path]], platform: str | None = None, dry_run: bool = False,
    known: dict[str, str] | None = None, known_ps: dict[str, str] | None = None, work: Path | None = None,
    progress: Any = None,
) -> dict[str, Any]:  # fmt: skip
    """`lds fonts import`: the user's own font files, at their own licence, into the library, each
    once and through add_file's checks; `uploads`: (name, path) of font files and zip/tar archives of them. Each file's
    platform: `platform` (explicit), else the OS a capture's file of that SHA-256 is (`known`) or AOSP's, else its
    path's (path_platform), else what the file says (intrinsic_platform), else the OS whose captures alone name its
    PostScript name (`known_ps`), else the one OS all the import's other files have (one machine's copy), else none.
    A file the library already has keeps its name and gets the platform when it had none or one is given."""
    from lds.runtime.browser import android_fonts

    aosp = android_fonts.aosp_sha256()
    have = await library.hashes()
    tagged = await asyncio.to_thread(platforms, library.dir)
    budget = [MAX_IMPORT_TOTAL]
    added: list[str] = []
    refused: dict[str, str] = {}
    found: dict[str, tuple[str | None, str | None]] = {}  # library (or, dry, would-be) name -> (platform, how)
    seen: set[str] = set()
    present = skipped = 0
    unreadable = (OSError, RuntimeError, ValueError, EOFError, zipfile.BadZipFile, tarfile.TarError, zlib.error,
                  lzma.LZMAError)  # fmt: skip
    n = 0
    with tempfile.TemporaryDirectory(prefix="lds-fontimp-", dir=work) as tmp:
        for i, (display, source) in enumerate(uploads):
            if budget[0] < 0:
                break
            if progress is not None:
                await progress(0.05 + 0.85 * i / max(1, len(uploads)), f"reading {display}")
            members = _members(source, display)  # advanced in a thread, the archive open until it ends
            try:
                while (item := await asyncio.to_thread(next, members, None)) is not None:
                    name, opener = item
                    base = name.replace("\\", "/").rsplit("/", 1)[-1]
                    if Path(base).suffix.lower() not in FONT_EXTS or base.startswith("."):
                        skipped += 1
                        continue
                    n += 1
                    dest = Path(tmp) / str(n) / _font_name(base)
                    dest.parent.mkdir()
                    try:
                        sha = await asyncio.to_thread(_copy_capped, opener, dest, budget)
                        if sha in seen:
                            continue
                        seen.add(sha)
                        plat, how = await _detect(dest, name, sha, platform, known or {}, aosp)
                        if sha in have:
                            present += 1
                            if platform or tagged.get(have[sha], (None, None))[1] in (None, "metadata"):
                                found[have[sha]] = (plat, how)
                            continue
                        if dry_run:
                            with dest.open("rb") as f:
                                if not f.read(4).startswith(MAGIC):
                                    raise LdsError("font_type", f"{base} is not a TrueType/OpenType font", status=415)
                            await asyncio.to_thread(make_readable, dest)  # as add_file: PingFangUI.ttc (hvgl) reads
                            faces, lib_name = await library.faces(dest), dest.name
                        else:
                            entry = await library.add_file(dest)
                            faces, lib_name = entry["faces"], entry["name"]
                        added.append(lib_name)
                        if plat is None:
                            names = {(known_ps or {}).get(f.get("postscript_name") or "") for f in faces} - {None}
                            if len(names) == 1:
                                plat, how = names.pop(), "postscript"
                        found[lib_name] = (plat, how)
                    except LdsError as e:
                        refused[name] = e.message
                        if e.code == "import_too_large":
                            break
                    except unreadable as e:
                        refused[name] = f"unreadable: {e}"
                    finally:
                        dest.unlink(missing_ok=True)
                        dest.parent.rmdir()
            except LdsError as e:
                refused[display] = e.message
            except unreadable as e:
                refused[display] = f"not a readable font or archive: {e}"
            finally:
                members.close()
    one = {plat for plat, _how in found.values() if plat}
    if len(one) == 1:  # the files that say nothing take the one OS the others have: a copy of one machine's fonts
        batch = one.pop()
        found = {k: (plat, how) if plat else (batch, "batch") for k, (plat, how) in found.items()}
    if not dry_run:
        for lib_name, (plat, how) in found.items():
            if plat and how != "metadata":  # what the file says is read again each time; the rest is recorded
                await asyncio.to_thread(library.set_platform, lib_name, plat, how or "explicit")
    counts: dict[str, int] = {}
    for plat, _how in found.values():
        counts[plat or "none"] = counts.get(plat or "none", 0) + 1
    return {"added": added, "present": present, "skipped": skipped, "refused": refused, "platforms": counts,
            "files": {k: {"platform": plat, "how": how} for k, (plat, how) in sorted(found.items())},
            "dry_run": dry_run}  # fmt: skip


async def capture_fonts(lab: Any) -> tuple[dict[str, str], dict[str, str]]:
    """(SHA-256 -> platform, PostScript name -> platform) of the font faces the Device Lab's captures name (fonts.faces:
    Chrome's Local Font Access), by each capture's OS; a name two OSes share (ArialMT) is left out."""
    from lds.devicelab.validator import os_name  # not at the top: the validator imports the lab's modules

    snaps = await lab.registry.list_snapshots()
    docs, _status = await lab.registry.docs({s.id for s in snaps})
    sha: dict[str, str] = {}
    ps: dict[str, set[str]] = {}
    for doc in docs.values():
        faces, plat = doc.value("fonts", "faces"), identity_platform(os_name(doc))
        if not plat or not isinstance(faces, list):
            continue
        for f in faces:
            if isinstance(f, dict) and isinstance(f.get("sha256"), str):
                sha[f["sha256"]] = plat
            if isinstance(f, dict) and isinstance(f.get("postscript_name"), str):
                ps.setdefault(f["postscript_name"], set()).add(plat)
    return sha, {k: next(iter(v)) for k, v in ps.items() if len(v) == 1}


async def run_import_job(lab: Any, ctx: Any) -> dict[str, Any]:
    """Job device_lab.import_fonts: import_fonts() of the request's files (ctx.params["staging"], a directory of
    POST /device-lab/fonts/import, removed afterwards), audited as a font change."""
    from lds.devicelab.registry import changed  # not at the top: the registry imports the lab's modules

    staging = Path(ctx.params["staging"])
    try:
        await ctx.progress(0.02, "reading the captures' font manifests")
        known, known_ps = await capture_fonts(lab)
        uploads = [(p.name, p) for d in sorted(staging.iterdir()) if d.is_dir() for p in sorted(d.iterdir())]
        result = await import_fonts(lab.fonts, uploads, ctx.params.get("platform"), bool(ctx.params.get("dry_run")),
                                    known, known_ps, work=staging, progress=ctx.progress)  # fmt: skip
    finally:
        await asyncio.to_thread(shutil.rmtree, staging, True)
    if not result["dry_run"]:
        await changed(
            lab.c,
            "font",
            "import",
            "files",
            ctx.params.get("actor") or "system",
            {"added": len(result["added"]), "present": result["present"], "platforms": result["platforms"]},
        )
    return result


async def postscript_files(files: dict[str, Path]) -> dict[str, str]:
    """PostScript name -> SHA-256 of the file (system_font_files()) with that face, by fc-query; {} without it."""
    if not fontconfig.available("fc-query"):
        return {}
    by_path = {str(p): h for h, p in files.items()}
    paths = list(by_path)
    out: dict[str, str] = {}
    for i in range(0, len(paths), 200):  # a Windows command line holds 32k characters
        for line in (await _run("fc-query", "-f", "%{file}\t%{postscriptname}\n", *paths[i : i + 200]))[1].splitlines():
            file, _, name = line.partition("\t")
            if name and file in by_path:
                out.setdefault(name, by_path[file])
    return out


async def run_system_job(lab: Any, ctx: Any) -> dict[str, Any]:
    """Job device_lab.system_fonts: import_system() into the Device Lab's library (the snapshot's faces when one is
    named), audited as a font change."""
    from lds.devicelab.registry import changed  # not at the top: the registry imports the lab's modules

    faces = None
    if sid := ctx.params.get("snapshot_id"):
        data = (await lab.registry.get_snapshot(sid)).data
        found = (o for o in data.get("observations", []) if (o.get("category"), o.get("name")) == ("fonts", "faces"))
        obs: dict[str, Any] = next(found, {})
        faces = obs.get("value") if isinstance(obs.get("value"), list) else []
    await ctx.progress(0.05, "reading this machine's font files")
    result = await import_system(lab.fonts, faces, bool(ctx.params.get("dry_run")))
    if not result["dry_run"]:
        await changed(lab.c, "font", "import_system", sid or "all", ctx.params.get("actor") or "system",
                      {"added": len(result["added"]), "present": result["present"]})  # fmt: skip
    return result


def _read_origins(directory: Path) -> dict[str, dict[str, Any]]:
    """The provenance record; a library without one gets it from the files' identity first (_legacy_origins)."""
    path = directory / ORIGIN_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        files = doc.get("files") if isinstance(doc, dict) else None
        if isinstance(files, dict):
            return {k: v for k, v in files.items() if isinstance(v, dict)}
    except FileNotFoundError:
        if directory.is_dir():
            record = _legacy_origins(directory)
            _write_origins(directory, record)
            return record
    except (OSError, ValueError):
        pass
    return {}


def _write_origins(directory: Path, record: dict[str, dict[str, Any]]) -> None:
    tmp = directory / f"{ORIGIN_FILE}.tmp"
    tmp.write_text(json.dumps({"version": 1, "files": record}, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(directory / ORIGIN_FILE)


def _legacy_origins(directory: Path) -> dict[str, dict[str, Any]]:
    """A library from before the record: a file identical to one LDS pins or pinned (open_fonts.json, its replaced
    pins), to a file of a known AOSP release (android_fonts names.json's aosp_sha256), to one an earlier LDS setup
    copied there (EARLIER_SETUP_SHA256) or to this host's own font file
    of that name (an import from this machine, or an earlier copy of its distribution's fonts) is LDS's; the rest the
    user's. Earlier copies of Ubuntu's Noto Sans Thai, Noto Serif and Noto Naskh Arabic (whose names are no AOSP
    release's) would otherwise shadow Android 17's files as if a device's own."""
    from lds.devicelab import open_fonts
    from lds.platform.fontconfig import SYSTEM_FONT_DIRS
    from lds.runtime.browser import android_fonts

    known = {f["sha256"] for f in open_fonts.manifest()["fonts"]}
    known |= {old for f in open_fonts.manifest()["fonts"] for old in f.get("replaces", [])}
    known |= set(android_fonts.aosp_sha256()) | EARLIER_SETUP_SHA256
    host: dict[str, list[Path]] = {}
    for d in SYSTEM_FONT_DIRS:
        for dirpath, _dirs, names in os.walk(d):
            for n in names:
                host.setdefault(n, []).append(Path(dirpath) / n)

    def sha(p: Path) -> str:
        with p.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    out: dict[str, dict[str, Any]] = {}
    for p in sorted(directory.iterdir()):  # not digests(): the same bytes may be there under two names
        if p.is_symlink() or not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in FONT_EXTS:
            continue
        name, digest = p.name, sha(p)
        same_size = [h for h in host.get(name, []) if h.is_file() and h.stat().st_size == p.stat().st_size]
        origin = "fetched" if digest in known else "imported" if any(sha(h) == digest for h in same_size) else None
        if origin:
            st = p.stat()
            out[name] = {"origin": origin, "sha256": digest, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    return out


def lds_made(directory: Path) -> dict[str, str]:
    """Name -> origin of each library file LDS put there itself and that still holds the recorded bytes (its size and
    modification time); a file of that name the user put there since is the user's."""
    out = {}
    with _ORIGIN_LOCK:
        record = _read_origins(directory)
    for name, entry in record.items():
        try:
            st = (directory / name).stat()
        except OSError:
            continue
        if (st.st_size, st.st_mtime_ns) == (entry.get("size"), entry.get("mtime_ns")):
            out[name] = str(entry.get("origin"))
    return out


def digests(directory: Path) -> dict[str, str]:
    """SHA-256 -> file name of each font file in `directory` now (empty when it does not exist); a file an import
    rewrote (make_readable) also under the SHA-256 of the user's file while it holds the recorded bytes."""
    out: dict[str, str] = {}
    for p in sorted(directory.iterdir()) if directory.is_dir() else ():
        if not p.is_symlink() and p.is_file() and not p.name.startswith(".") and p.suffix.lower() in FONT_EXTS:
            with p.open("rb") as f:
                out[hashlib.file_digest(f, "sha256").hexdigest()] = p.name
    with _ORIGIN_LOCK:
        record = _read_json(directory / REWRITTEN_FILE) if directory.is_dir() else {}
    for name, entry in record.items():
        try:
            st = (directory / name).stat()
        except OSError:
            continue
        if (st.st_size, st.st_mtime_ns) == (entry.get("size"), entry.get("mtime_ns")):
            out.setdefault(str(entry.get("sha256")), name)
    return out


def _read_json(path: Path) -> dict[str, dict[str, Any]]:
    """The "files" map of a library record (PLATFORM_FILE); {} without one."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = doc.get("files") if isinstance(doc, dict) else None
    return {k: v for k, v in files.items() if isinstance(v, dict)} if isinstance(files, dict) else {}


def _write_json(path: Path, files: dict[str, dict[str, Any]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "files": files}, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def identity_platform(os_name: str | None) -> str | None:
    """The library platform whose files an identity of `os_name` (validator.os_name, chrome_ranges.target_os) takes:
    an iPhone's and iPad's are Apple's (macos), a Chromebook's Linux's; None for an unknown OS (no file left out)."""
    return {"ios": "macos", "chromeos": "linux"}.get(os_name or "", os_name if os_name in PLATFORMS else None)


def env_platform(env: dict[str, Any]) -> str | None:
    """identity_platform of an environment document's OS (chrome_ranges.target_os of its User-Agent, platform and
    mobile), this host's when it names none (a profile keeping this host's identity)."""
    from lds.schemas.environment import BrowserEnvironmentConfig  # not at the top: the schemas import the runtime
    from lds.services.chrome_ranges import target_os

    found = target_os(
        BrowserEnvironmentConfig.model_construct(
            client_hints=None,
            user_agent=env.get("user_agent"),
            platform=env.get("platform"),
            mobile=bool(env.get("mobile")),
        )
    )
    return identity_platform(found) if found else HOST_PLATFORM


def path_platform(name: str) -> str | None:
    """The OS a file's path names (_PATH_HINTS): an archive member's or a copied tree's directories."""
    low = "/" + name.replace("\\", "/").lower()
    return next((plat for hint, plat in _PATH_HINTS if hint in low), None)


def _sfnt_marks(path: Path) -> tuple[set[bytes], bytes, str]:
    """(table tags, OS/2 vendor, name strings: copyright, trademark, manufacturer, description, licence) of a font
    file's first face; read by offset, so a 192 MB file costs a few KB."""
    with path.open("rb") as f:
        head = f.read(12)
        if head[:4] == b"ttcf":
            f.seek(struct.unpack(">I", f.read(4))[0])
            head = f.read(12)
        n = struct.unpack(">H", head[4:6])[0]
        recs = f.read(16 * min(n, 128))
        tables = {recs[i : i + 4]: struct.unpack(">II", recs[i + 8 : i + 16]) for i in range(0, len(recs) - 15, 16)}
        vendor = b""
        if b"OS/2" in tables:
            f.seek(tables[b"OS/2"][0] + 58)
            vendor = f.read(4)
        texts = []
        if b"name" in tables:
            f.seek(tables[b"name"][0])
            data = f.read(min(tables[b"name"][1], 1 << 20))
            count, base = struct.unpack(">HH", data[2:6])
            for i in range(min(count, 2000)):
                pid, enc, _lang, nid, ln, off = struct.unpack(">6H", data[6 + 12 * i : 18 + 12 * i])
                if nid in (0, 7, 8, 10, 13) and pid in (0, 1, 3):
                    raw = data[base + off : base + off + ln]
                    texts.append(raw.decode("mac_roman" if pid == 1 and enc == 0 else "utf-16-be", "replace"))
    return set(tables), vendor, "\n".join(texts)


def _checksum(data: bytes) -> int:
    data += b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def hvgl_readable(data: bytes) -> bytes | None:
    """An hvgl font (Apple's Hierarchical Variation Fonts: PingFang since macOS 26) whose faces have no other outlines,
    rewritten so FreeType and fontconfig open it (they refuse a TrueType face without loca): each face gets an empty
    glyf and loca, its head the short loca format; every other table keeps its bytes and alignment. The engines draw
    the hvgl outlines (native/hvgl/lds_hvgl.h). None: not such a font."""
    ttc = data[:4] == b"ttcf"
    if len(data) < 12:
        return None
    starts = [0]
    if ttc:
        count = struct.unpack_from(">I", data, 8)[0]
        if not 1 <= count <= 1024 or 12 + 4 * count > len(data):
            return None
        starts = list(struct.unpack_from(f">{count}I", data, 12))
        if len(set(starts)) != count:
            return None
    faces = []
    # Faces may share tables, but each directory and the generated loca cost space per face.
    records = generated = 0
    for at in starts:
        if at + 12 > len(data):
            return None
        n = struct.unpack_from(">H", data, at + 4)[0]
        records += n
        if n > 4093 or records > 65536 or at + 12 + n * 16 > len(data):
            return None
        recs = [struct.unpack_from(">4sIII", data, at + 12 + 16 * i) for i in range(n)]
        for tag, _, offset, length in recs:
            if offset + length > len(data) or (tag == b"head" and length != 54):
                return None
            if tag == b"maxp":
                if length < 6:
                    return None
                generated += 2 * (1 + struct.unpack_from(">H", data, offset + 4)[0])
                if generated > 16 << 20:
                    return None
        tags = {r[0] for r in recs}
        if b"hvgl" not in tags or tags & {b"glyf", b"loca", b"CFF ", b"CFF2"} or not {b"head", b"maxp"} <= tags:
            return None
        faces.append((data[at : at + 4], recs))
    dir_size = (12 + 4 * len(starts) if ttc else 0) + sum(12 + 16 * (len(r) + 2) for _, r in faces)
    shift = dir_size + (-dir_size % 8)  # the old bytes move by a multiple of 8: hvgl stays Float64-aligned
    tail = bytearray()
    added: dict[bytes, int] = {}

    def put(blob: bytes) -> int:
        if blob not in added:
            tail.extend(b"\0" * (-(len(data) + len(tail)) % 4))
            added[blob] = shift + len(data) + len(tail)
            tail.extend(blob)
        return added[blob]

    dirs, offsets = bytearray(), []
    for version, recs in faces:
        table = {r[0]: r for r in recs}
        head = bytearray(data[table[b"head"][2] : table[b"head"][2] + table[b"head"][3]])
        head[8:12], head[50:52] = b"\0\0\0\0", b"\0\0"  # no whole-font checksum; loca of 16-bit offsets
        glyphs = struct.unpack_from(">H", data, table[b"maxp"][2] + 4)[0]
        new = {tag: (tag, cs, off + shift, ln) for tag, cs, off, ln in recs}
        for tag, blob in ((b"head", bytes(head)), (b"glyf", b"\0\0\0\0"), (b"loca", bytes(2 * (glyphs + 1)))):
            new[tag] = (tag, _checksum(blob), put(blob), len(blob))
        n = len(new)
        es = 1 << (n.bit_length() - 1)
        offsets.append((12 + 4 * len(starts) if ttc else 0) + len(dirs))
        dirs += struct.pack(">4sHHHH", version, n, 16 * es, es.bit_length() - 1, 16 * (n - es))
        dirs += b"".join(struct.pack(">4sIII", *new[tag]) for tag in sorted(new))
    front = struct.pack(f">4sII{len(starts)}I", b"ttcf", 0x00010000, len(starts), *offsets) if ttc else b""
    out = bytearray(front + dirs)
    out += b"\0" * (shift - len(out))
    return bytes(out + data + tail)


def make_readable(path: Path) -> str | None:
    """hvgl_readable() of the file at `path` in place, except on a Mac (CoreText reads PingFang itself, mac-0100);
    the SHA-256 the file had when rewritten, else None."""
    if HOST_PLATFORM == "macos":
        return None
    try:
        if b"hvgl" not in _sfnt_marks(path)[0]:  # its table directory only: the file can be 200 MB
            return None
        data = path.read_bytes()
        out = hvgl_readable(data)
    except (struct.error, IndexError):
        return None
    if out is None:
        return None
    path.write_bytes(out)
    return hashlib.sha256(data).hexdigest()


@functools.lru_cache(maxsize=8192)
def _intrinsic(path: str, _mtime_ns: int, _size: int) -> str | None:
    try:
        tables, vendor, text = _sfnt_marks(Path(path))
    except (OSError, struct.error, IndexError):
        return None
    if "Microsoft supplied font" in text:  # Windows' own files (144 of Windows Server 2025's 145): a Mac's Verdana not
        return "windows"
    if vendor == b"GOOG":  # Noto 3D Emoji stores bitmaps in sbix too
        tables.discard(b"sbix")
    if tables & _APPLE_TABLES or vendor == b"APPL" or re.search(r"\bApple (Inc|Computer)", text):
        return "macos"
    return None


def intrinsic_platform(path: Path) -> str | None:
    """The OS a font file itself says it ships with: Windows' own carry "Microsoft supplied font" in their name table;
    a Mac's AAT tables (morx, trak, sbix ...), Apple's vendor id or an Apple copyright (137 of macOS 26's 373 files:
    its Monotype, Microsoft and Noto files say neither; their path or import batch tells). None: it does not say."""
    try:
        st = path.stat()
    except OSError:
        return None
    return _intrinsic(str(path), st.st_mtime_ns, st.st_size)


def platforms(directory: Path) -> dict[str, tuple[str | None, str | None]]:
    """Name -> (platform, how) of each library font file: an import's record (PLATFORM_FILE) while the file holds the
    recorded bytes, else what the file itself says ("metadata", intrinsic_platform), else (None, None): every
    identity's. Blocking."""
    with _ORIGIN_LOCK:
        record = _read_json(directory / PLATFORM_FILE)
    out: dict[str, tuple[str | None, str | None]] = {}
    for p in sorted(directory.iterdir()) if directory.is_dir() else ():
        if p.is_symlink() or not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in FONT_EXTS:
            continue
        st, entry = p.stat(), record.get(p.name, {})
        if (st.st_size, st.st_mtime_ns) == (entry.get("size"), entry.get("mtime_ns")):
            plat = entry.get("platform")
            out[p.name] = (plat if plat in PLATFORMS else None, str(entry.get("how") or "explicit"))
        else:
            found = _intrinsic(str(p), st.st_mtime_ns, st.st_size)
            out[p.name] = (found, "metadata" if found else None)
    return out


@functools.lru_cache(maxsize=8192)
def _families(path: str, _mtime_ns: int, _size: int) -> frozenset[str]:
    """The family names (name IDs 1 and 16, case-folded) of a font file's faces; empty for one that cannot be read."""
    out: set[str] = set()
    try:
        with open(path, "rb") as f:
            data = f.read(12)
            offsets = [0]
            if data[:4] == b"ttcf":
                count = min(struct.unpack(">I", data[8:12])[0], 64)
                offsets = list(struct.unpack(f">{count}I", f.read(4 * count)))
            for offset in offsets:
                f.seek(offset)
                head = f.read(12)
                n = min(struct.unpack(">H", head[4:6])[0], 128)
                recs = f.read(16 * n)
                tables = {recs[i : i + 4]: struct.unpack(">II", recs[i + 8 : i + 16])
                          for i in range(0, len(recs) - 15, 16)}  # fmt: skip
                if b"name" not in tables:
                    continue
                f.seek(tables[b"name"][0])
                name = f.read(min(tables[b"name"][1], 1 << 20))
                count, base = struct.unpack(">HH", name[2:6])
                for i in range(min(count, 2000)):
                    pid, enc, _lang, nid, ln, off = struct.unpack(">6H", name[6 + 12 * i : 18 + 12 * i])
                    if nid in (1, 16) and pid in (0, 1, 3):
                        raw = name[base + off : base + off + ln]
                        out.add(raw.decode("mac_roman" if pid == 1 and enc == 0 else "utf-16-be", "replace").casefold())
    except (OSError, struct.error, IndexError, ValueError):
        return frozenset()
    return frozenset(out)


def foreign_files(directory: Path | None, platform: str | None) -> list[Path]:
    """The library files an identity of `platform` (identity_platform) never sees: those of another OS, and an open
    font LDS fetched (open_fonts: no OS of its own) whose family one of the identity's OS's files has (the
    AOSP NotoSansAdlam-VF.ttf beside a Mac's own Noto Sans Adlam would draw a Mac identity's Latin at 700, which a Mac
    draws
    in Times Bold). A user's file of no OS stays everyone's (a copy of a Mac's Hiragino whose import record did not
    survive is still the Mac's face). None: the OS is unknown, nothing is left out. Blocking."""
    from lds.devicelab import open_fonts  # not at the top: it imports this module

    if directory is None or platform is None or not directory.is_dir():
        return []
    tagged = platforms(directory)
    fetched = {n for n, origin in lds_made(directory).items() if origin == "fetched" and n in tagged}

    def families(name: str) -> frozenset[str]:
        st = (directory / name).stat()
        return _families(str(directory / name), st.st_mtime_ns, st.st_size)

    emoji_3d = {f["size"] for f in open_fonts.manifest()["fonts"] if f["name"] == ANDROID_EMOJI_3D}
    own: set[str] = set()
    for n, (plat, _how) in tagged.items():
        if plat == platform and fetched:
            own |= families(n)
    # Noto 3D Emoji, whatever put it there, is named "Noto Color Emoji" and would win by fontversion. Only an Android
    # profile that selected it by measurement gets it, through android_fonts.resolve's explicit file pick.
    return [
        directory / n
        for n, (plat, _how) in tagged.items()
        if (plat and plat != platform)
        or n == ANDROID_EMOJI_3D
        or (directory / n).stat().st_size in emoji_3d
        or (not plat and n in fetched and families(n) & own)
    ]


# The coverage probe's letters (capture/src/core/collect/fonts.ts SCRIPTS: test_the_script_letters_are_the_probes)
SCRIPTS = {
    "latin": "A", "greek": "Ω", "cyrillic": "Ж", "armenian": "Ա", "georgian": "ა", "hebrew": "א", "arabic": "ع",
    "syriac": "ܐ", "thaana": "ހ", "nko": "ߊ", "devanagari": "क", "bengali": "ক", "gurmukhi": "ਕ", "gujarati": "ક",
    "oriya": "କ", "tamil": "க", "telugu": "క", "kannada": "ಕ", "malayalam": "ക", "sinhala": "ක", "thai": "ก",
    "lao": "ກ", "tibetan": "ཀ", "myanmar": "က", "khmer": "ក", "mongolian": "ᠠ", "ethiopic": "አ", "cherokee": "Ꭰ",
    "canadian": "ᐁ", "hangul": "한", "hiragana": "あ", "katakana": "ア", "han": "漢", "yi": "ꀀ", "javanese": "ꦄ",
    "tifinagh": "ⴰ", "math": "∑", "symbols": "⚕", "braille": "⠁",
}  # fmt: skip
EMOJI = "\U0001f600"  # the probe's emoji: "color" when a colour font draws it


def script_families(fc_list: str) -> dict[str, list[str]]:
    """Each script's families (and "emoji_color": the colour fonts with the probe's emoji) from fc-list lines
    'families<TAB>color<TAB>charset' (a face's names comma-separated, its own first; charset: space-separated hex code
    points and ranges)."""
    out: dict[str, set[str]] = {}
    want = {**{k: ord(v) for k, v in SCRIPTS.items()}, "emoji_color": ord(EMOJI)}
    for line in fc_list.splitlines():
        family, _, rest = line.partition("\t")
        color, _, charset = rest.partition("\t")
        if not family or "<" in family:
            continue
        ranges = []
        for part in charset.split():
            lo, _, hi = part.partition("-")
            with contextlib.suppress(ValueError):
                ranges.append((int(lo, 16), int(hi or lo, 16)))
        for script, cp in want.items():
            if (script != "emoji_color" or color == "True") and any(lo <= cp <= hi for lo, hi in ranges):
                out.setdefault(script, set()).add(family.split(",")[0])
    return {k: sorted(v, key=lambda f: ("Sans" not in f, len(f), f)) for k, v in sorted(out.items())}


async def installed_families(library: Path | None = None, skip: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """The system's font families (fc-list), plus those of the font files in `library` but the names in `skip`; empty
    without fontconfig."""
    fams: set[str] = set()
    if fontconfig.available("fc-list"):
        with tempfile.TemporaryDirectory(prefix="lds-fc-") as d:
            env = None
            if conf := fontconfig.listing_conf():  # macOS: bitmap-only faces too, as CoreText lists them
                (Path(d) / "fonts.conf").write_text(conf, encoding="utf-8")
                env = {**os.environ, "FONTCONFIG_FILE": str(Path(d) / "fonts.conf")}
            fams |= parse_families((await _run("fc-list", "--format", "%{family}\n", env=env))[1])
        if sys.platform == "win32":  # DirectWrite's families of named instances ("Sitka Small"), as a session has them
            from lds.runtime.browser import emulation  # not at the top: the runtime imports lds.devicelab

            out = (await _run("fc-list", "--format", emulation.INSTANCE_FORMAT))[1]
            fams |= {name for _file, _style, name in emulation.windows_instances(out)}
        lib = library if library is not None and library.is_dir() else None
        files = [str(p) for p in lib.iterdir() if not p.is_symlink() and p.is_file() and p.suffix.lower() in FONT_EXTS
                 and p.name not in skip] if lib else []  # fmt: skip
        if files and fontconfig.available("fc-query"):
            fams |= parse_families((await _run("fc-query", "-f", "%{family}\n", *files))[1])
            # and the DirectWrite names of the library's named instances, which a Windows identity's fontconfig gives
            # them on any host (manager: windows_instance_rules of the library: "Sitka Small")
            from lds.runtime.browser import emulation

            out = (await _run("fc-query", "-f", emulation.INSTANCE_FORMAT, *files))[1]
            fams |= {name for _file, _style, name in emulation.windows_instances(out)}
    return fams
