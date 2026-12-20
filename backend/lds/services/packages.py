"""Portable profile packages (.ldsprofile ZIP) and config-file imports."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from lds import __version__
from lds.core.errors import Conflict, LdsError
from lds.core.paths import ensure_private_dir
from lds.core.states import ACTIVE
from lds.importers.config_files import (
    detect_format,
    parse_text,
    profile_from_doc,
    profiles_from_csv,
    upgrade_environment,
)
from lds.models.orm import Profile
from lds.network.manager import validate_body
from lds.schemas.camera import CameraBody, MediaSource
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import AudioSource, MediaConfig, ProfileCreate, ProfileUpdate
from lds.schemas.template import DeviceTemplateDoc
from lds.security.crypto import (
    decrypt_file,
    decrypt_with_passphrase,
    dumps_bundle,
    encrypt_file,
    encrypt_with_passphrase,
)
from lds.security.secrets import REF_PREFIX, is_ref, ref_id
from lds.services import data_lock
from lds.services.archive import ZIP_ERRORS, SafeZip, extract_tar, sha256_file, tar_user_data

FORMAT = "lds-profile"
PKG_FILES = {
    "manifest.json",
    "profile.json",
    "network.json",
    "camera.json",
    "template.json",
    "secrets.enc",
    "user-data.tar.gz",
    "user-data.tar.gz.enc",  # with an export passphrase (crypto.encrypt_file)
}
USER_DATA = frozenset({"user-data.tar.gz", "user-data.tar.gz.enc"})
# the font library's files of the profile's font set (fonts/<library name>): its text draws the same on any host
FONT_MEMBER = re.compile(r"^fonts/[\w.\- ()]{1,120}\.(?:ttf|otf|ttc)$", re.I)
MAX_PACKAGE = 8 * 1024 * 1024 * 1024
PROFILE_FIELDS = (
    "name",
    "group_name",
    "tags",
    "description",
    "notes",
    "runtime",
    "isolation",
    "template_id",
    "environment",
    "permissions",
    "media",
    "automation",
    "storage",
    "resource_limits",
    "start_urls",
    "priority",
)
SYNC_FIELDS = {"description", "notes", "start_urls", "tags"}
SYNC_PREFERENCES = {
    "color_scheme", "forced_colors", "languages", "locale", "reduced_motion", "timezone", "tls_min_version"
}  # fmt: skip


def _whole(env: BrowserEnvironmentConfig) -> BrowserEnvironmentConfig:
    """Every key but a missing seed counts as set: an update keeps the stored value of an environment key it leaves
    out, and a package's environment replaces the target's whole one (the target keeps its seed if the package has
    none)."""
    unset_seed = set() if "noise_seed" in env.model_fields_set else {"noise_seed"}
    return BrowserEnvironmentConfig.model_validate(env.model_dump(exclude=unset_seed))


def _font_members(data: bytes) -> set[str]:
    """The package's font file members (FONT_MEMBER), read from its directory before SafeZip checks every member."""
    import io

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return {n for n in z.namelist() if FONT_MEMBER.fullmatch(n)}
    except ZIP_ERRORS:
        return set()  # SafeZip reports it


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_obj(z: SafeZip, name: str) -> dict[str, Any]:
    try:
        doc = json.loads(z.read(name))
    except (ValueError, RecursionError) as e:
        raise LdsError("bad_package", f"{name} is not valid JSON") from e
    if not isinstance(doc, dict):
        raise LdsError("bad_package", f"{name} must be a JSON object")
    return doc


