"""P5 cam-default (0067 with capture page 7's camera_default, no rebuild needed): Chrome's getUserMedia({video: true})
takes the native mode nearest 640x480 at 30 fps. The Pixel 9a's front camera read 640x480 there, LDS gave 1280x720
because the resolver's modes had no 640x480 at 30; with camera_default first the file camera gives the device's."""

import contextlib
import os
import subprocess
import sys

import pytest

from tests.integration.test_native_cameras_codecs_wheel_fonts import media, needs  # noqa: F401  (the fixture)
from tests.integration.test_native_switches import evaluate

pytestmark = pytest.mark.chromium

DEFAULT = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({video: true}), [t] = s.getVideoTracks();
  const st = t.getSettings(), c = t.getCapabilities();
  await t.applyConstraints({width: {ideal: 2560}, height: {ideal: 1440}}); const qhd = t.getSettings();
  await t.applyConstraints({width: {ideal: 3840}, height: {ideal: 2160}}); const uhd = t.getSettings();
  t.stop();
  return {first: [st.width, st.height, st.frameRate, st.resizeMode], caps: [c.width.max, c.height.max, c.frameRate.max],
          qhd: [qhd.width, qhd.height], uhd: [uhd.width, uhd.height]};
})()"""


async def test_getusermedias_default_and_the_ladder_are_the_devices(media, tmp_path):  # noqa: F811
    needs("camera_formats")
    from lds.devicelab.resolve import camera_modes
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import FRONT, MAC, MAC_DEFAULT, MAC_MODES, PIXEL_DEFAULT, PIXEL_MODES

    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    pixel = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)[FRONT]["modes"]
    seen = await evaluate(media, DEFAULT, file_cameras_switch(str(feed), FRONT, "user", [], pixel),
                          "--use-fake-ui-for-media-stream")  # fmt: skip
    assert seen["first"] == [640, 480, 30, "none"] and seen["caps"] == [4208, 3072, 60], seen
    mac = camera_modes(MAC_MODES, "macos", MAC_DEFAULT)[MAC]["modes"]
    seen = await evaluate(media, DEFAULT, file_cameras_switch(str(feed), MAC, None, [], mac),
                          "--use-fake-ui-for-media-stream")  # fmt: skip
    # a MacBook's: 640x480 by default, capabilities 1920x1920, 2560x1440 asked gives 1760x1328, 3840x2160 1080x1920
    assert seen == {"first": [640, 480, 30, "none"], "caps": [1920, 1920, 30], "qhd": [1760, 1328],
                    "uhd": [1080, 1920]}, seen  # fmt: skip


PORTRAIT = """(async () => {
  const s = await navigator.mediaDevices.getUserMedia({video: true}), [t] = s.getVideoTracks(), now = t.getSettings();
  const v = document.createElement('video'); v.muted = true; v.srcObject = s; await v.play();
  const frame = () => new Promise(r => v.requestVideoFrameCallback(() => r()));
  await frame(); await frame();
  const first = t.getSettings();
  await t.applyConstraints({width: {ideal: 1280}, height: {ideal: 720}, frameRate: {ideal: 60}});
  const hd = t.getSettings();
  await new Promise(r => setTimeout(r, 300)); await frame(); await frame();
  const out = {now: [now.width, now.height], first: [first.width, first.height], hd: [hd.width, hd.height],
               video: [v.videoWidth, v.videoHeight]};
  t.stop();
  return out;
})()"""


async def test_an_upright_phones_frames_come_turned(media, tmp_path):  # noqa: F811
    """Patch 0110 (capture: a Pixel upright): Chrome on Android turns a phone camera's frames to
    the screen, so getUserMedia({video: true}) reads 480x640 once frames came, applyConstraints() the format's 1280x720
    at once, the video 720x1280; the same file camera in landscape is not turned. `now`: getSettings() right after
    getUserMedia(), as the capture page reads camera_default, already has the first frame's 480x640 (the Mac's
    IOSurface path brought it later, 640x480: mac-0110)."""
    needs("camera_formats")
    needs("camera_rotation")
    from lds.devicelab.resolve import camera_modes
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import FRONT, PIXEL_DEFAULT, PIXEL_MODES

    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    pixel = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)[FRONT]["modes"]
    upright = file_cameras_switch(str(feed), FRONT, "user", [], pixel, display=0)
    seen = await evaluate(media, PORTRAIT, upright, "--use-fake-ui-for-media-stream")
    assert seen == {"now": [480, 640], "first": [480, 640], "hd": [1280, 720], "video": [720, 1280]}, seen
    landscape = file_cameras_switch(str(feed), FRONT, "user", [], pixel, display=90)
    seen = await evaluate(media, PORTRAIT, landscape, "--use-fake-ui-for-media-stream")
    assert seen == {"now": [640, 480], "first": [640, 480], "hd": [1280, 720], "video": [1280, 720]}, seen


FIRST_OPENS = """(async () => {
  const seen = [];
  for (let i = 0; i < 30; i++) {
    const s = await navigator.mediaDevices.getUserMedia({video: true}), [t] = s.getVideoTracks(), st = t.getSettings();
    seen.push(st.width + 'x' + st.height);
    t.stop();
  }
  return seen;
})()"""
# the capture page's first open and ladder, each answer read at once (capture/src/core/collect/media.ts), ten times
LADDERS = """(async () => {
  const seen = [];
  for (let i = 0; i < 10; i++) {
    const s = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 1280}, height: {ideal: 720},
                                                                 frameRate: {ideal: 30}}});
    const [t] = s.getVideoTracks(), rungs = [];
    for (const [w, h] of [[640, 480], [1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]]) {
      await t.applyConstraints({width: {ideal: w}, height: {ideal: h}, frameRate: {ideal: 60}});
      const st = t.getSettings();
      rungs.push(st.width + 'x' + st.height);
    }
    seen.push(rungs.join(' '));
    t.stop();
  }
  return seen;
})()"""


@contextlib.contextmanager
def busy_host():
    """Every core of this host busy (a Device Lab host with sessions at once, a build)."""
    busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(os.cpu_count() or 4)]
    try:
        yield
    finally:
        for p in busy:
            p.kill()
            p.wait()


def _feed(tmp_path):
    feed = tmp_path / "feed.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1",
                    "-f", "mjpeg", str(feed)], check=True)  # fmt: skip
    return feed


async def test_an_upright_phones_first_open_is_turned_on_a_busy_host(media, tmp_path):  # noqa: F811
    """Patch 0110: getUserMedia() resolves once ImageCapture has the camera's photo state, which an
    upright phone's file camera gives two frames later, as VideoCaptureDeviceAndroid answers after its first frame: the
    page's getSettings() right after it is the turned frame's 480x640 every time. Answered at once, a busy host's page
    read the started format's 640x480 now and then (Device Lab camera_default and camera_answers)."""
    needs("camera_rotation")
    from lds.devicelab.resolve import camera_modes
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import FRONT, PIXEL_DEFAULT, PIXEL_MODES

    pixel = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)[FRONT]["modes"]
    upright = file_cameras_switch(str(_feed(tmp_path)), FRONT, "user", [], pixel, display=0)
    with busy_host():
        seen = await evaluate(media, FIRST_OPENS, upright, "--use-fake-ui-for-media-stream")
    assert {s: seen.count(s) for s in seen} == {"480x640": 30}


