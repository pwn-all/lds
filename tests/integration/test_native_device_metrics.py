"""Device metrics, touch, media features and geolocation of a profile in the LDS Chromium build, with no DevTools
Emulation command sent for them (Project rule: values are launch switches, DevTools only throttles the CPU).

Patch 0012 (--lds-screen, --lds-viewport, --lds-mobile), patch 0013 (--lds-color-scheme, --lds-forced-colors,
--lds-geolocation) and Chromium's own --force-device-scale-factor, --touch-events, --blink-settings and
--force-prefers-reduced-motion, through real LDS profiles. The page embeds a cross-site iframe, which site isolation
puts in another renderer process (OOPIF): every value must be the same there. None of these values exist in workers
(no screen, matchMedia, maxTouchPoints or geolocation in WorkerGlobalScope). The live view of a phone, a Mac and a
default profile draws within seconds of the start (B3). Needs a build installed by
native/chromium/build.sh (LDS_NATIVE_CHROME selects it); runs as a regular user (sandbox).
"""

import asyncio
import contextlib
import itertools
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.core.errors import LdsError
from lds.runtime import control
from tests.conftest import NATIVE_CHROME, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
NEEDED = {"screen", "viewport", "color_scheme", "forced_colors", "geolocation", "keep_focused"}


def _features() -> set[str]:
    try:
        return set(json.loads(lds_build_json(NATIVE).read_text())["features"])
    except (OSError, ValueError, KeyError):
        return set()


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(not _features() >= NEEDED, reason=f"no LDS Chromium build with {sorted(NEEDED)}"),
]

HINTS: dict[str, dict] = {}  # path -> the media-feature client hints the request carried

PAGE = b"""<!doctype html><meta name="viewport" content="width=device-width"><title>lds</title>
<iframe id="f" src="http://localhost:PORT/frame"></iframe>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        HINTS[self.path] = {h: self.headers.get(h) for h in ("Sec-CH-Prefers-Color-Scheme", "Sec-CH-Prefers-Reduced-Motion")}
        body = b"<p>frame</p>" if self.path.startswith("/frame") else PAGE
        body = body.replace(b"PORT", str(self.server.server_port).encode())
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-CH", "Sec-CH-Prefers-Color-Scheme, Sec-CH-Prefers-Reduced-Motion")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


PROBE = """(() => { const mm = q => matchMedia(q).matches; return {
  screen: [screen.width, screen.height, screen.availWidth, screen.availHeight, screen.availLeft, screen.availTop],
  window: [outerWidth, outerHeight, screenX, screenY], inner: [innerWidth, innerHeight], dpr: devicePixelRatio,
  touch: [navigator.maxTouchPoints, 'ontouchstart' in window, mm('(pointer: coarse)'), mm('(hover: none)'),
          mm('(any-pointer: fine)'), mm('(any-hover: hover)')],
  media: [mm('(prefers-color-scheme: dark)'), mm('(prefers-reduced-motion: reduce)'), mm('(forced-colors: active)')],
  orientation: screen.orientation.type, mobile: ['orientation' in window, innerWidth - document.documentElement.clientWidth],
  deviceWidth: mm(`(device-width: ${screen.width}px)`) }; })()"""
GEO = """new Promise(r => navigator.geolocation.getCurrentPosition(
  p => r([p.coords.latitude, p.coords.longitude, p.coords.accuracy]), e => r('error ' + e.code), {timeout: 10000}))"""


async def start(api, container, env, permissions=None, **extra):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    build = builds[str(NATIVE.resolve())]
    body = {"name": "metrics", "environment": env, "browser_build_id": build["id"], "permissions": permissions or {},
            **extra}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    return p, container.browsers.socket_path(p["id"])


async def frames(sock, url, expression=PROBE):
    """Navigate, then the probe in the page and in its cross-site iframe (an OOPIF, its own target)."""
    assert (await control.call(sock, "navigate", {"url": url}))["ok"]
    for _ in range(40):
        infos = (await control.call(sock, "cdp", {"method": "Target.getTargets"}))["targetInfos"]
        iframe = next((t for t in infos if t["type"] == "iframe" and "/frame" in t["url"]), None)
        if iframe:
            break
        await asyncio.sleep(0.25)
    assert iframe, infos  # site isolation: localhost in a 127.0.0.1 page is another site
    page = await control.call(sock, "evaluate", {"expression": expression})
    frame = await control.call(sock, "evaluate", {"target_id": iframe["targetId"], "expression": expression})
    return page, frame


async def settled(sock, expression, want, tries=40):
    """The value once the browser's resize reached the page (visual properties arrive asynchronously)."""
    for _ in range(tries):
        if (seen := await control.call(sock, "evaluate", {"expression": expression})) == want:
            break
        await asyncio.sleep(0.25)
    return seen


def no_devtools_emulation(rt):
    sent = [m for m in {**rt["emulation"]["applied"], **rt["emulation"]["errors"]} if m.startswith("Emulation.")]
    assert sent == [], rt["emulation"]  # LDS sent no Emulation command at all (no CPU throttling set here)


