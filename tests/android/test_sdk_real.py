"""Against the real Android SDK on this machine: AVD creation, missing-KVM handling, a real boot (KVM),
Camera Bridge mapping."""

import asyncio
import os
import shutil
import struct
from pathlib import Path

import pytest

from lds.runtime.android.sdk import find_sdk
from tests.support.android_probe import PACKAGE, build_probe_apk

SDK = find_sdk(None)
IMAGE = "system-images;android-34;google_apis;x86_64"
KVM = Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK)
HELPER = Path(os.environ.get("LDS_HELPER_SOCKET", "/run/lds-helper.sock"))
pytestmark = pytest.mark.skipif(SDK is None or IMAGE not in {i["package"] for i in SDK.system_images()},
                                reason="Android SDK with the API 34 x86_64 image not installed")


async def test_avd_lifecycle_without_kvm_fails_fast_with_a_reason(api, container):
    sdk = (await api.get("/devices/sdk")).json()
    assert sdk["tools"]["emulator"] and any(i["package"] == IMAGE for i in sdk["system_images"])
    assert sdk["emulator"]["version"]
    r = await api.post("/devices", json={"name": "Pixel QA", "template_id": "android-avd-pixel"})
    assert r.status_code == 201, r.text
    dev = r.json()
    avd = container.extras["android"].avd_home / f"{dev['avd_name']}.avd"
    cfg = (avd / "config.ini").read_text()
    assert "hw.ramSize=4096" in cfg and "image.sysdir.1=system-images/android-34/google_apis/x86_64/" in cfg
    caps = {c["feature"]: c for c in (await api.get("/capabilities")).json()["capabilities"]}
    if KVM:  # before start: the emulator would boot and outlive the test
        await api.delete(f"/devices/{dev['id']}")
        pytest.skip("this host has KVM: covered by the requires_kvm boot test instead")
    r = await api.post(f"/devices/{dev['id']}/start")
    assert r.status_code == 503 and r.json()["code"] == "android_accel_unavailable", r.text
    assert caps["android.avd"]["status"] == "UNAVAILABLE" and "kvm" in caps["android.avd"]["reason"].lower()
    assert (await api.get(f"/devices/{dev['id']}")).json()["status"] == "error"
    assert (await api.delete(f"/devices/{dev['id']}")).status_code == 200
    assert not avd.exists()


