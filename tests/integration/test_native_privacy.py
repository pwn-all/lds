"""Privacy protections of a profile (environment.py: webrtc_policy "off", battery, netinfo, webgpu,
strip_tracking_params, global_privacy_control, do_not_track) in the LDS Chromium build.

Patch 0009 (--lds-battery-fixed, --lds-webrtc-off), patch 0010 (--lds-strip-tracking-params) and Chromium's own
switches are launched directly with Playwright; the last test runs a real LDS profile with every option, so the
switches, the Default/Preferences pref and the labels go through the LDS plumbing. Pages come from a local HTTP
server that *.test names resolve to (--host-resolver-rules). Needs a build installed by native/chromium/build.sh
(LDS_NATIVE_CHROME selects it); runs as a regular user (sandbox).
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from lds.runtime import control
from lds.services.consistency import host_has_global_ipv6  # bound before conftest pins it for validation tests
from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> set[str]:
    try:
        return set(json.loads(lds_build_json(NATIVE).read_text())["features"])
    except (OSError, ValueError, KeyError):
        return set()


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not {"battery_fixed", "webrtc_off", "strip_tracking_params"} <= _features(),
        reason="no LDS Chromium build with battery_fixed, webrtc_off and strip_tracking_params",
    ),
]

SEEN: list[dict] = []  # every request the server answered: host, path, privacy headers

PAGE = b"""<!doctype html><title>lds</title><body>
<a id="cross" href="http://b.test:PORT/landing?fbclid=IwAR1&utm_source=news&utm_medium=mail&q=kept&gclid=">x</a>
<a id="same" href="/landing?fbclid=same-site">s</a>
<form id="post" method="post" action="http://b.test:PORT/posted?fbclid=post"></form>
</body>"""
WORKER = b"""onmessage = async () => { await fetch('/from-worker');
  postMessage({gpc: navigator.globalPrivacyControl, ect: navigator.connection.effectiveType,
               rtt: navigator.connection.rtt, downlink: navigator.connection.downlink}); };"""


class _Handler(BaseHTTPRequestHandler):
    def _serve(self) -> None:
        url = urlsplit(self.path)
        SEEN.append(
            {
                "host": self.headers.get("Host", "").split(":")[0],
                "path": self.path,
                **{h: self.headers.get(h) for h in ("Sec-GPC", "DNT", "ECT", "RTT", "Downlink")},
            }
        )
        if url.path == "/r":  # /r?to=URL redirects there
            self.send_response(302)
            self.send_header("Location", parse_qs(url.query)["to"][0])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body, kind = (WORKER, "text/javascript") if url.path == "/w.js" else (PAGE, "text/html")
        body = body.replace(b"PORT", str(self.server.server_port).encode())
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if url.path == "/cch":  # Critical-CH for a hint not sent by default: Chromium restarts the navigation once
            self.send_header("Accept-CH", "Sec-CH-UA-Platform-Version")
            self.send_header("Critical-CH", "Sec-CH-UA-Platform-Version")
        else:
            self.send_header("Accept-CH", "ECT, RTT, Downlink")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _serve

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


async def launch(pw, *args: str, env: dict[str, str] | None = None):
    return await pw.chromium.launch(
        executable_path=str(NATIVE),
        headless=True,
        args=["--host-resolver-rules=MAP *.test 127.0.0.1", *SESSION_GPU_FLAGS, *args],
        env=env,
    )


async def run(port: int, js: str, *args: str, url: str = "http://localhost:{port}/", env=None):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await launch(pw, *args, env=env)
        try:
            page = await browser.new_page()
            await page.goto(url.format(port=port))
            return await page.evaluate(js)
        finally:
            await browser.close()


BATTERY = """async () => { const b = await navigator.getBattery();
  return [b.charging, b.chargingTime, String(b.dischargingTime), b.level]; }"""


@pytest.fixture
def fake_battery():
    """A private D-Bus bus whose UPower reports a discharging battery at 37 % (tests/support/fake_upower.py)."""
    chromium_or_skip()  # before any D-Bus setup: the root lane skips here
    python = "/usr/bin/python3"
    if not shutil.which("dbus-daemon") or subprocess.run([python, "-c", "import dbus, gi"]).returncode:
        pytest.skip("needs dbus-daemon and the system python3-dbus / python3-gi")
    short = tempfile.mkdtemp(dir="/tmp")  # a long --basetemp would exceed sun_path's 108 bytes
    bus = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1", f"--address=unix:path={short}/bus"],
        stdout=subprocess.PIPE,
        text=True,
    )
    address = bus.stdout.readline().strip()
    if not address.startswith("unix:"):
        bus.kill()
        shutil.rmtree(short)
        pytest.fail(f"dbus-daemon printed no address (exit {bus.wait()})")
    fake = Path(__file__).parents[1] / "support" / "fake_upower.py"
    upower = subprocess.Popen([python, "-I", str(fake), address, "37"], stdout=subprocess.PIPE, text=True)
    assert upower.stdout.readline().strip() == "ready"
    yield {**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": address}
    upower.kill()
    bus.kill()
    upower.wait()
    bus.wait()
    shutil.rmtree(short)


async def test_battery_fixed_hides_the_device_battery(port, fake_battery):
    chromium_or_skip()
    host = await run(port, BATTERY, env=fake_battery)
    if host != [False, float("inf"), "3600", 0.37]:
        pytest.skip(f"Chromium does not read the fake UPower here: {host}")
    # plugged in and full, the BatteryStatus() default, like Vanadium; the device service is never asked
    assert await run(port, BATTERY, "--lds-battery-fixed", env=fake_battery) == [True, 0, "Infinity", 1]


WEBRTC = """async () => {
  const f = document.body.appendChild(document.createElement('iframe'));
  return {page: [typeof RTCPeerConnection, typeof webkitRTCPeerConnection, 'RTCPeerConnection' in window],
          frame: [typeof f.contentWindow.RTCPeerConnection, typeof f.contentWindow.webkitRTCPeerConnection],
          kept: [typeof RTCSessionDescription, typeof RTCIceCandidate, typeof navigator.mediaDevices.getUserMedia]};
}"""


async def test_webrtc_off_removes_rtcpeerconnection(port):
    chromium_or_skip()
    on = await run(port, WEBRTC)
    assert on["page"] == ["function", "function", True] and on["frame"] == ["function", "function"]
    off = await run(port, WEBRTC, "--lds-webrtc-off")
    assert off == {"page": ["undefined", "undefined", False], "frame": ["undefined", "undefined"], "kept": on["kept"]}


async def navigations(port: int, *args: str) -> dict[str, list[str]]:
    """Where each kind of top-level navigation landed: the path the server saw on b.test."""
    from playwright.async_api import async_playwright

    out = {}
    async with async_playwright() as pw:
        browser = await launch(pw, *args)
        try:
            page = await browser.new_page()

            async def landed(action, host: str = "b.test") -> list[str]:
                SEEN.clear()
                async with page.expect_navigation():
                    await action()
                paths = [s["path"] for s in SEEN if s["host"] == host and s["path"] != "/favicon.ico"]
                return [*paths, urlsplit(page.url).query]

            b = f"http://b.test:{port}"
            out["typed"] = await landed(lambda: page.goto(f"{b}/landing?utm_campaign=x&msclkid=1&q=1"))
            await page.goto(f"http://a.test:{port}/")
            out["cross_link"] = await landed(lambda: page.click("#cross"))
            out["same_link"] = await landed(lambda: page.click("#same"))
            await page.goto(f"http://a.test:{port}/")
            out["post"] = await landed(lambda: page.evaluate("document.getElementById('post').submit()"))
            to = quote(f"{b}/x?gclid=abc&q=2", safe="")
            out["cross_redirect"] = await landed(lambda: page.goto(f"http://a.test:{port}/r?to={to}"))
            out["same_redirect"] = await landed(lambda: page.goto(f"{b}/r?to={to}"))
            # Client hints need a secure origin: 127.0.0.1 typed, localhost from a link on a.test
            cch = "/cch?fbclid=IwAR1&q=3"
            out["cch_typed"] = await landed(lambda: page.goto(f"http://127.0.0.1:{port}{cch}"), "127.0.0.1")
            await page.goto(f"http://a.test:{port}/")
            go = f"location.href = 'http://localhost:{port}{cch}'"
            out["cch_link"] = await landed(lambda: page.evaluate(go), "localhost")
            SEEN.clear()
            await page.evaluate(f"fetch('{b}/sub?fbclid=1', {{mode: 'no-cors'}})")
            out["subresource"] = [s["path"] for s in SEEN if s["path"].startswith("/sub")]
        finally:
            await browser.close()
    return out


async def test_tracking_parameters_are_stripped_from_top_level_navigations(port):
    chromium_or_skip()
    off = await navigations(port)
    assert off["typed"] == ["/landing?utm_campaign=x&msclkid=1&q=1", "utm_campaign=x&msclkid=1&q=1"]
    assert off["cch_typed"] == [*["/cch?fbclid=IwAR1&q=3"] * 2, "fbclid=IwAR1&q=3"]  # restarted once for Critical-CH
    res = await navigations(port, "--lds-strip-tracking-params")
    assert res["typed"] == ["/landing?q=1", "q=1"]  # no initiator: stripped before the request
    # from another site: click IDs and utm_* go, other and empty parameters stay
    assert res["cross_link"] == ["/landing?q=kept&gclid=", "q=kept&gclid="]
    assert res["same_link"] == ["/landing?fbclid=same-site", "fbclid=same-site"]  # same site: left alone
    assert res["post"] == ["/posted?fbclid=post", "fbclid=post"]  # GET only
    # a redirect from another site: the target never sees gclid and the page commits the stripped URL
    assert res["cross_redirect"] == ["/x?q=2", "q=2"]
    assert res["same_redirect"][1:] == ["/x?gclid=abc&q=2", "gclid=abc&q=2"]  # within one site: left alone
    assert res["subresource"] == ["/sub?fbclid=1"]  # only top-level navigations
    # a Critical-CH restart requests the stripped URL again, not the one the navigation started with
    assert res["cch_typed"] == ["/cch?q=3", "/cch?q=3", "q=3"]
    assert res["cch_link"] == ["/cch?q=3", "/cch?q=3", "q=3"]


async def test_webgpu_disabled_offers_no_adapter(port):
    chromium_or_skip()
    from playwright.async_api import async_playwright

    js = """async () => {
      const w = new Worker(URL.createObjectURL(new Blob(
        ['onmessage = async () => postMessage(String(await navigator.gpu.requestAdapter()))'])));
      const worker = await new Promise(r => { w.onmessage = e => r(e.data); w.postMessage(0); });
      return {gpu: typeof navigator.gpu, page: String(await navigator.gpu.requestAdapter()), worker};
    }"""
    out = []
    async with async_playwright() as pw:
        for args in ((), ("--disable-features=WebGPUService",)):
            browser = await launch(pw, *args)
            try:
                status = (await (await browser.new_browser_cdp_session()).send("SystemInfo.getInfo"))["gpu"]
                page = await browser.new_page()
                await page.goto(f"http://localhost:{port}/")
                out.append((status["featureStatus"]["webgpu"], await page.evaluate(js)))
            finally:
                await browser.close()
    assert out[0][0] != "disabled_off"
    # the GPU process refuses WebGPU (this host has no adapter either way: LDS's own flags never offer SwiftShader)
    assert out[1] == ("disabled_off", {"gpu": "object", "page": "null", "worker": "null"})


NETINFO = """async () => {
  const w = new Worker('/w.js');
  const worker = await new Promise(r => { w.onmessage = e => r(e.data); w.postMessage(0); });
  const c = navigator.connection;
  return {page: {ect: c.effectiveType, rtt: c.rtt, downlink: c.downlink}, worker, type: 'type' in c};
}"""


async def test_netinfo_reports_typical_4g(port):
    chromium_or_skip()
    SEEN.clear()
    res = await run(port, NETINFO, "--force-effective-connection-type=4G")
    for side in (res["page"], {k: res["worker"][k] for k in ("ect", "rtt", "downlink")}):
        # Chromium's typical 4G (175 ms, 1.6 Mbit/s) with its own rounding and +-10 % per-site noise
        assert side["ect"] == "4g" and side["rtt"] in (150, 200) and 1.4 <= side["downlink"] <= 1.8, res
    assert res["type"] is False  # type/downlinkMax are not exposed on desktop Linux
    hinted = [s for s in SEEN if s["ECT"]]
    assert hinted and all(s["ECT"] == "4g" and s["RTT"] in ("150", "200") for s in hinted), SEEN


async def test_gpc_header_and_api(port):
    chromium_or_skip()
    js = """async () => { const w = new Worker('/w.js');
      const worker = await new Promise(r => { w.onmessage = e => r(e.data); w.postMessage(0); });
      await fetch('/sub'); return [navigator.globalPrivacyControl, worker.gpc]; }"""
    SEEN.clear()
    assert await run(port, js) == [None, None]  # off: no API (undefined) and no header
    assert not [s for s in SEEN if s["Sec-GPC"]]
    SEEN.clear()
    assert await run(port, js, "--enable-features=GlobalPrivacyControlForce") == [True, True]
    paths = {s["path"]: s["Sec-GPC"] for s in SEEN}
    assert {paths[p] for p in ("/", "/w.js", "/from-worker", "/sub")} == {"1"}, SEEN


HOST_CANDIDATES = """async () => {
  const pc = new RTCPeerConnection();
  pc.createDataChannel('x');
  const found = [];
  pc.onicecandidate = e => { if (e.candidate && e.candidate.address) found.push(e.candidate.address); };
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise(r => { setTimeout(r, 5000);
    pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && r(); });
  pc.close();
  return found;
}"""


async def test_ip_family_ipv4_gathers_no_ipv6_webrtc_candidates(port):
    """The stock field trial LDS passes for ip_family ipv4 removes IPv6 from WebRTC on a dual-stack host."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig as Env

    chromium_or_skip()
    if not host_has_global_ipv6():
        pytest.skip("this host has no global IPv6 address")
    real = "--disable-features=WebRtcHideLocalIpsWithMdns"  # host candidates with addresses, not mDNS names
    auto = await run(port, HOST_CANDIDATES, real, *emulation.chromium_flags(Env(ip_family="auto")))
    ipv4 = await run(port, HOST_CANDIDATES, real, *emulation.chromium_flags(Env(ip_family="ipv4")))
    assert [a for a in auto if ":" in a] and [a for a in auto if ":" not in a], auto
    assert ipv4 and not [a for a in ipv4 if ":" in a], ipv4


