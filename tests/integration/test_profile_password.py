"""Profile password over the API: set, change, remove; wrong or missing passwords; what is refused
while the data is encrypted; the server seals what a crash left open."""

import asyncio
import subprocess
import sys

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from lds.core.config import Settings
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.models.db import MIGRATIONS_DIR
from lds.schemas.profile import ProfileCreate
from lds.security import crypto
from lds.services import data_lock

MARKER = b"session=very-private-cookie-marker"
PASSWORD = "correct horse battery"


async def locked_profile(api, container):
    pid = (await api.post("/profiles", json={"name": "locked"})).json()["id"]
    paths = container.profiles.paths(pid)
    (paths.user_data / "Default").mkdir(parents=True)
    (paths.user_data / "Default" / "Cookies").write_bytes(MARKER)
    r = await api.post(f"/profiles/{pid}/password", json={"new_password": PASSWORD})
    assert r.status_code == 200 and r.json()["data_encrypted"] is True, r.text
    return pid, paths


async def test_set_change_and_remove_the_password(api, container):
    pid, paths = await locked_profile(api, container)
    got = (await api.get(f"/profiles/{pid}")).json()
    assert got["data_encrypted"] is True and "data_key" not in got
    assert paths.sealed.is_file() and not paths.user_data.exists() and MARKER not in paths.sealed.read_bytes()
    r = await api.post(f"/profiles/{pid}/password", json={"new_password": "another one"})
    assert r.status_code == 422 and r.json()["code"] == "password_required"
    r = await api.post(f"/profiles/{pid}/password", json={"password": "wrong password", "new_password": "another one"})
    assert r.status_code == 403 and r.json()["code"] == "bad_password"
    old_key = (await container.profiles.get(pid)).data_key  # e.g. in a backup of lds.db
    r = await api.post(f"/profiles/{pid}/password", json={"password": PASSWORD, "new_password": "another one"})
    assert r.status_code == 200 and (await container.profiles.get(pid)).data_key["public"] != old_key["public"]
    r = await api.post(f"/profiles/{pid}/password", json={"password": PASSWORD})
    assert r.status_code == 403  # the old password no longer opens it
    with pytest.raises(LdsError) as e:  # nor does the old key document: the data was sealed under a new key pair
        data_lock.unseal(paths, crypto.open_data_key(old_key, PASSWORD))
    assert e.value.code == "bad_sealed_data" and paths.sealed.is_file() and not paths.unsealed.exists()
    r = await api.post(f"/profiles/{pid}/password", json={"password": "another one"})
    assert r.status_code == 200 and r.json()["data_encrypted"] is False
    assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER
    assert not paths.sealed.exists() and not paths.unsealed.exists()
    events = [e for e in await container.audit.list(100, None) if e.action == "profile.password"]
    assert sorted(e.details["action"] for e in events if e.outcome == "ok") == ["change", "remove", "set"]
    denied = [e.details for e in events if e.outcome == "denied"]  # the wrong passwords, never their text
    assert sorted(d["action"] for d in denied) == ["change", "remove"] and {d["reason"] for d in denied} == {
        "bad_password"
    }
    assert "wrong password" not in str([e.details for e in events])
    r = await api.post(f"/profiles/{pid}/password", json={"password": "another one"})
    assert r.status_code == 409 and r.json()["code"] == "no_password"


async def test_start_needs_the_password_and_data_operations_are_refused(api, container):
    pid, _ = await locked_profile(api, container)
    r = await api.post(f"/profiles/{pid}/start")
    assert r.status_code == 422 and r.json()["code"] == "password_required"
    r = await api.post(f"/profiles/{pid}/start", json={"password": "wrong password"})
    assert r.status_code == 403 and r.json()["code"] == "bad_password"
    starts = [e for e in await container.audit.list(100, None) if e.action == "profile.start"]
    assert [(e.outcome, e.details) for e in starts] == [("denied", {"reason": "bad_password"})]
    assert (await api.get(f"/profiles/{pid}")).json()["status"] == "CREATED"  # refused before anything changed
    for path, body in (
        (f"/profiles/{pid}/snapshot", {}),
        (f"/profiles/{pid}/clone", {"include_user_data": True}),
        (f"/profiles/{pid}/export", {"include_user_data": True}),
    ):
        r = await api.post(path, json=body)
        assert r.status_code == 409 and "encrypted" in r.json()["message"], (path, r.text)
    copy = (await api.post(f"/profiles/{pid}/clone", json={})).json()[0]
    assert copy["data_encrypted"] is False  # a copy without browser data has no password
    vm = (await api.post("/profiles", json={"name": "vm", "runtime": "android_avd"})).json()
    r = await api.post(f"/profiles/{vm['id']}/password", json={"new_password": PASSWORD})
    assert r.status_code == 409 and r.json()["code"] == "not_applicable"
    r = await api.post(f"/profiles/{pid}/password", json={"new_password": "short"})
    assert r.status_code == 422


