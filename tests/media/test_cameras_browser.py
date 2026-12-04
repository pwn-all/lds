"""Virtual cameras seen by a real Chromium (run as a regular user; v4l2loopback needs a running lds-helper)."""

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from tests.conftest import chromium_or_skip

HELPER = Path(os.environ.get("LDS_HELPER_SOCKET", "/run/lds-helper.sock"))  # as test_netns_browser.py
pytestmark = [pytest.mark.chromium, pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")]
needs_helper = pytest.mark.skipif(not HELPER.exists(), reason="lds-helper not running")


@pytest.fixture
def settings(settings):
    settings.helper_socket = HELPER
    return settings


@pytest.fixture(autouse=True)
def _chromium():
    chromium_or_skip()


@needs_helper
async def test_two_v4l2_cameras_with_custom_names(api):
    ids = []
    for name, label, size in (("QA Webcam 720p", "LDS QA Webcam", (1280, 720)),
                              ("Android Rear Camera", "LDS Rear Cam", (640, 480))):
        r = await api.post("/cameras", json={"name": name, "os_label": label, "backend": "v4l2loopback",
                                             "source": {"kind": "test_pattern"},
                                             "settings": {"width": size[0], "height": size[1], "fps": 30,
                                                          "timestamp": True}})
        assert r.status_code == 201, r.text
        cam = (await api.post(f"/cameras/{r.json()['id']}/start")).json()
        assert cam["status"] == "running" and cam["device_path"].startswith("/dev/video")
        ids.append(cam["id"])
    try:
        snap = await api.get(f"/cameras/{ids[0]}/preview.jpg")
        assert snap.headers["content-type"] == "image/jpeg" and snap.content[:2] == b"\xff\xd8"
        check = (await api.post(f"/cameras/{ids[0]}/check")).json()
        assert check["browser_label"] == "LDS QA Webcam", check
        assert check["internal_name"] == "QA Webcam 720p"
        assert check["matches"]["resolution"] and check["matches"]["released"], check
        assert check["matches"]["fps_within_20pct"], check["measured_fps"]
        labels = {d["label"] for d in check["devices_after_permission"] if d["kind"] == "videoinput"}
        assert {"LDS QA Webcam", "LDS Rear Cam"} <= labels
        second = (await api.post(f"/cameras/{ids[1]}/check")).json()  # the check opens the camera it was asked for
        assert second["browser_label"] == "LDS Rear Cam" and second["settings"]["width"] == 640, second
        caps = (await api.get(f"/cameras/{ids[0]}/capabilities")).json()
        assert caps["observed"]["settings"]["width"] == 1280
        await api.post(f"/cameras/{ids[1]}/pause")
        assert (await api.get(f"/cameras/{ids[1]}")).json()["status"] == "paused"
        await api.post(f"/cameras/{ids[1]}/pause", params={"paused": False})
    finally:
        for cid in ids:
            stopped = (await api.post(f"/cameras/{cid}/stop")).json()
            assert stopped["status"] == "stopped" and stopped["device_path"] is None


@needs_helper
async def test_profile_prefers_its_bound_camera(api):
    cams = []
    for label in ("LDS Other Cam", "LDS Bound Cam"):
        c = (await api.post("/cameras", json={"name": label, "os_label": label, "source": {"kind": "test_pattern"},
                                              "settings": {"width": 640, "height": 480, "fps": 15}})).json()
        await api.post(f"/cameras/{c['id']}/start")
        cams.append(c["id"])
    try:
        p = (await api.post("/profiles", json={"name": "cam user", "camera_id": cams[1],
                                               "permissions": {"camera": "granted"}})).json()
        assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
        rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"camera": True})).json()
        track = rep["raw"]["media"]["track"]
        assert track["label"] == "LDS Bound Cam", track
        assert track["settings"]["width"] == 640
        await api.post(f"/profiles/{p['id']}/stop")
    finally:
        for cid in cams:
            await api.post(f"/cameras/{cid}/stop")


async def test_file_backed_fake_capture_from_image(api, tmp_path):
    img = tmp_path / "frame.png"
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                                                "smptebars=size=800x600", "-frames:v", "1", str(img))
    await proc.wait()
    cam = (await api.post("/cameras", json={"name": "Still image", "backend": "chromium_fake_capture",
                                            "source": {"kind": "image", "path": str(img)},
                                            "settings": {"width": 640, "height": 480, "fps": 15}})).json()
    assert (await api.post(f"/cameras/{cam['id']}/start")).json()["status"] == "ready"
    check = (await api.post(f"/cameras/{cam['id']}/check")).json()
    assert check["settings"]["width"] == 640 and check["settings"]["height"] == 480, check
    assert check["browser_label"]  # chosen by Chromium, not by LDS
    assert check["matches"]["released"]


