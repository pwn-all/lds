"""Regression tests for the stage-3 review findings in the Device Lab backend: races between requests, documents
that are not standard JSON, wrong-typed observation values and the LAN listener's limits."""

import asyncio
import json
import math
import time
from pathlib import Path

import httpx
import pytest

from lds.devicelab import lan as lan_mod
from lds.devicelab.lan import lan_addresses
from lds.models.orm import LabSession
from tests.integration.test_devicelab_api import PAGE, _ctx, fixture, save


async def until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.02)


def rendezvous(monkeypatch, lab):
    """host_info waits (up to 1 s) for a second caller: two requests both pass their checks before either writes."""
    barrier, real = asyncio.Barrier(2), lab.host_info

    async def host_info(*a, **kw):
        try:
            await asyncio.wait_for(barrier.wait(), 1)
        except TimeoutError:  # the other request is held elsewhere (by a lock): go on alone
            pass
        return await real(*a, **kw)

    monkeypatch.setattr(lab, "host_info", host_info)


# ---- wrong-typed observation values (AC-012) -----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("cat", "name", "value"),
    [
        ("cpu", "device_memory_gb", "x"),
        ("fonts", "families", 5),
        ("gpu", "webgl.extensions", [1, {"a": 1}]),
        ("platform", "user_agent", 5),
    ],
)
async def test_profile_on_a_wrong_typed_snapshot_is_invalid_not_500(api, cat, name, value):
    d = fixture("windows_chrome_nvidia")
    next(o for o in d["observations"] if (o["category"], o["name"]) == (cat, name))["value"] = value
    snap = (await api.post("/device-lab/snapshots", json={"doc": d})).json()
    assert snap["validation_status"] == "INVALID"
    r = await api.post("/device-lab/profiles", json={"name": "p", "source_snapshot_id": snap["id"]})
    assert r.status_code == 201, r.text
    prof = r.json()
    assert prof["validation_status"] == "INVALID"
    assert "source_invalid" in {i["code"] for i in prof["validation"]["issues"]}
    assert (await api.post(f"/device-lab/profiles/{prof['id']}/validate")).status_code == 200
    assert (await api.get(f"/device-lab/profiles/{prof['id']}/resolved")).status_code == 200
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"]})
    assert r.status_code in (409, 422) and r.status_code != 500  # 409 when the capture page is not built
    export = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json()
    await api.delete(f"/device-lab/devices/{snap['device_id']}")
    r = await api.post("/device-lab/import", files={"file": ("x.json", json.dumps(export).encode())})
    assert r.status_code == 200, r.text
    item = next(i for i in r.json()["items"] if i["kind"] == "profile")
    assert item["validation_status"] == "INVALID"


