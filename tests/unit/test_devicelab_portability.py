import io
import json
import zipfile
from pathlib import Path

import pytest

from lds.core.config import Settings
from lds.core.container import Container
from lds.core.errors import LdsError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


async def make_source(api):
    win = fixture("windows_chrome_nvidia")
    snap = (await api.post("/device-lab/snapshots", json={"doc": win, "note": "n1"})).json()
    # another Windows device: a profile takes values only from devices of its own platform
    again = {**win, "conditions": {**win["conditions"], "user_note": "second run"}}
    other = (await api.post("/device-lab/snapshots", json={"doc": again})).json()
    prof = (await api.post("/device-lab/profiles", json={
        "name": "Office", "source_snapshot_id": snap["id"],
        "configuration_settings": {"sources": {"audio": other["id"]}}})).json()
    return snap, other, prof


async def upload(api, data, name="x.json", **form):
    return await api.post("/device-lab/import", files={"file": (name, data)},
                          data={k: json.dumps(v) if isinstance(v, dict) else v for k, v in form.items()})


async def test_json_and_bundle_roundtrip_into_another_machine(api, tmp_path):
    snap, other, prof = await make_source(api)
    exported = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]}))
    assert "attachment" in exported.headers["content-disposition"]
    doc = exported.json()
    assert doc["format"] == "lds.device-lab-export" and len(doc["snapshots"]) == 2 and len(doc["devices"]) == 2
    bundle = (await api.post("/device-lab/export/bundle", json={"profile_ids": [prof["id"]]})).content
    names = set(zipfile.ZipFile(io.BytesIO(bundle)).namelist())
    assert names == {"manifest.json", "devices.json", "snapshots.json", "profiles.json"}

    machine = Container(Settings(data_dir=tmp_path / "machine-b", port=8765))
    await machine.start()
    try:
        port = machine.extras["device_lab"].portability
        preview = await port.import_data(json.dumps(doc).encode(), mode="dry_run")
        assert {i["action"] for i in preview["items"]} == {"new"} and preview["counts"]["created"] == 5
        assert not (await machine.extras["device_lab"].registry.list_devices())  # dry run changes nothing
        done = await port.import_data(json.dumps(doc).encode(), mode="apply", actor="tester")
        assert done["counts"] == {"created": 5, "copied": 0, "replaced": 0, "skipped": 0}
        reg = machine.extras["device_lab"].registry
        row = await reg.get_snapshot(snap["id"])
        assert row.sha256 == snap["sha256"] and row.origin == "import" and row.note == "n1"
        p = await machine.extras["device_lab"].profiles.get(prof["id"])
        assert p.configuration_settings["sources"]["audio"] == other["id"] and p.validation_status

        again = await port.import_data(bundle, mode="apply")  # the same content as a bundle: all identical
        assert {i["action"] for i in again["items"]} == {"identical"} and again["counts"]["skipped"] == 5
    finally:
        await machine.stop()

    machine = Container(Settings(data_dir=tmp_path / "machine-c", port=8765))
    await machine.start()
    try:
        done = await machine.extras["device_lab"].portability.import_data(bundle, mode="apply")
        assert done["kind"] == "bundle" and done["counts"]["created"] == 5
    finally:
        await machine.stop()


async def test_tampered_snapshot_is_rejected(api):
    snap, _other, prof = await make_source(api)
    doc = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json()
    target = next(s for s in doc["snapshots"] if s["id"] == snap["id"])
    target["doc"]["observations"][0]["value"] = "macos"  # sha256 kept
    await api.delete(f"/device-lab/devices/{snap['device_id']}")
    r = (await upload(api, json.dumps(doc).encode(), mode="apply")).json()
    item = next(i for i in r["items"] if i["id"] == snap["id"])
    assert item["action"] == "invalid" and "integrity" in item["warnings"][0] and item["result"] == "skipped"
    prof_item = next(i for i in r["items"] if i["kind"] == "profile")
    assert prof_item["result"] == "skipped" and "neither here nor" in prof_item["warnings"][0]
    assert (await api.get(f"/device-lab/snapshots/{snap['id']}")).status_code == 404


def zip_bytes(files, manifest=None, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        if manifest is not None:
            z.writestr("manifest.json", manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest))
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def good_manifest(files):
    import hashlib

    return {"format": "lds.device-lab-bundle", "schema_version": 1,
            "files": {n: hashlib.sha256(d if isinstance(d, bytes) else d.encode()).hexdigest() for n, d in files.items()}}


