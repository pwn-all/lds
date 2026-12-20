"""Import / export of devices, snapshots and lab profiles: a JSON export document, a ZIP bundle
(.ldslab) with a manifest, a raw snapshot document from the capture page, or a capture service's run (its inbox file,
the snapshot with the page's media part). Imports never execute anything,
never overwrite a snapshot and apply in one database transaction."""

from __future__ import annotations

import hashlib
import io
import json
import lzma
import re
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from lds import __version__
from lds.core.errors import Conflict, LdsError, NotFound
from lds.devicelab.profiles import own_seed, referenced, spec_of
from lds.devicelab.registry import changed, new_snapshot
from lds.devicelab.schemas import (
    BUNDLE_FORMAT,
    EXPORT_FORMAT,
    MAX_DOC_BYTES,
    SNAPSHOT_FORMAT,
    BundleRequest,
    DeviceSnapshotDoc,
    ExportDeviceItem,
    ExportDoc,
    ExportProfileItem,
    ExportSnapshotItem,
    LabProfileCreate,
    ValidationReport,
    canonical_json,
    canonical_sha256,
)
from lds.devicelab.validator import validate_profile, validate_snapshot
from lds.importers.config_files import upgrade_lab_settings
from lds.models.orm import LabDevice, LabProfile, LabSnapshot, new_id
from lds.services.archive import SafeZip

MAX_ITEMS = 10000  # each item expands into a preview row and potentially a database lookup
MAX_UPLOAD = 32 << 20
MAX_TOTAL, MAX_MEMBER = 64 << 20, 16 << 20  # inside a bundle
ID = re.compile(r"^[A-Za-z0-9_-]{1,36}$")  # ids LDS makes: uuid4 / uuid5


def capture_run_snapshot(run: dict[str, Any]) -> dict[str, Any]:
    """A capture service run's snapshot. A page before capabilities.microphone_modes and camera_modes (collector
    1.11) kept the microphone track's settings and capabilities (its latency range) and the cameras' settings,
    capabilities and resolution ladder in the run's media part only: they become those observations, as the page
    records them now (Device Lab's microphone latency, the cameras' modes and controls); a device list the page made
    before the grant (no labels), or none (collector 1.0), becomes the media part's, made after it."""
    doc: dict[str, Any] = run["snapshot"]
    media = run["media"] if isinstance(run.get("media"), dict) else {}
    for key in ("devices", "cameras"):
        if media.get(key) is not None and not isinstance(media[key], list):
            raise ValueError(f"media.{key} must be an array")
    obs = doc.get("observations")
    if not isinstance(obs, list):
        return doc
    names = {
        o["name"]
        for o in obs
        if isinstance(o, dict) and o.get("category") == "capabilities" and isinstance(o.get("name"), str)
    }

    def clean(track: Any) -> dict[str, Any]:
        out = dict(track)
        for k in ("settings", "capabilities"):
            if isinstance(out.get(k), dict):
                out[k] = {n: x for n, x in out[k].items() if n not in ("deviceId", "groupId")}
        return out

    added = []
    value: Any
    mic = media.get("microphone")
    if isinstance(mic, dict) and "microphone_modes" not in names:
        value = {k: clean(mic).get(k) if isinstance(mic.get(k), dict) else None for k in ("settings", "capabilities")}
        added.append({"category": "capabilities", "name": "microphone_modes", "status": "available", "method": "api",
                      "source": "getUserMedia(): the microphone track's getSettings(), getCapabilities() (the run's "
                      "media part)", "value": value})  # fmt: skip
    cam = media.get("camera")
    if isinstance(cam, dict) and isinstance(cam.get("settings"), dict) and "camera_modes" not in names:
        cams = [clean(c) for c in media.get("cameras") or [] if isinstance(c, dict)]
        added.append({"category": "capabilities", "name": "camera_modes", "status": "available",
                      "method": "measurement", "source": "getUserMedia(): getSettings(), getCapabilities(), "
                      "applyConstraints() 640x480..3840x2160 (the run's media part)",
                      "value": {"main": clean(cam), "cameras": cams}})  # fmt: skip
    # the page listed the devices before the grant (no labels); the media part again after it: the device's own names,
    # which a session's cameras and their controls (keyed by name) take (without them an iPhone session would get two
    # stock cameras)
    listed = [d for d in media.get("devices") or [] if isinstance(d, dict) and d.get("kind") and d.get("label")]
    out = []
    for o in obs:
        value = (
            o.get("value")
            if isinstance(o, dict) and (o.get("category"), o.get("name")) == ("capabilities", "media_devices")
            else None
        )
        if listed and isinstance(value, list) and not any(isinstance(d, dict) and d.get("label") for d in value):
            o = {**o, "value": [{"kind": d["kind"], "label": d["label"], "facing": d.get("facing")} for d in listed]}
        out.append(o)
    if listed and "media_devices" not in names:  # collector 1.0 listed none: its cameras' modes are keyed by name
        value = [{"kind": d["kind"], "label": d["label"], "facing": d.get("facing")} for d in listed]
        added.append(
            {
                "category": "capabilities",
                "name": "media_devices",
                "status": "available",
                "method": "api",
                "source": "enumerateDevices() after the grant (the run's media part)",
                "value": value,
            }
        )
    return {**doc, "observations": [*out, *added]} if added or out != obs else doc


