import asyncio
import base64
import copy
import hashlib
import ipaddress
import json
import shutil
import ssl
from pathlib import Path

import httpx
import pytest

from lds.core.errors import NotFound
from lds.devicelab.lan import csp_for, lan_addresses

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
PAGE = "<!doctype html><html><head><style>body{margin:0}</style></head><body><script type=\"module\">" \
       "document.body.textContent='capture'</script></body></html>"


def fixture(name, **conditions):
    d = json.loads((FIXTURES / f"{name}.json").read_text())
    d["conditions"].update(conditions)
    return d


async def save(api, name, device_id=None, **conditions):
    body = {"doc": fixture(name, **conditions)} | ({"device_id": device_id} if device_id else {})
    r = await api.post("/device-lab/snapshots", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def test_profile_without_a_browser_reports_the_missing_build(api, container, monkeypatch):
    from lds.devicelab.resolve import HostInfo

    async def no_build():
        return HostInfo("linux", None, False, set())

    monkeypatch.setattr(container.extras["device_lab"], "host_info", no_build)
    win = await save(api, "windows_chrome_nvidia")
    r = await api.post("/device-lab/profiles", json={"name": "Office PC", "source_snapshot_id": win["id"]})
    assert r.status_code == 201 and r.json()["validation_status"] == "INVALID"
    assert "no_browser" in {i["code"] for i in r.json()["validation"]["issues"] if i["severity"] == "error"}


async def test_lifecycle_devices_snapshots_profiles(api, container, monkeypatch):
    from tests.unit.test_devicelab_resolve import GPU_STRINGS, host

    async def with_build(*args, **kwargs):
        return host(features=[*GPU_STRINGS, "cpu_throttling"])

    monkeypatch.setattr(container.extras["device_lab"], "host_info", with_build)
    win = await save(api, "windows_chrome_nvidia")
    win2 = await save(api, "windows_chrome_nvidia", device_id=win["device_id"], user_note="second run")
    mac = await save(api, "macos_safari_m1")
    android = await save(api, "android_chrome")
    android2 = await save(api, "android_chrome", device_id=android["device_id"], visibility="hidden")
    assert win["origin"] == "capture" and win["validation_status"] == "VALID" and win["data"]["format"]
    assert win2["sha256"] != win["sha256"] and android2["validation_status"] == "PARTIALLY_VALID"
    devices = (await api.get("/device-lab/devices")).json()
    assert devices["total"] == 3
    by_id = {d["id"]: d for d in devices["items"]}
    assert by_id[win["device_id"]]["snapshot_count"] == 2 and by_id[win["device_id"]]["name"] == "Office PC (RTX 3060)"
    listed = (await api.get("/device-lab/snapshots", params={"device_id": android["device_id"]})).json()
    assert listed["total"] == 2 and all(s["data"] is None for s in listed["items"])

    # snapshots are immutable: only the note changes; no endpoint takes data or sha256
    r = await api.patch(f"/device-lab/snapshots/{win['id']}", json={"note": "baseline"})
    assert r.json()["note"] == "baseline" and r.json()["sha256"] == win["sha256"]
    assert (await api.patch(f"/device-lab/snapshots/{win['id']}", json={"data": {}})).status_code == 422
    r = await api.post(f"/device-lab/snapshots/{win['id']}/validate")
    assert r.json()["sha256"] == win["sha256"] and r.json()["validation_status"] == "VALID"
    obs = (await api.get(f"/device-lab/snapshots/{mac['id']}/observations")).json()
    assert obs["total"] == len(fixture("macos_safari_m1")["observations"])

    # several profiles per snapshot; every update raises profile_version; history comes from the audit log
    p1 = (await api.post("/device-lab/profiles", json={"name": "Office PC", "source_snapshot_id": win["id"]})).json()
    p2 = (await api.post("/device-lab/profiles", json={
        "name": "Office PC, no fonts", "source_snapshot_id": win["id"],
        "enabled_adapters": {"fonts": False, "audio": False}})).json()
    p3 = (await api.post("/device-lab/profiles", json={"name": "Pixel", "source_snapshot_id": android2["id"],
                                                        "enabled_adapters": {"performance": True},
                                                        "performance_settings": {"mode": "manual", "cpu_rate": 3}})).json()
    p4 = (await api.post("/device-lab/profiles", json={"name": "Mac", "source_snapshot_id": mac["id"]})).json()
    assert p1["profile_version"] == 1 and p1["device_id"] == win["device_id"] and not p1["composite"]
    assert p1["validation_status"] in ("PARTIALLY_VALID", "UNSUPPORTED") and p1["validation"]["issues"]
    assert p4["validation_status"] != "INVALID"
    assert (await api.post("/device-lab/profiles", json={"name": "x", "source_snapshot_id": "nope"})).status_code == 422
    r = await api.post("/device-lab/profiles", json={"name": "x", "source_snapshot_id": win["id"],
                                                     "configuration_settings": {"sources": {"platform": "nope"}}})
    assert r.status_code == 422 and "nope" in r.json()["message"]  # every composed source must exist
    r = await api.patch(f"/device-lab/profiles/{p1['id']}", json={
        # an explicit zone applies with follow_exit off (else the session's exit decides it)
        "configuration_settings": {"browser": {"timezone": "Asia/Tokyo", "follow_exit": False},
                                   "sources": {"display": win2["id"]}}})  # fmt: skip
    assert r.status_code == 200 and r.json()["profile_version"] == 2 and r.json()["composite"]
    r = await api.patch(f"/device-lab/profiles/{p1['id']}", json={"archived": True})
    assert r.json()["profile_version"] == 3 and r.json()["archived_at"]
    assert p1["id"] not in {p["id"] for p in (await api.get("/device-lab/profiles")).json()["items"]}
    assert p1["id"] in {p["id"] for p in (await api.get("/device-lab/profiles", params={"archived": True})).json()["items"]}
    dup = (await api.post(f"/device-lab/profiles/{p2['id']}/duplicate")).json()
    assert dup["name"] == "Office PC, no fonts (copy)" and dup["id"] != p2["id"] and dup["profile_version"] == 1
    hist = (await api.get(f"/device-lab/profiles/{p1['id']}/history")).json()["items"]
    assert [h["action"] for h in hist] == ["device_lab.profile.archive", "device_lab.profile.update",
                                           "device_lab.profile.create"]
    assert hist[1]["details"]["profile_version"] == 2
    res = (await api.get(f"/device-lab/profiles/{p1['id']}/resolved")).json()
    assert res["env"]["timezone"] == "Asia/Tokyo" and res["sources"]["display"] == win2["id"] and res["host"]["key"]
    # Auto selects the captured GPU identity even on a software renderer.
    row = next(r for r in res["rows"] if r["parameter"] == "gpu.webgl.unmasked_renderer")
    mode = (res["env"].get("webgl_identity") or {}).get("mode")
    assert (row["plan"], mode) == ("APPLY", "device"), (row, mode)
    res3 = (await api.get(f"/device-lab/profiles/{p3['id']}/resolved")).json()
    assert res3["env"]["cpu_throttling_rate"] == 3
    r = await api.post(f"/device-lab/profiles/{p4['id']}/validate")
    assert r.status_code == 200 and r.json()["profile_version"] == 1

    # compare: measured numbers only
    cmp = (await api.get("/device-lab/compare", params={"snapshot_ids": f"{win['id']},{android['id']}"})).json()
    row = next(b for b in cmp["benchmarks"] if b["name"] == "cpu.int_arith")
    assert row["values"][0]["ratio"] == 1 and row["values"][1]["ratio"] > 1  # the phone is slower in the fixtures
    assert {o["name"] for o in cmp["observations"]} >= {"os_family", "logical_processors"}
    assert (await api.get("/device-lab/compare", params={"snapshot_ids": "nope"})).status_code == 404

    # archive a device, then delete it: its snapshots and profiles go too
    await api.patch(f"/device-lab/devices/{android['device_id']}", json={"archived": True})
    assert (await api.get("/device-lab/devices")).json()["total"] == 2
    assert (await api.get("/device-lab/devices", params={"archived": True})).json()["total"] == 3
    assert (await api.delete(f"/device-lab/devices/{android['device_id']}")).json() == {"ok": True}
    assert (await api.get(f"/device-lab/snapshots/{android2['id']}")).status_code == 404
    assert (await api.get(f"/device-lab/profiles/{p3['id']}")).status_code == 404
    assert (await api.get(f"/device-lab/devices/{android['device_id']}")).status_code == 404
    r = await api.delete(f"/device-lab/snapshots/{win2['id']}")  # p1 composes its display from it
    assert r.status_code == 409 and p1["name"] in r.json()["message"]
    await api.delete(f"/device-lab/snapshots/{win['id']}")
    assert {p["id"] for p in (await api.get("/device-lab/profiles", params={"archived": True})).json()["items"]} == {p4["id"]}
    assert (await api.delete(f"/device-lab/snapshots/{win2['id']}")).status_code == 200  # p1 went with win
    events = (await api.get("/events", params={"limit": 200})).json()
    assert {"device_lab.device.delete", "device_lab.snapshot.note", "device_lab.profile.duplicate",
            "device_lab.device.archive"} <= {e["action"] for e in events}
    deleted = {(e["action"], e["target_id"]) for e in events if e["action"].endswith(".delete")}
    assert {("device_lab.snapshot.delete", android["id"]), ("device_lab.snapshot.delete", android2["id"]),
            ("device_lab.profile.delete", p3["id"]), ("device_lab.profile.delete", p1["id"]),
            ("device_lab.profile.delete", dup["id"])} <= deleted  # every cascaded row is audited


async def test_a_profile_takes_values_only_from_its_own_platform(api, container):
    """Each dimension from the device, a saved device of the profile's platform, custom values or
    this host's own; another platform's device, this host's values in another platform's profile and a class or preset
    of another platform are a 422 naming the setting, and nothing is saved."""
    win = await save(api, "windows_chrome_nvidia")
    win2 = await save(api, "windows_chrome_nvidia", user_note="second run")
    mac = await save(api, "macos_safari_m1")
    android = await save(api, "android_chrome")
    listed = {s["id"]: s["os_family"] for s in (await api.get("/device-lab/snapshots")).json()["items"]}
    assert listed == {win["id"]: "windows", win2["id"]: "windows", mac["id"]: "macos", android["id"]: "android"}

    # the project's example: an Android profile must not get an Apple M4's (here an M1's) GPU
    r = await api.post("/device-lab/profiles", json={"name": "Pixel", "source_snapshot_id": android["id"],
                                                     "configuration_settings": {"sources": {"gpu": mac["id"]}}})
    assert r.status_code == 422 and r.json()["code"] == "foreign_platform", r.text
    (detail,) = r.json()["details"]
    assert detail["loc"] == ["body", "configuration_settings", "sources", "gpu"] and "macos device" in detail["msg"]
    assert (await api.get("/device-lab/profiles")).json()["total"] == 0

    # per dimension from another saved Windows device: taken, shown as composite
    dims = {c: win2["id"] for c in ("display", "gpu", "cpu", "fonts", "audio")}
    r = await api.post("/device-lab/profiles", json={"name": "Office", "source_snapshot_id": win["id"],
                                                     "configuration_settings": {"sources": dims}})
    assert r.status_code == 201 and r.json()["composite"], r.text
    office = r.json()
    res = (await api.get(f"/device-lab/profiles/{office['id']}/resolved")).json()
    assert res["platform"] == "windows" and res["sources"]["cpu"] == win2["id"] and res["recommendations"]
    assert res["host_choices"] == (res["host"]["host_os"] == "windows")

    # an Android profile: no host runs Android, so this host's values are another platform's; no x64 class for it
    pixel = (await api.post("/device-lab/profiles", json={"name": "Pixel", "source_snapshot_id": android["id"]})).json()
    r = await api.patch(f"/device-lab/profiles/{pixel['id']}", json={"configuration_settings": {
        "fonts": {"source": "host", "rendering": "system"}, "cpu": {"cpu_class": "x64-ml3"}}})  # fmt: skip
    assert r.status_code == 422 and r.json()["code"] == "host_platform", r.text
    where = {(d["type"], ".".join(d["loc"][1:])) for d in r.json()["details"]}
    assert where == {("host_platform", "configuration_settings.fonts.source"),
                     ("host_platform", "configuration_settings.fonts.rendering"),
                     ("cpu_class_platform", "configuration_settings.cpu.cpu_class")}  # fmt: skip
    # changing the profile's platform under its composed sources is refused too
    r = await api.patch(f"/device-lab/profiles/{office['id']}", json={"source_snapshot_id": android["id"]})
    assert r.status_code == 422 and r.json()["code"] == "foreign_platform"
    assert (await api.get(f"/device-lab/profiles/{pixel['id']}")).json()["profile_version"] == 1  # nothing saved
    ok = await api.patch(f"/device-lab/profiles/{pixel['id']}", json={"configuration_settings": {
        "cpu": {"cpu_class": "arm64"}, "fonts": {"source": "preset"}, "audio": {"input": "none"},
        "surfaces": {"webgl": "config"}}})  # fmt: skip
    assert ok.status_code == 200 and ok.json()["configuration_settings"]["cpu"]["cpu_class"] == "arm64", ok.text

    # a profile saved before the rule (written past the API) and its older report: revalidated once at start, so the
    # list shows INVALID with the field-located reason
    from sqlalchemy import update

    from lds.models.orm import LabProfile

    old = {**office["validation"], "validator_version": "2", "status": "VALID"}
    cfg = {**office["configuration_settings"], "sources": {"gpu": mac["id"]}}
    async with container.db.session() as s:
        await s.execute(update(LabProfile).where(LabProfile.id == office["id"])
                        .values(configuration_settings=cfg, validation=old, validation_status="VALID"))  # fmt: skip
        await s.commit()
    assert await container.extras["device_lab"].profiles.revalidate_stale() == 1  # the others are current
    listed = {p["id"]: p for p in (await api.get("/device-lab/profiles")).json()["items"]}
    bad = [i for i in listed[office["id"]]["validation"]["issues"] if i["code"] == "foreign_platform"]
    assert listed[office["id"]]["validation_status"] == "INVALID" and bad[0]["parameter"].endswith("sources.gpu")
    assert await container.extras["device_lab"].profiles.revalidate_stale() == 0  # once


async def test_validate_unsaved_doc_and_capabilities(api, container):
    doc = fixture("windows_chrome_nvidia")
    doc["benchmarks"][0]["stats"]["median"] += 1
    r = (await api.post("/device-lab/validate", json=doc)).json()
    assert r["status"] == "INVALID" and any(i["code"] == "stats_mismatch" for i in r["issues"])
    r = (await api.post("/device-lab/validate", json={"format": "nope"})).json()
    assert r["status"] == "INVALID" and r["issues"][0]["area"] == "structure"
    caps = (await api.get("/device-lab/capabilities")).json()
    assert caps["platforms"] == ["windows", "macos", "linux", "android", "ios"]
    cpu_model = next(r for r in caps["collect"] if r["group"] == "cpu: model")
    assert {c["status"] for c in cpu_model["platforms"].values()} == {"unavailable"}
    platform = next(r for r in caps["collect"] if r["group"].startswith("platform:"))
    assert platform["platforms"]["macos"]["status"] == "partial"  # no UA-CH in Safari / Firefox
    feats = (caps["host"]["build"] or {}).get("features", [])
    for group, feature in (("gpu identity:", "webgl_identity"), ("fingerprint: profile noise", "profile_noise")):
        row = next(r for r in caps["apply"] if r["group"].startswith(group))
        assert row["status"] == ("supported" if feature in feats else "unsupported"), row
        assert feature in feats or (feature in row["reason"] and row["alternative"]), row
    precision = next(r for r in caps["apply"] if r["group"].startswith("webgl: shader precision"))
    assert precision["status"] == ("supported" if "webgl_caps_angle" in feats else "unsupported"), precision
    assert "webgl_caps_angle" in feats or precision["alternative"], precision
    assert (await api.get("/device-lab/capabilities", headers={"Authorization": "Bearer nope"})).status_code == 401


async def test_capture_page_download(api, container, tmp_path):
    lab = container.extras["device_lab"]
    lab.lan.page = tmp_path / "missing.html"
    r = await api.get("/device-lab/capture-page")
    assert r.status_code == 409 and r.json()["code"] == "web_ui_not_built"
    lab.lan.page.write_text(PAGE)
    r = await api.get("/device-lab/capture-page")
    assert r.status_code == 200 and "lds-capture.html" in r.headers["content-disposition"] and r.text == PAGE


@pytest.mark.skipif(not shutil.which("fc-query"), reason="fontconfig tools missing")
async def test_font_library(api, container):
    src = next(Path("/usr/share/fonts").rglob("*.ttf"), None)
    if src is None:
        pytest.skip("no TrueType font on this host")
    r = await api.post("/device-lab/fonts", files={"file": ("Test Font.ttf", src.read_bytes())})
    assert r.status_code == 201, r.text
    entry = r.json()
    assert entry["name"] == "Test Font.ttf" and entry["families"]
    listed = (await api.get("/device-lab/fonts")).json()
    assert listed["total"] == 1 and set(entry["families"]) <= set(listed["available_families"])
    bad = await api.post("/device-lab/fonts", files={"file": ("evil.ttf", b"\x00\x01\x00\x00not a font")})
    assert bad.status_code == 415
    assert (await api.post("/device-lab/fonts", files={"file": ("x.woff", b"wOFF")})).status_code == 415
    assert (await api.delete("/device-lab/fonts/Test Font.ttf")).json() == {"ok": True}
    assert (await api.delete("/device-lab/fonts/..%2Fx.ttf")).status_code in (400, 404)
    # the user's own files: an archive copied from a PC, each file tagged with its OS
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("C/Windows/Fonts/test.ttf", src.read_bytes())
        z.writestr("../escape.txt", b"x")
    files = [("files", ("pc.zip", buf.getvalue()))]
    assert (await api.post("/device-lab/fonts/import", files=files, data={"platform": "beos"})).status_code == 422
    job = (await api.post("/device-lab/fonts/import", files=files)).json()
    for _ in range(200):
        j = (await api.get(f"/jobs/{job['job_id']}")).json()
        if j["status"] in {"succeeded", "failed"}:
            break
        await asyncio.sleep(0.05)
    assert j["status"] == "succeeded" and j["result"]["added"] == ["test.ttf"], j
    listed = (await api.get("/device-lab/fonts")).json()["items"]
    assert [(f["name"], f["platform"], f["platform_source"]) for f in listed] == [("test.ttf", "windows", "path")]
    assert not any((container.settings.data_dir / "font-imports").iterdir())  # the upload went with its job
    assert (await api.delete("/device-lab/fonts/test.ttf")).json() == {"ok": True}
    # the open font sets (lds fonts fetch): their size and none in an empty library; an unknown set refused at once
    sets = (await api.get("/device-lab/fonts/open")).json()["sets"]
    assert set(sets) == {"android", "cjk", "emoji", "emoji-3d", "desktop", "scripts"} and sets["android"]["files"] > 200
    assert all(s["installed"] == 0 for s in sets.values())
    assert (await api.post("/device-lab/fonts/open", json={"sets": ["apple"]})).status_code == 422


# ---- LAN capture: a real TLS socket ----------------------------------------------------------------------------------
def _ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


async def raw(url, head, body=b""):
    """Send a hand-made request (to lie about Content-Length); returns (status, headers, body)."""
    host, port = url.split("//")[1].split("/")[0].rsplit(":", 1)
    reader, writer = await asyncio.open_connection(host.strip("[]"), int(port), ssl=_ctx())
    writer.write(head.encode() + body)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    status = int(data.split(b" ", 2)[1])
    return status, data.split(b"\r\n\r\n", 1)[0].decode(), data.split(b"\r\n\r\n", 1)[1]


@pytest.mark.skipif(not lan_addresses(), reason="no LAN interface on this host")
async def test_lan_capture_server(api, container, tmp_path):
    lab = container.extras["device_lab"]
    lab.lan.page = tmp_path / "capture.html"
    bind = lan_addresses()[0]
    assert (await api.post("/device-lab/lan-capture", json={"bind": bind})).json()["code"] == "web_ui_not_built"
    lab.lan.page.write_text(PAGE)
    (tmp_path / "capture-sw.js").write_text("self.postMessage({})")  # the page's service worker, beside it
    assert (await api.post("/device-lab/lan-capture", json={"bind": "0.0.0.0"})).status_code == 422
    assert (await api.post("/device-lab/lan-capture", json={"bind": "127.0.0.1"})).status_code == 422
    body = {"bind": bind, "ttl_minutes": 5, "max_submissions": 2}
    first, second = await asyncio.gather(*(api.post("/device-lab/lan-capture", json=body) for _ in range(2)))
    assert sorted((first.status_code, second.status_code)) == [201, 409]  # concurrent starts: one listener
    st = (first if first.status_code == 201 else second).json()
    assert st["active"] and st["url"].startswith(f"https://{bind}:") and len(st["cert_sha256"]) == 95
    assert (await api.post("/device-lab/lan-capture", json={"bind": bind})).status_code == 409
    assert all(ipaddress.ip_address(a).is_private for a in st["addresses"])  # never a public address
    url = st["url"]
    token = url.rstrip("/").rsplit("/", 1)[1]
    hostport = url.split("/c/")[0].split("//")[1]

    async with httpx.AsyncClient(verify=_ctx(), timeout=10) as client:
        r = await client.get(url, headers={"Cookie": "lds_session=should-be-ignored"})
        assert r.status_code == 200 and r.text == PAGE and "set-cookie" not in r.headers
        csp = r.headers["content-security-policy"]
        script = "document.body.textContent='capture'"
        assert f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'" in csp
        assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "'unsafe-inline'" not in csp
        assert "connect-src 'self';" in csp and "worker-src 'self' blob:" in csp  # no echo: nothing else to reach
        assert csp_for(PAGE, "https://echo.lan:8443") == csp.replace("connect-src 'self'", "connect-src 'self' https://echo.lan:8443")
        with pytest.raises(ValueError):
            csp_for(PAGE, "https://echo.lan; script-src *")
        sw = await client.get(url + "capture-sw.js")
        assert (sw.status_code, sw.text, sw.headers["content-type"]) == (200, "self.postMessage({})", "text/javascript; charset=utf-8")
        assert sw.headers["content-security-policy"] == "default-src 'none'"
        assert (await client.post(url + "capture-sw.js", json={})).status_code == 404
        assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
        assert (await client.get(f"https://{hostport}/c/{'x' * len(token)}/")).status_code == 404
        assert (await client.get(f"https://{hostport}/")).status_code == 404
        assert (await client.get(url + "submit")).status_code == 404
        bad = await client.post(url + "submit", content=b"{not json", headers={"Content-Type": "application/json"})
        assert bad.status_code == 400
        invalid = await client.post(url + "submit", json={"format": "lds.device-snapshot"})
        assert invalid.status_code == 400 and invalid.json()["details"]
        assert (await client.post(url + "submit", content=b"{}", headers={"Content-Type": "text/plain"})).status_code == 415
        assert (await client.post(f"https://{hostport}/c/{token[:-1]}A/submit", json={})).status_code == 404

        # oversized: refused from the header, before any body byte is read
        status, _, _ = await raw(url, f"POST /c/{token}/submit HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                                      f"Content-Length: {5 << 20}\r\n\r\n")
        assert status == 413
        status, _, _ = await raw(url, f"POST /c/{token}/submit HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n\r\n")
        assert status == 411

        ok = await client.post(url + "submit", json=fixture("android_chrome"))
        assert ok.status_code == 201
        item_id = ok.json()["id"]
        inbox = (await api.get("/device-lab/inbox")).json()
        assert inbox["total"] == 1 and inbox["items"][0]["device"]["name"] == "Pixel 7"
        assert (lab.lan.inbox / f"{item_id}.json").stat().st_mode & 0o777 == 0o600
        detail = (await api.get(f"/device-lab/inbox/{item_id}")).json()
        assert detail["validation"]["status"] == "PARTIALLY_VALID"
        with pytest.raises(NotFound):
            lab.lan.inbox_get("../../etc/passwd")  # httpx would normalise the dots away before the router
        assert (await api.get(f"/device-lab/inbox/{'z' * 36}")).status_code == 404

        second = await client.post(url + "submit", json=fixture("macos_safari_m1"))
        assert second.status_code == 201
        assert (await api.get("/device-lab/lan-capture")).json()["active"] is False  # max_submissions reached
        with pytest.raises(httpx.ConnectError):
            await client.get(url)

    snap = (await api.post("/device-lab/snapshots", json={"inbox_id": item_id})).json()
    assert snap["origin"] == "lan" and snap["validation_status"] == "PARTIALLY_VALID"
    assert (await api.get("/device-lab/inbox")).json()["total"] == 1  # the saved item left the inbox

    # TTL: the expiry timer stops the listener
    st = (await api.post("/device-lab/lan-capture", json={"bind": bind, "ttl_minutes": 1})).json()
    assert st["active"]
    lab.lan._timer.cancel()
    await lab.lan._expire(0)
    assert lab.lan.status()["active"] is False and lab.lan.status()["stopped"] == "expired"
    assert (await api.delete("/device-lab/lan-capture")).json() == {"ok": True}
    events = {e["action"] for e in (await api.get("/events", params={"limit": 50})).json()}
    assert {"device_lab.lan_capture.start", "device_lab.lan_capture.max_submissions", "device_lab.lan_capture.expired",
            "device_lab.inbox.received"} <= events  # auto-stops are audited too


async def test_browser_noise_across_captures_is_marked_in_snapshot_and_plan(api, container):
    """Through the registry: three 1.0.0-style captures of one browser on one device (no known-answer probe),
    one with another audio hash: that one is marked as the browser's noise (warning browser_noise) and its profile's
    plan does not compare the audio rows; an older validator's stored report is redone at start."""
    from sqlalchemy import update

    from lds.models.orm import LabSnapshot

    def capture(audio_hash):
        d = fixture("windows_chrome_nvidia")
        d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) not in
                             {("audio", "noise"), ("render", "canvas_noise")}]  # fmt: skip
        next(o for o in d["observations"] if o["name"] == "offline_render_hash")["value"] = audio_hash
        return d

    first = (await api.post("/device-lab/snapshots", json={"doc": capture("aa11")})).json()
    dev = first["device_id"]
    second = (await api.post("/device-lab/snapshots", json={"doc": capture("aa11"), "device_id": dev})).json()
    odd = (await api.post("/device-lab/snapshots", json={"doc": capture("bb22"), "device_id": dev})).json()
    codes = {s["id"]: [i["code"] for i in s["validation"]["issues"]] for s in (first, second, odd)}
    assert "browser_noise" in codes[odd["id"]] and "browser_noise" not in codes[second["id"]], codes
    p = (await api.post("/device-lab/profiles", json={"name": "odd", "source_snapshot_id": odd["id"]})).json()
    rows = {r["parameter"]: r for r in (await api.get(f"/device-lab/profiles/{p['id']}/resolved")).json()["rows"]}
    assert rows["audio.offline_render_hash"]["plan"] == "INFO"
    assert "varies between 3 captures" in rows["audio.offline_render_hash"]["reason"]
    assert rows["cpu.math"]["reason"].startswith("LDS applies nothing to it")  # compared, not noise
    # the first capture's stored report predates the third: a start with an older validator's report redoes it
    async with container.db.session() as s:
        stale = dict(first["validation"], validator_version="1")
        await s.execute(update(LabSnapshot).where(LabSnapshot.id == first["id"]).values(validation=stale))
        await s.commit()
    assert await container.extras["device_lab"].registry.revalidate_stale() == 1
    again = (await api.get(f"/device-lab/snapshots/{first['id']}")).json()
    assert again["validation"]["validator_version"] == "3" and "browser_noise" not in str(again["validation"])