async def probe_log(adb, needle: str, timeout: float) -> str:
    """Wait for a line of the probe app (tag LDSPROBE) that contains needle; return the probe's log."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        log = (await adb.run("logcat", "-d", "-s", "LDSPROBE:I", timeout=60)).decode(errors="replace")
        if needle in log or asyncio.get_running_loop().time() > deadline:
            return log
        await asyncio.sleep(3)


@pytest.mark.slow
@pytest.mark.requires_kvm
@pytest.mark.skipif(not KVM and os.environ.get("LDS_ANDROID_BOOT_SOFTWARE") != "1",
                    reason="boots Android: needs KVM or explicit LDS_ANDROID_BOOT_SOFTWARE=1")
async def test_device_boots_and_answers_console_adb_and_screen(api, container, tmp_path):
    """One boot: console values reach a real app, APK lifecycle, text input, screen, recording, rotation, stop."""
    if shutil.disk_usage(container.settings.data_dir).free < 10 * 2**30:
        pytest.skip("the AVD needs ~10 GB free in the data dir: run pytest with --basetemp on a disk")
    apk = build_probe_apk(SDK.root, tmp_path)
    if apk is None:
        pytest.skip("the probe APK needs SDK build-tools, a platform android.jar, javac and keytool")
    container.settings.android_software_fallback = not KVM
    dev = (await api.post("/devices", json={"name": "boot", "template_id": "android-avd-pixel"})).json()
    base = f"/devices/{dev['id']}"
    try:
        r = await api.post(f"{base}/start")  # wait=False, as the UI does
        assert r.status_code == 200 and r.json()["status"] == "starting", r.text
        for _ in range((2500 if not KVM else 700) // 5):
            state = (await api.get(base)).json()
            if state["status"] != "starting":
                break
            await asyncio.sleep(5)
        assert state["status"] == "running", state
        assert state["config"]["software_cpu"] is not KVM
        if not KVM:
            for action in ("save", "load"):
                r = await api.post(f"{base}/snapshot", json={"action": action, "name": "test"})
                assert r.status_code == 409 and r.json()["code"] == "snapshot_unavailable", r.text
        r = await api.post(f"{base}/control", json={"battery": {"capacity": 42}})
        assert r.status_code == 200 and r.json()["applied"] == [["power", "capacity"]], r.text
        adb = await container.extras["android"].adb(dev["id"])
        if not KVM:
            # On the slow test guest a modal SystemUI ANR can take focus from the probe APK.
            await adb.shell("settings put global hide_error_dialogs 1")
        for _ in range(30):  # the battery service applies the console value asynchronously
            if "level: 42" in await adb.shell("dumpsys battery"):
                break
            await asyncio.sleep(2)
        assert "level: 42" in await adb.shell("dumpsys battery")
        assert (await adb.props())["ro.build.version.sdk"] == "34"

        with apk.open("rb") as f:
            r = await api.post(f"{base}/apps", files={"file": ("lds-probe.apk", f, "application/vnd.android.package-archive")},
                               timeout=600)
        assert r.status_code == 201 and "Success" in r.json()["result"], r.text
        assert PACKAGE in (await api.get(f"{base}/apps")).json()
        r = await api.post(f"{base}/apps/{PACKAGE}/launch", timeout=300)
        assert r.status_code == 200, r.text
        assert "launches=1" in await probe_log(adb, "launches=1", 300)
        text = "it's 100% ok %s"
        r = await api.post(f"{base}/input", json={"type": "text", "text": text})
        assert r.status_code == 200, r.text
        expected = f"text=[{text}]"
        if expected not in await probe_log(adb, expected, 300):
            pytest.fail(await adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'"))
        r = await api.post(f"{base}/control", json={"sensors": {"acceleration": [1.5, 2.5, 9.0]},
                                                     "geo": {"latitude": 48.8566, "longitude": 2.3522}})
        assert r.status_code == 200, r.text
        assert "acceleration 1.50 2.50 9.00" in await probe_log(adb, "acceleration 1.50 2.50 9.00", 300)
        for _ in range(60):  # the guest GNSS service needs a stream of fixes to report one
            log = await probe_log(adb, "location 48.85660 2.35220", 0)
            if "location 48.85660 2.35220" in log:
                break
            await api.post(f"{base}/control", json={"geo": {"latitude": 48.8566, "longitude": 2.3522}})
            await asyncio.sleep(10)
        assert "location 48.85660 2.35220" in log, log[-2000:]
        r = await api.post(f"{base}/apps/{PACKAGE}/clear", timeout=300)
        assert r.status_code == 200 and "Success" in r.json()["result"], r.text
        await adb.run("logcat", "-c")
        r = await api.post(f"{base}/apps/{PACKAGE}/launch", timeout=300)
        assert r.status_code == 200, r.text
        assert "launches=1" in await probe_log(adb, "launches=1", 300)  # the cleared data started again at 1
        r = await api.delete(f"{base}/apps/{PACKAGE}", timeout=300)
        assert r.status_code == 200 and "Success" in r.json()["result"], r.text
        assert PACKAGE not in (await api.get(f"{base}/apps")).json()

        r = await api.get(f"{base}/screen.png")
        assert r.status_code == 200 and r.content.startswith(b"\x89PNG"), r.text[:200]
        r = await api.post(f"{base}/record", params={"seconds": 3}, timeout=120)
        assert r.status_code == 200 and r.headers["content-type"] == "video/webm", r.text[:200]
        assert r.content.startswith(b"\x1a\x45\xdf\xa3") and len(r.content) > 10_000  # EBML header, real frames
        assert not list((container.extras["android"].home / "tmp").iterdir())  # the recording was cleaned up
        for turns, landscape in ((1, True), (3, False)):  # relative to the current orientation
            r = await api.post(f"{base}/input", json={"type": "rotate", "quarter_turns": turns})
            assert r.status_code == 200, r.text
            for _ in range(30):  # the emulator's display, which screen.png shows, turns with the device
                png = (await api.get(f"{base}/screen.png")).content
                width, height = struct.unpack(">II", png[16:24])
                if (width > height) == landscape:
                    break
                await asyncio.sleep(2)
            assert (width > height) == landscape, (turns, width, height)
        assert "ActivityManager" in (await api.get(f"{base}/logcat", params={"lines": 500})).json()["log"]
        r = await api.post(f"{base}/stop")
        assert r.status_code == 200 and r.json()["status"] == "stopped", r.text
    finally:
        await api.post(f"/devices/{dev['id']}/stop")
        await api.delete(f"/devices/{dev['id']}")


async def test_a_server_restart_during_boot_resumes_waiting_for_it(container, monkeypatch):
    import psutil

    from lds.models.orm import AndroidInstance
    from lds.runtime.android.adb import Adb

    me = psutil.Process()  # stands in for an emulator that outlived the previous server process
    async with container.db.session() as s:
        inst = AndroidInstance(name="adopted", avd_name="lds-adopted", system_image=IMAGE, status="starting",
                               console_port=5554, pid=me.pid, pid_create_time=me.create_time())
        s.add(inst)
        await s.flush()
        device_id = inst.id
        await s.commit()

    async def booted(self):
        return True

    monkeypatch.setattr(Adb, "boot_completed", booted)
    mgr = container.extras["android"]
    await mgr.start_service()
    assert await mgr._boots[device_id] is None
    assert (await mgr.get(device_id)).status == "running"


async def test_missing_image_is_reported(api):
    r = await api.post("/devices", json={"name": "x", "spec": {"api_level": 21, "abi": "x86"}})
    assert r.status_code == 422 and r.json()["code"] == "system_image_missing"


@pytest.mark.chromium
async def test_the_android_panel_shows_software_mode_and_disables_snapshot_writes(container, live_server, monkeypatch):
    from playwright.async_api import async_playwright, expect

    from lds.models.orm import AndroidInstance
    from tests.conftest import ADMIN, NATIVE_CHROME, chromium_or_skip

    chromium_or_skip()
    manager = container.extras["android"]
    container.settings.android_software_fallback = True
    monkeypatch.setattr(manager, "accel_problem", lambda _abi: "no KVM in the test")

    async def list_snapshots(_device_id, _commands):
        return ["OK"]

    monkeypatch.setattr(manager, "console_commands", list_snapshots)
    async with container.db.session() as session:
        session.add(AndroidInstance(name="Android QA", avd_name="lds-qa", system_image=IMAGE, status="running",
                                    config={"software_cpu": True}))
        await session.commit()
    await container.auth.setup(container.setup_token, *ADMIN)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=NATIVE_CHROME, headless=True)
        page = await browser.new_page()
        await page.goto(f"http://{live_server}/#/android")
        await page.get_by_label("Username").fill(ADMIN[0])
        await page.get_by_label("Password").fill(ADMIN[1])
        await page.get_by_role("button", name="Sign in").click()
        # the caveat is a header chip whose (!) popover holds the text
        await page.get_by_role("button", name="Software emulation (no KVM)").click()
        await expect(page.get_by_text("Android uses software CPU emulation", exact=False)).to_be_visible()
        await page.keyboard.press("Escape")
        await page.get_by_role("button", name="Android QA", exact=True).click()
        panel = page.get_by_role("region", name="Device Android QA")
        await panel.get_by_role("tab", name="Snapshots").click()
        await expect(panel.get_by_role("button", name="Save snapshot")).to_be_disabled()
        await browser.close()


@pytest.mark.skipif(not HELPER.exists(), reason="lds-helper not running")
async def test_camera_bridge_maps_a_virtual_camera_to_an_emulator_webcam(api, container):
    if os.geteuid() == 0:
        pytest.skip("run as the user lds-helper serves")
    container.extras["cameras"].helper.path = HELPER
    cam = (await api.post("/cameras", json={"name": "Android Rear Camera", "os_label": "LDS Android Rear",
                                            "source": {"kind": "test_pattern"},
                                            "settings": {"width": 640, "height": 480, "fps": 15}})).json()
    dev = (await api.post("/devices", json={"name": "cam phone", "template_id": "android-avd-pixel",
                                            "camera_id": cam["id"]})).json()
    try:
        inst = await container.extras["android"].get(dev["id"])
        argv = await container.extras["android"].emulator_argv(inst, 5554)
        webcam = argv[argv.index("-camera-back") + 1]
        assert webcam.startswith("webcam"), argv
        assert (await api.get(f"/cameras/{cam['id']}")).json()["status"] == "running"  # started for the bridge
    finally:
        await api.delete(f"/devices/{dev['id']}")
        await api.post(f"/cameras/{cam['id']}/stop")