def _collect_refs(obj: Any, path: str = "") -> dict[str, str]:
    """{json path: secret ref} for every *_ref value inside a network config."""
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else k
            if is_ref(v):
                out[p] = v
            else:
                out.update(_collect_refs(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(_collect_refs(v, f"{path}.{i}"))
    return out


def _plain_network(config: dict[str, Any], secrets: dict[str, str]) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """Turn an exported config with *_ref keys into a NetworkBody dict with write-only plaintext fields."""
    doc = json.loads(json.dumps(config))
    missing: list[str] = []
    inline: dict[str, str] = {}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            for k in list(o):
                v = o[k]
                if k == "inline_refs" and isinstance(v, dict):
                    for tag, ref in v.items():
                        if not isinstance(ref, str):
                            raise LdsError("bad_package", "network inline references must be strings")
                        if ref in secrets:
                            inline[tag] = secrets[ref]
                        else:
                            missing.append(f"openvpn <{tag}>")
                    del o[k]
                elif k.endswith("_ref") and is_ref(v):
                    del o[k]
                    if v in secrets:
                        o[k.removesuffix("_ref")] = secrets[v]
                    else:
                        missing.append(k.removesuffix("_ref"))
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(doc)
    return doc, missing, inline


class PackageManager:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.exports = ensure_private_dir(c.settings.data_dir / "exports")

    # ---- export -------------------------------------------------------------------------------
    async def export_profile(
        self,
        profile_id: str,
        *,
        include_user_data: bool = False,
        passphrase: str | None = None,
        include_network: bool = True,
        actor: str = "system",
    ) -> Path:
        p = await self.c.profiles.get(profile_id)
        if include_user_data and p.status in ACTIVE:
            raise Conflict("stop the profile before exporting its browser data")
        if include_user_data:
            self.c.profiles.require_kept_data(p)
        files: dict[str, bytes] = {}
        profile_doc = {"schema_version": 1, **{k: getattr(p, k) for k in PROFILE_FIELDS}}
        secrets: dict[str, str] = {}
        if include_network and p.network_id:
            net = await self.c.networks.get(p.network_id)
            files["network.json"] = json.dumps(
                {"schema_version": 1, "name": net.name, "kind": net.kind, "config": net.config, "notes": net.notes},
                indent=2,
            ).encode()
            if passphrase:
                for ref in _collect_refs(net.config).values():
                    secrets[ref] = await self.c.secrets.get_value(ref_id(ref))
        if p.camera_id:
            cam = await self.c.extras["cameras"].get(p.camera_id)
            files["camera.json"] = json.dumps(
                {
                    "schema_version": 1,
                    "name": cam.name,
                    "os_label": cam.os_label,
                    "backend": cam.backend,
                    "source": cam.source,
                    "settings": cam.settings,
                },
                indent=2,
            ).encode()
        if p.template_id:
            tpl = await self.c.templates.get(p.template_id)
            if not tpl.builtin:
                files["template.json"] = json.dumps(tpl.data, indent=2).encode()
        if secrets and passphrase:
            files["secrets.enc"] = dumps_bundle(encrypt_with_passphrase(json.dumps(secrets).encode(), passphrase))
        files["profile.json"] = json.dumps(profile_doc, indent=2, default=str).encode()
        files |= await self._font_files(p)
        manifest: dict[str, Any] = {
            "format": FORMAT,
            "schema_version": 1,
            "lds_version": __version__,
            "created_at": datetime.now(UTC).isoformat(),
            "source_profile_id": p.id,
            "files": {name: _sha(data) for name, data in files.items()},
            "secrets_included": "secrets.enc" in files,
            "user_data": {
                "included": include_user_data,
                "portable": (p.storage or {}).get("password_store", "basic") == "basic",
            },
        }
        safe = re.sub(r"[^\w.-]+", "_", p.name)[:60] or "profile"
        out = self.exports / f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}-{p.id[:8]}.ldsprofile"
        with tempfile.TemporaryDirectory(dir=self.exports) as tmp:
            ud = Path(tmp) / "user-data.tar.gz"
            if include_user_data:
                async with self.c.profiles.lock(profile_id):
                    current = await self.c.profiles.get(profile_id)
                    self.c.profiles.require_kept_data(current)
                    if current.updated_at != p.updated_at:
                        raise Conflict("profile changed while preparing export")
                    if current.status in ACTIVE:
                        raise Conflict("stop the profile before exporting its browser data")
                    paths = self.c.profiles.paths(profile_id)
                    if await asyncio.to_thread(data_lock.in_use, paths):
                        raise Conflict("profile data is in use by a running browser")
                    sums = await asyncio.to_thread(tar_user_data, paths.user_data, ud)
                if passphrase:  # the file list (it names site origins) stays inside the encrypted archive
                    enc = Path(tmp) / "user-data.tar.gz.enc"
                    await asyncio.to_thread(encrypt_file, ud, enc, passphrase)
                    ud.unlink()
                    ud = enc
                    manifest["user_data"]["encrypted"] = True
                else:
                    manifest["user_data"]["files"] = sums
                manifest["files"][ud.name] = await asyncio.to_thread(sha256_file, ud)

            def write() -> None:
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr("manifest.json", json.dumps(manifest, indent=2))
                    for name, data in files.items():
                        z.writestr(name, data)
                    if include_user_data:
                        z.write(ud, ud.name, compress_type=zipfile.ZIP_STORED)

            await asyncio.to_thread(write)
        out.chmod(0o600)
        await self.c.audit.record(
            "profile.export",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"file": out.name, "user_data": include_user_data, "secrets": manifest["secrets_included"]},
        )
        return out

    async def _font_files(self, p: Any) -> dict[str, bytes]:
        """The library's files that give the profile's font set its families (environment.fonts), as package members;
        a family the host's system fonts give stays this host's (those files are the OS's, not LDS's to move)."""
        families = {f.casefold() for f in ((p.environment or {}).get("fonts") or {}).get("families") or []}
        library = getattr(self.c.browsers, "font_library", None)
        if not families or library is None:
            return {}
        out = {}
        for f in await library.list():
            if families & {name.casefold() for name in f["families"]}:
                out[f"fonts/{f['name']}"] = await asyncio.to_thread(library.path(f["name"]).read_bytes)
        return out

    async def _import_fonts(self, z: SafeZip, warnings: list[str]) -> int:
        """A package's font files into this host's library (one already there by its SHA-256 is not added twice)."""
        library = getattr(self.c.browsers, "font_library", None)
        names = sorted(n for n in z.names if FONT_MEMBER.fullmatch(n))
        if not names:
            return 0
        if library is None:
            warnings.append("the package's font files were not imported: this LDS has no font library")
            return 0
        have, added = await library.hashes(), 0
        for name in names:
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() in have:
                continue
            try:
                await library.add(name.removeprefix("fonts/"), data)
                added += 1
            except LdsError as e:
                warnings.append(f"{name}: {e.message}")
        return added

    # ---- import -------------------------------------------------------------------------------
    async def import_package(
        self,
        data: bytes,
        *,
        mode: str = "new",
        passphrase: str | None = None,
        target_profile_id: str | None = None,
        sync_revision: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        if mode not in {"new", "replace", "merge", "dry_run", "sync_preview", "sync"}:
            raise LdsError("bad_mode", "mode is new, replace, merge, dry_run, sync_preview or sync")
        fonts = _font_members(data)
        z = SafeZip(
            data,
            allowed=PKG_FILES | fonts,
            max_total=MAX_PACKAGE,
            max_member=2 * 1024 * 1024,
            large_members=USER_DATA | fonts,
        )
        if "manifest.json" not in z.names or "profile.json" not in z.names:
            raise LdsError("bad_package", "manifest.json or profile.json missing")
        manifest = _json_obj(z, "manifest.json")
        if (
            manifest.get("format") != FORMAT
            or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1
        ):
            raise LdsError("bad_package", "not an LDS profile package (or an unsupported schema version)")
        manifest_files = manifest.get("files")
        if not isinstance(manifest_files, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in manifest_files.items()
        ):
            raise LdsError("bad_package", "manifest.json has an invalid files map")
        listed = set(manifest_files)
        if (z.names - {"manifest.json"}) != listed:
            raise LdsError("integrity", "package files do not match the manifest")
        if z.names >= USER_DATA:
            raise LdsError("bad_package", "package cannot contain both encrypted and unencrypted user data")
        for name in listed - USER_DATA:
            if _sha(z.read(name)) != manifest_files[name]:
                raise LdsError("integrity", f"checksum mismatch: {name}")
        try:
            body = profile_from_doc(_json_obj(z, "profile.json"))
        except (ValueError, RecursionError) as e:
            raise LdsError("bad_package", f"profile.json: {e}") from e
        if mode in {"sync_preview", "sync"}:
            return await self._sync_settings(
                body, mode, target_profile_id, manifest_files["profile.json"], sync_revision, actor
            )
        warnings: list[str] = []
        secrets: dict[str, str] = {}
        if "secrets.enc" in z.names:
            if passphrase:
                bundle = _json_obj(z, "secrets.enc")
                try:
                    raw_secrets = json.loads(decrypt_with_passphrase(bundle, passphrase))
                except (ValueError, RecursionError) as e:
                    raise LdsError("bad_package", "secrets.enc does not contain valid JSON") from e
                if not isinstance(raw_secrets, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in raw_secrets.items()
                ):
                    raise LdsError("bad_package", "secrets.enc must be a string map")
                secrets = raw_secrets
            else:
                warnings.append("package has encrypted secrets; give the passphrase to import them")
        net_doc = _json_obj(z, "network.json") if "network.json" in z.names else None
        cam_doc = _json_obj(z, "camera.json") if "camera.json" in z.names else None
        tpl_raw = _json_obj(z, "template.json") if "template.json" in z.names else None
        if isinstance(tpl_raw, dict) and "environment" in tpl_raw:  # a template an earlier LDS exported
            tpl_raw["environment"] = upgrade_environment(tpl_raw["environment"])
        try:
            tpl_doc = DeviceTemplateDoc.model_validate(tpl_raw) if tpl_raw is not None else None
        except ValidationError as e:
            raise LdsError("bad_package", "invalid template.json", status=422) from e
        net_body = None
        inline: dict[str, str] = {}
        if net_doc is not None:
            if (
                not isinstance(net_doc.get("config"), dict)
                or not isinstance(net_doc.get("name"), str)
                or not isinstance(net_doc.get("kind"), str)
            ):
                raise LdsError("bad_package", "network.json is missing name, kind or config")
            plain, missing, inline = _plain_network(net_doc["config"], secrets)
            if missing:
                warnings.append(f"network secrets not imported: {', '.join(sorted(set(missing)))}; set them before use")
            plain.update(name=net_doc["name"], kind=net_doc["kind"], notes=net_doc.get("notes", ""))
            try:
                net_body = validate_body(plain)
                if net_body.kind == "openvpn" and not inline:
                    raise LdsError("missing_secrets", "OpenVPN keys and CA are secrets")
            except LdsError as e:
                warnings.append(f"network '{net_doc['name']}' not imported ({e.message}); assign one after import")
                net_body = None
            if net_body is not None and net_body.proxy is not None and net_body.proxy.ca_file is not None:
                warnings.append("proxy CA file path not imported")
                net_body = net_body.model_copy(update={"proxy": net_body.proxy.model_copy(update={"ca_file": None})})
        try:
            cam_body = (
                CameraBody.model_validate({k: v for k, v in cam_doc.items() if k != "schema_version"})
                if cam_doc
                else None
            )
        except ValidationError as e:
            raise LdsError("bad_package", "invalid camera.json", status=422) from e
        # A package comes from elsewhere: it must not reach this machine's devices, files or clipboard on its own.
        if cam_body is not None and cam_body.backend == "host_device":
            warnings.append(f"camera '{cam_body.name}' uses a host camera; not imported")
            cam_body = None
        elif cam_body is not None and cam_body.source.kind not in {"test_pattern", "synthetic"}:
            warnings.append(f"camera '{cam_body.name}' source ({cam_body.source.kind}) replaced by a test pattern")
            cam_body = cam_body.model_copy(update={"source": MediaSource(kind="test_pattern")})
        if cam_body is not None and cam_body.backend == "v4l2loopback" and not sys.platform.startswith("linux"):
            # a Linux profile moved to Windows or macOS: the engine's file camera, which every OS has
            warnings.append(f"camera '{cam_body.name}' (v4l2loopback, Linux's) imported as the engine's file camera")
            cam_body = cam_body.model_copy(update={"backend": "chromium_fake_capture"})
        dropped = sorted(k for k, v in body.permissions.items() if v == "granted")
        if dropped:
            warnings.append(f"granted permissions not imported (grant them yourself): {', '.join(dropped)}")
            body = body.model_copy(
                update={"permissions": {k: v for k, v in body.permissions.items() if v != "granted"}}
            )
        if body.media.microphone == "fake_file":
            warnings.append("fake microphone file path not imported")
            body = body.model_copy(update={"media": MediaConfig()})
        src = body.media.microphone_source
        if body.media.microphone == "virtual" and src is not None and src.kind in {"file", "stream"}:
            warnings.append(f"virtual microphone source ({src.kind}) replaced by a tone")
            body = body.model_copy(
                update={"media": body.media.model_copy(update={"microphone_source": AudioSource(kind="tone")})}
            )
        ud_info = manifest.get("user_data", {})
        if not isinstance(ud_info, dict):
            raise LdsError("bad_package", "manifest.json has an invalid user_data section")
        ud_encrypted = "user-data.tar.gz.enc" in z.names
        sums = ud_info.get("files", {})
        if (
            ud_info.get("included", False) is not bool(USER_DATA & z.names)
            or ud_info.get("encrypted", ud_encrypted) is not ud_encrypted
            or not isinstance(ud_info.get("portable", False), bool)
            or not isinstance(sums, dict)
            or not all(isinstance(v, str) for v in sums.values())
        ):
            raise LdsError("bad_package", "invalid or inconsistent user_data metadata")
        if ud_encrypted and not passphrase:
            warnings.append("package has encrypted browser data; give the passphrase to import it")
        if ud_info.get("included") and not ud_info.get("portable"):
            warnings.append("browser data was encrypted with the source machine's keyring; cookies will not decrypt")
        preview = {
            "mode": mode,
            "profile": body.name,
            "network": net_body.kind if net_body else None,
            "camera": cam_body.name if cam_body else None,
            "template": tpl_doc.id if tpl_doc else None,
            "user_data": bool(ud_info.get("included")),
            "user_data_encrypted": ud_encrypted,
            "secrets": bool(secrets),
            "start_urls": body.start_urls,
            "permissions": body.permissions,
            "fonts": sorted(n.removeprefix("fonts/") for n in z.names if FONT_MEMBER.fullmatch(n)),
            "warnings": warnings,
        }
        if mode == "dry_run":
            return preview
        created: list[tuple[str, str]] = []
        # merge never takes the package's browser data, so it needs neither the archive nor its passphrase
        with_data = ud_info.get("included") and mode != "merge"
        staging = await self._prepare_user_data(z, manifest, passphrase) if with_data else None
        try:
            if tpl_doc is not None:
                with contextlib.suppress(Conflict):
                    await self.c.templates.save(tpl_doc)
                    created.append(("template", tpl_doc.id))
            if mode == "merge":
                target = await self._target(target_profile_id)
                env = body.environment
                patch = ProfileUpdate(
                    # the target keeps its own noise (no stored seed: an explicit null draws one)
                    environment=_whole(env.model_copy(update={"noise_seed": target.environment.get("noise_seed")}))
                    if env
                    else None,
                    permissions=body.permissions or None,
                    start_urls=body.start_urls or None,
                    tags=sorted({*target.tags, *body.tags}),
                    notes=(target.notes + "\n" + body.notes).strip() or None,
                )
                prof = await self.c.profiles.update(target.id, patch, actor)
                await self._import_fonts(z, warnings)
                return {**preview, "profile_id": prof.id, "merged": True}
            network_id = camera_id = None
            if net_body is not None:
                if inline:
                    refs = {}
                    for tag, pem in inline.items():
                        sec = await self.c.secrets.create(f"{net_body.name}: <{tag}>", "openvpn_key", pem)
                        created.append(("secret", sec.id))
                        refs[tag] = REF_PREFIX + sec.id
                    net_body.openvpn.inline_refs = refs  # type: ignore[union-attr]
                net = await self.c.networks.create(net_body, actor)
                created.append(("network", net.id))
                network_id = net.id
            if cam_body is not None:
                cam = await self.c.extras["cameras"].create(cam_body, actor)
                created.append(("camera", cam.id))
                camera_id = cam.id
            fields = body.model_copy(
                update={
                    "network_id": network_id,
                    "camera_id": camera_id,
                    "browser_build_id": None,
                    "android_instance_id": None,
                }
            )
            if mode == "replace":
                target = await self._target(target_profile_id)
                # the package's storage whole, as create() stores a copy's: keys its source never had stay unset
                storage = fields.storage.model_dump(include={"password_store", *fields.storage.model_fields_set})
                if staging is not None:  # as snapshot/restore/clone: no browser data for a profile that never reads it
                    self.c.profiles.require_kept_data(Profile(storage=storage, data_key=target.data_key))
                fields = await self._unique_seed(fields, besides=target.id)  # into the exporting profile: kept
                patch = ProfileUpdate(
                    **{k: getattr(fields, k) for k in PROFILE_FIELDS if k not in {"runtime", "environment", "storage"}},
                    environment=fields.environment and _whole(fields.environment),
                    storage=storage,
                    network_id=network_id,
                    camera_id=camera_id,
                )
                prof = await self.c.profiles.update(
                    target.id, patch, actor, whole_storage=True, require_stopped=True, staged_data=staging
                )
            else:
                existing, _ = await self.c.profiles.list(q=fields.name, archived=None)
                if any(e.name == fields.name for e in existing):
                    fields = fields.model_copy(update={"name": f"{fields.name} (imported)"[:128]})
                prof = await self.c.profiles.create(await self._unique_seed(fields), actor, staged_data=staging)
                created.append(("profile", prof.id))
            report = await self.c.profiles.revalidate(prof.id)
            if report.state == "invalid":
                first = next(i for i in report.issues if i["level"] == "error")
                await self.c.profiles.set_status(
                    prof.id, "IMPORT_FAILED", f"invalid on this machine: {first['message']}", force=True
                )
                warnings.append(f"imported as IMPORT_FAILED: {first['message']}")
        except BaseException:
            await self._rollback(created)
            raise
        finally:
            if staging is not None:
                shutil.rmtree(staging.parent, ignore_errors=True)
        await self.c.audit.record(
            "profile.import",
            actor=actor,
            target_type="profile",
            target_id=prof.id,
            details={"mode": mode, "user_data": bool(ud_info.get("included"))},
        )
        await self._import_fonts(z, warnings)  # the profile's text draws with the same files here
        return {**preview, "profile_id": prof.id, "warnings": warnings}

    async def _sync_settings(
        self, body: ProfileCreate, mode: str, target_id: str | None, digest: str, revision: str | None, actor: str
    ) -> dict[str, Any]:
        target = await self._target(target_id)
        expected = _sha(f"{target.id}/{target.updated_at.isoformat()}/{digest}".encode())
        updates = body.model_dump(include=SYNC_FIELDS)
        before = BrowserEnvironmentConfig.model_validate(target.environment).model_dump(include=SYNC_PREFERENCES)
        preferences = (body.environment or BrowserEnvironmentConfig()).model_dump(include=SYNC_PREFERENCES)
        changed = sorted(k for k, value in updates.items() if getattr(target, k) != value)
        changed.extend(f"environment.{k}" for k in sorted(preferences) if preferences[k] != before[k])
        if mode == "sync":
            if revision != expected:
                raise Conflict("the target profile or package changed; preview the synchronization again")
            if changed:
                await self.c.profiles.update(
                    target.id,
                    ProfileUpdate(environment=BrowserEnvironmentConfig.model_validate(preferences), **updates),
                    actor,
                    expected_updated_at=target.updated_at,
                    require_stopped=True,
                )
        return {
            "mode": mode,
            "profile": target.name,
            "profile_id": target.id,
            "source_profile": body.name,
            "sync_fields": changed,
            "sync_revision": expected if mode == "sync_preview" else None,
            "warnings": [],
        }

    async def _unique_seed(self, body: ProfileCreate, besides: str | None = None) -> ProfileCreate:
        """Noise seeds stay unique (spec P17): a seed another profile has (e.g. the package's source on this
        machine) gives way to a new one; an explicit null makes create() or update() draw it."""
        env = body.environment
        if env is None or env.noise_seed is None or not await self.c.profiles.seed_used(env.noise_seed, besides):
            return body
        return body.model_copy(update={"environment": env.model_copy(update={"noise_seed": None})})

    async def _target(self, profile_id: str | None) -> Any:
        if not profile_id:
            raise LdsError("bad_request", "this import mode needs target_profile_id", status=422)
        target = await self.c.profiles.get(profile_id)
        if target.status in ACTIVE:
            raise Conflict("stop the target profile first")
        return target

    async def _prepare_user_data(self, z: SafeZip, manifest: dict[str, Any], passphrase: str | None) -> Path:
        """Extract and verify the browser data before any profile is changed (checksums per file, or the
        authenticated encryption of the whole archive)."""
        name = "user-data.tar.gz.enc" if "user-data.tar.gz.enc" in z.names else "user-data.tar.gz"
        if name.endswith(".enc") and not passphrase:
            raise LdsError(
                "passphrase_required", "the package's browser data is encrypted; give the passphrase", status=422
            )
        tmp = Path(tempfile.mkdtemp(prefix="lds-import-", dir=self.c.settings.profiles_dir))
        try:
            archive = await asyncio.to_thread(z.extract, name, tmp)
            if await asyncio.to_thread(sha256_file, archive) != manifest["files"].get(name):
                raise LdsError("integrity", f"checksum mismatch: {name}")
            if passphrase and name.endswith(".enc"):
                plain = tmp / "user-data.tar.gz"
                await asyncio.to_thread(decrypt_file, archive, plain, passphrase)
                archive.unlink()
                archive = plain
            staging = tmp / "user-data"
            await asyncio.to_thread(
                extract_tar, archive, staging, max_bytes=MAX_PACKAGE, expected=manifest["user_data"].get("files", {})
            )
            archive.unlink()
            return staging
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    async def _rollback(self, created: list[tuple[str, str]]) -> None:
        for kind, ident in reversed(created):
            with contextlib.suppress(Exception):
                if kind == "profile":
                    await self.c.profiles.delete(ident)
                elif kind == "network":
                    await self.c.networks.delete(ident)
                elif kind == "camera":
                    await self.c.extras["cameras"].delete(ident, "rollback")
                elif kind == "secret":
                    await self.c.secrets.delete(ident)
                elif kind == "template":
                    await self.c.templates.delete(ident)

    # ---- config files (JSON / YAML / TOML / CSV) ------------------------------------------------
    async def import_profiles_file(
        self, filename: str, data: bytes, *, dry_run: bool = False, actor: str = "system"
    ) -> dict[str, Any]:
        fmt = detect_format(filename)
        doc = parse_text(data, fmt)
        rows: list[tuple[int, Any]] = []
        errors: list[dict[str, Any]] = []
        if fmt == "csv":
            rows, errors = profiles_from_csv(doc)
        else:
            items: list[Any] = (
                doc
                if isinstance(doc, list)
                else (list(doc["profiles"]) if isinstance(doc, dict) and "profiles" in doc else [doc])
            )
            for n, item in enumerate(items, start=1):
                try:
                    rows.append((n, profile_from_doc(item)))
                except (LdsError, ValidationError) as e:
                    errors.append(
                        {
                            "row": n,
                            "code": getattr(e, "code", "invalid"),
                            "message": str(e),
                            "details": getattr(e, "details", None),
                        }
                    )
        created = []
        if not dry_run:
            for n, body in rows:
                try:
                    # a config file describes a new profile, as POST /profiles does: the same protective defaults
                    prof = await self.c.profiles.create(await self._unique_seed(body), actor, new_defaults=True)
                    created.append({"row": n, "id": prof.id})
                except LdsError as e:
                    errors.append({"row": n, "code": e.code, "message": e.message, "details": e.details})
        return {"format": fmt, "valid_rows": len(rows), "created": created, "errors": errors, "dry_run": dry_run}