async def test_snapshot_size_limit_and_doc_hint(api, container):
    doc = copy.deepcopy(fixture("android_chrome"))
    r = await api.post("/device-lab/snapshots", json={"doc": doc, "device": {"name": "Lab phone", "device_type": "phone",
                                                                              "platform": "android"}})
    assert (await api.get(f"/device-lab/devices/{r.json()['device_id']}")).json()["name"] == "Lab phone"
    doc["errors"] = [{"collector": "x", "message": "y" * 1000}] * 200
    doc["observations"].append({"category": "browser", "name": "padding", "value": "z" * (4 << 20),
                                "status": "available"})
    assert (await api.post("/device-lab/snapshots", json={"doc": doc})).status_code == 413
    assert (await api.post("/device-lab/snapshots", json={"doc": doc, "inbox_id": "x"})).status_code == 422


async def test_webkit_session_preserves_the_planned_safari_protection(api, container, monkeypatch):
    from types import SimpleNamespace

    from lds.devicelab import sessions
    from lds.devicelab.schemas import SessionCreate
    from tests.unit.test_devicelab_engines import host

    lab = container.extras["device_lab"]

    async def with_protection(*args, **kwargs):
        return host(webkit_features=frozenset({"fingerprinting_protections"}))

    async def queued(*args, **kwargs):
        return SimpleNamespace(id="queued")

    monkeypatch.setattr(lab, "host_info", with_protection)
    monkeypatch.setattr(sessions, "_page_built", lambda: None)
    monkeypatch.setattr(container.jobs, "submit", queued)
    doc = fixture("macos_safari_m1")
    next(o for o in doc["observations"] if o["name"] == "canvas_noise").update(value={"exact": False}, status="available")
    snap = (await api.post("/device-lab/snapshots", json={"doc": doc})).json()
    prof = (await api.post("/device-lab/profiles", json={"name": "Safari", "source_snapshot_id": snap["id"],
                                                       "configuration_settings": {"noise": "profile"}})).json()
    row, job = await lab.sessions.create(SessionCreate(profile_id=prof["id"]), "test")
    assert job == "queued" and row.profile_doc["engine"] == "webkit"
    resolved = row.profile_doc["resolved"]
    assert resolved["env"]["noise"] == "device"
    assert next(r["plan"] for r in resolved["rows"] if r["parameter"] == "fingerprint.noise") == "NOT_REQUESTED"
