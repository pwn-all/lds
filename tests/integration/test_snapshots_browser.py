"""Snapshots and user-data export with real Chromium data (run as a regular user)."""

import pytest

from lds.core.config import Settings
from lds.core.container import Container
from lds.runtime import control
from tests.conftest import chromium_or_skip

pytestmark = pytest.mark.chromium


async def set_marker(api, c, lab_url, pid, value=None):
    assert (await api.post(f"/profiles/{pid}/start", params={"wait": True})).json()["status"] == "RUNNING"
    sock = c.browsers.socket_path(pid)
    assert (await control.call(sock, "navigate", {"url": lab_url}))["ok"]
    expr = f"localStorage.setItem('m', {value!r}); document.cookie='c={value}; max-age=3600'; true" if value \
        else "[localStorage.getItem('m'), document.cookie]"
    out = await control.call(sock, "evaluate", {"expression": expr})
    await api.post(f"/profiles/{pid}/stop")
    return out


async def test_snapshot_restore_and_portable_export(api, container, lab, tmp_path):
    chromium_or_skip()
    await lab.start_ip_echo()
    url = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    pid = (await api.post("/profiles", json={"name": "snap"})).json()["id"]
    await set_marker(api, container, url, pid, "first")
    snap = (await api.post(f"/profiles/{pid}/snapshot", json={"note": "after first"})).json()
    assert snap["file_count"] > 0
    await set_marker(api, container, url, pid, "second")
    assert (await api.post(f"/snapshots/{snap['id']}/verify")).json()["ok"] is True
    assert (await api.post(f"/snapshots/{snap['id']}/restore")).status_code == 200
    assert await set_marker(api, container, url, pid) == ["first", "c=first"]

    # a running profile is snapshotted only with an explicit controlled stop
    await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert (await api.post(f"/profiles/{pid}/snapshot", json={})).status_code == 409
    assert (await api.post(f"/profiles/{pid}/snapshot", json={"stop_if_running": True})).status_code == 201
    assert (await api.get(f"/profiles/{pid}")).json()["status"] == "STOPPED"

    exp = (await api.post(f"/profiles/{pid}/export", json={"include_user_data": True})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765, min_free_disk_mb=10))
    await other.start()
    try:
        res = await other.extras["packages"].import_package(pkg, mode="new")
        from lds.schemas.profile import ProfileCreate  # noqa: F401  (container API only)

        await other.browsers.request_start(res["profile_id"], wait=True)
        sock = other.browsers.socket_path(res["profile_id"])
        assert (await control.call(sock, "navigate", {"url": url}))["ok"]
        # cookies use --password-store=basic, so they decrypt on the other "machine" too
        assert await control.call(sock, "evaluate", {"expression": "[localStorage.getItem('m'), document.cookie]"}) \
            == ["first", "c=first"]
        await other.browsers.stop(res["profile_id"])
    finally:
        await other.stop()

    # a damaged snapshot archive is detected
    snaps = (await api.get(f"/profiles/{pid}/snapshots")).json()
    path = (await container.extras["snapshots"].get(snaps[-1]["id"])).path
    with open(path, "r+b") as f:
        f.seek(100)
        f.write(b"XXXX")
    assert (await api.post(f"/snapshots/{snaps[-1]['id']}/verify")).json()["ok"] is False