async def test_each_rung_of_the_ladder_answers_as_the_device_on_a_busy_host(media, tmp_path):  # noqa: F811
    """Patch 0131: applyConstraints() resolves with the size of the track's new settings, as the
    devices read it: a MacBook's 3840x2160 rung restarted at 1760x1328 when the browser still had the camera in use
    as the source asked for the formats (this renderer's Stop came after its STOPPED), an upright Pixel's 1280x720
    rung read 480x640 from a frame the 640x480 rung's settings had adapted, now and then on a busy host."""
    needs("camera_rotation")
    needs("capture_settings_order")
    from lds.devicelab.resolve import camera_modes
    from lds.media.cameras.manager import file_cameras_switch
    from tests.unit.test_camera_photo_aac import FRONT, MAC, MAC_DEFAULT, MAC_MODES, PIXEL_DEFAULT, PIXEL_MODES

    feed = str(_feed(tmp_path))
    mac = file_cameras_switch(feed, MAC, None, [], camera_modes(MAC_MODES, "macos", MAC_DEFAULT)[MAC]["modes"])
    pixel = camera_modes(PIXEL_MODES, "android", PIXEL_DEFAULT)[FRONT]["modes"]
    upright = file_cameras_switch(feed, FRONT, "user", [], pixel, display=0)
    with busy_host():
        macs = await evaluate(media, LADDERS, mac, "--use-fake-ui-for-media-stream")
        pixels = await evaluate(media, LADDERS, upright, "--use-fake-ui-for-media-stream")
    assert {s: macs.count(s) for s in macs} == {"640x480 1280x720 1920x1080 1760x1328 1080x1920": 10}
    assert {s: pixels.count(s) for s in pixels} == {"640x480 1280x720 1920x1080 1920x1080 3840x2160": 10}
