"""Media files for cameras and microphones: photos, videos and audio uploaded into the data directory.

Replacing a file keeps its name and path, so a camera or microphone that uses it picks up the new
content while it runs ("edit the photo, the video follows").
"""

from __future__ import annotations

import asyncio
import builtins
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.paths import ensure_private_dir
from lds.media import FFMPEG_HINT, ffmpeg_tool

KINDS = {
    "image": {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"},
    "video": {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".y4m", ".mjpeg"},
    "audio": {".wav", ".mp3", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac"},
}
MAX_BYTES = 2 << 30
_NAME = re.compile(r"^[\w.\- ()]{1,120}$")


def kind_of(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return next((k for k, exts in KINDS.items() if ext in exts), None)


class MediaLibrary:
    def __init__(self, data_dir: Path) -> None:
        self.dir = ensure_private_dir(data_dir / "media")
        self.ffprobe = ffmpeg_tool("ffprobe")
        self.ffmpeg = ffmpeg_tool()

    def path(self, name: str) -> Path:
        if not _NAME.fullmatch(name) or name.startswith("."):
            raise LdsError("bad_name", f"{name!r} is not a media file name")
        p = self.dir / name
        if not p.is_file():
            raise NotFound("media", name)
        return p

    async def probe(self, p: Path) -> dict[str, Any]:
        """What ffprobe sees: refuses files ffmpeg could not use as a source."""
        if not self.ffprobe:
            raise LdsError("ffmpeg_missing", "ffprobe is not installed", hint=FFMPEG_HINT)
        proc = await asyncio.create_subprocess_exec(
            self.ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(p),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise LdsError(
                "media_unreadable", f"not a media file ffmpeg can read: {err.decode(errors='replace')[-200:]}"
            )
        data = json.loads(out or b"{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        fmt = data.get("format") or {}
        duration = fmt.get("duration")
        return {
            "format": fmt.get("format_name"),
            "width": video.get("width") if video else None,
            "height": video.get("height") if video else None,
            "video_codec": video.get("codec_name") if video else None,
            "audio_codec": audio.get("codec_name") if audio else None,
            "sample_rate": int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
            "channels": audio.get("channels") if audio else None,
            "duration": float(duration) if duration not in (None, "N/A") else None,
        }

    async def entry(self, p: Path) -> dict[str, Any]:
        st = p.stat()
        return {
            "name": p.name,
            "kind": kind_of(p.name),
            "path": str(p),
            "size": st.st_size,
            "modified": st.st_mtime,
            **(await self.probe(p)),
        }

    async def list(self) -> builtins.list[dict[str, Any]]:
        out = []
        for p in sorted(self.dir.iterdir()):
            if p.is_file() and not p.name.startswith(".") and kind_of(p.name):
                try:
                    out.append(await self.entry(p))
                except LdsError:
                    continue
        return out

    async def save(self, name: str, chunks: Any, replace: str | None = None) -> dict[str, Any]:
        """Store an upload (async iterator of bytes). `replace`: overwrite that file in place (atomic rename)."""
        safe = re.sub(r"[^\w.\- ()]", "_", Path(name).name)[:120].lstrip(".") or "media"
        kind = kind_of(safe)
        if kind is None:
            raise LdsError("media_type", f"{safe}: not an image, video or audio file", status=415)
        if replace is not None:
            target = self.path(replace)
            if kind_of(target.name) != kind:
                raise LdsError(
                    "media_type", f"{target.name} is {kind_of(target.name)}, the upload is {kind}", status=415
                )
        else:
            target = self.dir / safe
            n = 1
            while target.exists():
                target = self.dir / f"{Path(safe).stem} ({n}){Path(safe).suffix}"
                n += 1
        fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=target.suffix, dir=self.dir)
        tmp = Path(tmp_name)
        size = 0
        try:
            with os.fdopen(fd, "wb") as out:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise LdsError("media_too_large", "media files are limited to 2 GiB", status=413)
                    out.write(chunk)
            self._check_content(kind, await self.probe(tmp))
            await self._decodes(tmp)
            tmp.replace(target)  # same directory: atomic; readers see the old or the new file
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return await self.entry(target)

    async def _decodes(self, p: Path) -> None:
        """ffprobe trusts the extension; decoding the first second shows whether ffmpeg can really use it."""
        if not self.ffmpeg:
            raise LdsError("ffmpeg_missing", "ffmpeg is not installed", hint=FFMPEG_HINT)
        proc = await asyncio.create_subprocess_exec(
            self.ffmpeg, "-v", "error", "-xerror", "-i", str(p), "-t", "1", "-f", "null", "-",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        _out, err = await proc.communicate()
        if proc.returncode != 0:
            raise LdsError("media_unreadable", f"ffmpeg cannot decode it: {err.decode(errors='replace')[-200:]}")

    @staticmethod
    def _check_content(kind: str, info: dict[str, Any]) -> None:
        """The content must be what the extension says (ffmpeg reads even plain text as "video")."""
        image_codecs = {"png", "mjpeg", "webp", "bmp", "gif", "tiff", "jpegls", "apng"}
        ok = {
            "image": info["video_codec"] in image_codecs,
            "video": bool(info["video_codec"]) and info["format"] not in {"tty", None},
            "audio": bool(info["audio_codec"]),
        }[kind]
        if not ok:
            raise LdsError("media_unreadable", f"the file is not a usable {kind}")

    def delete(self, name: str, used_by: builtins.list[str]) -> None:
        p = self.path(name)
        if used_by:
            raise Conflict(f"{name} is used by: {', '.join(used_by[:5])}", hint="choose another source first")
        p.unlink()
