"""Real LDS Chromium: a profile with a password runs on its opened data, which is sealed again when
it stops and after its runtime is killed; the data a page stored survives both. The identifying switches (noise
seed, GPU identity) are on no command line of the browser's process tree on a build with switches_file, yet reach
every process. A frame rate limit reaches the page. Run as a regular user (DEVELOPMENT.md)."""

import asyncio
import contextlib
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

from lds.platform.process import still_running
from lds.runtime import control
from lds.runtime.browser.discovery import lds_patch_info
from tests.conftest import NATIVE_CHROME, chromium_or_skip

pytestmark = pytest.mark.chromium

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
PASSWORD = "correct horse battery"
MARKER = "lds-q1-local-storage-marker"


def features() -> set[str]:
    return set((lds_patch_info(NATIVE) or {}).get("features", [])) if NATIVE.is_file() else set()


@pytest.fixture(autouse=True)
def _need_chromium():
    chromium_or_skip()


@pytest.fixture
def settings(settings):
    if NATIVE.is_file():
        settings.chromium_path = NATIVE
    return settings


class _Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>q1</title>q1"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a: object) -> None:
        pass


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


async def call(container, pid, method, **params):
    return await control.call(container.browsers.socket_path(pid), method, params, timeout=60)


async def start(api, pid, password=PASSWORD):
    r = await api.post(f"/profiles/{pid}/start", params={"wait": True}, json={"password": password})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text


async def settled(api, pid):
    for _ in range(300):
        got = (await api.get(f"/profiles/{pid}")).json()
        if got["status"] not in {"RUNNING", "STOPPING"}:
            return got
        await asyncio.sleep(0.1)
    raise AssertionError("the profile did not settle")


def at_rest(paths):
    return paths.sealed.is_file() and not paths.user_data.exists() and not paths.unsealed.exists()


async def stored(container, pid, site):
    assert (await call(container, pid, "navigate", url=site))["ok"]
    return await call(container, pid, "evaluate", expression="localStorage.getItem('q1')")


async def test_password_profile_runs_on_opened_data_and_is_sealed_after_stop_and_kill(api, container, site):
    p = (await api.post("/profiles", json={"name": "q1", "environment": {"webgl": "swiftshader"}})).json()
    paths = container.profiles.paths(p["id"])
    assert (await api.post(f"/profiles/{p['id']}/password", json={"new_password": PASSWORD})).status_code == 200
    assert at_rest(paths)
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True}, json={"password": "wrong password"})
    assert r.status_code == 403 and at_rest(paths)

    await start(api, p["id"])
    assert paths.unsealed.exists() and paths.user_data.is_dir()
    assert (await call(container, p["id"], "navigate", url=site))["ok"]
    await call(container, p["id"], "evaluate", expression=f"localStorage.setItem('q1', '{MARKER}')")
    assert (await api.post(f"/profiles/{p['id']}/stop")).status_code == 200
    assert (await settled(api, p["id"]))["status"] == "STOPPED" and at_rest(paths)
    assert MARKER.encode() not in paths.sealed.read_bytes()

    await start(api, p["id"])
    assert await stored(container, p["id"], site) == MARKER
    # the runtime and its browser die without a stop (OOM killer, kill -9): the server seals what is left
    browser = psutil.Process((await call(container, p["id"], "status"))["browser_pid"])
    host, tree = browser.parent(), [browser, *browser.children(recursive=True)]
    for proc in tree:  # kill -9 of the browser's process group, on every OS
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.kill()
    still_running(tree, 10)
    host.kill()
    got = await settled(api, p["id"])
    assert got["status"] == "CRASHED" and at_rest(paths), got
    await start(api, p["id"])
    assert await stored(container, p["id"], site) == MARKER
    # only the runtime host dies (OOM killer): its browser is still shutting down when the server sees the exit
    browser = psutil.Process((await call(container, p["id"], "status"))["browser_pid"])
    browser.parent().kill()
    got = await settled(api, p["id"])
    assert got["status"] == "CRASHED" and at_rest(paths) and not browser.is_running(), got
    await start(api, p["id"])
    assert await stored(container, p["id"], site) == MARKER
    await api.post(f"/profiles/{p['id']}/stop")
    await settled(api, p["id"])
    assert at_rest(paths)


RENDERER = "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)"
WEBGL = """(() => { const g = document.createElement('canvas').getContext('webgl');
  const d = g.getExtension('WEBGL_debug_renderer_info');
  return {renderer: g.getParameter(d.UNMASKED_RENDERER_WEBGL), textures: g.getParameter(g.MAX_TEXTURE_SIZE)} })()"""


@pytest.mark.skipif("switches_file" not in features(), reason="this build lacks switches_file")
async def test_identifying_switches_are_on_no_command_line(api, container):
    """A new profile (profile noise) with a device GPU identity and WebGL caps on a build with switches_file."""
    env = {
        "webgl": "swiftshader",
        "webgl_caps": {"webgl2": False, "limits": {"MAX_TEXTURE_SIZE": 4096}},
        "webgl_identity": {"mode": "device", "unmasked_vendor": "Google Inc. (NVIDIA)", "unmasked_renderer": RENDERER},
    }
    p = (await api.post("/profiles", json={"name": "q2", "environment": env})).json()
    seed = p["environment"]["noise_seed"]
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    assert any(i["code"] == "switches_file" for i in r.json()["validation"]["issues"])
    browser = psutil.Process((await call(container, p["id"], "status"))["browser_pid"])
    tree = [browser, *browser.children(recursive=True)]
    cmdlines = []
    for proc in tree:
        with contextlib.suppress(psutil.NoSuchProcess):
            cmdlines.append(" ".join(proc.cmdline()))
    assert len(cmdlines) >= 3 and not [c for c in cmdlines if seed in c or "--lds-webgl-identity" in c], cmdlines
    switches_file = next(a for a in browser.cmdline() if a.startswith("--lds-switches-file="))
    assert not Path(switches_file.partition("=")[2]).exists()  # read at start, then removed
    status = await call(container, p["id"], "status")
    assert {"lds-farbling-seed", "lds-webgl-identity", "lds-webgl-caps"} <= set(status["emulation"]["switches_file"])
    # what the renderer and the GPU process apply came from the file: the device's strings, the caps' limit
    got = await call(container, p["id"], "evaluate", expression=WEBGL)
    assert got == {"renderer": RENDERER, "textures": 4096}, got
    await api.post(f"/profiles/{p['id']}/stop")


RAF = """new Promise((done) => { const t = []; const tick = (now) => { t.push(now); if (t.length < 31)
  requestAnimationFrame(tick); else done(t.slice(1).map((v, i) => v - t[i]).sort((a, b) => a - b)[15]); };
  requestAnimationFrame(tick); })"""


@pytest.mark.skipif("max_fps" not in features(), reason="this build lacks max_fps")
async def test_frame_rate_limit_reaches_the_page(api, container):
    """A profile with max_fps 10 gets animation frames about 100 ms apart (median of 30); without it, the host's."""
    got = {}
    for name, env in (("limited", {"max_fps": 10}), ("host", {})):
        p = (await api.post("/profiles", json={"name": name, "environment": env})).json()
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        assert r.status_code == 200, r.text
        got[name] = await call(container, p["id"], "evaluate", expression=RAF)
        await api.post(f"/profiles/{p['id']}/stop")
    assert 95 <= got["limited"] <= 210 and got["host"] < 50, got
