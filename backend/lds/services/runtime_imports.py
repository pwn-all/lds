"""Import runtime components from local archives: Chromium builds and Android system images.

Every archive is checked against the SHA-256 the user supplies (from the publisher) and, optionally, an
Ed25519 signature over that digest; extraction refuses traversal, absolute paths, devices and links that
leave the destination.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from lds.core.errors import Conflict, LdsError
from lds.core.paths import ensure_private_dir, safe_join
from lds.models.orm import BrowserBuild, new_id
from lds.runtime.browser import discovery
from lds.services.archive import (
    ALLOWED_ZIP_COMPRESSION,
    MAX_TAR_ENTRIES,
    TAR_ERRORS,
    ZIP_ERRORS,
    LimitedTarInfo,
    sha256_file,
)
from lds.services.consistency import UNVERIFIED_HINT

MAX_EXTRACT = 6 * 1024 * 1024 * 1024
_IMAGE_SEG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def verify_archive(path: Path, sha256: str, signature_b64: str | None = None, public_key_b64: str | None = None) -> str:
    digest = sha256_file(path)
    if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256 or ""):
        raise LdsError("bad_checksum", "give the publisher's SHA-256 (64 hex characters)", status=422)
    if digest.lower() != sha256.lower():
        raise LdsError("checksum_mismatch", f"archive SHA-256 is {digest}, expected {sha256.lower()}")
    if signature_b64 or public_key_b64:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        try:
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64 or "", validate=True))
            key.verify(base64.b64decode(signature_b64 or "", validate=True), bytes.fromhex(digest))
        except (ValueError, InvalidSignature) as e:
            raise LdsError("bad_signature", "Ed25519 signature over the SHA-256 digest does not verify") from e
    return digest


def extract_runtime(archive: Path, dest: Path) -> None:
    """Extract a zip or tar.* keeping file modes; links may point only inside dest."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    total = 0
    if zipfile.is_zipfile(archive):
        try:
            with zipfile.ZipFile(archive) as z:
                infos = z.infolist()
                if len(infos) > MAX_TAR_ENTRIES:
                    raise LdsError("archive_too_many_files", "archive has too many entries")
                seen: set[Path] = set()
                dirs = {root}
                for info in infos:
                    name = info.filename
                    parts = PurePosixPath(name).parts
                    if name.startswith(("/", "\\")) or ".." in parts or ":" in name or "\\" in name:
                        raise LdsError("path_traversal", f"unsafe path in archive: {name!r}")
                    target = (dest / name).resolve()
                    if root not in target.parents and target != root:
                        raise LdsError("path_traversal", f"unsafe path in archive: {name!r}")
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise LdsError("archive_link", f"symlink in zip: {name}")
                    if target in seen or (not info.is_dir() and target in dirs):
                        raise LdsError("bad_archive", f"conflicting entry in zip: {name}")
                    for parent in target.parents:
                        if parent in dirs:
                            break
                        if parent in seen:
                            raise LdsError("bad_archive", f"file used as directory in zip: {name}")
                        dirs.add(parent)
                    if info.is_dir():
                        dirs.add(target)
                        continue
                    seen.add(target)
                    if info.flag_bits & 1 or info.compress_type not in ALLOWED_ZIP_COMPRESSION:
                        raise LdsError("bad_archive", f"unsupported zip encryption or compression for {name}")
                    total += info.file_size
                    if total > MAX_EXTRACT:
                        raise LdsError("archive_too_large", "archive expands beyond 6 GiB")
                written = 0
                for info in infos:
                    target = (dest / info.filename).resolve()
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, target.open("wb") as out:
                        while chunk := src.read(1 << 20):
                            written += len(chunk)
                            if written > MAX_EXTRACT:
                                raise LdsError("archive_too_large", "archive expands beyond 6 GiB")
                            out.write(chunk)
                        if out.tell() != info.file_size:
                            raise LdsError("bad_archive", f"truncated ZIP entry {info.filename}")
                    mode = (info.external_attr >> 16) & 0o777
                    if mode:
                        target.chmod(mode & 0o755)
        except ZIP_ERRORS as e:
            raise LdsError("bad_archive", f"corrupted zip archive: {e}") from e
        return
    try:
        with tarfile.open(archive, "r:*", tarinfo=LimitedTarInfo) as tar:
            members: list[tarfile.TarInfo] = []
            while (m := tar.next()) is not None:
                if len(members) >= MAX_TAR_ENTRIES:
                    raise LdsError("archive_too_many_files", "archive has too many entries")
                if m.size < 0:
                    raise LdsError("archive_unsafe", f"invalid archive member size: {m.name}")
                total += m.size
                if total > MAX_EXTRACT:
                    raise LdsError("archive_too_large", "archive expands beyond 6 GiB")
                members.append(m)
            # filter="data" blocks absolute paths, escaping links, devices, setuid
            tar.extractall(dest, members=members, filter="data")
    except tarfile.FilterError as e:
        raise LdsError("archive_unsafe", f"unsafe archive member: {e}") from e
    except TAR_ERRORS as e:
        raise LdsError("bad_archive", "not a zip or tar archive") from e


