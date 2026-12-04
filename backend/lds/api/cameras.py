from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import Response, StreamingResponse

from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.schemas.camera import CameraBody, CameraOut, CameraSettings, MediaSource
from lds.schemas.environment import Strict

router = APIRouter(prefix="/cameras", tags=["cameras"])


def mgr(c: Any) -> Any:
    m = c.extras.get("cameras")
    if m is None:
        raise LdsError("unavailable", "camera subsystem is not available", status=503)
    return m


@router.get("")
async def list_cameras(c: C, _u: User) -> list[CameraOut]:
    return [CameraOut.model_validate(x) for x in await mgr(c).list()]


@router.post("", status_code=201)
async def create_camera(body: CameraBody, c: C, u: User) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).create(body, u.name))


@router.get("/{camera_id}")
async def get_camera(camera_id: str, c: C, _u: User) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).get(camera_id))


@router.put("/{camera_id}")
async def update_camera(camera_id: str, body: CameraBody, c: C, u: User) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).update(camera_id, body, u.name))


@router.delete("/{camera_id}")
async def delete_camera(camera_id: str, c: C, u: User) -> dict[str, bool]:
    await mgr(c).delete(camera_id, u.name)
    return {"ok": True}


@router.post("/{camera_id}/start")
async def start_camera(camera_id: str, c: C, u: User) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).start(camera_id, u.name))


@router.post("/{camera_id}/stop")
async def stop_camera(camera_id: str, c: C, u: User) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).stop(camera_id, u.name))


@router.post("/{camera_id}/pause")
async def pause_camera(camera_id: str, c: C, _u: User, paused: bool = True) -> CameraOut:
    return CameraOut.model_validate(await mgr(c).pause(camera_id, paused))


@router.post("/{camera_id}/check")
async def check_camera(camera_id: str, c: C, _u: User) -> dict[str, Any]:
    result: dict[str, Any] = await mgr(c).check(camera_id)
    return result


@router.get("/{camera_id}/capabilities")
async def camera_capabilities(camera_id: str, c: C, _u: User) -> dict[str, Any]:
    """What a real browser reported for this camera at the last check (run POST /check to refresh)."""
    cam = await mgr(c).get(camera_id)
    return {
        "camera_id": cam.id,
        "backend": cam.backend,
        "declared": cam.settings,
        "compatibility": cam.compatibility,
        "observed": cam.last_check,
    }


class FrameBody(Strict):
    source: MediaSource
    settings: CameraSettings
    stage: Literal["source", "camera"] = "camera"


@router.post("/frame")
async def frame(body: FrameBody, c: C, _u: User) -> Response:
    """One JPEG of a source and settings not saved yet: the source as the frame gets it, for the editor to place, or
    the camera's frame (what pages get)."""
    return Response(await mgr(c).frame(body.source, body.settings, body.stage), media_type="image/jpeg")


@router.get("/{camera_id}/preview.mjpeg")
async def preview(camera_id: str, c: C, _u: User) -> StreamingResponse:
    frames = mgr(c).frames(camera_id)

    async def body() -> AsyncIterator[bytes]:
        async for frame in frames:
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(frame)).encode()
                + b"\r\n\r\n"
                + frame
                + b"\r\n"
            )

    return StreamingResponse(body(), media_type="multipart/x-mixed-replace; boundary=frame")


@router.get("/{camera_id}/preview.jpg")
async def snapshot(camera_id: str, c: C, _u: User) -> Response:
    feed = mgr(c).feeds.get(camera_id)
    if feed is None or feed.frame is None:
        raise LdsError("not_running", "camera has no frame yet", status=409)
    return Response(feed.frame, media_type="image/jpeg")
