import io
import json
import zipfile
from pathlib import Path

from lds.core.config import Settings
from lds.core.container import Container
from lds.schemas.profile import ProfileCreate
from lds.security.secrets import ref_id


async def make_source(api, tmp_path):
    net = (await api.post("/networks", json={"name": "corp socks", "kind": "socks5", "proxy": {
        "host": "proxy.example", "port": 1080, "username": "u", "password": "p@ss-w0rd!"}})).json()
    img = tmp_path / "x.png"
    img.write_bytes(b"\x89PNG")
    cam = (await api.post("/cameras", json={"name": "Desk cam", "backend": "chromium_fake_capture",
                                            "source": {"kind": "image", "path": str(img)}})).json()
    await api.post("/device-templates", json={"id": "my-phone", "name": "My phone", "kind": "custom",
                                              "backend": "chromium_mobile_emulation", "os": "android",
                                              "environment": {"mobile": True, "viewport": {"width": 400, "height": 800}}})
    prof = (await api.post("/profiles", json={"name": "Exported", "network_id": net["id"], "camera_id": cam["id"],
                                              "template_id": "my-phone", "tags": ["a"],
                                              "environment": {"timezone": "Europe/Oslo", "languages": ["nb-NO", "nb"]},
                                              "permissions": {"geolocation": "denied"}})).json()
    return prof


async def test_export_import_roundtrip_with_encrypted_secrets(api, tmp_path, settings):
    prof = await make_source(api, tmp_path)
    exp = (await api.post(f"/profiles/{prof['id']}/export", json={"passphrase": "transfer-pass"})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    names = set(zipfile.ZipFile(io.BytesIO(pkg)).namelist())
    assert {"manifest.json", "profile.json", "network.json", "camera.json", "template.json", "secrets.enc"} == names
    assert b"p@ss-w0rd!" not in pkg  # the secret travels only inside secrets.enc

    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765))
    await other.start()
    try:
        preview = await other.extras["packages"].import_package(pkg, mode="dry_run")
        assert preview["network"] == "socks5" and preview["secrets"] is False and preview["warnings"]
        assert (await other.profiles.list())[1] == 0
        res = await other.extras["packages"].import_package(pkg, mode="new", passphrase="transfer-pass")
        p = await other.profiles.get(res["profile_id"])
        assert p.environment["timezone"] == "Europe/Oslo" and p.tags == ["a"] and p.template_id == "my-phone"
        assert p.permissions == {"geolocation": "denied"}
        net = await other.networks.get(p.network_id)
        pw = await other.secrets.get_value(ref_id(net.config["proxy"]["password_ref"]))
        assert pw == "p@ss-w0rd!"
        assert (await other.extras["cameras"].get(p.camera_id)).name == "Desk cam"
        bad = await other.extras["packages"].import_package(pkg, mode="new", passphrase=None)
        assert any("passphrase" in w for w in bad["warnings"])
    finally:
        await other.stop()