@pytest.mark.parametrize("case", [
    "manifest_not_json", "files_is_list", "file_list_mismatch", "checksum", "wrong_format", "schema_v2",
    "no_manifest", "array_expected", "deflate", "crc", "encrypted", "deep_json", "not_utf8", "not_a_doc", "garbage",
])
async def test_malformed_imports_are_400_not_500(api, case):
    files = {"devices.json": "[]"}
    data = {
        "manifest_not_json": lambda: zip_bytes(files, "{nope"),
        "files_is_list": lambda: zip_bytes(files, {**good_manifest(files), "files": ["devices.json"]}),
        "file_list_mismatch": lambda: zip_bytes(files, {**good_manifest(files), "files": {}}),
        "checksum": lambda: zip_bytes({"devices.json": "[{}]"}, good_manifest(files)),
        "wrong_format": lambda: zip_bytes(files, {**good_manifest(files), "format": "lds-profile"}),
        "schema_v2": lambda: zip_bytes(files, {**good_manifest(files), "schema_version": 2}),
        "no_manifest": lambda: zip_bytes(files),
        "array_expected": lambda: zip_bytes({"devices.json": "{}"}, good_manifest({"devices.json": "{}"})),
        "deep_json": lambda: b"[" * 100000 + b"]" * 100000,
        "not_utf8": lambda: b'{"format": "\xff\xfe"}',
        "not_a_doc": lambda: b'{"format": "lds-profile"}',
        "garbage": lambda: b"\x00\x01binary",
    }
    if case == "crc":  # stored member with a flipped byte: BadZipFile (bad CRC-32)
        raw = bytearray(zip_bytes({"devices.json": "[]   "}, good_manifest({"devices.json": "[]   "}), zipfile.ZIP_STORED))
        raw[raw.find(b"[]   ")] ^= 0x01
        body = bytes(raw)
    elif case == "deflate":  # corrupt compressed stream: zlib.error
        raw = bytearray(zip_bytes({"devices.json": "[]" + " " * 2000}, good_manifest({"devices.json": "[]" + " " * 2000})))
        i = raw.find(b"PK\x03\x04", raw.find(b"devices.json") - 40)
        raw[raw.find(b"devices.json", i) + 20] ^= 0xFF  # corrupt the compressed member data
        body = bytes(raw)
    elif case == "encrypted":
        raw = bytearray(zip_bytes(files, good_manifest(files)))
        for sig in (b"PK\x03\x04", b"PK\x01\x02"):  # set the "encrypted" flag on every entry
            at = raw.find(sig)
            while at != -1:
                raw[at + (6 if sig == b"PK\x03\x04" else 8)] |= 1
                at = raw.find(sig, at + 4)
        body = bytes(raw)
    else:
        body = data[case]()
    r = await upload(api, body)
    assert r.status_code == 400, (case, r.text)


@pytest.mark.parametrize("entries,code", [
    ([("../evil.json", b"x", 0)], "path_traversal"),
    ([("/etc/devices.json", b"x", 0)], "path_traversal"),
    ([("devices.json", b"/etc/passwd", 0o120777)], "archive_link"),
    ([("payload.sh", b"#!/bin/sh", 0)], "unexpected_file"),
    ([("devices.json", b"\0" * (15 << 20), 0)], "zip_bomb"),  # under the member cap, ratio ~1000:1
    ([("devices.json", b"[" + b" " * (17 << 20) + b"]", 0)], "archive_member_too_large"),
])
async def test_malicious_bundles(api, container, entries, code):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode:
                info.external_attr = mode << 16
            z.writestr(info, data)
    with pytest.raises(LdsError) as e:
        await container.extras["device_lab"].portability.import_data(buf.getvalue(), mode="dry_run")
    assert e.value.code == code
    r = await upload(api, buf.getvalue())
    assert r.status_code == 400 and r.json()["code"] == code


async def test_upload_size_cap(api):
    r = await upload(api, b" " * ((32 << 20) + 1))
    assert r.status_code == 413


