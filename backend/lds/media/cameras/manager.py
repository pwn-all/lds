"""CameraVirtualizationManager: named virtual cameras fed by ffmpeg, bound to profiles/AVDs."""

from __future__ import annotations

import asyncio
import base64
import builtins
import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import psutil
from sqlalchemy import select

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.logging import get_logger
from lds.core.paths import ensure_private_dir
from lds.media import FFMPEG_HINT, ffmpeg_tool
from lds.media.cameras import pipeline
from lds.media.cameras.ring import VideoRing
from lds.models.orm import AndroidInstance, Camera, Profile
from lds.runtime.browser import discovery
from lds.schemas.camera import CameraBody, CameraSettings, MediaSource
from lds.services.capabilities import cap
from lds.services.consistency import NO_BUILD, NO_BUILD_HINT

log = get_logger(__name__)
# Chrome's label of a USB camera: its name and " (vid:pid)", the descriptor's model (GetNameAndModel)
MODEL_SUFFIX = re.compile(r"^(.+?) \(([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\)$")


Mode = tuple[int, int, float] | list[Any]
# The device class's camera (environment.class_devices): one black 1280x720 frame, a laptop camera's closed shutter
CLASS_CAMERA = Path(__file__).with_name("class-camera.mjpeg")
# Sources an engine file camera plays live (Chromium 0069, WebKit 0064: a ring of the newest frames) instead of a clip.
LIVE_KINDS = {"stream", "rtsp"}
# Sources a Chromium build with 0069 also plays through the ring (media_devices-5): an edit shows in a running track.
RING_FILE_KINDS = {"file", "image"}


def live_engine_camera(backend: str, source: Any) -> bool:
    kind = source.kind if hasattr(source, "kind") else (source or {}).get("kind")
    return backend == "chromium_fake_capture" and kind in LIVE_KINDS


Other = tuple[str, str | None, list[Mode] | None] | tuple[str, str | None, list[Mode] | None, dict[str, Any] | None]


def phone_camera_rotation(facing: str | None, display: int) -> int:
    """How far Chrome on Android turns a phone camera's frames, clockwise (VideoCaptureCamera.getCameraRotation): the
    sensor's mounting, 270 at the front and 90 at the back as phones have them, plus the screen's angle, mirrored at
    the back. In portrait (angle 0) the frames come turned, a 640x480 mode's as 480x640; in landscape not at all."""
    return (270 + display) % 360 if facing == "user" else (90 + 360 - display) % 360