async def test_tampered_package_is_rejected_and_nothing_is_created(api, tmp_path):
    prof = await make_source(api, tmp_path)
    exp = (await api.post(f"/profiles/{prof['id']}/export", json={})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    src = zipfile.ZipFile(io.BytesIO(pkg))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in src.namelist():
            data = src.read(n)
            if n == "profile.json":
                doc = json.loads(data)
                doc["start_urls"] = ["https://evil.example/"]
                data = json.dumps(doc).encode()
            z.writestr(n, data)
    before = (await api.get("/profiles")).json()["total"]
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", out.getvalue())}, data={"mode": "new"})
    assert r.status_code == 400 and r.json()["code"] == "integrity"
    assert (await api.get("/profiles")).json()["total"] == before


async def test_a_package_of_an_earlier_lds_is_imported_upgraded(api, tmp_path):
    """Stored data is migrated, files too: a package an earlier LDS exported carries
    webgpu_adapter_masked, which the schema no longer has; it imports with what migrations 0003-0009 gave stored
    profiles, its template too. A current document keeps its explicit choices."""
    import hashlib

    prof = await make_source(api, tmp_path)
    exp = (await api.post(f"/profiles/{prof['id']}/export", json={"include_network": False})).json()
    src = zipfile.ZipFile(io.BytesIO((await api.get(f"/exports/{exp['file']}")).content))
    files = {n: src.read(n) for n in src.namelist()}
    old = {"webgpu_adapter_masked": False, "webrtc_policy": "off", "quic": False, "webgl": "gpu",
           "client_hints": {"brands": [{"brand": "Chromium", "version": "{major}"},
                                       {"brand": "Not_A Brand", "version": "24"}], "platform": "Android"}}  # fmt: skip
    for name in ("profile.json", "template.json"):
        doc = json.loads(files[name])
        doc["environment"] = {**doc["environment"], **old}
        files[name] = json.dumps(doc).encode()
    manifest = json.loads(files["manifest.json"])
    manifest["files"] = {n: hashlib.sha256(files[n]).hexdigest() for n in manifest["files"]}
    files["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765))
    await other.start()
    try:
        res = await other.extras["packages"].import_package(out.getvalue(), mode="new")
        env = (await other.profiles.get(res["profile_id"])).environment
        assert "webgpu_adapter_masked" not in env and env["webrtc_policy"] == "auto", env
        assert env.get("quic", True) is True and env["webgl"] == "auto" and "brands" not in env["client_hints"], env
        assert env["timezone"] == "Europe/Oslo"  # everything else as exported
        tpl = (await other.templates.get("my-phone")).data["environment"]
        assert "webgpu_adapter_masked" not in tpl and tpl["webgl"] == "auto", tpl
    finally:
        await other.stop()
    from lds.importers.config_files import upgrade_environment

    current = {"webrtc_policy": "off", "quic": False, "webgl": "gpu"}  # a document of today: the user's choices
    assert upgrade_environment(current) == current


async def test_merge_keeps_target_network_and_csv_reports_rows(api, tmp_path):
    prof = await make_source(api, tmp_path)
    target = (await api.post("/profiles", json={"name": "Target", "tags": ["t"]})).json()
    exp = (await api.post(f"/profiles/{prof['id']}/export", json={"include_network": False})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)},
                       data={"mode": "merge", "target_profile_id": target["id"]})
    assert r.status_code == 200, r.text
    t = (await api.get(f"/profiles/{target['id']}")).json()
    assert t["environment"]["timezone"] == "Europe/Oslo" and sorted(t["tags"]) == ["a", "t"] and t["network_id"] is None
    csv = b"name,group_name,tags,timezone,start_urls\nCSV one,imp,x;y,Asia/Tokyo,https://a.example/\n" \
          b"CSV bad,imp,,Not/AZone,\n,imp,,,\n"
    r = (await api.post("/imports/profiles", files={"file": ("p.csv", csv)})).json()
    assert len(r["created"]) == 1 and [e["row"] for e in r["errors"]] == [3, 4]
    yml = b"profiles:\n  - name: Y1\n    group: yaml\n  - name: Y2\n    runtime: nonsense\n"
    r = (await api.post("/imports/profiles", files={"file": ("p.yaml", yml)})).json()
    assert len(r["created"]) == 1 and r["errors"][0]["row"] == 2


async def test_sync_portable_settings_with_preview_between_instances(api, container, tmp_path):
    other = Container(Settings(data_dir=tmp_path / "sync-source", port=8765))
    await other.start()
    try:
        source = await other.profiles.create(ProfileCreate.model_validate({
            "name": "Source", "notes": "Shared QA notes", "tags": ["qa"], "start_urls": ["https://example.test/"],
            "environment": {"languages": ["fr-FR", "fr"], "timezone": "Europe/Paris", "tls_min_version": "tls1.3"},
        }))
        exported = await other.extras["packages"].export_profile(source.id)
        package = exported.read_bytes()
    finally:
        await other.stop()

    target = (await api.post("/profiles", json={
        "name": "Local copy", "group_name": "qa-team", "notes": "Old notes", "tags": ["old"],
        "automation": {"cdp_enabled": True}, "permissions": {"geolocation": "denied"},
        "environment": {"timezone": "UTC", "color_scheme": "dark"},
    })).json()
    path = f"/profiles/{target['id']}"
    local_file = container.profiles.paths(target["id"]).user_data / "local-settings"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_text("local data")

    async def submit(mode, revision=None):
        fields = {"mode": mode, "target_profile_id": target["id"]}
        if revision:
            fields["sync_revision"] = revision
        return await api.post("/imports/package", files={"file": ("p.ldsprofile", package)}, data=fields)

    first = await submit("sync_preview")
    assert first.status_code == 200, first.text
    assert first.json()["source_profile"] == "Source" and first.json()["profile"] == "Local copy"
    assert {"notes", "environment.color_scheme", "environment.tls_min_version"} <= set(first.json()["sync_fields"])
    assert (await api.get(path)).json()["notes"] == "Old notes"
    await api.patch(path, json={"notes": "Edited after preview"})
    stale = await submit("sync", first.json()["sync_revision"])
    assert stale.status_code == 409 and (await api.get(path)).json()["notes"] == "Edited after preview"

    current = (await submit("sync_preview")).json()
    applied = await submit("sync", current["sync_revision"])
    assert applied.status_code == 200, applied.text
    synced = (await api.get(path)).json()
    assert synced["notes"] == "Shared QA notes" and synced["tags"] == ["qa"]
    assert synced["start_urls"] == ["https://example.test/"]
    assert synced["group_name"] == "qa-team" and synced["name"] == "Local copy"
    assert synced["automation"] == target["automation"] and synced["permissions"] == target["permissions"]
    assert synced["environment"]["noise_seed"] == target["environment"]["noise_seed"]
    assert synced["environment"]["languages"] == ["fr-FR", "fr"] and synced["environment"]["timezone"] == "Europe/Paris"
    assert synced["environment"]["tls_min_version"] == "tls1.3" and synced["environment"].get("color_scheme") is None
    assert local_file.read_text() == "local data"
    repeated = (await submit("sync_preview")).json()
    assert repeated["sync_fields"] == [], repeated
    assert (await submit("sync", repeated["sync_revision"])).status_code == 200


