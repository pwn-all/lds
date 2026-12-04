"""Live cameras (Chromium 0069, WebKit 0064): the ring LDS writes, streams it receives, the editor's frames."""

import asyncio
import functools
import shutil
import struct
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import ValidationError

from lds.media.cameras.ring import VideoRing
from lds.schemas.camera import MediaSource

FFMPEG = shutil.which("ffmpeg")


def newest(path) -> tuple[int, bytes]:
    """The engines' reader (LdsVideoRing::Latest, LDSVideoRing::latest), ported: the newest frame and its number."""
    b = path.read_bytes()
    magic, version, _w, _h, _fps, slots, slot_bytes, _ = struct.unpack_from("<4sIIIIIII", b)
    assert (magic, version) == (b"LDSV", 1)
    n = struct.unpack_from("<Q", b, 32)[0]
    slot = (n - 1) % slots
    frame, size, _ = struct.unpack_from("<QII", b, 40 + 16 * slot)
    assert frame == n
    at = 40 + 16 * slots + slot * slot_bytes
    return n, b[at : at + size]


def test_the_ring_holds_the_newest_frame_as_the_engines_read_it(tmp_path):
    path = tmp_path / "feed.ring"
    ring = VideoRing(path, 64, 48, 25, b"\xff\xd8black\xff\xd9")
    assert struct.unpack_from("<4sIIIIIII", path.read_bytes()) == (b"LDSV", 1, 64, 48, 25, 3, 64 * 48 * 3 // 2 + 65536,
                                                                    0)  # fmt: skip
    assert newest(path) == (1, b"\xff\xd8black\xff\xd9")  # a picture at once
    for i in range(2, 6):
        assert ring.write(b"\xff\xd8" + bytes([i]) * i + b"\xff\xd9")
    assert newest(path) == (5, b"\xff\xd8" + b"\x05" * 5 + b"\xff\xd9")
    assert not ring.write(b"x" * (ring.slot_bytes + 1)) and newest(path)[0] == 5  # too big: skipped
    ring.set_fps(30)
    assert struct.unpack_from("<I", path.read_bytes(), 16)[0] == 30
    ring.close()


@pytest.mark.parametrize(
    "source,ok",
    [
        ({"kind": "stream", "url": "rtmp://127.0.0.1:1935/live/key"}, True),  # OBS on this machine
        ({"kind": "stream", "url": "srt://0.0.0.0:9000?passphrase=0123456789"}, True),  # a phone, encrypted
        ({"kind": "rtsp", "url": "rtsp://127.0.0.1:8554/live"}, True),
        ({"kind": "stream", "url": "udp://127.0.0.1:5000"}, True),
        ({"kind": "stream", "url": "rtmp://0.0.0.0:1935/live/key"}, False),  # RTMP takes any key: not the network
        ({"kind": "stream", "url": "udp://0.0.0.0:5000"}, False),
        ({"kind": "stream", "url": "srt://0.0.0.0:9000"}, False),  # no passphrase
        ({"kind": "stream", "url": "srt://0.0.0.0:9000?passphrase=short"}, False),
        ({"kind": "stream", "url": "https://example.org/live.m3u8"}, False),  # pulled, never received
        ({"kind": "stream", "url": "rtmp://127.0.0.1/live/key"}, False),  # no port
    ],
)
def test_lds_receives_a_stream_only_where_it_is_safe(source, ok):
    if ok:
        assert MediaSource(**source, listen=True).listen
    else:
        with pytest.raises(ValidationError):
            MediaSource(**source, listen=True)


def test_a_received_stream_waits_for_its_sender():
    from lds.media.cameras.pipeline import input_args
    from lds.schemas.camera import CameraSettings

    s = CameraSettings()
    rtmp = input_args(MediaSource(kind="stream", url="rtmp://127.0.0.1:1935/live/k", listen=True), s)
    assert rtmp[rtmp.index("-listen") + 1] == "1"
    srt = input_args(MediaSource(kind="stream", url="srt://0.0.0.0:9000?passphrase=0123456789", listen=True), s)
    assert srt[-1].endswith("&mode=listener")
    rtsp = input_args(MediaSource(kind="rtsp", url="rtsp://127.0.0.1:8554/live", listen=True), s)
    assert rtsp[:2] == ["-rtsp_flags", "listen"]