async def test_conflicts_skip_by_default_replace_and_copy_remap(api):
    snap, other, prof = await make_source(api)
    doc = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json()
    dev = next(d for d in doc["devices"] if d["id"] == snap["device_id"])
    dev["name"] = "Renamed elsewhere"
    doc["profiles"][0]["name"] = "Office (edited)"
    data = json.dumps(doc).encode()

    r = (await upload(api, data, mode="apply")).json()
    actions = {(i["kind"], i["id"]): (i["action"], i["result"]) for i in r["items"]}
    assert actions[("device", snap["device_id"])] == ("conflict", "skipped")
    assert actions[("profile", prof["id"])] == ("conflict", "skipped")
    assert actions[("snapshot", snap["id"])] == ("identical", "skipped")
    assert (await api.get(f"/device-lab/devices/{snap['device_id']}")).json()["name"] == "Office PC (RTX 3060)"

    r = await upload(api, data, mode="apply", decisions={snap["device_id"]: "replace", prof["id"]: "replace"})
    assert r.json()["counts"]["replaced"] == 2
    assert (await api.get(f"/device-lab/devices/{snap['device_id']}")).json()["name"] == "Renamed elsewhere"
    p = (await api.get(f"/device-lab/profiles/{prof['id']}")).json()
    assert p["name"] == "Office (edited)" and p["profile_version"] == 2

    r = await upload(api, data, mode="apply", decisions={snap["id"]: "replace"})
    assert r.status_code == 400 and r.json()["code"] == "bad_decision"  # snapshots are immutable
    assert (await upload(api, data, decisions="not json")).status_code == 422

    r = (await upload(api, data, mode="apply", decisions={snap["id"]: "copy", other["id"]: "copy",
                                                          prof["id"]: "copy"})).json()
    new = {i["id"]: i["new_id"] for i in r["items"] if i["result"] == "copied"}
    assert set(new) == {snap["id"], other["id"], prof["id"]}
    copy = (await api.get(f"/device-lab/profiles/{new[prof['id']]}")).json()
    assert copy["source_snapshot_id"] == new[snap["id"]]
    assert copy["configuration_settings"]["sources"]["audio"] == new[other["id"]]
    copied = (await api.get(f"/device-lab/snapshots/{new[snap['id']]}")).json()
    assert copied["sha256"] == snap["sha256"] and copied["origin"] == "import"


async def test_raw_capture_document_and_benchmarks_export(api):
    raw = json.dumps(fixture("macos_safari_m1")).encode()
    preview = (await upload(api, raw)).json()
    assert preview["kind"] == "capture" and [i["kind"] for i in preview["items"]] == ["device", "snapshot"]
    done = (await upload(api, raw, mode="apply")).json()
    assert done["counts"]["created"] == 2
    again = (await upload(api, raw, mode="apply")).json()
    assert again["counts"]["skipped"] == 2  # same content, same ids
    sid = next(i["id"] for i in done["items"] if i["kind"] == "snapshot")
    snap = (await api.get(f"/device-lab/snapshots/{sid}")).json()
    assert snap["origin"] == "import" and snap["validation_status"] == "PARTIALLY_VALID"
    bench = (await api.get("/device-lab/export", params={"kind": "benchmarks", "id": sid})).json()
    item = bench["snapshots"][0]
    assert item["benchmarks_only"] and item["doc"]["observations"] == [] and item["id"] != sid
    assert item["sha256"] != snap["sha256"] and item["doc"]["benchmarks"]
    dev = (await api.post("/device-lab/devices", json={"name": "Target"})).json()
    r = (await upload(api, json.dumps(fixture("android_chrome")).encode(), mode="apply", device_id=dev["id"])).json()
    assert [i["kind"] for i in r["items"]] == ["snapshot"] and r["counts"]["created"] == 1
    assert (await upload(api, raw, device_id="nope")).status_code == 404


async def test_a_capture_service_run_imports_its_snapshot_with_the_microphones_modes(api):
    """A run of a page before microphone_modes (every capture run of older collectors)
    kept the microphone's latency in its media part; the import makes it the observation Device Lab reads."""
    from lds.devicelab.portability import capture_run_snapshot
    from lds.devicelab.schemas import DeviceSnapshotDoc
    from lds.devicelab.sessions import device_microphone

    doc = fixture("android_chrome")
    caps = {"latency": {"min": 0.02, "max": 0.04}, "deviceId": "secret-ish", "groupId": "g"}
    run = {"saved_at": "2026-11-24T14:00:00Z", "platform": "android", "snapshot": doc,
           "media": {"microphone": {"label": "Default", "settings": {"latency": 0.02, "deviceId": "d"},
                                    "capabilities": caps}}}  # fmt: skip
    done = (await upload(api, json.dumps(run).encode(), mode="apply")).json()
    sid = next(i["id"] for i in done["items"] if i["kind"] == "snapshot")
    obs = (await api.get(f"/device-lab/snapshots/{sid}/observations")).json()["items"]
    modes = next(o for o in obs if o["name"] == "microphone_modes")
    assert modes["value"] == {"settings": {"latency": 0.02}, "capabilities": {"latency": {"min": 0.02, "max": 0.04}}}
    mic = device_microphone(DeviceSnapshotDoc.model_validate(capture_run_snapshot(run)), None, True)
    assert mic is not None and mic["microphone_latency"] == [0.02, 0.04]
    plain = (await upload(api, json.dumps(doc).encode())).json()  # the page's own download: as before
    assert plain["kind"] == "capture"