def build_package(files: dict[str, bytes], manifest_extra: dict | None = None) -> bytes:
    import hashlib

    manifest = {"format": "lds-profile", "schema_version": 1,
                "files": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()},
                "user_data": {"included": False, "portable": True}}
    manifest.update(manifest_extra or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        for n, d in files.items():
            z.writestr(n, d)
    return out.getvalue()


# a file of the importing host, absolute on every OS (Windows: under C:\)
HOST_WAV, HOST_JPG = (str(Path(f"/home/someone/{n}").resolve()) for n in ("private.wav", "passport.jpg"))


async def test_imported_package_cannot_grant_host_devices(api):
    profile = {"schema_version": 1, "name": "hostile", "start_urls": ["https://attacker.example/"],
               "permissions": {"camera": "granted", "clipboard-read": "granted", "notifications": "denied"},
               "media": {"microphone": "fake_file", "microphone_file": HOST_WAV}}
    camera = {"schema_version": 1, "name": "cam", "backend": "v4l2loopback",
              "source": {"kind": "image", "path": HOST_JPG}}
    pkg = build_package({"profile.json": json.dumps(profile).encode(), "camera.json": json.dumps(camera).encode()})
    preview = (await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)},
                              data={"mode": "dry_run"})).json()
    assert preview["start_urls"] == ["https://attacker.example/"]
    assert preview["permissions"] == {"notifications": "denied"}
    assert any("granted permissions not imported" in w for w in preview["warnings"])
    res = (await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})).json()
    p = (await api.get(f"/profiles/{res['profile_id']}")).json()
    assert p["permissions"] == {"notifications": "denied"} and p["media"]["microphone"] == "none"
    cam = (await api.get(f"/cameras/{p['camera_id']}")).json()
    assert cam["source"]["kind"] == "test_pattern"
    host_cam = dict(camera, backend="host_device", source={"kind": "v4l2_device", "device": "/dev/video0"})
    pkg = build_package({"profile.json": json.dumps(profile).encode(), "camera.json": json.dumps(host_cam).encode()})
    res = (await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})).json()
    assert (await api.get(f"/profiles/{res['profile_id']}")).json()["camera_id"] is None

    net = {
        "schema_version": 1,
        "name": "https-proxy",
        "kind": "https",
        "config": {"proxy": {"host": "proxy.example", "port": 443, "ca_file": HOST_JPG}},
    }
    pkg = build_package({"profile.json": json.dumps(profile).encode(), "network.json": json.dumps(net).encode()})
    res = (await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})).json()
    assert any("proxy CA file path not imported" in w for w in res["warnings"])
    p = (await api.get(f"/profiles/{res['profile_id']}")).json()
    imported_net = (await api.get(f"/networks/{p['network_id']}")).json()
    assert imported_net["config"]["proxy"].get("ca_file") is None


