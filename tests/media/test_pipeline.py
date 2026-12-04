import shutil
import subprocess

import pytest

from lds.media.cameras import pipeline
from lds.schemas.camera import CameraBody, CameraSettings, MediaSource

FFMPEG = shutil.which("ffmpeg")


def test_filter_chain_order_and_options():
    s = CameraSettings(
        width=640,
        height=480,
        fps=15,
        mirror=True,
        rotate=90,
        brightness=0.1,
        contrast=1.2,
        crop={"x": 10, "y": 20, "width": 300, "height": 200},
        timestamp=True,
    )
    f = pipeline.video_filter(s)
    assert f.startswith("crop=300:200:10:20,transpose=1,hflip,scale=w='2*trunc(iw*min(640/iw,480/ih)*1/2)'")
    assert "fps=15" in f and "eq=brightness=0.1:contrast=1.2" in f and "drawtext" in f
    assert f.endswith("format=yuv420p")
    cmd = pipeline.v4l2_command("ffmpeg", MediaSource(kind="test_pattern"), s, "/dev/video9")
    assert cmd[cmd.index("-map") + 1] == "[cam]" and "/dev/video9" in cmd and cmd[-1] == "pipe:1"


def test_source_validation():
    with pytest.raises(ValueError):
        MediaSource(kind="file", path="relative.mp4")
    with pytest.raises(ValueError):
        MediaSource(kind="rtsp", url="http://x")
    with pytest.raises(ValueError):
        CameraSettings(width=641)
    with pytest.raises(ValueError, match="not a webcam mode"):
        CameraSettings(width=1000, height=700)  # even, in bounds, but no camera has it
    with pytest.raises(ValueError, match="not a webcam rate"):
        CameraSettings(width=1280, height=720, fps=17)
    assert CameraSettings(width=1920, height=1080, fps=60).fps == 60
    with pytest.raises(ValueError):
        CameraBody(name="x", os_label="bad/name")


def test_split_jpegs_keeps_partial_frame():
    buf = bytearray(b"junk\xff\xd8AAA\xff\xd9\xff\xd8BB")
    assert pipeline.split_jpegs(buf) == [b"\xff\xd8AAA\xff\xd9"]
    assert bytes(buf) == b"\xff\xd8BB"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")
@pytest.mark.parametrize("kind,extra", [("test_pattern", {}), ("synthetic", {"pattern": "life"})])
def test_ffmpeg_accepts_the_generated_filters(tmp_path, kind, extra):
    s = CameraSettings(
        width=640, height=480, fps=15, mirror=True, rotate=180, brightness=-0.2, contrast=1.5, timestamp=True
    )
    out = tmp_path / "clip.mjpeg"
    cmd = pipeline.mjpeg_file_command(FFMPEG, MediaSource(kind=kind, **extra), s, str(out), seconds=1)
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert out.read_bytes()[:2] == b"\xff\xd8" and out.stat().st_size > 1000


def test_a_camera_saved_before_fit_keeps_its_framing():
    assert CameraSettings(keep_aspect=False).fit == "stretch" and CameraSettings().fit == "contain"
    assert CameraSettings(fit="cover").keep_aspect and not CameraSettings(fit="stretch").keep_aspect
    with pytest.raises(ValueError):
        CameraSettings(zoom=0)
    with pytest.raises(ValueError):
        CameraSettings(pan_x=1.5)


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")
@pytest.mark.parametrize(
    "framing,left,centre",
    [
        ({}, "black", "picture"),  # a portrait source contained: bars at the sides
        ({"fit": "cover"}, "picture", "picture"),  # filled: no bars
        ({"fit": "stretch"}, "picture", "picture"),
        ({"zoom": 0.5, "pan_x": 1}, "black", "black"),  # smaller, at the right edge
        ({"zoom": 0.5, "pan_x": 1, "background": "blur"}, "picture", "picture"),  # the blurred copy around it
    ],
)
def test_the_framing_places_the_picture(tmp_path, framing, left, centre):
    """A white portrait photo in a 640x480 camera: where the picture is (bright) and where the background is."""
    photo = tmp_path / "portrait.png"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:size=300x600", "-frames:v", "1",
                    str(photo)], check=True)  # fmt: skip
    s = CameraSettings(width=640, height=480, fps=15, **framing)
    out = tmp_path / "frame.mjpeg"
    cmd = pipeline.mjpeg_file_command(FFMPEG, MediaSource(kind="image", path=str(photo)), s, str(out))
    assert subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0
    jpeg = out.read_bytes()
    assert jpeg[jpeg.find(b"\xff\xc0") + 11] == 0x22  # 4:2:0 from a PNG too (an RGB source gave 4:4:4: mac 0031)
    gray = subprocess.run([FFMPEG, "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          capture_output=True, check=True).stdout  # fmt: skip
    assert len(gray) == 640 * 480
    at = {"left": gray[240 * 640 + 20], "centre": gray[240 * 640 + 320]}
    for where, want in (("left", left), ("centre", centre)):
        assert (at[where] > 128) == (want == "picture"), (framing, where, at[where])
