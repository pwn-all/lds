"""Android devices (AVD instances): lifecycle, console controls, screen, input, apps."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, UploadFile, WebSocket
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask

from lds.api.deps import C, User, ws_principal
from lds.core.errors import LdsError
from lds.runtime.android import console as con
from lds.schemas.template import AndroidDeviceSpec

router = APIRouter(prefix="/devices", tags=["devices"])
MAX_APK = 512 * 1024 * 1024


def mgr(c: Any) -> Any:
    m = c.extras.get("android")
    if m is None:
        raise LdsError("unavailable", "Android subsystem is not available", status=503)
    return m


class DeviceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    template_id: str | None = None
    spec: AndroidDeviceSpec | None = None
    camera_id: str | None = None
    network_id: str | None = None


class InputBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["tap", "swipe", "text", "key", "rotate"]
    x: int = 0
    y: int = 0
    x2: int = 0
    y2: int = 0
    ms: int = 300
    text: str = ""
    key: str = ""
    quarter_turns: int = 1  # rotate: quarter turns clockwise from the current orientation


class Geo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    latitude: float
    longitude: float
    altitude: float | None = None


class Battery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capacity: int | None = None
    ac: bool | None = None
    status: str | None = None


class NetShaping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speed: str | None = None
    delay: str | None = None


class Sms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender: str = Field(alias="from")
    text: str


class Call(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = "call"
    number: str


class ControlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geo: Geo | None = None
    sensors: dict[str, list[float]] | None = None
    battery: Battery | None = None
    network: NetShaping | None = None
    sms: Sms | None = None
    call: Call | None = None


class SnapshotBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["list", "save", "load", "delete"] = "save"
    name: str | None = None


def out(inst: Any) -> dict[str, Any]:
    return {
        "id": inst.id,
        "name": inst.name,
        "avd_name": inst.avd_name,
        "system_image": inst.system_image,
        "config": inst.config,
        "status": inst.status,
        "status_reason": inst.status_reason,
        "console_port": inst.console_port,
        "adb_serial": f"emulator-{inst.console_port}" if inst.console_port else None,
        "camera_id": inst.camera_id,
        "network_id": inst.network_id,
        "created_at": inst.created_at,
        "last_started_at": inst.last_started_at,
        "isolation": "vm",
    }


@router.get("")
async def list_devices(c: C, _u: User) -> list[dict[str, Any]]:
    return [out(i) for i in await mgr(c).list()]


@router.get("/sdk")
async def sdk_status(c: C, _u: User) -> dict[str, Any]:
    result: dict[str, Any] = await mgr(c).status_report()
    return result


@router.post("", status_code=201)
async def create_device(body: DeviceBody, c: C, u: User) -> dict[str, Any]:
    spec = body.spec
    if spec is None:
        if not body.template_id:
            raise LdsError("bad_request", "give a template_id (android_avd backend) or a spec", status=422)
        doc = await c.templates.doc(body.template_id)
        if doc.backend != "android_avd" or doc.android is None:
            raise LdsError("bad_template", f"template {doc.id} is not an Android AVD template", status=422)
        spec = doc.android
    return out(await mgr(c).create(body.name, spec, u.name, camera_id=body.camera_id, network_id=body.network_id))


@router.get("/{device_id}")
async def get_device(device_id: str, c: C, _u: User) -> dict[str, Any]:
    inst = await mgr(c).get(device_id)
    data = out(inst)
    if inst.status == "running":
        with contextlib.suppress(LdsError):
            data["properties"] = await (await mgr(c).adb(device_id)).props()
    return data


@router.delete("/{device_id}")
async def delete_device(device_id: str, c: C, u: User) -> dict[str, bool]:
    await mgr(c).delete(device_id, u.name)
    return {"ok": True}


@router.post("/{device_id}/start")
async def start_device(device_id: str, c: C, u: User, wait: bool = False) -> dict[str, Any]:
    return out(await mgr(c).start(device_id, u.name, wait=wait))


@router.post("/{device_id}/stop")
async def stop_device(device_id: str, c: C, u: User) -> dict[str, Any]:
    return out(await mgr(c).stop(device_id, u.name))


@router.post("/{device_id}/snapshot")
async def snapshot(device_id: str, body: SnapshotBody, c: C, u: User) -> dict[str, Any]:
    res: dict[str, Any] = await mgr(c).snapshot(device_id, body.action, body.name)
    await c.audit.record(
        f"device.snapshot.{body.action}",
        actor=u.name,
        target_type="device",
        target_id=device_id,
        details={"name": body.name},
    )
    return res


async def apply_input(m: Any, device_id: str, adb: Any, body: InputBody) -> None:
    if body.type == "tap":
        await adb.tap(body.x, body.y)
    elif body.type == "swipe":
        await adb.swipe(body.x, body.y, body.x2, body.y2, body.ms)
    elif body.type == "text":
        await adb.text(body.text)
    elif body.type == "key":
        await adb.key(body.key)
    elif body.type == "rotate":
        await m.rotate(device_id, body.quarter_turns)


@router.post("/{device_id}/input")
async def device_input(device_id: str, body: InputBody, c: C, _u: User) -> dict[str, bool]:
    await apply_input(mgr(c), device_id, await mgr(c).adb(device_id), body)
    return {"ok": True}


@router.post("/{device_id}/control")
async def control(device_id: str, body: ControlBody, c: C, u: User) -> dict[str, Any]:
    """Emulator console features: GPS, sensors, battery, network shaping, simulated SMS and calls."""
    cmds: list[str] = []
    if body.geo:
        cmds.append(con.geo_fix(body.geo.longitude, body.geo.latitude, body.geo.altitude))
    for name, values in (body.sensors or {}).items():
        cmds.append(con.sensor_set(name, values))
    if body.battery:
        cmds += con.power(body.battery.capacity, body.battery.ac, body.battery.status)
    if body.network:
        cmds += con.network(body.network.speed, body.network.delay)
    if body.sms:
        cmds.append(con.sms(body.sms.sender, body.sms.text))
    if body.call:
        cmds.append(con.call(body.call.action, body.call.number))
    if not cmds:
        raise LdsError("bad_request", "nothing to apply", status=422)
    results = await mgr(c).console_commands(device_id, cmds)
    await c.audit.record(
        "device.control",
        actor=u.name,
        target_type="device",
        target_id=device_id,
        details={"commands": [x.split(" ", 2)[:2] for x in cmds]},
    )
    return {"applied": [x.split(" ", 2)[:2] for x in cmds], "output": results}


@router.get("/{device_id}/screen.png")
async def screen(device_id: str, c: C, _u: User) -> Response:
    return Response(await mgr(c).screenshot(device_id), media_type="image/png")


@router.get("/{device_id}/apps")
async def apps(device_id: str, c: C, _u: User, all_packages: bool = False) -> list[str]:
    result: list[str] = await (await mgr(c).adb(device_id)).packages(third_party=not all_packages)
    return result


@router.post("/{device_id}/apps", status_code=201)
async def install_app(device_id: str, file: UploadFile, c: C, u: User) -> dict[str, str]:
    adb = await mgr(c).adb(device_id)
    with tempfile.TemporaryDirectory(prefix="lds-apk-") as d:
        apk = Path(d) / "app.apk"
        size = 0
        with apk.open("wb") as f:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_APK:
                    raise LdsError("too_large", "APK larger than 512 MiB", status=413)
                f.write(chunk)
        with apk.open("rb") as f:
            if f.read(4) != b"PK\x03\x04":
                raise LdsError("bad_apk", "not an APK (zip) file")
        res = await adb.install(apk)
    await c.audit.record(
        "device.app.install", actor=u.name, target_type="device", target_id=device_id, details={"file": file.filename}
    )
    return {"result": res}


@router.delete("/{device_id}/apps/{package}")
async def uninstall_app(device_id: str, package: str, c: C, _u: User) -> dict[str, str]:
    return {"result": await (await mgr(c).adb(device_id)).uninstall(package)}


@router.post("/{device_id}/apps/{package}/{action}")
async def app_action(
    device_id: str, package: str, action: Literal["clear", "launch"], c: C, _u: User
) -> dict[str, str]:
    adb = await mgr(c).adb(device_id)
    return {"result": await (adb.clear(package) if action == "clear" else adb.launch(package))}


@router.get("/{device_id}/logcat")
async def logcat(device_id: str, c: C, _u: User, lines: int = 300) -> dict[str, str]:
    return {"log": await (await mgr(c).adb(device_id)).logcat(lines)}


@router.post("/{device_id}/record")
async def record(device_id: str, c: C, _u: User, seconds: int = 10) -> FileResponse:
    """WebM (VP9) of the device screen, 1-180 s, recorded by the emulator on the host."""
    dest = await mgr(c).record(device_id, seconds)
    return FileResponse(
        dest,
        media_type="video/webm",
        filename=f"{device_id[:8]}-screen.webm",
        background=BackgroundTask(shutil.rmtree, dest.parent, ignore_errors=True),
    )


@router.websocket("/{device_id}/screen")
async def screen_ws(ws: WebSocket, device_id: str) -> None:
    """Live screen (PNG frames as base64 JSON, ~3 fps) and input from the Android panel. A failed frame is reported
    as {"type": "error"}, a failed input as {"type": "input_error"}; the stream goes on until the client disconnects."""
    c = ws.app.state.container
    if await ws_principal(ws, c) is None:
        return
    await ws.accept()
    m = mgr(c)
    try:
        adb = await m.adb(device_id)
    except LdsError as e:
        await ws.send_text(json.dumps({"type": "error", "message": e.message}))
        await ws.close()
        return

    async def error(message: str, kind: str = "error") -> None:
        await ws.send_text(json.dumps({"type": kind, "message": message}))

    async def frames() -> None:
        while True:
            try:
                png = await m.screenshot(device_id)
            except LdsError as e:
                await error(e.message)
                await asyncio.sleep(2)
                continue
            await ws.send_text(json.dumps({"type": "frame", "format": "png", "data": base64.b64encode(png).decode()}))
            await asyncio.sleep(0.3)

    async def inputs() -> None:
        while True:
            raw = await ws.receive_text()
            try:
                await apply_input(m, device_id, adb, InputBody.model_validate_json(raw))
            except LdsError as e:
                await error(e.message, "input_error")
            except ValidationError as e:
                await error(f"bad input: {e.errors()[0]['msg']}", "input_error")

    tasks = [asyncio.create_task(frames()), asyncio.create_task(inputs())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)  # a disconnect ends a task with an exception
        with contextlib.suppress(Exception):
            await ws.close()