class RuntimeImporter:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.browsers_dir = ensure_private_dir(c.settings.data_dir / "browsers")

    async def import_browser(
        self,
        archive: Path,
        sha256: str,
        *,
        name: str | None = None,
        signature: str | None = None,
        public_key: str | None = None,
        actor: str = "system",
    ) -> BrowserBuild:
        digest = await asyncio.to_thread(verify_archive, archive, sha256, signature, public_key)
        dest = self.browsers_dir / new_id()
        try:
            await asyncio.to_thread(extract_runtime, archive, dest)
            names = {"linux": "chrome", "darwin": "Chromium", "win32": "chrome.exe"}
            wanted = names.get(os.uname().sysname.lower() if hasattr(os, "uname") else "win32", "chrome")
            candidates = [p for p in dest.rglob(wanted) if p.is_file() and os.access(p, os.X_OK)]
            if not candidates:
                raise LdsError("no_browser_binary", f"no executable '{wanted}' in the archive")
            binary = min(candidates, key=lambda p: len(p.parts))
            version = await discovery.read_version(binary)
            if version is None:
                raise LdsError("not_a_browser", f"{binary.name} --version did not report a Chromium version")
            lds_patch = await asyncio.to_thread(discovery.lds_patch_info, binary)
            if why := discovery.refusal(lds_patch):  # LDS runs only verified LDS builds: never register another
                raise LdsError("build_unverified", f"{why}: not imported", status=422, hint=UNVERIFIED_HINT)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        build = BrowserBuild(
            name=name or f"Imported {version}",
            path=str(binary),
            version=version,
            major=int(version.split(".")[0]),
            source="imported",
            sha256=digest,
            lds_patch=lds_patch,
        )
        async with self.c.db.session() as s:
            s.add(build)
            await s.commit()
        await self.c.audit.record(
            "browser.import",
            actor=actor,
            target_type="browser_build",
            target_id=build.id,
            details={"version": version, "sha256": digest, "signed": bool(signature)},
        )
        return build

    async def delete_browser(self, build_id: str, actor: str = "system") -> None:
        async with self.c.db.session() as s:
            build = await s.get(BrowserBuild, build_id)
            if build is None or build.source != "imported":
                raise Conflict("only imported builds can be deleted")
            path = Path(build.path)
            await s.delete(build)
            await s.commit()
        root = self.browsers_dir.resolve()
        for parent in path.resolve().parents:
            if parent.parent == root:
                shutil.rmtree(parent, ignore_errors=True)
        await self.c.audit.record("browser.delete", actor=actor, target_type="browser_build", target_id=build_id)

    async def import_system_image(
        self,
        archive: Path,
        sha256: str,
        *,
        signature: str | None = None,
        public_key: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        android = self.c.extras.get("android")
        sdk = android.require_sdk() if android else None
        if sdk is None:
            raise LdsError("android_sdk_missing", "Android SDK not found", status=503)
        if not os.access(sdk.root, os.W_OK):
            raise LdsError(
                "sdk_not_writable",
                f"{sdk.root} is not writable by the LDS user",
                status=409,
                hint="install images with sdkmanager as the SDK owner, or give this user write access",
            )
        digest = await asyncio.to_thread(verify_archive, archive, sha256, signature, public_key)
        staging = sdk.root / f".lds-import-{digest[:12]}"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            await asyncio.to_thread(extract_runtime, archive, staging)
            props = next(iter(staging.rglob("source.properties")), None)
            if props is None:
                raise LdsError("not_a_system_image", "source.properties not found in the archive")
            info = dict(re.findall(r"^([\w.]+)=(.*)$", props.read_text(errors="replace", encoding="utf-8"), re.M))
            api, tag, abi = (
                info.get("AndroidVersion.ApiLevel"),
                info.get("SystemImage.TagId"),
                info.get("SystemImage.Abi"),
            )
            if not (
                api
                and tag
                and abi
                and re.fullmatch(r"\d{1,3}", api)
                and _IMAGE_SEG.fullmatch(tag)
                and _IMAGE_SEG.fullmatch(abi)
                and ".." not in tag
                and ".." not in abi
            ):
                raise LdsError("not_a_system_image", "source.properties lacks valid ApiLevel/TagId/Abi")
            images_root = sdk.root / "system-images"
            target = safe_join(images_root, f"android-{api}", tag, abi)
            if target.exists():
                raise Conflict(f"system-images;android-{api};{tag};{abi} is already installed")
            target.parent.mkdir(parents=True, exist_ok=True)
            props.parent.rename(target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        package = f"system-images;android-{api};{tag};{abi}"
        await self.c.audit.record("android.image.import", actor=actor, details={"package": package, "sha256": digest})
        return {"package": package, "path": str(target), "sha256": digest}