FILES = {"device": "devices.json", "snapshot": "snapshots.json", "profile": "profiles.json"}
Kind = Literal["device", "snapshot", "profile"]
Decision = Literal["copy", "replace", "skip"]
ITEM_MODELS: dict[Kind, type[BaseModel]] = {
    "device": ExportDeviceItem,
    "snapshot": ExportSnapshotItem,
    "profile": ExportProfileItem,
}
# A malformed upload: bad JSON (ValueError incl. pydantic and JSON errors), deep nesting, bad UTF-8, a broken or
# encrypted ZIP member (BadZipFile, RuntimeError, zlib/lzma/bz2 errors, truncated data).
BAD_INPUT = (
    zipfile.BadZipFile,
    RuntimeError,
    ValueError,
    RecursionError,
    UnicodeDecodeError,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    OSError,
)
CREATES = ("created", "copied", "replaced")


@dataclass
class Item:
    kind: Kind
    id: str
    name: str
    action: str = "new"  # new | identical | conflict | invalid
    model: Any = None
    validation_status: str | None = None
    report: ValidationReport | None = None
    warnings: list[str] = field(default_factory=list)
    result: str = ""  # created | copied | replaced | skipped (planned on dry_run)
    new_id: str | None = None

    def preview(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "name": self.name,
            "action": self.action,
            "validation_status": self.validation_status,
            "warnings": self.warnings,
            "result": self.result,
            "new_id": self.new_id,
        }


def _device_item(r: LabDevice) -> ExportDeviceItem:
    return ExportDeviceItem.model_validate(
        {"id": r.id, "name": r.name, "device_type": r.device_type, "platform": r.platform, "description": r.description}
    )


def _snapshot_item(r: LabSnapshot, benchmarks_only: bool = False) -> ExportSnapshotItem:
    doc = DeviceSnapshotDoc.model_validate(r.data)
    if benchmarks_only:  # observations stripped: another document, so its own sha256 and id
        doc = doc.model_copy(update={"observations": []})
    return ExportSnapshotItem.model_validate(
        {
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"lds-benchmarks:{r.id}")) if benchmarks_only else r.id,
            "device_id": r.device_id,
            "origin": r.origin,
            "captured_at": r.captured_at,
            "sha256": canonical_sha256(doc) if benchmarks_only else r.sha256,
            "note": r.note,
            "benchmarks_only": benchmarks_only,
            "doc": doc,
        }
    )


def _profile_item(r: LabProfile) -> ExportProfileItem:
    return ExportProfileItem(id=r.id, profile_version=r.profile_version, **spec_of(r).model_dump())


def _spec(m: ExportProfileItem) -> LabProfileCreate:
    return LabProfileCreate(**m.model_dump(exclude={"id", "profile_version"}))