async def test_the_server_seals_what_a_crash_left_open(tmp_path):
    """A server killed between opening and sealing (or during a seal) leaves the plaintext with its marker; the next
    server start seals it, and the data is complete."""
    settings = Settings(data_dir=tmp_path / "data", port=8766, min_free_disk_mb=10, min_free_ram_mb=64)
    first = Container(settings)
    await first.start()
    p = await first.profiles.create(ProfileCreate(name="locked"))
    paths = first.profiles.paths(p.id)
    await first.profiles.change_password(p.id, None, PASSWORD)
    key = (await first.profiles.get(p.id)).data_key
    data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))  # as a start does
    (paths.user_data / "Default").mkdir()
    (paths.user_data / "Default" / "Cookies").write_bytes(MARKER + b"-newer")  # what the run changed
    await first.stop()  # the "crash": nothing sealed it
    assert paths.unsealed.exists()
    again = Container(settings)
    await again.start()
    try:
        assert paths.sealed.is_file() and not paths.user_data.exists() and not paths.unsealed.exists()
        data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))
        assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER + b"-newer"
    finally:
        await again.stop()


async def test_a_failed_seal_says_the_data_stays_open_and_loses_nothing(api, container, monkeypatch):
    pid = (await api.post("/profiles", json={"name": "full disk"})).json()["id"]
    paths = container.profiles.paths(pid)
    (paths.user_data / "Default").mkdir(parents=True)
    (paths.user_data / "Default" / "Cookies").write_bytes(MARKER)
    seal = data_lock.seal

    def no_room(*_a: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(data_lock, "seal", no_room)
    r = await api.post(f"/profiles/{pid}/password", json={"new_password": PASSWORD})
    assert r.status_code == 507 and r.json()["code"] == "seal_failed", r.text
    assert "password is set" in r.json()["message"] and "unencrypted" in r.json()["message"]
    assert (await api.get(f"/profiles/{pid}")).json()["data_encrypted"] is True
    assert paths.unsealed.exists() and (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER
    monkeypatch.setattr(data_lock, "seal", seal)
    key = (await container.profiles.get(pid)).data_key
    data_lock.recover(paths, key["public"])  # as the profile's next exit or a server restart does
    data_lock.unseal(paths, crypto.open_data_key(key, PASSWORD))
    assert (paths.user_data / "Default" / "Cookies").read_bytes() == MARKER


async def test_no_password_change_while_a_browser_runs_on_the_data(api, container):
    """A crashed profile whose orphaned Chromium still writes to user-data: no seal or open under it."""
    pid = (await api.post("/profiles", json={"name": "orphan"})).json()["id"]
    paths = container.profiles.paths(pid)
    code = "import time; time.sleep(60)"
    browser = subprocess.Popen([sys.executable, "-c", code, f"--user-data-dir={paths.user_data}"])
    try:
        for _ in range(100):
            if data_lock.in_use(paths):
                break
            await asyncio.sleep(0.05)
        r = await api.post(f"/profiles/{pid}/password", json={"new_password": PASSWORD})
        assert r.status_code == 409 and "still runs" in r.json()["message"], r.text
        assert (await api.get(f"/profiles/{pid}")).json()["data_encrypted"] is False and not paths.sealed.exists()
    finally:
        browser.kill()
        browser.wait()


async def test_downgrade_keeps_the_key_of_a_password_profile(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", port=8767, min_free_disk_mb=10, min_free_ram_mb=64)
    c = Container(settings)
    await c.start()
    p = await c.profiles.create(ProfileCreate(name="locked"))
    await c.profiles.change_password(p.id, None, PASSWORD)
    await c.stop()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{settings.db_path}")
    ours = next(r for r in ScriptDirectory.from_config(cfg).walk_revisions() if "data_key" in (r.doc or ""))
    with pytest.raises(RuntimeError, match="remove them first"):
        command.downgrade(cfg, str(ours.down_revision))
    c = Container(settings)
    await c.start()
    await c.profiles.change_password(p.id, PASSWORD, None)
    await c.stop()
    command.downgrade(cfg, str(ours.down_revision))
