"""Fonts and screen in the LDS Chromium build, through real profiles: Chrome on Windows' system fonts
(font: menu, status-bar, small-caption Segoe UI 12px, system-ui Segoe UI; patch 0033's --lds-system-fonts),
one screen whatever this host's monitors and the device's several (patch 0041's screen_single and
--lds-screens), the screen's angle at the start and the rotate command (--lds-screen-rotation,
Emulation.updateScreen through POST /profiles/{id}/screen/rotation). Needs a build installed by
native/chromium/build.sh with those features (LDS_NATIVE_CHROME selects it); runs as a regular user."""

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from lds.runtime import control
from tests.conftest import NATIVE_CHROME
from tests.integration.test_native_screen_window import MANIFEST, identity, port, run, settled  # noqa: F401

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FEATURES = set(MANIFEST.get("features", []))
pytestmark = [pytest.mark.chromium]
SCREEN = "[screen.width, screen.height, screen.orientation.type, screen.orientation.angle, screen.isExtended]"
KEYWORDS = (
    "Object.fromEntries(['caption', 'icon', 'menu', 'message-box', 'small-caption', 'status-bar'].map((k) => {"
    " const s = document.createElement('span'); document.body.append(s); s.style.font = k;"
    " const c = getComputedStyle(s); const v = [c.fontFamily.replace(/\"/g, ''), c.fontSize]; s.remove(); return [k, v];"
    " }))"
)
FRAME_SCREEN = ("new Promise((r) => { addEventListener('message', (e) => r(e.data), {once: true});"
                " document.getElementById('f').contentWindow.postMessage(0, '*') })")  # fmt: skip


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


async def start(api, container, env: dict[str, Any], permissions: dict[str, str] | None = None):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for a Mac's GPU
    env = {"webgl": "swiftshader", **env}
    body = {"name": "fonts-screen", "environment": env, "browser_build_id": builds[str(NATIVE.resolve())]["id"],
            "permissions": permissions or {}}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    return p, container.browsers.socket_path(p["id"])


@pytest.mark.skipif("system_fonts" not in FEATURES, reason="no LDS Chromium build with system_fonts (0033)")
async def test_a_windows_identity_has_chrome_on_windows_system_fonts(api, container, port):  # noqa: F811
    screen = {"screen": {"width": 1920, "height": 1080}, "viewport": {"width": 1920, "height": 960}}
    p, sock = await start(api, container, {**identity("windows"), **screen})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        fonts = await run(sock, KEYWORDS)
        for k in ("menu", "small-caption", "status-bar"):
            assert fonts[k] == ["Segoe UI", "12px"], (k, fonts)
        assert fonts["caption"] == ["Arial", "16px"] and fonts["icon"] == ["Arial", "16px"], fonts
        system = "(() => { const s = document.createElement('span'); s.style.font = '16px system-ui';"
        system += " document.body.append(s); const f = getComputedStyle(s).fontFamily; s.remove(); return f; })()"
        assert await run(sock, system) == "system-ui"  # resolved inside the engine: the width probe below decides
        widths = "(() => { const c = document.createElement('canvas').getContext('2d'); const w = (f) => {"
        widths += " c.font = '72px ' + f; return c.measureText('mmmmmmmmmmlli').width; };"
        widths += " return [w('system-ui'), w('\"Segoe UI\"'), w('serif')]; })()"
        ui, segoe, serif = await run(sock, widths)
        assert ui == segoe, (ui, segoe, serif)  # system-ui is Segoe UI (live run: it was serif's width)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif(not {"screen_single", "screens", "screen_rotation"} <= FEATURES,
                    reason="no LDS Chromium build with screen_single, screens and screen_rotation (0041)")  # fmt: skip
async def test_one_screen_the_devices_several_and_a_turn(api, container, port):  # noqa: F811
    phone = {"screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 839}, "mobile": True,
             "device_scale_factor": 2.625}  # fmt: skip
    p, sock = await start(api, container, {**identity("android"), **phone}, {"window-management": "granted"})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        assert await run(sock, SCREEN) == [412, 915, "portrait-primary", 0, False]
        detail = "getScreenDetails().then((d) => [d.screens.length, d.screens[0].isPrimary])"
        assert await run(sock, detail, gesture=True) == [1, True]
        await run(sock, "window.turns = 0; screen.orientation.onchange = () => window.turns++;"
                        " window.changes = 0; screen.onchange = () => window.changes++")
        assert (await api.post(f"/profiles/{p['id']}/screen/rotation", json={"angle": 90})).json() == {"angle": 90}
        turned = await settled(sock, SCREEN, lambda s: s[3] == 90)
        assert turned == [915, 412, "landscape-primary", 90, False], turned
        # the view turned too, below the browser's bars as before (lvh was 468 on a 412 px high screen)
        seen = await settled(sock, "[innerWidth, innerHeight, turns, changes, units().lvh]", lambda s: s[2] == 1)
        assert seen[0] == 915 and seen[1] < 412 and seen[3] >= 1 and seen[4] <= 412, seen
        # a child frame in another process turns with the page (it kept 412x915 at 0)
        assert await settled(sock, FRAME_SCREEN, lambda s: s[3] == 90) == [915, 412, "landscape-primary", 90]
        assert (await api.post(f"/profiles/{p['id']}/screen/rotation", json={"angle": 0})).status_code == 200
        assert (await settled(sock, SCREEN, lambda s: s[3] == 0))[:4] == [412, 915, "portrait-primary", 0]
        assert await settled(sock, FRAME_SCREEN, lambda s: s[3] == 0) == [412, 915, "portrait-primary", 0]
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
    two = [
        {"rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}, "avail": {"x": 0, "y": 0, "width": 1920,
         "height": 1032}, "primary": True, "current": True},
        {"rect": {"x": 1920, "y": 0, "width": 1280, "height": 1024}, "avail": {"x": 1920, "y": 0, "width": 1280,
         "height": 976}, "device_scale_factor": 1.25, "label": "DELL P1917S"},
    ]  # fmt: skip
    desk = {"screen": {"width": 1920, "height": 1080}, "viewport": {"width": 1920, "height": 960}, "screens": two}
    p, sock = await start(api, container, {**identity("windows"), **desk}, {"window-management": "granted"})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        assert (await run(sock, SCREEN))[4] is True
        many = "getScreenDetails().then((d) => d.screens.map((s) => [s.left, s.width, s.devicePixelRatio, s.label,"
        many += " s.isPrimary, s === d.currentScreen]))"
        seen = await run(sock, many, gesture=True)
        assert seen == [[0, 1920, 1, "", True, True], [1920, 1280, 1.25, "DELL P1917S", False, False]], seen
        # a desktop's screen does not turn: the command is a phone's
        assert (await api.post(f"/profiles/{p['id']}/screen/rotation", json={"angle": 90})).status_code == 409
        await asyncio.sleep(0)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
