"""Browser data in packages and snapshots: encrypted with a passphrase, old unencrypted formats still work."""

import io
import json
import zipfile
from pathlib import Path

import pytest

from lds.core.config import Settings
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.schemas.profile import ProfileCreate

MARKER = b"session=very-private-cookie-marker"


def put_user_data(container, pid: str, value: bytes = MARKER) -> Path:
    f = container.profiles.paths(pid).user_data / "Default" / "Cookies"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(value)
    return f


async def test_package_user_data_is_encrypted_with_the_export_passphrase(api, container, tmp_path):
    pid = (await api.post("/profiles", json={"name": "enc"})).json()["id"]
    put_user_data(container, pid)
    exp = (await api.post(f"/profiles/{pid}/export", json={"include_user_data": True, "passphrase": "transfer-pass"}))
    pkg = (await api.get(f"/exports/{exp.json()['file']}")).content
    z = zipfile.ZipFile(io.BytesIO(pkg))
    assert "user-data.tar.gz.enc" in z.namelist() and "user-data.tar.gz" not in z.namelist()
    manifest = json.loads(z.read("manifest.json"))
    assert manifest["user_data"]["encrypted"] is True and "files" not in manifest["user_data"]  # no path list
    assert MARKER not in z.read("user-data.tar.gz.enc") and b"Cookies" not in pkg

    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765, min_free_disk_mb=10))
    await other.start()
    try:
        pk = other.extras["packages"]
        preview = await pk.import_package(pkg, mode="dry_run")
        assert preview["user_data_encrypted"] and any("encrypted browser data" in w for w in preview["warnings"])
        for passphrase, code in ((None, "passphrase_required"), ("wrong-passphrase", "bad_passphrase")):
            with pytest.raises(LdsError) as e:
                await pk.import_package(pkg, mode="new", passphrase=passphrase)
            assert e.value.code == code
        assert (await other.profiles.list())[1] == 0  # nothing created
        target = await other.profiles.create(ProfileCreate(name="merge target"))
        merged = await pk.import_package(pkg, mode="merge", target_profile_id=target.id)  # takes no browser data
        assert merged["merged"] and not (other.profiles.paths(target.id).user_data / "Default").exists()
        await other.profiles.delete(target.id)
        assert not list(other.settings.profiles_dir.glob("lds-import-*"))  # no decrypted leftovers
        res = await pk.import_package(pkg, mode="new", passphrase="transfer-pass")
        cookies = other.profiles.paths(res["profile_id"]).user_data / "Default" / "Cookies"
        assert cookies.read_bytes() == MARKER
    finally:
        await other.stop()


async def test_package_without_passphrase_keeps_the_old_unencrypted_format(api, container, tmp_path):
    pid = (await api.post("/profiles", json={"name": "plain"})).json()["id"]
    put_user_data(container, pid)
    exp = (await api.post(f"/profiles/{pid}/export", json={"include_user_data": True})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    z = zipfile.ZipFile(io.BytesIO(pkg))
    assert "user-data.tar.gz" in z.namelist()
    assert json.loads(z.read("manifest.json"))["user_data"]["files"]  # per-file checksums as before
    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765, min_free_disk_mb=10))
    await other.start()
    try:
        res = await other.extras["packages"].import_package(pkg, mode="new", passphrase="ignored-pass")
        assert (other.profiles.paths(res["profile_id"]).user_data / "Default" / "Cookies").read_bytes() == MARKER
    finally:
        await other.stop()