@pytest.fixture
def photo(tmp_path):
    if FFMPEG is None:
        pytest.skip("needs ffmpeg")
    path = tmp_path / "portrait.png"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:size=600x1200", "-frames:v", "1",
                    str(path)], check=True)  # fmt: skip
    return path


def size_of(jpeg: bytes) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", "-"],
                         input=jpeg, capture_output=True, check=True).stdout.decode().strip()  # fmt: skip
    w, h = out.split(",")
    return int(w), int(h)


async def test_the_editor_gets_the_source_and_the_cameras_frame(api, photo):
    """The editor places the source (at most 960 px, its own shape) in the camera's frame; the camera's frame is what
    pages get, for settings not saved yet."""
    body = {"source": {"kind": "image", "path": str(photo)},
            "settings": {"width": 640, "height": 480, "fit": "cover", "zoom": 1.5, "pan_y": -1}}  # fmt: skip
    r = await api.post("/cameras/frame", json={**body, "stage": "source"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert size_of(r.content) == (480, 960)  # 600x1200 within 960 px
    r = await api.post("/cameras/frame", json=body)
    assert size_of(r.content) == (640, 480)
    r = await api.post("/cameras/frame", json={**body, "source": {"kind": "image", "path": str(photo) + ".gone"}})
    assert r.status_code == 400 and r.json()["code"] == "source_missing"


@pytest.fixture
def stream(tmp_path):
    """An HTTP server of a 10 s test clip (MPEG-TS), as a network stream LDS pulls."""
    if FFMPEG is None:
        pytest.skip("needs ffmpeg")
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15", "-t", "10",
                    "-c:v", "mpeg2video", str(tmp_path / "clip.ts")], check=True)  # fmt: skip
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/clip.ts"
    server.shutdown()


async def test_a_stream_camera_is_live_in_the_engine(api, container, tmp_path, stream):
    """An engine camera of a stream writes its ring as frames come (no clip), and a profile's Chromium gets the ring
    only with patch 0069; changing the picture keeps the ring (the engine keeps its camera)."""
    from tests.conftest import schema_env
    from tests.network.test_network_protections import fake_build

    body = {"name": "Live", "backend": "chromium_fake_capture", "os_label": "FaceTime HD Camera",
            "source": {"kind": "stream", "url": stream}, "settings": {"width": 640, "height": 480, "fps": 15}}  # fmt: skip
    cam = (await api.post("/cameras", json=body)).json()
    started = (await api.post(f"/cameras/{cam['id']}/start")).json()
    try:
        assert started["status"] == "running" and started["device_path"].endswith("feed.ring"), started
        ring = container.browsers.camera_flags.feeds[cam["id"]].ring
        for _ in range(50):
            if ring.published > 3:
                break
            await asyncio.sleep(0.1)
        n, jpeg = newest(Path(started["device_path"]))
        assert n > 3 and jpeg[:2] == b"\xff\xd8" and size_of(jpeg) == (640, 480)

        async def args(features: list[str]) -> list[str]:
            build = await fake_build(container, tmp_path, features)
            p = (await api.post("/profiles", json={"name": "l", "browser_build_id": build, "camera_id": cam["id"],
                                                   "environment": schema_env()})).json()  # fmt: skip
            spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
            return spec.args

        assert any(a.startswith("--lds-file-cameras=") for a in await args(["file_cameras", "camera_live"]))
        with pytest.raises(Exception, match="cannot play"):
            await args(["file_cameras"])

        body["settings"] = {**body["settings"], "fit": "cover", "zoom": 2}  # same size: applied in place
        await api.put(f"/cameras/{cam['id']}", json=body)
        assert container.browsers.camera_flags.feeds[cam["id"]].ring is ring
    finally:
        await api.post(f"/cameras/{cam['id']}/stop")