async def test_ids_and_references_are_checked(api):
    snap, _other, prof = await make_source(api)
    doc = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json()
    for d in (await api.get("/device-lab/devices")).json()["items"]:
        await api.delete(f"/device-lab/devices/{d['id']}")

    # a malformed id (non-ASCII, too long) is refused before it can become a primary key or a header
    bad = json.loads(json.dumps(doc))
    dev = next(d for d in bad["devices"] if d["id"] == snap["device_id"])
    for s in bad["snapshots"]:
        if s["device_id"] == dev["id"]:
            s["device_id"] = "设备-1"
    dev["id"] = "设备-1"
    bad["devices"].append({**bad["devices"][0], "id": "x" * 100})
    r = (await upload(api, json.dumps(bad).encode(), mode="apply")).json()
    invalid = {i["id"]: i["warnings"] for i in r["items"] if i["action"] == "invalid"}
    assert {"设备-1", snap["id"], "x" * 64} <= set(invalid) and "malformed id" in invalid["设备-1"][0]
    assert (await api.get("/device-lab/devices")).json()["total"] == 1  # only the other capture's untouched device

    # a profile whose composed source is neither here nor in the import is skipped, never a 500
    dangling = json.loads(json.dumps(doc))
    dangling["profiles"][0]["configuration_settings"]["sources"]["platform"] = "missing"
    r = await upload(api, json.dumps(dangling).encode(), mode="dry_run")
    item = next(i for i in r.json()["items"] if i["kind"] == "profile")
    assert r.status_code == 200 and item["result"] == "skipped" and "missing" in item["warnings"][0]


async def test_an_export_of_an_earlier_lds_imports_its_lab_profiles(api):
    """A lab profile exported before rm-int carries webgl.webgpu_adapter_masked, which no longer exists: it imports
    without it (migration 0004 for files), not as 'invalid'."""
    _, _, prof = await make_source(api)
    doc = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json()
    doc["profiles"][0]["configuration_settings"]["webgl"]["webgpu_adapter_masked"] = True
    await api.delete(f"/device-lab/profiles/{prof['id']}")
    r = (await upload(api, json.dumps(doc).encode(), mode="apply")).json()
    item = next(i for i in r["items"] if i["kind"] == "profile")
    assert item["action"] != "invalid" and item["result"] in ("created", "replaced"), item
    got = (await api.get(f"/device-lab/profiles/{prof['id']}")).json()
    assert "webgpu_adapter_masked" not in got["configuration_settings"]["webgl"]


async def test_profile_version_survives_import(api, tmp_path):
    _, _, prof = await make_source(api)
    export = {"kind": "profile", "id": prof["id"]}
    v1 = (await api.get("/device-lab/export", params=export)).content
    await api.patch(f"/device-lab/profiles/{prof['id']}", json={"name": "Office (edited)"})
    v2 = (await api.get("/device-lab/export", params=export)).content
    bundle = (await api.post("/device-lab/export/bundle", json={"profile_ids": [prof["id"]]})).content
    assert json.loads(v2)["profiles"][0]["profile_version"] == 2

    for name, data in (("json", v2), ("bundle", bundle)):  # created in an empty Container
        machine = Container(Settings(data_dir=tmp_path / name, port=8765))
        await machine.start()
        try:
            await machine.extras["device_lab"].portability.import_data(data, mode="apply")
            assert (await machine.extras["device_lab"].profiles.get(prof["id"])).profile_version == 2
        finally:
            await machine.stop()

    machine = Container(Settings(data_dir=tmp_path / "older", port=8765))
    await machine.start()
    try:  # replacing a local v1 copy follows the source
        port = machine.extras["device_lab"].portability
        await port.import_data(v1, mode="apply")
        r = await port.import_data(v2, mode="apply", decisions={prof["id"]: "replace"})
        assert r["counts"]["replaced"] == 1
        assert (await machine.extras["device_lab"].profiles.get(prof["id"])).profile_version == 2
    finally:
        await machine.stop()

    for i in range(3):  # the local copy is ahead (v5): replacing still raises it
        await api.patch(f"/device-lab/profiles/{prof['id']}", json={"name": f"Office {i}"})
    r = (await upload(api, v2, mode="apply", decisions={prof["id"]: "replace"})).json()
    assert r["counts"]["replaced"] == 1
    assert (await api.get(f"/device-lab/profiles/{prof['id']}")).json()["profile_version"] == 6
    r = (await upload(api, v2, mode="apply", decisions={prof["id"]: "copy"})).json()
    new = next(i["new_id"] for i in r["items"] if i["result"] == "copied" and i["kind"] == "profile")
    assert (await api.get(f"/device-lab/profiles/{new}")).json()["profile_version"] == 2