async def test_malformed_packages_return_typed_errors(api):
    # Invalid JSON manifest
    bad_manifest = io.BytesIO()
    with zipfile.ZipFile(bad_manifest, "w") as z:
        z.writestr("manifest.json", "{not-json")
        z.writestr("profile.json", "{}")
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", bad_manifest.getvalue())}, data={"mode": "new"})
    assert r.status_code == 400 and r.json()["code"] == "bad_package"

    # Manifest claims user_data included, but no user-data archive is present
    pkg = build_package(
        {"profile.json": json.dumps({"schema_version": 1, "name": "missing-ud"}).encode()},
        {"user_data": {"included": True, "portable": True}},
    )
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})
    assert r.status_code == 400 and r.json()["code"] == "bad_package"

    # Invalid camera.json fails with 422 bad_package, not 500
    pkg = build_package(
        {
            "profile.json": json.dumps({"schema_version": 1, "name": "bad-cam"}).encode(),
            "camera.json": json.dumps({"schema_version": 1, "name": "c", "backend": "bogus"}).encode(),
        }
    )
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})
    assert r.status_code == 422 and r.json()["code"] == "bad_package"


async def test_oversized_member_and_failed_replace_leave_no_changes(api):
    big = {"schema_version": 1, "name": "x", "notes": "y" * 100}
    big_bytes = json.dumps(big).encode() + b" " * (3 * 1024 * 1024)
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", build_package({"profile.json": big_bytes}))},
                       data={"mode": "dry_run"})
    assert r.json()["code"] == "archive_member_too_large"
    target = (await api.post("/profiles", json={"name": "keep me", "notes": "original"})).json()
    tar = io.BytesIO()
    import tarfile

    with tarfile.open(fileobj=tar, mode="w:gz") as t:
        info = tarfile.TarInfo("Default/Cookies")
        info.size = 3
        t.addfile(info, io.BytesIO(b"abc"))
    pkg = build_package({"profile.json": json.dumps({"schema_version": 1, "name": "new name",
                                                     "notes": "replaced"}).encode(),
                         "user-data.tar.gz": tar.getvalue()},
                        {"user_data": {"included": True, "portable": True, "files": {"Default/Cookies": "00" * 32}}})
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)},
                       data={"mode": "replace", "target_profile_id": target["id"]})
    assert r.status_code == 400 and r.json()["code"] == "integrity"
    after = (await api.get(f"/profiles/{target['id']}")).json()
    assert after["name"] == "keep me" and after["notes"] == "original"


async def test_a_profiles_library_fonts_travel_with_it(api, container, tmp_path):
    """The font library's files that give the profile's font set its families go into the package (fonts/<name>, in
    the manifest's checksums) and into the importing LDS's library, once; a family of the host's own fonts does not."""
    import shutil
    from pathlib import Path

    from lds.platform import fontconfig

    font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
    if not font.is_file() or not fontconfig.available("fc-query"):
        import pytest

        pytest.skip("no DejaVu Sans Mono file or fontconfig here")
    up = await api.post("/device-lab/fonts", files={"file": ("lds-test-mono.ttf", font.read_bytes(), "font/ttf")})
    assert up.status_code == 201, up.text
    prof = (await api.post("/profiles", json={"name": "Fonts", "environment": {
        "fonts": {"families": ["DejaVu Sans Mono", "DejaVu Sans"]}}})).json()  # fmt: skip
    exp = (await api.post(f"/profiles/{prof['id']}/export", json={})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    z = zipfile.ZipFile(io.BytesIO(pkg))
    fonts = [n for n in z.namelist() if n.startswith("fonts/")]
    assert fonts == ["fonts/lds-test-mono.ttf"]  # DejaVu Sans is the host's own: not in the library, not moved
    assert json.loads(z.read("manifest.json"))["files"]["fonts/lds-test-mono.ttf"]

    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765))
    await other.start()
    try:
        preview = await other.extras["packages"].import_package(pkg, mode="dry_run")
        assert preview["fonts"] == ["lds-test-mono.ttf"]
        for _ in range(2):  # a second import finds the file there by its SHA-256
            await other.extras["packages"].import_package(pkg, mode="new")
        library = other.browsers.font_library
        assert [f["name"] for f in await library.list()] == ["lds-test-mono.ttf"]
        assert (library.dir / "lds-test-mono.ttf").read_bytes() == font.read_bytes()
    finally:
        await other.stop()
        shutil.rmtree(tmp_path / "machine-b", ignore_errors=True)