async def test_privacy_options_through_an_lds_profile(api, container, port):
    """Every option set on a real profile: labels, switches, the DNT pref and what pages see."""
    chromium_or_skip()
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    build = builds[str(NATIVE.resolve())]
    env = {
        "webrtc_policy": "off",
        "battery": "fixed",
        "netinfo": "4g",
        "webgpu": "disabled",
        "strip_tracking_params": True,
        "global_privacy_control": True,
        "do_not_track": True,
    }
    p = (
        await api.post("/profiles", json={"name": "privacy", "environment": env, "browser_build_id": build["id"]})
    ).json()
    params = p["compatibility"]["params"]
    assert {params[k] for k in ("webrtc_policy", "battery", "strip_tracking_params")} == {"NATIVE (LDS patch)"}
    assert {params[k] for k in ("netinfo", "webgpu", "global_privacy_control", "do_not_track")} == {"NATIVE"}
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(p["id"])
        SEEN.clear()
        nav = await control.call(sock, "navigate", {"url": f"http://localhost:{port}/landing?fbclid=x&q=1"})
        assert nav["ok"]
        seen = await control.call(
            sock,
            "evaluate",
            {
                "expression": """(async () => {
          const b = await navigator.getBattery();
          return {dnt: navigator.doNotTrack, gpc: navigator.globalPrivacyControl, pc: typeof RTCPeerConnection,
                  battery: [b.charging, b.level], ect: navigator.connection.effectiveType,
                  rtt: navigator.connection.rtt, url: location.search};
        })()"""
            },
        )
        assert seen == {
            "dnt": "1",
            "gpc": True,
            "pc": "undefined",
            "battery": [True, 1],
            "ect": "4g",
            "rtt": seen["rtt"],
            "url": "?q=1",
        } and seen["rtt"] in (150, 200), seen
        first = next(s for s in SEEN if s["path"].startswith("/landing"))
        assert first["path"] == "/landing?q=1" and first["DNT"] == "1" and first["Sec-GPC"] == "1", SEEN
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_webrtc_off_is_not_relayed_or_forced_in_proxy_mode(api, container, lab):
    """A SOCKS5 network with UDP would turn on the UDP relay and narrow the policy: "off" keeps both off."""
    chromium_or_skip()
    await lab.start_socks5(udp=True)
    host, port_ = lab.endpoints["socks5"]
    proxy = {"host": host, "port": port_, "udp_associate": True}
    net = (await api.post("/networks", json={"name": "socks udp", "kind": "socks5", "proxy": proxy})).json()["id"]
    build = {b["path"]: b for b in (await api.get("/browser-builds")).json()}[str(NATIVE.resolve())]
    env = {"webrtc_policy": "off", "follow_exit": False}  # an unlocated lab proxy: its own place
    body = {"name": "off via proxy", "network_id": net, "browser_build_id": build["id"], "environment": env}
    p = (await api.post("/profiles", json=body)).json()
    assert "webrtc_off" in {i["code"] for i in p["validation"]["issues"]}
    assert "webrtc_forced" not in {i["code"] for i in p["validation"]["issues"]}
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--lds-webrtc-off" in spec.args and not spec.udp_relay
    assert spec.prefs["webrtc"] == {"ip_handling_policy": "disable_non_proxied_udp"}