# The page keeps one camera stream open and reads the average colour of its current frame.
OPEN_CAMERA = """(async () => {
  window.__cam = await navigator.mediaDevices.getUserMedia({video: true});
  const v = document.createElement("video");
  v.muted = true; v.srcObject = window.__cam; await v.play(); window.__video = v;
  return window.__cam.getVideoTracks()[0].label;
})()"""
FRAME_COLOUR = """(async () => {
  await new Promise(r => window.__video.requestVideoFrameCallback(() => r()));
  const c = document.createElement("canvas"); c.width = 64; c.height = 48;
  const g = c.getContext("2d"); g.drawImage(window.__video, 0, 0, 64, 48);
  const d = g.getImageData(0, 0, 64, 48).data; let r = 0, b = 0;
  for (let i = 0; i < d.length; i += 4) { r += d[i]; b += d[i + 2]; }
  const t = window.__cam.getVideoTracks()[0];
  return {r: r / (d.length / 4), b: b / (d.length / 4), state: t.readyState};
})()"""


@needs_helper
async def test_replacing_the_photo_updates_a_camera_the_browser_is_using(api, container, lab):
    from lds.runtime import control

    async def png(colour):
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color={colour}:size=800x600", "-frames:v", "1",
            "-f", "image2", "-c:v", "png", "pipe:1", stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate()
        return out

    photo = (await api.post("/media", files={"file": ("portrait.png", await png("red"))})).json()
    assert photo["kind"] == "image" and photo["width"] == 800
    cam = (await api.post("/cameras", json={"name": "Photo cam", "os_label": "LDS Photo Cam",
                                            "source": {"kind": "image", "path": photo["path"]},
                                            "settings": {"width": 640, "height": 480, "fps": 15}})).json()
    device = (await api.post(f"/cameras/{cam['id']}/start")).json()["device_path"]
    p = (await api.post("/profiles", json={"name": "photo", "camera_id": cam["id"],
                                           "permissions": {"camera": "granted"}})).json()
    try:
        assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
        sock = container.browsers.socket_path(p["id"])
        await lab.start_ip_echo()
        assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))["ok"]
        assert await control.call(sock, "evaluate", {"expression": OPEN_CAMERA}, timeout=30) == "LDS Photo Cam"
        red = await control.call(sock, "evaluate", {"expression": FRAME_COLOUR})
        assert red["r"] > 150 and red["b"] < 80, red

        r = await api.put(f"/media/{photo['name']}", files={"file": ("portrait.png", await png("blue"))})
        assert r.status_code == 200 and r.json()["applied_to"] == ["Photo cam"], r.text
        for _ in range(20):
            await asyncio.sleep(0.5)
            now = await control.call(sock, "evaluate", {"expression": FRAME_COLOUR})
            if now["b"] > 150:
                break
        assert now["b"] > 150 and now["r"] < 80 and now["state"] == "live", now  # same stream, new picture
        assert (await api.get(f"/cameras/{cam['id']}")).json()["device_path"] == device  # the device stayed

        # choosing another photo in the camera's settings switches the running picture too
        other = (await api.post("/media", files={"file": ("other.png", await png("lime"))})).json()
        body = {"name": "Photo cam", "os_label": "LDS Photo Cam", "source": {"kind": "image", "path": other["path"]},
                "settings": {"width": 640, "height": 480, "fps": 15, "mirror": True}}
        assert (await api.put(f"/cameras/{cam['id']}", json=body)).json()["device_path"] == device
        for _ in range(20):
            await asyncio.sleep(0.5)
            now = await control.call(sock, "evaluate", {"expression": FRAME_COLOUR})
            if now["b"] < 60:
                break
        assert now["b"] < 60 and now["r"] < 60 and now["state"] == "live", now  # lime: no red, no blue
    finally:
        await api.post(f"/profiles/{p['id']}/stop")
        await api.post(f"/cameras/{cam['id']}/stop")
    r = await api.delete(f"/media/{other['name']}")
    assert r.status_code == 409 and "Photo cam" in r.json()["message"]  # still the camera's source
    await api.delete(f"/profiles/{p['id']}")
    assert (await api.delete(f"/cameras/{cam['id']}")).status_code == 200
    assert (await api.delete(f"/media/{photo['name']}")).status_code == 200
    assert (await api.delete(f"/media/{other['name']}")).status_code == 200