async def test_replace_refuses_locked_data_before_changing_settings(api, container):
    from lds.core.paths import try_lock

    source = (await api.post("/profiles", json={"name": "incoming"})).json()
    target = (await api.post("/profiles", json={"name": "keep"})).json()
    paths = container.profiles.paths(target["id"])
    (paths.user_data / "marker").write_bytes(b"keep")
    exported = await container.extras["packages"].export_profile(source["id"], include_user_data=True)
    with paths.lock.open("a+b") as lock:
        assert try_lock(lock.fileno())
        response = await api.post("/imports/package", files={"file": ("p.ldsprofile", exported.read_bytes())},
                                  data={"mode": "replace", "target_profile_id": target["id"]})
        assert response.status_code == 409 and response.json()["code"] == "conflict"
    assert (await container.profiles.get(target["id"])).name == "keep"
    assert (paths.user_data / "marker").read_bytes() == b"keep"


async def test_export_rechecks_storage_after_preparing_settings(api, container, monkeypatch):
    p = (await api.post("/profiles", json={"name": "changing"})).json()
    path = f"/profiles/{p['id']}"

    async def change_storage(_profile):
        assert (await api.patch(path, json={"storage": {"ephemeral": True}})).status_code == 200
        return {}

    monkeypatch.setattr(container.extras["packages"], "_font_files", change_storage)
    response = await api.post(f"{path}/export", json={"include_user_data": True})
    assert response.status_code == 409 and response.json()["code"] == "conflict"


async def test_created_profiles_have_complete_data_when_published(api, container, monkeypatch):
    p = (await api.post("/profiles", json={"name": "source"})).json()
    (container.profiles.paths(p["id"]).user_data / "marker").write_bytes(b"source")
    published = {}
    publish = container.bus.publish

    def record(event, **kwargs):
        if event == "profile.created":
            pid = kwargs["id"]
            marker = container.profiles.paths(pid).user_data / "marker"
            published[pid] = marker.read_bytes() if marker.exists() else None
        publish(event, **kwargs)

    monkeypatch.setattr(container.bus, "publish", record)
    clone = (await api.post(f"/profiles/{p['id']}/clone", json={"include_user_data": True})).json()[0]
    packages = container.extras["packages"]
    exported = await packages.export_profile(p["id"], include_user_data=True)
    imported = await packages.import_package(exported.read_bytes())
    assert published == {clone["id"]: b"source", imported["profile_id"]: b"source"}


async def test_data_operations_refuse_orphaned_browser(api, container, monkeypatch):
    from lds.services import data_lock

    target = (await api.post("/profiles", json={"name": "orphan"})).json()["id"]
    exported = await container.extras["packages"].export_profile(target, include_user_data=True)
    monkeypatch.setattr(data_lock, "_browsers", lambda paths: [object()] if paths.root.name == target else [])
    outcomes = []
    for action in ("export", "clone", "archive"):
        r = await api.post(f"/profiles/{target}/{action}", json={"include_user_data": True})
        outcomes.append(r.status_code)
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", exported.read_bytes())},
                       data={"mode": "replace", "target_profile_id": target})
    assert [*outcomes, r.status_code] == [409] * 4


async def test_nested_package_metadata_is_validated_before_import(api):
    import tarfile

    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz"):
        pass
    files = {"profile.json": b'{"name":"import"}', "user-data.tar.gz": data.getvalue()}
    for extra in ({"files": []}, {"included": "false"}, {"included": False}, {"encrypted": True}):
        pkg = build_package(files, {"user_data": {"included": True, **extra}})
        r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})
        assert r.status_code == 400 and r.json()["code"] == "bad_package", extra
    assert (await api.get("/profiles")).json()["total"] == 0


async def test_package_rejects_non_string_inline_references(api):
    net = {"kind": "openvpn", "name": "vpn", "config": {"openvpn": {"inline_refs": {"ca": []}}}}
    pkg = build_package({"profile.json": b'{"name":"import"}', "network.json": json.dumps(net).encode()})
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)})
    assert r.status_code == 400 and r.json()["code"] == "bad_package"


async def test_package_rejects_excessive_json_nesting(api):
    depth = 100_000
    pkg = build_package({"profile.json": b'{"name":"x","notes":' + b"[" * depth + b"]" * depth + b"}"})
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)})
    assert r.status_code == 400 and r.json()["code"] == "bad_package"