class _Plan:
    """Id remapping of copied items: references follow their copies."""

    def __init__(self) -> None:
        self.ids: dict[tuple[Kind, str], str] = {}

    def map(self, ident: str, kind: Kind = "snapshot") -> str:
        return self.ids.get((kind, ident), ident)

    def profile(self, m: ExportProfileItem) -> LabProfileCreate:
        spec = _spec(m)
        cfg, perf = spec.configuration_settings, spec.performance_settings
        cal = perf.calibration
        if cal is not None:
            cal = cal.model_copy(update={"target_snapshot_id": self.map(cal.target_snapshot_id)})
        target = self.map(perf.target_snapshot_id) if perf.target_snapshot_id else None
        return spec.model_copy(
            update={
                "source_snapshot_id": self.map(spec.source_snapshot_id),
                "configuration_settings": cfg.model_copy(
                    update={"sources": {k: self.map(v) for k, v in cfg.sources.items()}}
                ),
                "performance_settings": perf.model_copy(update={"target_snapshot_id": target, "calibration": cal}),
            }
        )


class Portability:
    def __init__(self, c: Any, lab: Any) -> None:
        self.c = c
        self.lab = lab

    # ---- export ----------------------------------------------------------------------------------------------
    async def _collect(
        self, device_ids: set[str], snapshot_ids: set[str], profile_ids: set[str]
    ) -> tuple[list[LabDevice], list[LabSnapshot], list[LabProfile]]:
        """A device brings its snapshots and the profiles built on them; a profile brings the snapshots it uses;
        a snapshot brings its device."""
        async with self.c.db.session() as s:
            devices = {r.id: r for r in await s.scalars(select(LabDevice).where(LabDevice.id.in_(device_ids)))}
            q = select(LabSnapshot).where(LabSnapshot.id.in_(snapshot_ids) | LabSnapshot.device_id.in_(device_ids))
            snaps = {r.id: r for r in await s.scalars(q)}
            of_devices = {k for k, v in snaps.items() if v.device_id in device_ids}
            q2 = select(LabProfile).where(
                LabProfile.id.in_(profile_ids) | LabProfile.source_snapshot_id.in_(of_devices)
            )
            profiles = {r.id: r for r in await s.scalars(q2)}
            used = set[str]().union(*(referenced(spec_of(p)) for p in profiles.values())) - set(snaps)
            snaps |= {r.id: r for r in await s.scalars(select(LabSnapshot).where(LabSnapshot.id.in_(used)))}
            more = {r.device_id for r in snaps.values()} - set(devices)
            devices |= {r.id: r for r in await s.scalars(select(LabDevice).where(LabDevice.id.in_(more)))}
        for what, asked, found in (
            ("device", device_ids, devices),
            ("snapshot", snapshot_ids, snaps),
            ("lab profile", profile_ids, profiles),
        ):
            if asked - set(found):
                raise NotFound(what, ", ".join(sorted(asked - set(found))))
        return list(devices.values()), list(snaps.values()), list(profiles.values())

    async def export(self, kind: Literal["device", "snapshot", "benchmarks", "profile"], ident: str) -> dict[str, Any]:
        ids: dict[str, set[str]] = {"device": set(), "snapshot": set(), "profile": set()}
        ids["snapshot" if kind == "benchmarks" else kind].add(ident)
        devices, snaps, profiles = await self._collect(ids["device"], ids["snapshot"], ids["profile"])
        doc = ExportDoc(
            kind=kind,
            exported_at=datetime.now(UTC),
            lds_version=__version__,
            devices=[_device_item(d) for d in devices],
            snapshots=[_snapshot_item(r, kind == "benchmarks") for r in snaps],
            profiles=[_profile_item(p) for p in profiles],
        )
        return doc.model_dump(mode="json")

    async def bundle(self, req: BundleRequest) -> bytes:
        devices, snaps, profiles = await self._collect(set(req.device_ids), set(req.snapshot_ids), set(req.profile_ids))
        items: dict[str, list[BaseModel]] = {
            "device": [_device_item(d) for d in devices],
            "snapshot": [_snapshot_item(r) for r in snaps],
            "profile": [_profile_item(p) for p in profiles],
        }
        blobs = {
            FILES[k]: json.dumps([i.model_dump(mode="json") for i in v], ensure_ascii=False).encode()
            for k, v in items.items()
        }
        manifest = {
            "format": BUNDLE_FORMAT,
            "schema_version": 1,
            "lds_version": __version__,
            "created_at": datetime.now(UTC).isoformat(),
            "files": {n: hashlib.sha256(b).hexdigest() for n, b in blobs.items()},
            "counts": {f"{k}s": len(v) for k, v in items.items()},
        }
        if sum(map(len, blobs.values())) > MAX_TOTAL or max(map(len, blobs.values())) > MAX_MEMBER:
            raise LdsError(
                "too_large",
                f"a bundle is limited to {MAX_MEMBER >> 20} MiB per file and {MAX_TOTAL >> 20} MiB in all, "
                "so that it can be imported again",
                status=413,
                hint="export fewer devices or snapshots per bundle",
            )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
            for name, b in blobs.items():
                z.writestr(name, b)
        return buf.getvalue()

    # ---- import ----------------------------------------------------------------------------------------------
    @staticmethod
    def _parse(data: bytes, device_id: str | None) -> tuple[str, dict[str, list[Any]]]:
        """(kind, {'device'|'snapshot'|'profile': raw item dicts}); raises on a malformed container."""
        if data.startswith(b"PK"):
            z = SafeZip(data, allowed={"manifest.json", *FILES.values()}, max_total=MAX_TOTAL, max_member=MAX_MEMBER)
            if "manifest.json" not in z.names:
                raise ValueError("manifest.json is missing")
            m = json.loads(z.read("manifest.json"))
            if not isinstance(m, dict) or m.get("format") != BUNDLE_FORMAT or m.get("schema_version") != 1:
                raise ValueError(f"not a {BUNDLE_FORMAT} schema_version 1 manifest")
            files = m.get("files")
            if not isinstance(files, dict) or set(files) != z.names - {"manifest.json"}:
                raise ValueError("the manifest's file list does not match the archive")
            raw: dict[str, list[Any]] = {}
            for kind, name in FILES.items():
                if name in files:
                    blob = z.read(name)
                    if hashlib.sha256(blob).hexdigest() != files[name]:
                        raise ValueError(f"{name}: checksum mismatch")
                    raw[kind] = json.loads(blob)
                    if not isinstance(raw[kind], list):
                        raise ValueError(f"{name} must be a JSON array")
            return "bundle", raw
        doc = json.loads(data)
        if not isinstance(doc, dict):
            raise ValueError("expected a JSON object")
        if doc.get("format") == EXPORT_FORMAT:
            if doc.get("schema_version") != 1:
                raise ValueError(f"unsupported {EXPORT_FORMAT} schema_version {doc.get('schema_version')!r}")
            lists = {k: doc.get(f"{k}s", []) for k in FILES}
            if not all(isinstance(v, list) for v in lists.values()):
                raise ValueError("devices, snapshots and profiles must be arrays")
            return str(doc.get("kind", "export")), lists
        if isinstance(doc.get("snapshot"), dict) and doc["snapshot"].get("format") == SNAPSHOT_FORMAT:
            doc = capture_run_snapshot(doc)  # a capture service run: its snapshot
        if doc.get("format") == SNAPSHOT_FORMAT:  # a capture page download; ids derive from its content
            snap = DeviceSnapshotDoc.model_validate(doc)
            sha = canonical_sha256(snap)
            dev = device_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"lds-device:{sha}"))
            item = {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"lds-snapshot:{sha}")),
                "device_id": dev,
                "origin": "import",
                "captured_at": doc.get("captured_at"),
                "sha256": sha,
                "doc": doc,
            }
            devices = [] if device_id else [{"id": dev, **snap.device.model_dump()}]
            return "capture", {"device": devices, "snapshot": [item], "profile": []}
        raise ValueError(f"not a Device Lab document (format {doc.get('format')!r})")

    @staticmethod
    def _items(raw: dict[str, list[Any]]) -> list[Item]:
        if sum(map(len, raw.values())) > MAX_ITEMS:
            raise LdsError("too_many_items", f"imports are limited to {MAX_ITEMS} items", status=413)
        items: list[Item] = []
        seen: set[tuple[str, str]] = set()
        for kind, model in ITEM_MODELS.items():
            for r in raw.get(kind, []):
                d: dict[str, Any] = r if isinstance(r, dict) else {}
                doc: dict[str, Any] = d["doc"] if isinstance(d.get("doc"), dict) else {}
                hint: dict[str, Any] = doc["device"] if isinstance(doc.get("device"), dict) else {}
                it = Item(kind, str(d.get("id", "?"))[:64], str(d.get("name") or hint.get("name") or "")[:128])
                items.append(it)
                if kind == "profile" and "configuration_settings" in d:  # exported by an earlier LDS: upgraded
                    r = {**d, "configuration_settings": upgrade_lab_settings(d["configuration_settings"])}
                try:
                    it.model = model.model_validate(r)
                except ValidationError as e:
                    it.action = "invalid"
                    it.warnings = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:10]]
                    continue
                refs = (
                    {it.model.device_id}
                    if kind == "snapshot"
                    else referenced(_spec(it.model))
                    if kind == "profile"
                    else set()
                )
                bad = sorted(i[:40] for i in {it.model.id, *refs} if not ID.fullmatch(i))
                if bad:
                    it.action, it.warnings = "invalid", [f"malformed id {', '.join(map(repr, bad))}"]
                    continue
                if (kind, it.id) in seen:
                    it.action, it.warnings = "invalid", ["duplicate id in this import"]
                seen.add((kind, it.id))
                if kind == "snapshot":
                    data = canonical_json(it.model.doc.model_dump(mode="json"))
                    if len(data) > MAX_DOC_BYTES:
                        raise LdsError(
                            "too_large", f"snapshot documents are limited to {MAX_DOC_BYTES >> 20} MiB", status=413
                        )
                    if hashlib.sha256(data).hexdigest() != it.model.sha256:
                        it.action, it.warnings = "invalid", ["integrity: the document does not match its sha256"]
                    else:
                        it.report = validate_snapshot(it.model.doc)
                        it.validation_status = it.report.status
        return items

    async def _classify(self, items: list[Item]) -> None:
        async with self.c.db.session() as s:
            for it in items:
                if it.action == "invalid":
                    continue
                if it.kind == "device":
                    d = await s.get(LabDevice, it.id)
                    same = d is not None and _device_item(d) == it.model
                elif it.kind == "snapshot":
                    d = (await s.execute(select(LabSnapshot.sha256).where(LabSnapshot.id == it.id))).first()
                    same = d is not None and d[0] == it.model.sha256
                else:
                    d = await s.get(LabProfile, it.id)
                    same = d is not None and _spec(_profile_item(d)) == _spec(it.model)
                it.action = "new" if d is None else "identical" if same else "conflict"

    @staticmethod
    def _plan(items: list[Item], decisions: dict[str, Decision]) -> _Plan:
        """Default: new items are created; identical, conflicting and invalid ones are skipped."""
        plan = _Plan()
        for it in items:
            dec = decisions.get(it.id)
            if dec == "replace" and it.kind == "snapshot":
                raise LdsError("bad_decision", f"snapshot {it.id}: snapshots are immutable; use copy or skip")
            if it.action == "invalid" or dec == "skip" or (it.action != "new" and dec is None):
                it.result = "skipped"
            elif dec == "copy" and it.action != "new":
                it.result, it.new_id = "copied", new_id()
                plan.ids[it.kind, it.id] = it.new_id
            elif dec == "replace" and it.action == "conflict":
                it.result = "replaced"
            elif dec == "replace":
                it.result = "skipped" if it.action == "identical" else "created"
            else:
                it.result = "created"
        return plan

    async def _check_refs(self, items: list[Item], plan: _Plan) -> None:
        """Skip items whose device or snapshots (source, composed, throttling target) neither exist here nor come
        with this import."""
        coming: dict[str, set[str]] = {"device": set(), "snapshot": set()}
        for it in items:
            if it.kind in coming and it.result in ("created", "copied"):
                coming[it.kind].add(it.new_id or it.id)
        async with self.c.db.session() as s:
            devices = set((await s.scalars(select(LabDevice.id))).all()) | coming["device"]
            snapshots = set((await s.scalars(select(LabSnapshot.id))).all()) | coming["snapshot"]
        for it in items:
            if it.result not in CREATES:
                continue
            if it.kind == "snapshot":
                missing = set() if plan.map(it.model.device_id, "device") in devices else {it.model.device_id}
            elif it.kind == "profile":
                missing = referenced(plan.profile(it.model)) - snapshots
            else:
                continue
            if missing:
                gone = ", ".join(sorted(missing))
                it.result, it.warnings = "skipped", [*it.warnings, f"{gone} is neither here nor in this import"]
                if it.kind == "snapshot":
                    snapshots.discard(it.new_id or it.id)

    async def import_data(
        self,
        data: bytes,
        *,
        mode: str = "dry_run",
        decisions: dict[str, Decision] | None = None,
        device_id: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        if mode not in ("dry_run", "apply"):
            raise LdsError("bad_mode", "mode is dry_run or apply", status=422)
        if len(data) > MAX_UPLOAD:
            raise LdsError("too_large", f"imports are limited to {MAX_UPLOAD >> 20} MiB", status=413)
        if device_id is not None:
            await self.lab.registry.get_device(device_id)
        try:
            kind, raw = self._parse(data, device_id)
        except BAD_INPUT as e:
            msg = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
            raise LdsError("bad_import", f"cannot import this file: {msg}", status=400) from e
        items = self._items(raw)
        await self._classify(items)
        plan = self._plan(items, decisions or {})
        await self._check_refs(items, plan)
        coming = {it.new_id or it.id: it.model.doc for it in items if it.kind == "snapshot" and it.result in CREATES}
        wanted = {
            i for it in items if it.kind == "profile" and it.result in CREATES for i in referenced(_spec(it.model))
        }
        docs, status = await self.lab.registry.docs(wanted)
        status |= {
            it.new_id or it.id: it.validation_status for it in items if it.kind == "snapshot" and it.result in CREATES
        }
        host = await self.lab.host_info()
        for it in items:
            if it.kind == "profile" and it.result in CREATES:
                it.report = validate_profile(plan.profile(it.model), {**docs, **coming}, host, status)
                it.validation_status = it.report.status
        if mode == "apply":
            await self._apply(items, plan, actor)
        else:
            for it in items:
                it.new_id = None
        counts = {r: sum(it.result == r for it in items) for r in ("created", "copied", "replaced", "skipped")}
        return {"mode": mode, "kind": kind, "items": [it.preview() for it in items], "counts": counts}

    async def _apply(self, items: list[Item], plan: _Plan, actor: str) -> None:
        try:
            async with self.lab.profiles.seed_lock:  # P17: no lab profile may take a seed between check and commit
                await self._write(items, plan)
        except IntegrityError as e:  # e.g. a concurrent import created the same rows since this one checked
            raise Conflict("the data changed during the import", hint="run the dry run again") from e
        for it in items:
            if it.result in CREATES:
                action = "replace" if it.result == "replaced" else "import"
                await changed(self.c, it.kind, action, it.new_id or it.id, actor, {"source_id": it.id})

    async def _write(self, items: list[Item], plan: _Plan) -> None:
        async with self.c.db.session() as s:
            q = select(LabProfile.id, LabProfile.configuration_settings)
            seeds = {i: (c or {}).get("noise_seed") for i, c in (await s.execute(q)).all()}
            for kind in FILES:  # parents first: SQLite checks foreign keys per statement
                for it in items:
                    if it.kind != kind or it.result not in CREATES:
                        continue
                    rid = it.new_id or it.id
                    if kind == "snapshot":
                        s.add(
                            new_snapshot(
                                plan.map(it.model.device_id, "device"), it.model.doc, "import", it.model.note, id=rid
                            )
                        )
                        continue
                    fields: dict[str, Any] = (
                        it.model.model_dump(exclude={"id"})
                        if kind == "device"
                        else plan.profile(it.model).model_dump(mode="json")
                    )
                    if kind == "profile":
                        assert it.report is not None
                        cfg = fields["configuration_settings"]  # a copy next to its source gets its own noise seed
                        cfg["noise_seed"] = own_seed(cfg.get("noise_seed"), {v for k, v in seeds.items() if k != rid})
                        seeds[rid] = cfg["noise_seed"]
                        fields |= {
                            "validation_status": it.report.status,
                            "validation": it.report.model_dump(mode="json"),
                        }
                    model = LabDevice if kind == "device" else LabProfile
                    if it.result == "replaced":
                        row: Any = await s.get(model, rid)
                        if row is None:  # deleted since this import checked
                            raise Conflict(f"{kind} {rid} was deleted during the import", hint="run the dry run again")
                        for k, v in fields.items():
                            setattr(row, k, v)
                        if kind == "profile":  # monotonic for sessions that froze an older local version
                            row.profile_version = max(row.profile_version + 1, it.model.profile_version)
                    else:
                        if kind == "profile":
                            fields["profile_version"] = it.model.profile_version
                        s.add(model(id=rid, **fields))
                await s.flush()
            await s.commit()
