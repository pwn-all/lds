"""Safe archive helpers shared by snapshots and profile packages."""

from __future__ import annotations

import hashlib
import io
import lzma
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from lds.core.errors import LdsError

ALLOWED_ZIP_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
MAX_TAR_ENTRIES = 200_000
MAX_ZIP_ENTRIES = 10_000
ZIP_ERRORS = (zipfile.BadZipFile, NotImplementedError, UnicodeError, zlib.error, EOFError)
TAR_ERRORS = (tarfile.TarError, EOFError, zlib.error, lzma.LZMAError, RecursionError, ValueError)


class LimitedTarInfo(tarfile.TarInfo):
    def _proc_member(self, archive: tarfile.TarFile) -> tarfile.TarInfo:
        # tarfile reads extended headers into memory before next() returns the actual member.
        extended = (
            tarfile.XHDTYPE,
            tarfile.XGLTYPE,
            tarfile.SOLARIS_XHDTYPE,
            tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK,
        )
        if self.type in extended and not 0 <= self.size <= 1 << 20:
            raise LdsError("archive_too_large", "tar extended header exceeds 1 MiB")
        return super()._proc_member(archive)  # type: ignore[no-any-return, misc]


# Browser caches are large and rebuilt automatically; snapshots and exports skip them.
CACHE_DIRS = {
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "component_crx_cache",
    "Crashpad",
    "optimization_guide_model_store",
}
SKIP_FILES = {"SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort", "lds.lock"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def iter_user_data(root: Path) -> Iterable[Path]:
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if any(part in CACHE_DIRS for part in rel.parts) or p.name in SKIP_FILES:
            continue
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            continue
        yield p


def tar_user_data(root: Path, out: Path, *, gzip: bool = True) -> dict[str, str]:
    """Write root into a tar archive; returns {relative path: sha256} of the files it contains."""
    sums: dict[str, str] = {}
    with tarfile.open(out, "w:gz" if gzip else "w") as tar:
        for p in iter_user_data(root):
            rel = p.relative_to(root).as_posix()
            tar.add(p, arcname=rel, recursive=False)
            if p.is_file():
                sums[rel] = sha256_file(p)
    return sums


def extract_tar(archive: Path, dest: Path, *, max_bytes: int, expected: dict[str, str] | None = None) -> None:
    """Extract with Python's 'data' filter (no absolute paths, links out of dest, devices, setuid) and limits."""
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    total = 0
    members: list[tarfile.TarInfo] = []
    try:
        with tarfile.open(archive, "r:*", tarinfo=LimitedTarInfo) as tar:
            while (m := tar.next()) is not None:
                if len(members) >= MAX_TAR_ENTRIES:
                    raise LdsError("archive_too_many_files", "archive has too many entries")
                if m.issym() or m.islnk() or m.isdev():
                    raise LdsError("archive_link", f"links and devices are not accepted: {m.name}")
                if m.size < 0:
                    raise LdsError("archive_unsafe", f"invalid archive member size: {m.name}")
                total += m.size
                if total > max_bytes:
                    raise LdsError("archive_too_large", f"archive expands beyond {max_bytes // (1 << 20)} MiB")
                members.append(m)
            try:
                tar.extractall(dest, members=members, filter="data")
            except tarfile.FilterError as e:  # absolute paths, paths out of dest, special files
                raise LdsError("archive_unsafe", f"unsafe archive member: {e}") from e
    except TAR_ERRORS as e:
        raise LdsError("bad_archive", f"corrupted or unreadable archive: {e}") from e
    if expected is not None:
        for rel, digest in expected.items():
            path = Path(rel)
            if path.anchor or ".." in path.parts or "\0" in rel:
                raise LdsError("integrity", "unsafe checksum path")
            f = dest / path
            if not f.is_file() or sha256_file(f) != digest:
                raise LdsError("integrity", f"checksum mismatch for {rel}")


class SafeZip:
    """Read-only view of an uploaded ZIP with path, type, size and compression-ratio checks."""

    def __init__(
        self,
        data: bytes,
        *,
        allowed: set[str],
        max_total: int,
        max_ratio: int = 200,
        max_member: int | None = None,
        large_members: frozenset[str] = frozenset(),
    ) -> None:
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(data))
        except ZIP_ERRORS as e:
            raise LdsError("bad_zip", "not a ZIP archive") from e
        infos = self.zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise LdsError("archive_too_many_files", "archive has too many entries")
        total = 0
        seen: set[str] = set()
        self._limits: dict[str, int] = {}
        for info in infos:
            name = info.filename
            parts = PurePosixPath(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or ":" in name or "\\" in name:
                raise LdsError("path_traversal", f"unsafe path in archive: {name!r}")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise LdsError("archive_link", f"symlinks are not accepted: {name}")
            if info.is_dir():
                continue
            if name in seen:
                raise LdsError("bad_zip", f"duplicate file in archive: {name}")
            seen.add(name)
            if name not in allowed:
                raise LdsError("unexpected_file", f"unexpected file in package: {name}")
            if info.flag_bits & 1 or info.compress_type not in ALLOWED_ZIP_COMPRESSION:
                raise LdsError("bad_zip", f"unsupported encryption or compression for {name}")
            if max_member is not None and name not in large_members and info.file_size > max_member:
                raise LdsError("archive_member_too_large", f"{name} is larger than {max_member // 1024} KiB")
            total += info.file_size
            if total > max_total:
                raise LdsError("archive_too_large", f"package expands beyond {max_total // (1 << 20)} MiB")
            if info.compress_size and info.file_size / info.compress_size > max_ratio and info.file_size > 1 << 20:
                raise LdsError("zip_bomb", f"suspicious compression ratio for {name}")
            limit = max_total if (max_member is None or name in large_members) else max_member
            self._limits[name] = min(limit, info.file_size)
        self.names = seen

    def read(self, name: str) -> bytes:
        limit = self._limits[name]
        buf = bytearray()
        try:
            with self.zf.open(name) as src:
                while chunk := src.read(1 << 20):
                    if len(buf) + len(chunk) > limit:
                        raise LdsError("archive_too_large", f"{name} exceeds its declared size")
                    buf.extend(chunk)
        except ZIP_ERRORS as e:
            raise LdsError("bad_zip", f"corrupted ZIP entry {name}: {e}") from e
        if len(buf) != limit:
            raise LdsError("bad_zip", f"truncated ZIP entry {name}")
        return bytes(buf)

    def extract(self, name: str, dest: Path) -> Path:
        limit = self._limits[name]
        out = dest / Path(name).name
        written = 0
        dst = out.open("xb")
        try:
            with dst, self.zf.open(name) as src:
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > limit:
                        raise LdsError("archive_too_large", f"{name} exceeds its declared size")
                    dst.write(chunk)
                if written != limit:
                    raise LdsError("bad_zip", f"truncated ZIP entry {name}")
        except ZIP_ERRORS as e:
            out.unlink(missing_ok=True)
            raise LdsError("bad_zip", f"corrupted ZIP entry {name}: {e}") from e
        except BaseException:
            out.unlink(missing_ok=True)
            raise
        return out