@pytest.mark.parametrize("bad", [{"media": {"devices": 1}}, {"media": {"camera": {"settings": {}}, "cameras": 1}},
                                  {"snapshot": {"format": "lds.device-snapshot", "observations": [{"name": []}]}}])
async def test_invalid_capture_wrappers_are_bad_imports(api, bad):
    body = json.dumps({"snapshot": fixture("android_chrome"), **bad}).encode()
    r = await upload(api, body)
    assert r.status_code == 400 and r.json()["code"] == "bad_import"


async def test_oversize_snapshot_is_rejected_at_preview(api):
    doc = fixture("android_chrome")
    doc["observations"].append({"category": "browser", "name": "extra", "value": "x" * (4 << 20),
                                "status": "available"})
    r = await upload(api, json.dumps(doc).encode())
    assert r.status_code == 413 and r.json()["code"] == "too_large"


async def test_import_limits_preview_expansion(api):
    data = json.dumps({"format": "lds.device-lab-export", "schema_version": 1, "devices": [{}] * 10001})
    r = await upload(api, data.encode())
    assert r.status_code == 413 and r.json()["code"] == "too_many_items"


async def test_copy_remaps_same_named_device_and_snapshot_independently(api):
    doc = fixture("android_chrome")
    raw = json.dumps(doc).encode()
    imported = (await upload(api, raw, mode="apply")).json()
    sid = next(i["id"] for i in imported["items"] if i["kind"] == "snapshot")
    data = (await api.get("/device-lab/export", params={"kind": "snapshot", "id": sid})).json()
    data["devices"][0]["id"] = sid
    data["snapshots"][0]["device_id"] = sid
    body = json.dumps(data).encode()
    assert (await upload(api, body, mode="apply")).json()["counts"]["created"] == 1
    copied = (await upload(api, body, mode="apply", decisions={sid: "copy"})).json()
    assert copied["counts"]["copied"] == 2
    ids = {i["kind"]: i["new_id"] for i in copied["items"]}
    snapshot = (await api.get(f"/device-lab/snapshots/{ids['snapshot']}")).json()
    assert snapshot["device_id"] == ids["device"] != ids["snapshot"]


async def test_skipping_a_conflict_validates_the_profile_against_the_local_snapshot(api, container, monkeypatch):
    from unittest.mock import AsyncMock

    from lds.devicelab.schemas import DeviceSnapshotDoc, canonical_sha256
    from tests.unit.test_devicelab_resolve import GPU_STRINGS, host

    monkeypatch.setattr(container.extras["device_lab"], "host_info", AsyncMock(return_value=host(features=GPU_STRINGS)))
    snap, _, profile = await make_source(api)
    data = (await api.get("/device-lab/export", params={"kind": "profile", "id": profile["id"]})).json()
    data["profiles"][0]["id"] = "new-profile"
    incoming = next(s for s in data["snapshots"] if s["id"] == snap["id"])
    next(o for o in incoming["doc"]["observations"] if o["name"] == "screen_width")["value"] = "bad"
    incoming["sha256"] = canonical_sha256(DeviceSnapshotDoc.model_validate(incoming["doc"]))
    result = (await upload(api, json.dumps(data).encode(), mode="apply")).json()
    skipped = next(i for i in result["items"] if i["id"] == snap["id"])
    assert (skipped["validation_status"], skipped["result"]) == ("INVALID", "skipped")
    saved = (await api.get("/device-lab/profiles/new-profile")).json()
    assert saved["source_snapshot_id"] == snap["id"]
    assert saved["validation_status"] == profile["validation_status"] != "INVALID"