@contextlib.asynccontextmanager
async def relay(live_server, container, profile_id):
    """A DevTools client on the authenticated automation relay (/cdp): send(method, params, session) -> result."""
    import websockets

    token = (container.settings.data_dir / "cli-token").read_text().strip()
    url = f"ws://{live_server}/api/v1/profiles/{profile_id}/cdp?token={token}"
    async with websockets.connect(url, max_size=None) as ws:
        ids = itertools.count(1)

        async def send(method, params=None, session=None):
            n = next(ids)
            await ws.send(json.dumps({"id": n, "method": method, "params": params or {},
                                      **({"sessionId": session} if session else {})}))  # fmt: skip
            while (msg := json.loads(await ws.recv())).get("id") != n:
                pass  # events
            assert "error" not in msg, msg
            return msg["result"]

        yield send


@pytest.mark.parametrize("mobile", [True, False], ids=["mobile", "desktop"])
async def test_date_field_theme_and_scrollbars_in_page_and_oopif(api, container, port, mobile):
    chromium_or_skip()
    env = {"mobile": mobile, "device_scale_factor": 1, "color_scheme": "light", "locale": "en-US"}
    p, sock = await start(api, container, env)
    try:
        probe = """(() => {
          const i = document.createElement('input'); i.type = 'date'; document.body.append(i)
          const s = getComputedStyle(i)
          const box = document.createElement('div'); box.style.cssText = 'width:100px;height:100px;overflow:scroll'
          document.body.append(box)
          const tick = type => { const c = document.createElement('input'); c.type = type
            document.body.append(c); return [c.offsetWidth, c.offsetHeight] }
          return {ticks: [...tick('checkbox'), ...tick('radio')], display: s.display, width: s.width, background: s.backgroundColor, box: s.boxSizing,
                  border: [s.borderLeftWidth, s.borderRightWidth],
                  padding: [s.paddingLeft, s.paddingRight],
                  scrollbar: box.offsetWidth - box.clientWidth}
        })()"""
        page, frame = await frames(sock, f"http://127.0.0.1:{port}/", probe)
        # Chromium 159 draws date fields with the multiple-fields rules on Android and desktop:
        # inline-block on a white field. The pixel width is the fields' text, so it follows the
        # profile's fonts and is not a constant. The frame has no doctype: in quirks mode its
        # used width includes the borders and padding the standards-mode page leaves out.
        def px(value: str) -> float:
            assert value.endswith("px"), value
            return float(value[:-2])

        for seen in (page, frame):
            assert seen["display"] == "inline-block" and seen["background"] == "rgb(255, 255, 255)", seen
            assert px(seen["width"]) > 0, seen
        if mobile:  # overlay scrollbars: no gutter in either frame
            assert page["scrollbar"] == frame["scrollbar"] == 0, (page, frame)
        else:  # the platform's classic scrollbar, the same width in the cross-site frame
            assert page["scrollbar"] == frame["scrollbar"] > 0, (page, frame)
        # Android's checkbox and radio button are 16 px, the desktop's 13 px
        assert page["ticks"] == frame["ticks"] == [16 if mobile else 13] * 4, (page, frame)
        assert page["box"] == "content-box" and frame["box"] == "border-box", (page, frame)
        extra = sum(px(part) for part in (*frame["border"], *frame["padding"]))
        assert abs(px(frame["width"]) - px(page["width"]) - extra) < 0.05, (page, frame)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_mobile_profile_values_are_native_in_page_and_oopif(api, container, port, live_server):
    chromium_or_skip()
    env = {"screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 860}, "mobile": True,
           "device_scale_factor": 2.625, "max_touch_points": 5, "color_scheme": "dark", "reduced_motion": "reduce",
           "forced_colors": "active", "geolocation": {"latitude": -23.55, "longitude": -46.63, "accuracy": 30},
           "keep_active": True}  # fmt: skip
    p, sock = await start(api, container, env, {"geolocation": "granted"}, automation={"cdp_enabled": True})
    params = p["compatibility"]["params"]
    for name in ("screen", "viewport", "color_scheme", "forced_colors", "geolocation", "keep_active"):
        assert params[name] == "NATIVE (LDS patch)", (name, params)
    for name in ("touch", "reduced_motion", "device_scale_factor"):
        assert params[name] == "NATIVE", (name, params)
    try:
        page, frame = await frames(sock, f"http://127.0.0.1:{port}/")
        want = {
            "screen": [412, 915, 412, 915, 0, 0],
            "window": [412, 915, 0, 0],  # a phone's window: its whole screen at 0,0 (patch 0041)
            "dpr": 2.625,
            "touch": [5, True, True, True, False, False],  # coarse pointer, no hover
            "media": [True, True, True],
            "orientation": "portrait-primary",
            "deviceWidth": True,
        }
        assert {k: page[k] for k in want} == want, page
        assert page["inner"] == [412, 860] and page["mobile"] == [True, 0], page  # overlay scrollbars
        assert {k: frame[k] for k in want} == want, frame  # the OOPIF, another renderer process
        assert frame["mobile"][0] is True, frame
        # the browser sends the same media features as client hints (a navigation after Accept-CH; Blink's own
        # subresource hint says light in forced colors, as in stock Chromium)
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/hint"}))["ok"]
        assert HINTS["/hint"] == {"Sec-CH-Prefers-Color-Scheme": "dark", "Sec-CH-Prefers-Reduced-Motion": "reduce"}
        assert await control.call(sock, "evaluate", {"expression": GEO}) == [-23.55, -46.63, 30]
        no_devtools_emulation((await api.get(f"/profiles/{p['id']}/runtime")).json())

        # a DevTools client (automation relay) that sets and clears its own overrides returns to the profile's values;
        # LDS's control socket itself refuses the Emulation domain
        with pytest.raises(LdsError, match="not allowed"):
            await control.call(sock, "cdp", {"method": "Emulation.clearGeolocationOverride"})
        target = (await api.get(f"/profiles/{p['id']}/runtime")).json()["pages"][0]["id"]
        async with relay(live_server, container, p["id"]) as send:
            sid = (await send("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
            await send("Emulation.setGeolocationOverride", {"latitude": 10, "longitude": 20, "accuracy": 5}, sid)
            await send("Emulation.setDeviceMetricsOverride", {"width": 800, "height": 600, "deviceScaleFactor": 1,
                                                              "mobile": False}, sid)  # fmt: skip
            assert await control.call(sock, "evaluate", {"expression": GEO}) == [10, 20, 5]
            assert await settled(sock, "[innerWidth, innerHeight]", [800, 600]) == [800, 600]
            for method in ("Emulation.clearGeolocationOverride", "Emulation.clearDeviceMetricsOverride"):
                await send(method, None, sid)
            assert await control.call(sock, "evaluate", {"expression": GEO}) == [-23.55, -46.63, 30]
            back = [412, 860, 412, 915, 0, True]
            expr = "[innerWidth, innerHeight, outerWidth, outerHeight, screenX, 'orientation' in window]"
            assert await settled(sock, expr, back) == back
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_desktop_profile_screen_and_viewport_are_native(api, container, port):
    chromium_or_skip()
    env = {"screen": {"width": 1920, "height": 1080}, "viewport": {"width": 1280, "height": 720},
           "color_scheme": "light", "forced_colors": "none", "reduced_motion": "no-preference"}  # fmt: skip
    p, sock = await start(api, container, env)
    try:
        page, frame = await frames(sock, f"http://127.0.0.1:{port}/")
        for seen in (page, frame):
            assert seen["screen"] == [1920, 1080, 1920, 1080, 0, 0], seen
            assert seen["media"] == [False, False, False] and seen["orientation"] == "landscape-primary", seen
            assert seen["mobile"][0] is False and seen["deviceWidth"] is True, seen
        assert page["inner"] == [1280, 720], page  # the view has the profile's size, the window keeps its own
        assert frame["window"] == page["window"], (page, frame)
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/hint"}))["ok"]
        light = {"Sec-CH-Prefers-Color-Scheme": "light", "Sec-CH-Prefers-Reduced-Motion": "no-preference"}
        assert HINTS["/hint"] == light, HINTS
        no_devtools_emulation((await api.get(f"/profiles/{p['id']}/runtime")).json())
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_geolocation_needs_the_permission_and_never_the_device(api, container, port):
    chromium_or_skip()
    env = {"geolocation": {"latitude": 48.85, "longitude": 2.35, "accuracy": 100}}
    p, sock = await start(api, container, env, {"geolocation": "denied"})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        assert await control.call(sock, "evaluate", {"expression": GEO}) == "error 1"  # PERMISSION_DENIED
        no_devtools_emulation((await api.get(f"/profiles/{p['id']}/runtime")).json())
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


@pytest.mark.parametrize(
    "env",
    [
        {"screen": {"width": 412, "height": 924}, "viewport": {"width": 411, "height": 724}, "mobile": True,
         "device_scale_factor": 2.625},  # a phone (B3: its WebUI toolbar held the whole window for 100 s)
        {"screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 752},
         "device_scale_factor": 2.0},  # a Retina Mac
        {},  # LDS's defaults
    ],
    ids=["phone", "mac", "default"],
)  # fmt: skip
async def test_the_live_view_draws_within_seconds_of_the_start(api, container, env):
    chromium_or_skip()
    p, sock = await start(api, container, env)
    try:
        t0 = asyncio.get_running_loop().time()
        reader, writer = await control.open_stream(sock, "screencast", {})
        try:
            while (msg := json.loads(await asyncio.wait_for(reader.readline(), 60)))["type"] != "frame":
                assert msg["type"] in ("started", "viewport"), msg  # the viewport precedes the first frame
        finally:
            writer.close()
        assert asyncio.get_running_loop().time() - t0 < 30  # 0.2-3 s here; the bug: ~100 s after the start
    finally:
        await api.post(f"/profiles/{p['id']}/stop")