def file_cameras_switch(
    file: str,
    label: str,
    facing: str | None,
    others: Iterable[Other] = (),
    formats: list[Mode] | None = None,
    photo: dict[str, Any] | None = None,
    display: int | None = None,
) -> str:
    """--lds-file-cameras (Chromium patch 0065): the rendered file under the device's label, its USB model apart as
    Chrome keeps it (the page reads "name (model)" either way; the model is also the group id), with the device's
    `formats` ([[width, height, fps], ...], patch 0067) and ImageCapture state (`photo`, patch 0096), then the
    device's `others` (name, facing, formats[, photo]) playing the same file; 16 at most, as the patch takes.
    `display`: a phone's screen angle, its cameras' frames turned as Chrome on Android turns them (patch 0110)."""

    def one(
        name: str, way: str | None, modes: list[Mode] | None, state: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        m = MODEL_SUFFIX.match(name)
        cam: dict[str, Any] = {"file": file, "name": m[1], "model": m[2]} if m else {"file": file, "name": name}
        if way in {"user", "environment"}:
            cam["facing"] = way
        if modes:
            cam["formats"] = [[int(w), int(h), float(fps)] for w, h, fps in modes][:32]
        if state:
            cam["photo"] = state
        if display is not None and (turn := phone_camera_rotation(way, display)):
            cam["rotation"] = turn
        return cam

    cams = [one(label, facing, formats, photo), *(one(*o) for o in others if o[0] and o[0] != label)][:16]
    return "--lds-file-cameras=" + base64.b64encode(json.dumps(cams, ensure_ascii=False).encode()).decode()


class _Feed:
    """A running ffmpeg process plus its latest preview frame."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.frame: bytes | None = None
        self.frames = 0
        self.changed = asyncio.Condition()
        self.paused = False
        self.task: asyncio.Task[None] | None = None
        self.ring: VideoRing | None = None  # a live engine camera's


class CameraVirtualizationManager:
    def __init__(self, c: Any, helper: Any | None) -> None:
        self.c = c
        self.helper = helper
        self.dir = ensure_private_dir(c.settings.data_dir / "cameras")
        self.feeds: dict[str, _Feed] = {}
        self.ffmpeg = ffmpeg_tool()
        self._sources: dict[str, tuple[str, float] | None] = {}  # camera -> (source file, mtime) it shows
        self._watcher: asyncio.Task[None] | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    # ---- CRUD -----------------------------------------------------------------------------
    async def create(self, body: CameraBody, actor: str) -> Camera:
        self._check_backend(body)
        cam = Camera(
            name=body.name,
            os_label=body.os_label or body.name[:31],
            backend=body.backend,
            source=body.source.model_dump(mode="json"),
            settings=body.settings.model_dump(mode="json"),
            compatibility=self._compat(body.backend),
        )
        async with self.c.db.session() as s:
            s.add(cam)
            await s.commit()
        await self.c.audit.record(
            "camera.create",
            actor=actor,
            target_type="camera",
            target_id=cam.id,
            details={"name": cam.name, "backend": cam.backend},
        )
        self.c.bus.publish("camera.created", id=cam.id)
        return cam

    def _check_backend(self, body: CameraBody) -> None:
        if body.backend in {"v4l2loopback", "host_device"} and not sys.platform.startswith("linux"):
            raise LdsError(  # host_device passes a V4L2 device (/dev/videoN) through: Linux's too
                "platform_unsupported",
                f"{body.backend} cameras exist on Linux only",
                hint="use chromium_fake_capture (the engine's file camera, on every OS)",
            )
        if body.backend == "host_device" and body.source.kind != "v4l2_device":
            raise LdsError("bad_camera", "host_device cameras use source kind v4l2_device (the OS camera itself)")

    @staticmethod
    def _compat(backend: str) -> dict[str, Any]:
        return {
            "v4l2loopback": {
                "os_device_name": "custom (card_label)",
                "browser_label": "OS device name after permission is granted",
                "real_mediastream": True,
                "android_bridge": "webcamN",
                "visibility": "every profile of this OS user can enumerate the device; the bound "
                "profile prefers it by default",
            },
            "chromium_fake_capture": {
                "os_device_name": "none: the engine plays the rendered file (no root, no driver, every OS)",
                "browser_label": "the camera's name on LDS builds (Chromium patch 0065, WebKit 0056); "
                "fake_device_0 on other Chromium builds",
                "real_mediastream": True,
                "android_bridge": None,
                "visibility": "only the bound profile; this machine's cameras stay hidden (LDS builds: its "
                "microphones stay; other builds' fake device replaces them too)",
            },
            "host_device": {
                "os_device_name": "the physical device's own",
                "real_mediastream": True,
                "android_bridge": "webcamN",
            },
        }[backend]

    async def get(self, camera_id: str) -> Camera:
        async with self.c.db.session() as s:
            cam: Camera | None = await s.get(Camera, camera_id)
        if cam is None:
            raise NotFound("camera", camera_id)
        return cam

    async def list(self) -> builtins.list[Camera]:
        async with self.c.db.session() as s:
            return list((await s.scalars(select(Camera).order_by(Camera.name))).all())

    async def update(self, camera_id: str, body: CameraBody, actor: str) -> Camera:
        self._check_backend(body)
        cam = await self.get(camera_id)
        old = CameraSettings.model_validate(cam.settings)
        # Same device (backend, name, size): the running camera switches to the new picture in place.
        live = cam.status in {"running", "ready"} and (
            cam.backend == body.backend
            and cam.os_label == (body.os_label or body.name[:31])
            and (old.width, old.height) == (body.settings.width, body.settings.height)
            and live_engine_camera(cam.backend, cam.source) == live_engine_camera(body.backend, body.source)
        )
        running = cam.status == "running" and not live
        if running:
            await self.stop(camera_id, actor)
        async with self.c.db.session() as s:
            row = await s.get(Camera, camera_id)
            assert row is not None
            row.name, row.os_label, row.backend = body.name, body.os_label or body.name[:31], body.backend
            row.source, row.settings = body.source.model_dump(mode="json"), body.settings.model_dump(mode="json")
            row.compatibility = self._compat(body.backend)
            await s.commit()
        await self.c.audit.record("camera.update", actor=actor, target_type="camera", target_id=camera_id)
        if live:
            await self.apply_live(camera_id)
        elif running:
            await self.start(camera_id, actor)
        return await self.get(camera_id)

    def _body(self, cam: Camera) -> CameraBody:
        return CameraBody(
            name=cam.name,
            os_label=cam.os_label,
            backend=cam.backend,  # type: ignore[arg-type]
            source=cam.source,  # type: ignore[arg-type]
            settings=cam.settings,  # type: ignore[arg-type]
        )

    async def apply_live(self, camera_id: str) -> bool:
        """Switch a running camera to its current source and settings; its device stays, so a browser using
        it keeps the camera (a few frames repeat while ffmpeg restarts)."""
        async with self._locks.setdefault(camera_id, asyncio.Lock()):  # one switch at a time per camera
            return await self._apply_live(camera_id)

    async def _apply_live(self, camera_id: str) -> bool:
        cam = await self.get(camera_id)
        body = self._body(cam)
        self._remember_source(camera_id, body)
        if cam.backend == "chromium_fake_capture" and cam.status == "ready":
            await self._render_fake(cam.id, body)  # Chromium reads it at the next getUserMedia
            return True
        feed = self.feeds.get(camera_id)
        if feed is not None and feed.ring is not None:  # a live engine camera: a new feeder, the same ring
            self.feeds.pop(camera_id, None)
            await self._terminate(feed)
            feed.ring.set_fps(body.settings.fps)
            await self._spawn_ring(cam.id, body, feed.ring)
            self.c.bus.publish("camera.updated", id=camera_id)
            return True
        if cam.backend != "v4l2loopback" or feed is None or not cam.device_path:
            return False
        self.feeds.pop(camera_id, None)  # the old pump must not release the device
        await self._terminate(feed)
        try:
            await self._spawn_v4l2(cam.id, body, cam.device_path)
        except LdsError:
            await self._release_device(camera_id)
            await self._set(camera_id, status="error", pid=None)
            raise
        self.c.bus.publish("camera.updated", id=camera_id)
        return True

    async def source_changed(self, path: str) -> builtins.list[str]:
        """A media file was replaced: cameras showing it switch to the new content."""
        applied = []
        for cam in await self.list():
            showing = (cam.source or {}).get("path") == path and cam.status in {"running", "ready"}
            if showing and await self.apply_live(cam.id):
                applied.append(cam.name)
        return applied

    def _watch_source(self, camera_id: str, body: CameraBody) -> None:
        """A camera about to play its source: a file or photo that exists, followed from now on (_watch_sources)."""
        if body.source.kind in {"file", "image"} and not Path(str(body.source.path)).is_file():
            raise LdsError("source_missing", f"source file {body.source.path} does not exist")
        self._remember_source(camera_id, body)

    def _remember_source(self, camera_id: str, body: CameraBody) -> None:
        path = body.source.path if body.source.kind in {"file", "image"} else None
        try:
            self._sources[camera_id] = (str(path), Path(str(path)).stat().st_mtime) if path else None
        except OSError:
            self._sources[camera_id] = None

    async def _watch_sources(self) -> None:
        """Edited in place (another program saved over the photo): follow the file."""
        while True:
            await asyncio.sleep(1)
            for camera_id, known in list(self._sources.items()):
                if known is None:
                    continue
                async with self._locks.setdefault(camera_id, asyncio.Lock()):
                    known = self._sources.get(camera_id)  # an explicit switch may have just applied it
                    try:
                        changed = known is not None and Path(known[0]).stat().st_mtime != known[1]
                    except OSError:
                        continue
                    if changed:
                        try:
                            await self._apply_live(camera_id)
                        except LdsError as e:
                            log.warning("camera_live_update_failed", camera=camera_id, error=e.message)

    async def delete(self, camera_id: str, actor: str) -> None:
        async with self.c.db.session() as s:
            users = (await s.scalars(select(Profile.name).where(Profile.camera_id == camera_id))).all()
            users += (await s.scalars(select(AndroidInstance.name).where(AndroidInstance.camera_id == camera_id))).all()
        if users:
            raise Conflict(f"camera is bound to: {', '.join(users[:5])}", hint="unbind it first")
        await self.stop(camera_id, actor)
        async with self.c.db.session() as s:
            row = await s.get(Camera, camera_id)
            if row is not None:
                await s.delete(row)
                await s.commit()
        shutil.rmtree(self.dir / camera_id, ignore_errors=True)
        await self.c.audit.record("camera.delete", actor=actor, target_type="camera", target_id=camera_id)
        self.c.bus.publish("camera.deleted", id=camera_id)

    async def _set(self, camera_id: str, **fields: Any) -> None:
        async with self.c.db.session() as s:
            row = await s.get(Camera, camera_id)
            if row is not None:
                for k, v in fields.items():
                    setattr(row, k, v)
                await s.commit()
        self.c.bus.publish("camera.status", id=camera_id, status=fields.get("status"))

    # ---- lifecycle ------------------------------------------------------------------------
    def _need_ffmpeg(self) -> str:
        if not self.ffmpeg:
            raise LdsError("ffmpeg_missing", "ffmpeg is not installed", hint=FFMPEG_HINT)
        return self.ffmpeg

    async def start(self, camera_id: str, actor: str = "system") -> Camera:
        cam = await self.get(camera_id)
        body = CameraBody(
            name=cam.name,
            os_label=cam.os_label,
            backend=cam.backend,  # type: ignore[arg-type]
            source=cam.source,
            settings=cam.settings,
        )  # type: ignore[arg-type]
        if cam.status == "running" and camera_id in self.feeds:
            return cam
        self._watch_source(camera_id, body)
        if live_engine_camera(cam.backend, body.source):
            await self._start_ring(cam.id, body)
        elif cam.backend == "chromium_fake_capture":
            out = await self._render_fake(camera_id, body)
            await self._set(camera_id, status="ready", device_path=str(out), pid=None)
        elif cam.backend == "host_device":
            if not Path(str(body.source.device)).exists():
                raise LdsError("device_missing", f"{body.source.device} does not exist")
            await self._set(camera_id, status="ready", device_path=body.source.device, pid=None)
        else:
            await self._start_v4l2(cam, body)
        await self.c.audit.record("camera.start", actor=actor, target_type="camera", target_id=camera_id)
        return await self.get(camera_id)

    async def _render_fake(self, camera_id: str, body: CameraBody) -> Path:
        out = ensure_private_dir(self.dir / camera_id) / "feed.mjpeg"
        tmp = out.with_suffix(".tmp.mjpeg")
        argv = pipeline.mjpeg_file_command(self._need_ffmpeg(), body.source, body.settings, str(tmp))
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _out, err = await proc.communicate()
        if proc.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise LdsError("ffmpeg_failed", err.decode(errors="replace")[-500:])
        tmp.replace(out)
        return out

    async def _start_v4l2(self, cam: Camera, body: CameraBody) -> None:
        if self.helper is None or not self.helper.exists():
            raise LdsError(
                "helper_unavailable",
                "v4l2loopback cameras are created by lds-helper (not running)",
                status=503,
                hint="start lds-helper, or use the chromium_fake_capture backend",
            )
        self._need_ffmpeg()  # before creating a device nothing would feed
        dev = await self.helper.call(
            "v4l2.add", {"label": cam.os_label, "max_width": body.settings.width, "max_height": body.settings.height}
        )
        device = dev["device"]
        try:
            await self._spawn_v4l2(cam.id, body, device)
        except BaseException:
            await self.helper.call("v4l2.remove", {"device": device})
            raise

    async def _exec(self, camera_id: str, argv: builtins.list[str]) -> asyncio.subprocess.Process:
        logf = (ensure_private_dir(self.dir / camera_id) / "ffmpeg.log").open("ab")
        try:
            return await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=logf,
                start_new_session=True,
            )
        finally:
            logf.close()

    async def _start_ring(self, camera_id: str, body: CameraBody) -> None:
        """A live engine camera: ffmpeg's frames into a ring the engine reads (Chromium 0069, WebKit 0064), black
        until the first frame."""
        ffmpeg, s = self._need_ffmpeg(), body.settings
        proc = await asyncio.create_subprocess_exec(
            *pipeline.black_frame_command(ffmpeg, s), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        black, err = await proc.communicate()
        if proc.returncode != 0:
            raise LdsError("ffmpeg_failed", err.decode(errors="replace")[-500:])
        ring = VideoRing(ensure_private_dir(self.dir / camera_id) / "feed.ring", s.width, s.height, s.fps, black)
        try:
            await self._spawn_ring(camera_id, body, ring)
        except BaseException:
            ring.close()
            raise

    async def _spawn_ring(self, camera_id: str, body: CameraBody, ring: VideoRing) -> None:
        """Returns at the stream's first frame, or after 5 s (a received stream waits for its sender); raises if
        ffmpeg exits before any frame (a wrong address)."""
        argv = pipeline.live_command(self._need_ffmpeg(), body.source, body.settings)
        feed = _Feed(await self._exec(camera_id, argv))
        feed.ring = ring
        feed.task = asyncio.create_task(self._ring_loop(camera_id, feed, argv))
        self.feeds[camera_id] = feed
        for _ in range(100):
            if feed.frames or feed.proc.returncode is not None:
                break
            await asyncio.sleep(0.05)
        if feed.proc.returncode is not None and not feed.frames:
            self.feeds.pop(camera_id, None)
            feed.task.cancel()
            tail = (self.dir / camera_id / "ffmpeg.log").read_text(errors="replace", encoding="utf-8")[-500:]
            raise LdsError("ffmpeg_failed", f"ffmpeg exited: {tail}")
        path = self.dir / camera_id / "feed.ring"
        await self._set(camera_id, status="running", device_path=str(path), pid=feed.proc.pid)

    async def _ring_loop(self, camera_id: str, feed: _Feed, argv: builtins.list[str]) -> None:
        """A stream that ends or drops (the sender stopped, the network) leaves the camera on its last picture, as a
        frozen webcam, while LDS connects again every 2 s."""
        while True:
            await self._read_frames(feed)
            await asyncio.sleep(2)
            if self.feeds.get(camera_id) is not feed:
                return
            log.info("camera_stream_reconnect", camera=camera_id)
            feed.proc = await self._exec(camera_id, argv)

    async def _read_frames(self, feed: _Feed) -> None:
        assert feed.proc.stdout is not None
        buf = bytearray()
        try:
            while chunk := await feed.proc.stdout.read(65536):
                buf += chunk
                for frame in pipeline.split_jpegs(buf):
                    if feed.ring is not None:
                        feed.ring.write(frame)
                    feed.frame = frame
                    feed.frames += 1
                    async with feed.changed:
                        feed.changed.notify_all()
        finally:
            await feed.proc.wait()

    async def _spawn_v4l2(self, camera_id: str, body: CameraBody, device: str) -> None:
        """ffmpeg writing the picture into `device`; returns once frames flow (raises if ffmpeg dies)."""
        argv = pipeline.v4l2_command(self._need_ffmpeg(), body.source, body.settings, device)
        feed = _Feed(proc := await self._exec(camera_id, argv))
        feed.task = asyncio.create_task(self._pump(camera_id, feed))
        self.feeds[camera_id] = feed
        # ffmpeg must deliver frames before Chromium opens the device (it rejects an empty loopback)
        for _ in range(100):
            if feed.frames or proc.returncode is not None:
                break
            await asyncio.sleep(0.05)
        if proc.returncode is not None:
            self.feeds.pop(camera_id, None)
            tail = (self.dir / camera_id / "ffmpeg.log").read_text(errors="replace", encoding="utf-8")[-500:]
            raise LdsError("ffmpeg_failed", f"ffmpeg exited: {tail}")
        await self._set(camera_id, status="running", device_path=device, pid=proc.pid)

    async def _pump(self, camera_id: str, feed: _Feed) -> None:
        try:
            await self._read_frames(feed)
        finally:
            if self.feeds.get(camera_id) is feed:  # died on its own
                self.feeds.pop(camera_id, None)
                await self._release_device(camera_id)
                await self._set(camera_id, status="error", pid=None)
                self.c.bus.publish("camera.error", id=camera_id, message="ffmpeg exited")

    async def _release_device(self, camera_id: str) -> None:
        cam = await self.get(camera_id)
        if cam.backend == "v4l2loopback" and cam.device_path and self.helper is not None:
            for _ in range(20):  # Chromium may still hold the device for a moment
                try:
                    await self.helper.call("v4l2.remove", {"device": cam.device_path})
                    break
                except LdsError as e:
                    if "Busy" not in e.message and "EBUSY" not in e.message and "16" not in e.message:
                        log.warning("v4l2_remove_failed", camera=camera_id, error=e.message)
                        break
                    await asyncio.sleep(0.25)

    @staticmethod
    async def _terminate(feed: _Feed) -> None:
        """A feeder writes JPEGs into LDS's pipe or a loopback device, nothing to flush: killed at once (macOS's ffmpeg
        7.1.1 ignores SIGTERM; SIGKILL also ends a paused one), before any await, so a cancelled stop still ends it."""
        if feed.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                feed.proc.kill()
        if feed.task:
            feed.task.cancel()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(feed.proc.wait(), 5)

    async def stop(self, camera_id: str, actor: str = "system") -> Camera:
        feed = self.feeds.pop(camera_id, None)
        self._sources.pop(camera_id, None)
        if feed is not None:
            await self._terminate(feed)
            if feed.ring is not None:
                feed.ring.close()
            await self._release_device(camera_id)
        cam = await self.get(camera_id)
        if cam.status != "stopped":
            await self._set(
                camera_id,
                status="stopped",
                pid=None,
                device_path=cam.device_path if cam.backend != "v4l2loopback" else None,
            )
            await self.c.audit.record("camera.stop", actor=actor, target_type="camera", target_id=camera_id)
        return await self.get(camera_id)

    async def pause(self, camera_id: str, paused: bool) -> Camera:
        feed = self.feeds.get(camera_id)
        if feed is None or feed.proc.returncode is not None:
            raise Conflict("camera is not running")
        proc = psutil.Process(feed.proc.pid)  # SIGSTOP and SIGCONT; Windows has neither
        (proc.suspend if paused else proc.resume)()
        feed.paused = paused
        await self._set(camera_id, status="paused" if paused else "running")
        return await self.get(camera_id)

    async def frames(self, camera_id: str) -> Any:
        """Async iterator of preview JPEG frames (for multipart MJPEG responses)."""
        feed = self.feeds.get(camera_id)
        if feed is None:
            raise Conflict("camera is not running")
        last = -1
        while self.feeds.get(camera_id) is feed:
            if feed.frames != last and feed.frame is not None:
                last = feed.frames
                yield feed.frame
            async with feed.changed:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(feed.changed.wait(), 2)

    # ---- profiles -------------------------------------------------------------------------
    async def backend_of(self, camera_id: str) -> str | None:
        try:
            return (await self.get(camera_id)).backend
        except NotFound:
            return None

    async def chromium_flags(
        self,
        profile: Profile,
        *,
        file_cameras: bool = False,
        facing: str | None = None,
        label: str | None = None,
        others: Iterable[Other] = (),
        formats: builtins.list[Mode] | None = None,
        live: bool = False,
        photo: dict[str, Any] | None = None,
        display: int | None = None,
    ) -> builtins.list[str]:
        """`file_cameras`: the build has patch 0065, whose file camera has the camera's name (`label`, else its
        os_label), the device's `formats` (0067) and ImageCapture state (`photo`, 0096) and leaves the microphones
        alone, and the device's `others`
        cameras play the same file; else
        Chromium's fake device (fake_device_0, and it replaces every microphone). `live`: the build has 0069, which
        plays a stream camera's ring."""
        cam = await self.get(str(profile.camera_id))
        if cam.backend == "chromium_fake_capture":
            async with self._locks.setdefault(cam.id, asyncio.Lock()):  # not while release() stops its ring
                cam = await self.get(cam.id)
                ringed = str(cam.device_path or "").endswith(".ring") and cam.id in self.feeds
                if file_cameras and live and (cam.source or {}).get("kind") in RING_FILE_KINDS and not ringed:
                    # media_devices-5: a file or photo plays through 0069's ring as a stream does, so an edit of the
                    # camera (apply_live) reaches a page's running track; Chromium read a rendered clip only at
                    # getUserMedia
                    self._watch_source(cam.id, body := self._body(cam))
                    await self._start_ring(cam.id, body)
                    cam = await self.get(cam.id)
                elif cam.status not in {"ready", "running", "paused"} or not cam.device_path:
                    cam = await self.start(cam.id)
            device = str(cam.device_path)
            if device.endswith(".ring") and not (file_cameras and live):
                if (cam.source or {}).get("kind") not in RING_FILE_KINDS:
                    raise LdsError(
                        "camera_live_unsupported",
                        f"camera {cam.name} shows a live stream, which this Chromium build cannot play",
                        status=422,
                        hint="an LDS Chromium build with patch 0069 (camera_live)",
                    )
                device = str(await self._render_fake(cam.id, self._body(cam)))  # its clip, as before 0069
            if file_cameras:
                return [file_cameras_switch(device, label or cam.os_label, facing, others, formats, photo, display)]
            return ["--use-fake-device-for-media-stream", f"--use-file-for-fake-video-capture={device}"]
        if cam.backend == "v4l2loopback" and cam.status not in {"running", "paused"}:
            cam = await self.start(cam.id)
        return []

    async def release(self, camera_id: str) -> None:
        """A profile's browser exited: a file or photo ring (chromium_flags) stops with the last profile using it, its
        ffmpeg would keep a core busy; the next launch feeds it again."""
        async with self._locks.setdefault(camera_id, asyncio.Lock()):
            feed = self.feeds.get(camera_id)
            if feed is None or feed.ring is None:
                return
            async with self.c.db.session() as s:
                cam = await s.get(Camera, camera_id)
                users = (await s.scalars(select(Profile.id).where(
                    Profile.camera_id == camera_id, Profile.status.in_(["VALIDATING", "QUEUED", "STARTING", "RUNNING"])
                ))).all()  # fmt: skip
            if cam is not None and (cam.source or {}).get("kind") in RING_FILE_KINDS and not users:
                await self.stop(camera_id)

    async def os_label(self, profile: Profile) -> str | None:
        """The name pages see for the profile's v4l2loopback or engine file camera (the facing is told by it), or
        None."""
        cam = await self.get(str(profile.camera_id))
        return cam.os_label if cam.backend in {"v4l2loopback", "chromium_fake_capture"} else None

    async def video_devices(self, profile: Profile) -> builtins.list[str]:
        """The V4L2 devices the profile's Chromium lists (patch 0050): its v4l2loopback or host camera's, once
        started (chromium_flags starts it); none for a fake-capture camera, which replaces V4L2."""
        cam = await self.get(str(profile.camera_id))
        return [cam.device_path] if cam.backend in {"v4l2loopback", "host_device"} and cam.device_path else []

    async def profile_prefs(self, profile: Profile) -> dict[str, Any]:
        """Make the bound camera the profile's preferred one (chrome://settings/content/camera).

        Chromium ranks video devices by a stable id = descriptor.GetNameAndModel(), i.e. the device name
        (plus a USB model id for physical cameras), not by /dev path.
        """
        cam = await self.get(str(profile.camera_id))
        name = cam.os_label if cam.backend == "v4l2loopback" else (cam.last_check or {}).get("browser_label")
        if cam.backend in {"v4l2loopback", "host_device"} and name:
            return {"media": {"video_input": {"user_preference_ranking": [name]}}}
        return {}

    async def frame(self, source: MediaSource, settings: CameraSettings, stage: str) -> bytes:
        """One JPEG for the camera editor, of a source and settings not saved yet (pipeline.frame_command)."""
        if source.kind in {"file", "image"} and not Path(str(source.path)).is_file():
            raise LdsError("source_missing", f"source file {source.path} does not exist")
        argv = pipeline.frame_command(self._need_ffmpeg(), source, settings, stage)
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:  # a received stream waits for its sender, a pulled one may hang
            out, err = await asyncio.wait_for(proc.communicate(), 20)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise LdsError(
                "source_silent", "no picture from the source in 20 s", status=422,
                hint="for a stream LDS receives, start sending from the program first",
            ) from None  # fmt: skip
        if proc.returncode != 0 or not out:
            raise LdsError("ffmpeg_failed", err.decode(errors="replace")[-500:] or "no picture", status=422)
        return out

    # ---- checks -----------------------------------------------------------------------------
    async def check(self, camera_id: str) -> dict[str, Any]:
        """Open the camera in a throwaway headless Chromium and report what MediaDevices really sees."""
        from lds.diagnostics.browser import DiagnosticsExtension
        from lds.runtime.browser.manager import HOST_RESOLVER_RULES  # here: that module imports this one
        from lds.runtime.host import RuntimeHost
        from lds.runtime.spec import RuntimeSpec

        cam = await self.get(camera_id)
        if cam.backend == "v4l2loopback" and cam.status not in {"running", "paused"}:
            raise Conflict("start the camera first")
        if cam.backend != "v4l2loopback" and cam.status not in {"ready", "running", "paused"}:
            cam = await self.start(camera_id)
        build = await self.c.browsers.resolve_build(Profile())  # a verified LDS build, as a new profile gets
        if build is None or discovery.refusal(build.lds_patch):
            raise LdsError("no_browser", NO_BUILD, status=422, hint=NO_BUILD_HINT)
        args = (
            ["--use-fake-device-for-media-stream", f"--use-file-for-fake-video-capture={cam.device_path}"]
            if cam.backend == "chromium_fake_capture"
            else []
        )
        if str(cam.device_path).endswith(".ring"):  # a live camera: the build's own file camera (0065, 0069)
            if "camera_live" not in (build.lds_patch or {}).get("features", []):
                raise LdsError("camera_live_unsupported", "this Chromium build cannot play a live camera", status=422,
                               hint="an LDS Chromium build with patch 0069 (camera_live)")  # fmt: skip
            args = [file_cameras_switch(str(cam.device_path), cam.os_label, None)]
        # a local page on this host's network: no background requests, and no name resolved (EXCLUDE: the page's own)
        args += ["--disable-background-networking", "--disable-component-update", HOST_RESOLVER_RULES]
        prefs = (
            {"media": {"video_input": {"user_preference_ranking": [cam.os_label]}}}
            if cam.backend == "v4l2loopback"
            else {}
        )
        with tempfile.TemporaryDirectory(prefix="lds-camcheck-", dir=self.c.browsers.run_dir) as d:
            for sub in ("ud", "logs", "home"):
                Path(d, sub).mkdir()
            spec = RuntimeSpec(
                profile_id=f"camcheck-{camera_id}",
                chrome_path=build.path,
                args=args,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": f"{d}/home", "TMPDIR": d},
                user_data_dir=f"{d}/ud",
                lock_path=f"{d}/lock",
                log_dir=f"{d}/logs",
                socket_path=f"{d}/s.sock",
                status_path=f"{d}/status.json",
                environment={},
                permissions={"camera": "granted"},
                prefs=prefs,
                headless=True,
            )
            host = RuntimeHost(spec, install_signal_handlers=False)
            ext = DiagnosticsExtension()
            host.extensions = [ext]
            task = asyncio.create_task(host.run())
            try:
                for _ in range(300):
                    if host.state == "running" or task.done():
                        break
                    await asyncio.sleep(0.1)
                if host.state != "running":
                    raise LdsError("check_failed", "Chromium did not start for the camera check")
                report = await ext.run({"camera": True, "timeout": 30})
            finally:
                host.stop_event.set()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(task, 20)
        media = report.get("media") or {}
        track = media.get("track") or {}
        settings = track.get("settings") or {}
        want = cam.settings
        result = {
            "browser_label": track.get("label"),
            "os_label": cam.os_label if cam.backend == "v4l2loopback" else None,
            "internal_name": cam.name,
            "settings": settings,
            "capabilities": track.get("capabilities"),
            "measured_fps": media.get("measuredFps"),
            "video_size": media.get("videoSize"),
            "devices_before_permission": media.get("devicesBeforePermission"),
            "devices_after_permission": media.get("devicesAfterPermission"),
            "track_state_after_stop": media.get("trackStateAfterStop"),
            "matches": {
                "resolution": settings.get("width") == want.get("width")
                and settings.get("height") == want.get("height"),
                "fps_within_20pct": bool(media.get("measuredFps"))
                and abs(float(media["measuredFps"]) - float(want.get("fps", 30))) <= 0.2 * float(want.get("fps", 30)),
                "label": track.get("label") == cam.os_label if cam.backend == "v4l2loopback" else None,
                "released": media.get("trackStateAfterStop") == "ended",
            },
            "errors": report.get("errors"),
        }
        await self._set(camera_id, last_check=result)
        return result

    # ---- reports ----------------------------------------------------------------------------
    async def capabilities(self) -> builtins.list[dict[str, Any]]:
        helper_ok = False
        if self.helper is not None and self.helper.exists():
            with contextlib.suppress(LdsError):
                helper_ok = bool((await self.helper.call("ping", timeout=5))["features"].get("v4l2loopback"))
        ff = bool(self.ffmpeg)
        return [
            cap(
                "camera.v4l2loopback",
                "AVAILABLE"
                if helper_ok and ff
                else ("PLATFORM UNSUPPORTED" if not sys.platform.startswith("linux") else "UNAVAILABLE"),
                "v4l2loopback via lds-helper + ffmpeg",
                "" if helper_ok and ff else ("ffmpeg missing" if not ff else "lds-helper or v4l2loopback missing"),
            ),
            cap(
                "camera.chromium_fake_capture",
                "AVAILABLE" if ff else "UNAVAILABLE",
                "the engine plays an MJPEG file: LDS Chromium --lds-file-cameras (patch 0065), else "
                "--use-file-for-fake-video-capture",
                "" if ff else "ffmpeg missing",
            ),
            cap(
                "camera.host_device",
                "AVAILABLE" if sys.platform.startswith("linux") else "PLATFORM UNSUPPORTED",
                "physical V4L2 camera passed through",
                "" if sys.platform.startswith("linux") else "V4L2 exists on Linux only",
            ),
            cap(
                "camera.custom_os_name",
                "AVAILABLE" if helper_ok else "UNAVAILABLE",
                "v4l2loopback card_label",
                "" if helper_ok else "needs v4l2loopback",
            ),
        ]

    async def summary(self) -> dict[str, Any]:
        cams = await self.list()
        return {"total": len(cams), "running": sum(1 for c in cams if c.status in {"running", "paused"})}

    async def start_service(self) -> None:
        """Cameras do not outlive the server (ffmpeg feeds its preview to it): settle stale states."""
        self._watcher = asyncio.create_task(self._watch_sources())
        for cam in await self.list():
            if cam.status in {"running", "paused"}:
                if cam.pid:
                    with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                        psutil.Process(cam.pid).kill()  # SIGKILL; Windows: TerminateProcess
                await self._release_device(cam.id)
                await self._set(cam.id, status="stopped", pid=None, device_path=None)

    async def stop_service(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
        for camera_id in list(self.feeds):
            await self.stop(camera_id)
