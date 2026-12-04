"""Android device lifecycle rules that need no emulator: rows stand in for devices, this process for an emulator."""

import asyncio

import psutil
import pytest

from lds.core.errors import Conflict
from lds.models.orm import AndroidInstance, Profile

IMAGE = "system-images;android-34;google_apis;x86_64"


async def row(container, status: str, **kw) -> str:
    async with container.db.session() as s:
        inst = AndroidInstance(name=f"d-{status}", avd_name=f"lds-{status}", system_image=IMAGE, status=status, **kw)
        s.add(inst)
        await s.flush()
        device_id = inst.id
        await s.commit()
    return device_id


async def test_a_stopping_device_can_be_neither_started_nor_deleted(container):
    mgr = container.extras["android"]
    dev = await row(container, "stopping")
    with pytest.raises(Conflict):
        await mgr.start(dev)
    with pytest.raises(Conflict):
        await mgr.delete(dev, "test")


async def test_start_respects_max_parallel_android(container):
    mgr = container.extras["android"]
    assert container.settings.max_parallel_android == 2
    await row(container, "running")
    await row(container, "starting")
    with pytest.raises(Conflict, match="limit is 2"):
        await mgr.start(await row(container, "stopped"))


async def test_the_exit_watcher_of_an_old_run_leaves_a_newer_run_alone(container):
    mgr = container.extras["android"]
    me = psutil.Process()
    dev = await row(container, "starting", pid=me.pid, pid_create_time=me.create_time(), console_port=5560)
    await mgr._watch_pid(dev, 12345, lambda: False)  # the old emulator (pid 12345) has exited
    assert (await mgr.get(dev)).status == "starting"
    await mgr._watch_pid(dev, me.pid, lambda: False)  # this run's own emulator has exited
    inst = await mgr.get(dev)
    assert inst.status == "error" and inst.pid is None and inst.console_port is None


async def test_boot_completion_does_not_overwrite_a_stop(container):
    mgr = container.extras["android"]
    dev = await row(container, "stopping")
    assert not await mgr._set_if(dev, "starting", status="running")
    assert (await mgr.get(dev)).status == "stopping"


async def test_android_profile_stop_stops_its_device(api, container, monkeypatch):
    mgr = container.extras["android"]
    dev = await row(container, "running")
    async with container.db.session() as s:
        p = Profile(name="phone", runtime="android_avd", isolation="vm", android_instance_id=dev)
        s.add(p)
        await s.flush()
        profile_id = p.id
        await s.commit()
    stopped: list[str] = []

    async def fake_stop(device_id, actor="system"):
        stopped.append(device_id)

    monkeypatch.setattr(mgr, "stop", fake_stop)
    r = await api.post(f"/profiles/{profile_id}/stop")
    assert r.status_code == 200, r.text
    assert stopped == [dev]
    r = await api.post("/profiles/bulk", json={"action": "stop", "ids": [profile_id]})
    assert r.status_code == 200 and r.json()["job_id"], r.text
    for _ in range(100):  # the bulk job runs in the dispatcher
        if len(stopped) == 2:
            break
        await asyncio.sleep(0.1)
    assert stopped == [dev, dev]


async def test_control_body_errors_are_422_not_500(api, container):
    dev = await row(container, "running", console_port=5562)
    for body in ({"geo": {"latitude": 1}}, {"battery": {"capacity": "full"}}, {"sms": {"text": "x"}},
                 {"call": {"action": "call"}}, {"network": {"speed": 5}}):
        r = await api.post(f"/devices/{dev}/control", json=body)
        assert r.status_code == 422, (body, r.text)