async def test_encrypted_snapshot_roundtrip_and_old_snapshots(api, container):
    pid = (await api.post("/profiles", json={"name": "snap"})).json()["id"]
    cookies = put_user_data(container, pid)
    plain = (await api.post(f"/profiles/{pid}/snapshot", json={"note": "plain"})).json()
    assert plain["encrypted"] is False
    r = await api.post(f"/profiles/{pid}/snapshot", json={"note": "enc", "passphrase": "short"})
    assert r.status_code == 422
    snap = (await api.post(f"/profiles/{pid}/snapshot", json={"note": "enc", "passphrase": "snapshot-pass"})).json()
    assert snap["encrypted"] is True and snap["file_count"] == 1
    path = Path((await container.extras["snapshots"].get(snap["id"])).path)
    assert path.name.endswith(".tar.gz.enc") and MARKER not in path.read_bytes()
    assert sorted(p.name for p in path.parent.iterdir()) == sorted([f"{snap['id']}.tar.gz.enc", f"{snap['id']}.json",
                                                                   f"{plain['id']}.tar.gz", f"{plain['id']}.json"])
    assert b"Cookies" not in (path.parent / f"{snap['id']}.json").read_bytes()
    assert (await api.post(f"/snapshots/{snap['id']}/verify")).json() == {
        "ok": True, "files": 1, "mismatched": [], "encrypted": True}
    dl = await api.get(f"/snapshots/{snap['id']}/download")
    assert dl.status_code == 200 and dl.content == path.read_bytes()

    cookies.write_bytes(b"changed")
    r = await api.post(f"/snapshots/{snap['id']}/restore")
    assert r.status_code == 422 and r.json()["code"] == "passphrase_required"
    r = await api.post(f"/snapshots/{snap['id']}/restore", json={"passphrase": "wrong-passphrase"})
    assert r.status_code == 400 and r.json()["code"] == "bad_passphrase"
    assert cookies.read_bytes() == b"changed"  # untouched by the failed restores
    assert not (container.profiles.paths(pid).root / "user-data.restore.tar.gz").exists()
    r = await api.post(f"/snapshots/{snap['id']}/restore", json={"passphrase": "snapshot-pass"})
    assert r.status_code == 200 and cookies.read_bytes() == MARKER

    cookies.write_bytes(b"changed again")  # an unencrypted snapshot restores as before, without a body
    assert (await api.post(f"/snapshots/{plain['id']}/verify")).json()["ok"] is True
    assert (await api.post(f"/snapshots/{plain['id']}/restore")).status_code == 200
    assert cookies.read_bytes() == MARKER

    # Encrypted snapshot still restores even if its empty sidecar JSON is missing
    (path.parent / f"{snap['id']}.json").unlink()
    cookies.write_bytes(b"overwrite")
    assert (await api.post(f"/snapshots/{snap['id']}/restore", json={"passphrase": "snapshot-pass"})).status_code == 200
    assert cookies.read_bytes() == MARKER

    # Missing sidecar on unencrypted snapshot returns ok=False on verify (never 500)
    (path.parent / f"{plain['id']}.json").unlink()
    ver = await api.post(f"/snapshots/{plain['id']}/verify")
    assert ver.status_code == 200 and ver.json()["ok"] is False

    # Missing archive file on disk returns 404 on download (never 500)
    path.unlink()
    dl_missing = await api.get(f"/snapshots/{snap['id']}/download")
    assert dl_missing.status_code == 404 and dl_missing.json()["code"] == "not_found"

    assert (await api.delete(f"/snapshots/{snap['id']}")).status_code == 200
    assert not path.exists() and not (path.parent / f"{snap['id']}.json").exists()


async def test_corrupt_snapshot_metadata_cannot_be_restored(api, container, monkeypatch):
    pid = (await api.post("/profiles", json={"name": "plain"})).json()["id"]
    cookies = put_user_data(container, pid)
    manager = container.extras["snapshots"]
    snap = await manager.create(pid)
    sidecar = Path(snap.path).parent / f"{snap.id}.json"
    original = sidecar.read_bytes()
    cookies.write_bytes(b"keep")
    verify = manager.verify

    async def changed(snapshot_id):
        result = await verify(snapshot_id)
        sidecar.write_bytes(b'{"files":[]}')
        return result

    monkeypatch.setattr(manager, "verify", changed)
    response = await api.post(f"/snapshots/{snap.id}/restore")
    assert response.status_code == 400 and response.json()["code"] == "integrity"
    assert cookies.read_bytes() == b"keep"
    sidecar.write_bytes(original)
