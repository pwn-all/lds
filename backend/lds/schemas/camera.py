"""Virtual camera documents: internal name, OS device label, media source, processing settings."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lds.schemas.environment import Strict

CameraBackend = Literal["v4l2loopback", "chromium_fake_capture", "host_device"]
SourceKind = Literal["file", "image", "test_pattern", "synthetic", "v4l2_device", "rtsp", "stream"]
# Network streams ffmpeg reads live: HTTP(S) (MJPEG, HLS, progressive), RTMP(S), SRT, UDP/RTP multicast.
STREAM_URL = re.compile(r"(https?|rtmps?|srt|udp|rtp)://[^\s'\"]+")
_LABEL = re.compile(r"^[\w .()\-]{1,31}$")  # a v4l2loopback card label (32 bytes with its NUL)
# The label of an engine file camera (Chromium patch 0065, WebKit patch 0056): the device's own, as a page reads it
# (Apple's NBSP, Android's "camera2 1, facing front"); a printable line of at most 127 bytes.
_FILE_LABEL = re.compile(r"^[^\x00-\x1f\x7f]+$")


class Crop(Strict):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(ge=16)
    height: int = Field(ge=16)


class MediaSource(Strict):
    kind: SourceKind = "test_pattern"
    path: str | None = None  # file / image (absolute path on this machine)
    device: str | None = None  # v4l2_device: /dev/videoN of a physical camera
    url: str | None = None  # rtsp://host[:port]/path, only when explicitly configured
    pattern: Literal["testsrc2", "smptehdbars", "rgbtestsrc", "mandelbrot", "life"] = "testsrc2"
    # LDS receives the stream (a program pushes to it: OBS, vMix, Larix, ffmpeg) instead of pulling `url`; `url` is
    # then the address LDS listens on.
    listen: bool = False

    @model_validator(mode="after")
    def _fields(self) -> MediaSource:
        if self.listen:
            listen_url_problem = _listen_problem(self.kind, self.url or "")
            if listen_url_problem:
                raise ValueError(listen_url_problem)
        if self.kind in {"file", "image"} and not (self.path and Path(self.path).is_absolute()):
            raise ValueError(f"source kind {self.kind} needs an absolute path")
        if self.kind == "v4l2_device" and not (self.device and re.fullmatch(r"/dev/video\d{1,3}", self.device)):
            raise ValueError("v4l2_device needs device=/dev/videoN")
        if self.kind == "rtsp" and not (self.url and re.fullmatch(r"rtsps?://[^\s'\"]+", self.url)):
            raise ValueError("rtsp needs url=rtsp://...")
        if self.kind == "stream" and not (self.url and STREAM_URL.fullmatch(self.url)):
            raise ValueError("stream needs url=http(s)://, rtmp(s)://, srt://, udp:// or rtp://")
        return self


def _listen_problem(kind: str, url: str) -> str | None:
    """Why LDS must not listen on `url`. RTMP, RTSP, UDP and RTP have no authentication (ffmpeg's RTMP server takes
    any stream key, it only logs "Unexpected stream"): those only on this machine; another device sends over SRT
    with a passphrase (encrypted, checked by libsrt)."""
    parts = urlsplit(url)
    scheme = parts.scheme
    if kind not in {"stream", "rtsp"} or scheme not in {"rtmp", "srt", "udp", "rtp", "rtsp"}:
        return "LDS receives rtmp://, srt://, rtsp://, udp:// or rtp:// streams (http(s) and HLS are pulled)"
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or not port:
        return "a stream LDS receives needs the address and port it listens on, e.g. rtmp://127.0.0.1:1935/live/key"
    if parts.hostname in {"127.0.0.1", "::1", "localhost"}:
        return None
    passphrase = parse_qs(parts.query).get("passphrase", [""])[0]
    if scheme == "srt" and 10 <= len(passphrase) <= 79:
        return None
    return (
        "from another device LDS receives only SRT with a passphrase (10-79 characters): RTMP, RTSP, UDP and RTP "
        "have no authentication, so they listen on 127.0.0.1 only"
    )


# Native modes of real webcams. Chrome shows the camera's mode in getCapabilities()/getSettings(), so an
# arbitrary size or rate is something no real camera reports.
WEBCAM_MODES = ((640, 480), (1280, 720), (1280, 960), (1920, 1080), (2560, 1440), (3840, 2160))
WEBCAM_FPS = (15, 24, 25, 30, 60)


class CameraSettings(Strict):
    width: int = Field(default=1280, ge=160, le=3840)
    height: int = Field(default=720, ge=120, le=2160)
    fps: float = Field(default=30, gt=0, le=60)
    keep_aspect: bool = True  # old form of `fit`: True "contain", False "stretch" (used when `fit` is not given)
    # The source in the camera's frame: "contain" whole, with a background around it; "cover" fills the frame and
    # crops what overflows (no bars, as a real camera); "stretch" to the frame's shape. `zoom` scales that (above 1
    # larger and cropped, below 1 smaller in the background), `pan_x`/`pan_y` move it: -1 left/top edge, 0 centred,
    # 1 right/bottom edge. `background` around a smaller picture: black, or the picture itself blurred.
    fit: Literal["contain", "cover", "stretch"] = "contain"
    zoom: float = Field(default=1.0, ge=0.1, le=8)
    pan_x: float = Field(default=0.0, ge=-1, le=1)
    pan_y: float = Field(default=0.0, ge=-1, le=1)
    background: Literal["black", "blur"] = "black"
    mirror: bool = False
    rotate: Literal[0, 90, 180, 270] = 0
    crop: Crop | None = None
    loop: bool = True
    brightness: float = Field(default=0.0, ge=-1, le=1)
    contrast: float = Field(default=1.0, ge=0, le=3)
    timestamp: bool = False

    @field_validator("width", "height")
    @classmethod
    def _even(cls, v: int) -> int:
        if v % 2:
            raise ValueError("width and height must be even (yuv420p)")
        return v

    @model_validator(mode="after")
    def _real_mode(self) -> CameraSettings:
        if "fit" not in self.model_fields_set and not self.keep_aspect:  # a camera saved before `fit`
            self.fit = "stretch"
        self.keep_aspect = self.fit != "stretch"
        if (self.width, self.height) not in WEBCAM_MODES:
            modes = ", ".join(f"{w}x{h}" for w, h in WEBCAM_MODES)
            raise ValueError(f"{self.width}x{self.height} is not a webcam mode; real cameras offer {modes}")
        if self.fps not in WEBCAM_FPS:
            raise ValueError(f"{self.fps:g} fps is not a webcam rate; real cameras run at 15, 24, 25, 30 or 60")
        return self


class CameraBody(Strict):
    name: str = Field(min_length=1, max_length=128)  # name inside LDS
    os_label: str | None = Field(
        default=None, description="the name pages see: the v4l2loopback device's, or the engine file camera's"
    )
    backend: CameraBackend = "v4l2loopback"
    source: MediaSource = Field(default_factory=MediaSource)
    settings: CameraSettings = Field(default_factory=CameraSettings)

    @model_validator(mode="after")
    def _label(self) -> CameraBody:
        v = self.os_label
        if v is None or self.backend == "host_device":
            return self
        if self.backend == "v4l2loopback" and not _LABEL.match(v):
            raise ValueError("OS device name: 1-31 letters, digits, spaces, . ( ) -")
        if not (_FILE_LABEL.match(v) and len(v.encode()) <= 127):
            raise ValueError("camera name: one printable line of at most 127 bytes")
        return self


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    schema_version: int
    name: str
    os_label: str
    backend: str
    source: dict[str, Any]
    settings: dict[str, Any]
    status: str
    device_path: str | None
    pid: int | None
    last_check: dict[str, Any] | None
    validation_state: str
    compatibility: dict[str, Any]
    created_at: datetime
    updated_at: datetime