# ---- standard JSON only ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "body", [b'{"collector_version": "\\ud800"}', b'{"\\ud800": 1}', b'{"captured_at": NaN}', b'{"x": [Infinity]}']
)
async def test_validate_refuses_what_is_not_standard_json(api, body):
    r = await api.post("/device-lab/validate", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["code"] == "bad_document", r.text
    ok = await api.post("/device-lab/validate", json={"collector_version": "x"})
    assert ok.status_code == 200 and ok.json()["status"] == "INVALID"


async def test_lone_surrogate_in_a_snapshot_is_refused_everywhere(api):
    d = fixture("windows_chrome_nvidia")
    d["observations"][0]["value"] = "@@"
    text = json.dumps({"doc": d}).replace('"@@"', '"\\ud800"')
    r = await api.post("/device-lab/snapshots", content=text, headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    snap = await save(api, "windows_chrome_nvidia")
    export = (await api.get("/device-lab/export", params={"kind": "snapshot", "id": snap["id"]})).json()
    await api.delete(f"/device-lab/devices/{snap['device_id']}")
    export["snapshots"][0]["doc"]["observations"][0]["value"] = "@@"
    data = json.dumps(export).replace('"@@"', '"\\udfff"').encode()
    r = await api.post("/device-lab/import", files={"file": ("x.json", data)}, data={"mode": "apply"})
    assert r.status_code == 200, r.text
    item = next(i for i in r.json()["items"] if i["kind"] == "snapshot")
    assert item["action"] == "invalid" and item["result"] == "skipped"


# ---- races ----------------------------------------------------------------------------------------------------------
async def test_profile_patch_and_validate_racing_a_delete_are_404(api, container, monkeypatch):
    lab = container.extras["device_lab"]
    snap = await save(api, "windows_chrome_nvidia")
    real = lab.profiles.validate

    for call in (
        lambda pid: api.patch(f"/device-lab/profiles/{pid}", json={"name": "renamed"}),
        lambda pid: api.post(f"/device-lab/profiles/{pid}/validate"),
    ):
        pid = (await api.post("/device-lab/profiles", json={"name": "p", "source_snapshot_id": snap["id"]})).json()["id"]

        async def validate_then_delete(spec, refuse=False, pid=pid):
            rep = await real(spec, refuse)
            await lab.profiles.delete(pid, "test")  # a DELETE commits while this request validates
            return rep

        monkeypatch.setattr(lab.profiles, "validate", validate_then_delete)
        r = await call(pid)
        assert r.status_code == 404 and r.json()["code"] == "not_found", r.text
        monkeypatch.setattr(lab.profiles, "validate", real)


async def test_session_delete_racing_a_delete_is_404(api, container, monkeypatch):
    sessions = container.extras["device_lab"].sessions
    async with container.db.session() as s:
        row = LabSession(status="stopped")
        s.add(row)
        await s.commit()
    real = sessions.get

    async def get_then_gone(session_id):
        found = await real(session_id)
        async with container.db.session() as s:  # the other DELETE commits first
            await s.delete(await s.get(LabSession, session_id))
            await s.commit()
        return found

    monkeypatch.setattr(sessions, "get", get_then_gone)
    r = await api.delete(f"/device-lab/sessions/{row.id}")
    assert r.status_code == 404, r.text


async def test_concurrent_import_applies_conflict_instead_of_500(api, container, monkeypatch):
    snap = await save(api, "windows_chrome_nvidia")
    prof = (await api.post("/device-lab/profiles", json={"name": "p", "source_snapshot_id": snap["id"]})).json()
    data = json.dumps((await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).json())
    await api.delete(f"/device-lab/devices/{snap['device_id']}")
    rendezvous(monkeypatch, container.extras["device_lab"])
    first, second = await asyncio.gather(
        *(api.post("/device-lab/import", files={"file": ("x.json", data.encode())}, data={"mode": "apply"})
          for _ in range(2))
    )
    assert sorted((first.status_code, second.status_code)) == [200, 409], (first.text, second.text)
    assert len((await api.get("/device-lab/snapshots")).json()["items"]) == 1
    assert len((await api.get("/device-lab/profiles")).json()["items"]) == 1


async def test_concurrent_creates_with_one_explicit_seed_keep_seeds_unique(api, container, monkeypatch):
    snap = await save(api, "windows_chrome_nvidia")
    rendezvous(monkeypatch, container.extras["device_lab"])
    body = {"name": "p", "source_snapshot_id": snap["id"],
            "configuration_settings": {"noise": "profile", "noise_seed": "ab" * 16}}
    created = await asyncio.gather(*(api.post("/device-lab/profiles", json=body) for _ in range(2)))
    assert [r.status_code for r in created] == [201, 201]
    seeds = [r.json()["configuration_settings"]["noise_seed"] for r in created]
    assert len(set(seeds)) == 2 and "ab" * 16 in seeds  # P17: one keeps the given seed, the other gets its own


def _inbox_item(lab, name="android_chrome"):
    item_id = "00000000-0000-4000-8000-000000000001"
    record = {"id": item_id, "received_at": "2026-11-15T00:00:00+00:00", "remote": "10.0.0.2", "doc": fixture(name)}
    (lab.lan.inbox / f"{item_id}.json").write_text(json.dumps(record))
    return item_id


async def test_saving_one_inbox_item_twice_makes_one_snapshot(api, container):
    lab = container.extras["device_lab"]
    item_id = _inbox_item(lab)
    r = await api.post("/device-lab/snapshots", json={"inbox_id": item_id, "device_id": "nope"})
    assert r.status_code == 404 and (await api.get("/device-lab/inbox")).json()["total"] == 1  # back in the inbox
    first, second = await asyncio.gather(
        *(api.post("/device-lab/snapshots", json={"inbox_id": item_id}) for _ in range(2))
    )
    assert sorted((first.status_code, second.status_code)) == [201, 404], (first.text, second.text)
    assert len((await api.get("/device-lab/snapshots")).json()["items"]) == 1
    assert len((await api.get("/device-lab/devices")).json()["items"]) == 1
    assert (await api.get("/device-lab/inbox")).json()["total"] == 0 and not list(lab.lan.inbox.iterdir())


# ---- LAN listener ---------------------------------------------------------------------------------------------------
async def _listener(api, container, tmp_path, **body):
    lab = container.extras["device_lab"]
    lab.lan.page = Path(tmp_path / "capture.html")
    lab.lan.page.write_text(PAGE)
    r = await api.post("/device-lab/lan-capture", json={"bind": lan_addresses()[0], **body})
    assert r.status_code == 201, r.text
    return lab, r.json()["url"]


lan = pytest.mark.skipif(not lan_addresses(), reason="no LAN interface on this host")


@lan
async def test_lan_submission_with_nan_is_400(api, container, tmp_path):
    lab, url = await _listener(api, container, tmp_path)
    d = fixture("android_chrome")
    d["observations"][0]["value"] = math.nan
    async with httpx.AsyncClient(verify=_ctx(), timeout=10) as client:
        r = await client.post(url + "submit", content=json.dumps(d), headers={"content-type": "application/json"})
    assert r.status_code == 400 and "not standard JSON" in r.text, r.text
    assert lab.lan.inbox_list() == [] and lab.lan.status()["submissions"] == 0
    await lab.lan.stop()


@lan
async def test_concurrent_lan_submissions_respect_max_submissions(api, container, tmp_path):
    lab, url = await _listener(api, container, tmp_path, max_submissions=1)
    body = json.dumps(fixture("android_chrome"))

    async def submit():
        async with httpx.AsyncClient(verify=_ctx(), timeout=15) as client:
            try:
                r = await client.post(url + "submit", content=body, headers={"content-type": "application/json"})
            except httpx.TransportError:  # connected after the listener stopped
                return None
            return r.status_code

    codes = await asyncio.gather(*(submit() for _ in range(5)))
    assert codes.count(201) == 1 and len(lab.lan.inbox_list()) == 1, codes
    assert lab.lan.status()["active"] is False and lab.lan.status()["submissions"] == 1


@lan
async def test_lan_listener_caps_connections_before_the_tls_handshake(api, container, tmp_path, monkeypatch):
    monkeypatch.setattr(lan_mod, "MAX_CONNECTIONS", 2)
    lab, url = await _listener(api, container, tmp_path)
    host, port = url.split("//")[1].split("/")[0].rsplit(":", 1)
    idle = [await asyncio.open_connection(host, int(port)) for _ in range(2)]  # plain TCP: no ClientHello
    await asyncio.sleep(0.3)  # both accepted and waiting in the handshake
    reader, writer = await asyncio.open_connection(host, int(port))
    assert await asyncio.wait_for(reader.read(), 2) == b""  # closed at once, not after a handshake timeout
    writer.close()
    for _, w in idle:
        w.close()
    await until(lambda: lab.lan._open == 0)
    async with httpx.AsyncClient(verify=_ctx(), timeout=10) as client:
        assert (await client.get(url)).status_code == 200  # slots free again
    await lab.lan.stop()


@lan
async def test_lan_listener_drops_a_stalled_tls_handshake(api, container, tmp_path, monkeypatch):
    monkeypatch.setattr(lan_mod, "HANDSHAKE_TIMEOUT", 0.5)
    lab, url = await _listener(api, container, tmp_path)
    host, port = url.split("//")[1].split("/")[0].rsplit(":", 1)
    reader, writer = await asyncio.open_connection(host, int(port))
    assert await asyncio.wait_for(reader.read(), 5) == b""  # not the default 60 s
    await until(lambda: lab.lan._open == 0)
    writer.close()
    await lab.lan.stop()


async def test_lan_upload_cannot_cross_a_listener_restart(container, monkeypatch):
    listener = container.extras["device_lab"].lan
    body = json.dumps(fixture("android_chrome")).encode()
    headers = {"content-type": "application/json", "content-length": str(len(body))}
    replies = []

    async def reply(writer, code, body):
        replies.append(code)

    async def read(length):
        listener.server = object()  # stopped and replaced while the client was sending its body
        listener.state = {"max_submissions": 1, "submissions": 0}
        return body

    from unittest.mock import Mock

    monkeypatch.setattr(listener, "_reply", reply)
    monkeypatch.setattr(listener, "server", object())
    await listener._submit(Mock(readexactly=read), Mock(), headers)
    assert replies == [404]
    assert listener.state["submissions"] == 0 and listener.inbox_list() == []


async def test_inbox_does_not_follow_links(container, tmp_path):
    from lds.core.errors import NotFound

    listener = container.extras["device_lab"].lan
    item = "00000000-0000-4000-8000-000000000002"
    outside = tmp_path / "record.json"
    outside.write_text(json.dumps({"id": item, "doc": {}, "received_at": "2026-01-01"}))
    (listener.inbox / f"{item}.json").symlink_to(outside)
    assert listener.inbox_list() == []
    with pytest.raises(NotFound):
        listener.inbox_get(item)


async def test_inbox_ignores_damaged_records_without_losing_good_ones(container):
    from lds.core.errors import LdsError

    lab = container.extras["device_lab"]
    good = _inbox_item(lab)
    bad = "00000000-0000-4000-8000-000000000003"
    path = lab.lan.inbox / f"{bad}.json"
    for text in ("[]", "{", json.dumps({"id": bad, "doc": [], "received_at": "today"})):
        path.write_text(text)
        assert [row["id"] for row in lab.lan.inbox_list()] == [good]
        with pytest.raises(LdsError) as err:
            lab.lan.inbox_get(bad)
        assert err.value.code == "bad_inbox_item"


@pytest.mark.parametrize("collision", [True, False])
async def test_lan_rejection_preserves_existing_records_and_submission_budget(container, monkeypatch, collision):
    from unittest.mock import AsyncMock, Mock

    lab = container.extras["device_lab"]
    item = _inbox_item(lab)
    listener = lab.lan
    original = listener.inbox_get(item)
    doc = fixture("android_chrome")
    doc["observations"] = [{"category": "display", "name": "screen_width", "status": "available", "value": 900}]
    doc.pop("benchmarks", None)
    doc.pop("errors", None)
    body = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    if collision:
        monkeypatch.setattr(lan_mod, "new_id", lambda: item)
    else:
        stored = lan_mod.DeviceSnapshotDoc.model_validate_json(body).model_dump(mode="json")
        assert len(lan_mod.canonical_json(stored)) > len(body)
        monkeypatch.setattr(lan_mod, "MAX_DOC_BYTES", len(body))
    monkeypatch.setattr(listener, "server", object())
    monkeypatch.setattr(listener, "_reply", AsyncMock())
    listener.state = {"max_submissions": 2, "submissions": 0}
    headers = {"content-type": "application/json", "content-length": str(len(body))}
    await listener._submit(Mock(readexactly=AsyncMock(return_value=body)), Mock(get_extra_info=lambda key: None), headers)
    assert listener._reply.await_args.args[1] == (409 if collision else 413)
    assert listener.state["submissions"] == 0
    assert listener.inbox_get(item) == original and len(listener.inbox_list()) == 1
