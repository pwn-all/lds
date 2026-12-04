"""Safe archive helpers shared by snapshots and profile packages."""

from __future__ import annotations

import hashlib
import io
import stat
import tarfile
import zipfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from lds.core.errors import LdsError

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
    with tarfile.open(archive, "r:*") as tar:
        members = tar.getmembers()
        if len(members) > 200_000:
            raise LdsError("archive_too_many_files", "archive has too many entries")
        for m in members:
            if m.issym() or m.islnk() or m.isdev():
                raise LdsError("archive_link", f"links and devices are not accepted: {m.name}")
            total += m.size
            if total > max_bytes:
                raise LdsError("archive_too_large", f"archive expands beyond {max_bytes // (1 << 20)} MiB")
        try:
            tar.extractall(dest, filter="data")
        except tarfile.FilterError as e:  # absolute paths, paths out of dest, special files
            raise LdsError("archive_unsafe", f"unsafe archive member: {e}") from e
    if expected is not None:
        for rel, digest in expected.items():
            f = dest / rel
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
        except zipfile.BadZipFile as e:
            raise LdsError("bad_zip", "not a ZIP archive") from e
        total = 0
        for info in self.zf.infolist():
            name = info.filename
            parts = PurePosixPath(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or ":" in name or "\\" in name:
                raise LdsError("path_traversal", f"unsafe path in archive: {name!r}")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise LdsError("archive_link", f"symlinks are not accepted: {name}")
            if info.is_dir():
                continue
            if name not in allowed:
                raise LdsError("unexpected_file", f"unexpected file in package: {name}")
            if max_member is not None and name not in large_members and info.file_size > max_member:
                raise LdsError("archive_member_too_large", f"{name} is larger than {max_member // 1024} KiB")
            total += info.file_size
            if total > max_total:
                raise LdsError("archive_too_large", f"package expands beyond {max_total // (1 << 20)} MiB")
            if info.compress_size and info.file_size / info.compress_size > max_ratio and info.file_size > 1 << 20:
                raise LdsError("zip_bomb", f"suspicious compression ratio for {name}")
        self.names = {i.filename for i in self.zf.infolist() if not i.is_dir()}

    def read(self, name: str) -> bytes:
        return self.zf.read(name)

    def extract(self, name: str, dest: Path) -> Path:
        out = dest / Path(name).name
        with self.zf.open(name) as src, out.open("wb") as dst:
            while chunk := src.read(1 << 20):
                dst.write(chunk)
        return out
