"""README screenshots (docs/screenshots) on demo data, from a private LDS instance.

    sudo install -d -o lds -g lds /tmp/lds-shots
    sudo systemd-run --scope -p User=lds --uid=lds --gid=lds -p Delegate=yes -- env HOME=<lds's home> \
        PYTHONPATH=<repo copy>/backend <venv>/bin/python <repo copy>/tests/e2e/readme_screenshots.py --out /tmp/lds-shots

Run as a regular user (the Chromium sandbox), from a copy of the repository the user can read with the web UI built
in it (`npm run build` in frontend/), with a venv that has the dev and tls extras (docs/DEVELOPMENT.md); the systemd
scope with Delegate=yes gives the WebKit session its cgroup cpu.max quota (without it that row is UNSUPPORTED, as on
a host without delegation). A fresh Container in <out>/data behind uvicorn on a free 127.0.0.1 port, the LDS Chromium
build of LDS_CHROMIUM (default below), the LDS WebKitGTK prefix (`lds doctor`: webkit ok; LDS_WEBKIT_PREFIX may name
it) and curl_cffi (the 'tls' extra) for the WebKit session's TLS row. About 10 minutes. Every page is taken in the
light and the dark theme (<name>.png, <name>-dark.png), the profiles list also at a phone's width (-phone). PNGs go to
<out>/png (palette PNGs when Pillow is installed; otherwise `--optimize <out>/png` with an interpreter that has it);
copy them to docs/screenshots.

Demo data only: invented profile and network names, example.com/.net/.org hosts, documentation addresses. The
"Office HTTP proxy (EU)" network is a stub on this machine that answers every request itself: its exit IP
203.0.113.10, IPv6 2001:db8::10 and DNS resolver 203.0.113.53 (RFC 5737/3849) come from the stub and a demo GeoIP
database, so no real address or resolver of this host appears. Device Lab uses the hand-written snapshots of
tests/fixtures/devicelab (synthetic, not captures of real devices) and one real capture: the Device Capture page opened
in the LDS Chromium build on this machine (a headless test browser); the TLS row reads a local fingerprint echo.
Calibrations name the machine "lds-demo". Look at every picture before committing it: nothing of the host (its
addresses, name, user names) may show.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from lds.api.app import create_app
from lds.core.config import Settings
from lds.core.container import Container
from lds.devicelab import DeviceLab

CHROME = os.environ.get("LDS_CHROMIUM", "/opt/lds-chromium-158.0.8127.107/chrome")
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
VIEWPORT = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}
REPORT_HEIGHT = 1300
USER = "admin"

IP4, IP6, RESOLVER = "203.0.113.10", "2001:db8::10", "203.0.113.53"
ECHO_HOSTS = {"ip.example.net": IP4, "ip6.example.net": IP6}
BEACON_ZONE = ".dns.example.net"
TRACKERS = b"# demo block list\ntracker.example.org\nads.example.net\n"
DEMO_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Demo checkout</title>
<style>body{font:16px system-ui,sans-serif;max-width:40rem;margin:3rem auto;color:#1f2937}
label{display:block;margin:.8rem 0 .2rem}input{width:100%;padding:.4rem;font:inherit}
button{margin-top:1rem;padding:.5rem 1.2rem;font:inherit}small{color:#6b7280}</style></head><body>
<h1>Demo checkout</h1><p><small>A demo page served by the screenshot script's local stub
(shop.example.com).</small></p>
<label>Name</label><input value="Alex Example"><label>E-mail</label><input value="alex@example.org">
<label>Card</label><input value="4111 1111 1111 1111"><button>Pay</button>
<img src="http://pixel.tracker.example.org/p.gif" alt="" width="1" height="1">
<script src="http://ads.example.net/ad.js"></script></body></html>"""


class DemoExit:
    """A stand-in for a proxy and the internet behind it: an HTTP proxy on 127.0.0.1 that answers every request
    itself (the IP and IPv6 checks, the DNS beacon, a demo page) with documentation addresses. CONNECT to anything
    but port 80 or 8080 of an example.* host is refused, so nothing leaves this machine."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.port = 0
        self.seen: list[str] = []  # request lines, printed at the end: what the demo network was asked for

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            self.seen.append(line)
            method, target = line.split(" ")[:2]
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                if port not in {"80", "8080"} or not host.rstrip(".").endswith(
                    (".example.com", ".example.net", ".example.org")
                ):
                    w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    return
                w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
                self.seen.append("  " + head.split(b"\r\n", 1)[0].decode("latin-1"))
            w.write(self.answer(head))
            await w.drain()
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError):
            pass  # a client that went away or did not speak HTTP gets nothing
        finally:
            w.close()

    @staticmethod
    def answer(head: bytes) -> bytes:
        lines = head.decode("latin-1").split("\r\n")
        headers = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:] if x)}
        host = headers.get("host", "").rsplit(":", 1)[0].lower()
        if host in ECHO_HOSTS:
            body, kind = ECHO_HOSTS[host].encode(), "text/plain"
        elif host.endswith(BEACON_ZONE):
            body, kind = json.dumps([{"ip": RESOLVER}]).encode(), "application/json"
        else:
            body, kind = DEMO_PAGE.encode(), "text/html; charset=utf-8"
        return (
            f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
            "Access-Control-Allow-Origin: *\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
        ).encode() + body


def demo_geoip(path: Path) -> Path:
    """A City-shaped GeoIP database that places the stub's documentation addresses in Frankfurt."""
    from mmdb_writer import MMDBWriter
    from netaddr import IPSet

    w = MMDBWriter(ip_version=6, ipv4_compatible=True, database_type="LDS-Demo-City", languages=["en"],
                   description="LDS demo: documentation ranges only")  # fmt: skip
    w.insert_network(IPSet(["203.0.113.0/24", "2001:db8::/32"]), {
        "city": {"names": {"en": "Frankfurt am Main"}}, "country": {"iso_code": "DE", "names": {"en": "Germany"}},
        "subdivisions": [{"names": {"en": "Hesse"}}],
        "location": {"time_zone": "Europe/Berlin", "latitude": 50.11, "longitude": 8.68}})  # fmt: skip
    w.to_db_file(str(path))
    return path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def ok(r: httpx.Response, *codes: int) -> Any:
    assert r.status_code in (codes or (200, 201)), f"{r.request.method} {r.request.url}: {r.status_code} {r.text[:500]}"
    return r.json()


async def wait_job(api: httpx.AsyncClient, job_id: str, timeout: float) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = ok(await api.get(f"/jobs/{job_id}"))
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        await asyncio.sleep(2)
    raise TimeoutError(f"job {job_id} still running after {timeout} s")


class Shots:
    def __init__(self, page: Any, out: Path) -> None:
        self.page, self.out = page, out

    async def take(self, name: str, height: int | None = None) -> None:
        """A viewport screenshot in the light and the dark theme (<name>.png, <name>-dark.png); `height` makes the
        viewport taller for a page or dialog that does not fit."""
        size = self.page.viewport_size
        if height:
            await self.page.set_viewport_size({"width": size["width"], "height": height})
            await self.page.wait_for_timeout(300)
        await self.page.mouse.move(0, size["height"] * 3)  # no hover state in the picture
        for dark in (False, True):  # the class theme.ts sets; the pictured pages have no theme-reading charts
            await self.page.evaluate("d => document.documentElement.classList.toggle('dark', d)", dark)
            await self.page.wait_for_timeout(250)
            await self.page.screenshot(path=str(self.out / f"{name}{'-dark' if dark else ''}.png"))
        await self.page.evaluate("document.documentElement.classList.remove('dark')")
        if height:
            await self.page.set_viewport_size(size)
        print("shot", name, flush=True)

    async def phone(self, name: str) -> None:
        """The same page at a phone's width (<name>-phone.png, <name>-phone-dark.png)."""
        size = self.page.viewport_size
        await self.page.set_viewport_size(PHONE)
        await self.page.wait_for_timeout(600)
        await self.take(f"{name}-phone")
        await self.page.set_viewport_size(size)


async def demo_data(api: httpx.AsyncClient, stub: DemoExit, tmp: Path, tls_echo: str) -> dict[str, str]:
    ok(await api.put("/settings/diagnostics", json={
        "ip_echo_url": "http://ip.example.net/", "ip6_echo_url": "http://ip6.example.net/",
        "dns_beacon_url": "http://{token}" + BEACON_ZONE + "/", "tls_echo_url": tls_echo}))  # fmt: skip
    db = demo_geoip(tmp / "LDS-Demo-City.mmdb")
    ok(await api.post("/settings/diagnostics/geoip", files={"file": (db.name, db.read_bytes())}))
    ok(await api.post("/networks/blocklists", files={"file": ("demo-trackers.txt", TRACKERS)}))
    office = ok(
        await api.post(
            "/networks",
            params={"check": True},
            json={"name": "Office HTTP proxy (EU)", "kind": "http", "proxy": {"host": "127.0.0.1", "port": stub.port}},
        )
    )
    residential = ok(
        await api.post(
            "/networks",
            json={
                "name": "Residential SOCKS5 (US)",
                "kind": "socks5",
                "proxy": {"host": "198.51.100.20", "port": 1080},
            },
        )
    )
    staging = ok(await api.post("/networks", json={
        "name": "Staging gateway (HTTP)", "kind": "http", "proxy": {"host": "192.0.2.30", "port": 3128}}))  # fmt: skip
    ids = {}
    for name, template, group, tags, net, description in (
        ("Checkout flow — Windows 11", "desktop-windows", "regression", ["checkout", "eu"], office,
         "Payment flow regression on a Windows desktop profile."),
        ("Landing page — macOS", "desktop-macos", "regression", ["landing"], residential, ""),
        ("Mobile web — Android phone", "android-chrome-phone", "qa-mobile", ["mobile"], staging, ""),
        ("Tablet layout — Android", "android-tablet", "qa-mobile", ["tablet"], None, ""),
        ("iPhone layout — compat preset", "ios-safari-compat", "qa-mobile", ["ios", "compat"], None, ""),
    ):  # fmt: skip
        body = {"name": name, "template_id": template, "group_name": group, "tags": tags, "description": description,
                "network_id": net["id"] if net else None}  # fmt: skip
        ids[name] = ok(await api.post("/profiles", json=body))["id"]
    # the exit's timezone and location from the network check (the Network tab's button)
    ok(await api.post(f"/profiles/{ids['Checkout flow — Windows 11']}/network-location"))
    return ids


async def sign_in(page: Any, base: str, password: str) -> None:
    await page.goto(f"{base}/")
    await page.get_by_label("Username").fill(USER)
    await page.get_by_label("Password").fill(password)
    await page.get_by_role("button", name="Sign in").click()
    await page.get_by_role("heading", name="Dashboard").wait_for(timeout=30_000)


async def editor(shots: Shots, base: str) -> None:
    page = shots.page
    name = "Checkout flow — Windows 11"
    await page.goto(f"{base}/#/profiles")
    await page.get_by_role("button", name=f"Edit {name}").click()
    dialog = page.get_by_role("dialog", name=f"Edit profile — {name}")
    await dialog.get_by_role("tablist", name="Profile sections").wait_for()
    await page.wait_for_timeout(1000)  # the validation chips in the header
    for tab in ("General", "Device", "Privacy", "Network"):  # the dialog has a fixed height: a taller page adds nothing
        await dialog.get_by_role("tab", name=tab).click()
        await page.wait_for_timeout(400)
        await shots.take(f"profile-{tab.lower()}")
    await dialog.get_by_role("button", name="Close", exact=True).click()


async def networks(shots: Shots, base: str) -> None:
    page = shots.page
    await page.goto(f"{base}/#/networks")
    await page.get_by_text("Office HTTP proxy (EU)").first.wait_for()
    await page.wait_for_timeout(800)
    await shots.take("networks")


async def capture(pw: Any, base: str, password: str) -> None:
    """One real capture: the Device Capture page measures the browser that opens it, here the LDS Chromium build on
    this host (headless), saved as a new device of Device Lab."""
    browser = await pw.chromium.launch(executable_path=CHROME)
    try:
        page = await (await browser.new_context(viewport=VIEWPORT)).new_page()
        await sign_in(page, base, password)
        await page.goto(f"{base}/#/device-lab/capture")
        await page.get_by_role("button", name="I agree, continue").click()
        await page.get_by_label("Device name").fill("Test browser (LDS Chromium, headless)")
        await page.get_by_label("Device type").select_option("desktop")
        await page.get_by_label("Platform").select_option("linux")
        await page.get_by_role("button", name="Scan Device").click()
        save = page.get_by_role("button", name="Save snapshot")
        await page.wait_for_function("b => !b.disabled", arg=await save.element_handle(), timeout=300_000)
        await save.click()
        await page.wait_for_url(re.compile(r"/device-lab/devices/[0-9a-f-]{36}"), timeout=60_000)
        print("captured", page.url, flush=True)
    finally:
        await browser.close()


async def live_and_diagnostics(shots: Shots, api: httpx.AsyncClient, base: str, pid: str) -> None:
    page = shots.page
    st = ok(await api.post(f"/profiles/{pid}/start", params={"wait": True}))
    assert st["status"] == "RUNNING", st
    try:
        await page.goto(f"{base}/#/profiles")
        await page.get_by_role("table", name="Profiles").get_by_text("Running").wait_for(timeout=30_000)
        await shots.take("profiles")
        await shots.phone("profiles")

        await page.goto(f"{base}/#/profiles/{pid}/live")
        await page.get_by_text("Connecting to the page…").wait_for(state="hidden", timeout=30_000)
        canvas = page.get_by_label("Remote page", exact=False).first
        await page.wait_for_function("c => c.width > 0", arg=await canvas.element_handle(), timeout=15_000)
        # a non-default port: Chromium's HTTPS upgrade would try port 443 first, which the stub refuses
        await page.locator("#live-url").fill("http://shop.example.com:8080/checkout")
        await page.get_by_role("button", name="Go").click()
        runtime = page.get_by_role("complementary", name="Runtime information")
        blocked = runtime.locator("xpath=.//dt[normalize-space()='Trackers blocked']/following-sibling::dd[1]")
        await blocked.filter(has_text=re.compile(r"^[1-9]")).wait_for(timeout=20_000)  # the demo page's trackers
        await page.wait_for_timeout(1500)  # the next frames
        await shots.take("live-view")  # no phone width: the live view does not lay out for phones yet

        await page.goto(f"{base}/#/profiles/{pid}/diagnostics")
        await page.get_by_role("button", name="Run diagnostics").click()
        network = page.get_by_role("heading", name="Network (what sites see)")
        await network.wait_for(timeout=90_000)
        await network.evaluate("e => e.closest('section').scrollIntoView({block: 'start'})")
        await shots.take("diagnostics-network")
    finally:
        ok(await api.post(f"/profiles/{pid}/stop"))


def fixture(name: str, label: str) -> dict[str, Any]:
    doc = copy.deepcopy(json.loads((FIXTURES / name).read_text()))
    doc["device"]["name"] = f"{doc['device']['name']} ({label})"
    return doc


def safari(doc: dict[str, Any]) -> dict[str, Any]:
    """The Safari API surface (standalone, audioSession), as tests/integration/test_devicelab_sessions.safari_doc."""
    apis = {"user_agent_data": False, "device_memory": False, "battery": False, "network_info": False,
            "web_sql": False, "standalone": True, "audio_session": True, "gpu_webgpu": True}  # fmt: skip
    doc["observations"] = [o for o in doc["observations"] if (o["category"], o["name"]) != ("capabilities", "apis")]
    doc["observations"].append({"category": "capabilities", "name": "apis", "value": apis, "status": "available",
                                "source": "", "method": "api", "note": ""})  # fmt: skip
    return doc


async def lab_profile(api: httpx.AsyncClient, doc: dict[str, Any], **body: Any) -> dict[str, Any]:
    snap = ok(await api.post("/device-lab/snapshots", json={"doc": doc}))
    assert snap["validation_status"] != "INVALID", snap["validation"]
    return ok(
        await api.post(
            "/device-lab/profiles",
            json={
                "name": doc["device"]["name"],
                "source_snapshot_id": snap["id"],
                **body,
            },
        )
    )


async def report(shots: Shots, base: str, session_id: str, name: str, adapter: str = "", end: str = "") -> None:
    """A session report as wide as its table (no horizontal scroll), from the top; `adapter` filters the rows, `end`
    names a second shot scrolled down to the calibration (the last rows of the table above it)."""
    page = shots.page
    await page.goto(f"{base}/#/device-lab/sessions/{session_id}")
    await page.get_by_role("heading", name="Expected vs requested vs observed").wait_for()
    await page.get_by_label("Filter by adapter").select_option(adapter)  # "": all (the page keeps the last choice)
    over = await page.locator('section[aria-labelledby="h-report"] table').evaluate(
        "t => t.scrollWidth - t.parentElement.clientWidth"  # the table scrolls in its own box
    )
    await page.set_viewport_size({"width": min(VIEWPORT["width"] + max(over, 0), 2200), "height": REPORT_HEIGHT})
    # the table at the top (a WebKit session's report opens with its live view)
    await page.locator('section[aria-labelledby="h-report"]').evaluate("e => e.scrollIntoView({block: 'start'})")
    await shots.take(name)
    if end:
        await page.locator('section[aria-labelledby="h-cal"]').evaluate("e => e.scrollIntoView({block: 'end'})")
        await shots.take(end)
    await page.set_viewport_size(VIEWPORT)


async def device_lab(shots: Shots, api: httpx.AsyncClient, base: str) -> None:
    page = shots.page
    await lab_profile(
        api, fixture("android_chrome.json", "synthetic fixture"), configuration_settings={"noise": "profile"}
    )
    perf = {"enabled_adapters": {"performance": True}, "performance_settings": {"mode": "manual", "cpu_rate": 2}}
    pc = await lab_profile(
        api,
        fixture("windows_chrome_nvidia.json", "synthetic fixture"),
        **perf,
        configuration_settings={"webgl": {"identity": "device"}, "noise": "profile"},
    )
    mac = await lab_profile(
        api,
        safari(fixture("macos_safari_m1.json", "synthetic fixture")),
        **perf,
        configuration_settings={"noise": "profile"},
    )

    # a run without WebGL restrictions first: LDS learns this host's WebGL from it and then requests what the host can
    # do (the lower of host and device), as on a lab instance that has run sessions before
    off = dict.fromkeys(("browser", "display", "webgl", "audio", "fonts"), False)
    baseline = await lab_profile(api, fixture("windows_chrome_nvidia.json", "host baseline"), enabled_adapters=off)
    for prof, name in ((baseline, ""), (pc, "devicelab-session-chromium")):
        s = ok(await api.post("/device-lab/sessions", json={"profile_id": prof["id"]}), 202)
        job = await wait_job(api, s["job_id"], 900)
        assert job["status"] == "succeeded", job
        try:
            ok(await api.post(f"/device-lab/sessions/{s['id']}/verify", timeout=900))
            if name:
                await report(shots, base, s["id"], name, adapter="webgl")
        finally:
            ok(await api.post(f"/device-lab/sessions/{s['id']}/stop"))

    s = ok(await api.post("/device-lab/sessions", json={"profile_id": mac["id"]}), 202)
    job = await wait_job(api, s["job_id"], 2400)  # the cpu.max quota is calibrated first
    assert job["status"] == "succeeded", job
    await report(shots, base, s["id"], "devicelab-session-webkit", end="devicelab-session-webkit-cpu-tls")

    await page.goto(f"{base}/#/device-lab/devices")
    await page.get_by_role("heading", name="My Devices").wait_for()
    await page.get_by_text("Test browser (LDS Chromium, headless)").first.wait_for()
    await shots.take("devicelab-devices")
    await page.get_by_role("link", name="Test browser (LDS Chromium, headless)").first.click()
    await page.get_by_label("Filter by category").wait_for()
    await page.wait_for_timeout(1000)
    await shots.take("devicelab-device")

    await page.goto(f"{base}/#/device-lab/profiles")
    await page.get_by_role("heading", name="Configuration Profiles").wait_for()
    await page.wait_for_timeout(800)
    await shots.take("devicelab-profiles")

    await page.goto(f"{base}/#/device-lab/capabilities")
    await page.get_by_role("heading", name="Apply on this host").wait_for()
    apply = page.locator('section[aria-labelledby="h-apply"]')
    await apply.locator("tbody tr").last.wait_for()
    await page.locator("main").evaluate("e => e.scrollTo(0, 0)")  # <main> keeps the report's scroll position
    box = await apply.bounding_box()
    assert box is not None
    await shots.take("devicelab-capabilities", int(box["y"] + box["height"] + 16))  # the whole "Apply" table


def optimize(out: Path) -> None:
    """Palette PNGs (UI screenshots keep their look at 256 colours) when Pillow is there; otherwise as taken."""
    try:
        from PIL import Image
    except ImportError:
        print("no Pillow: PNGs left as taken; run again with --optimize <out>/png from a venv that has it", flush=True)
        return
    for f in out.glob("*.png"):
        im = Image.open(f).convert("RGB")
        im.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(f, optimize=True)


async def main(out: Path, only: set[str], hold: bool) -> None:
    from playwright.async_api import async_playwright

    shutil.rmtree(out / "data", ignore_errors=True)
    (out / "png").mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="lds-shots-", dir=out))
    echo_tmp = tmp / "tls-echo.pem"
    from lds.diagnostics.tls_echo import TlsEcho

    echo = TlsEcho("localhost", "127.0.0.1")  # the WebKit session's TLS row: a local fingerprint echo
    echo_tmp.write_bytes(echo.cert_pem)
    os.environ["CURL_CA_BUNDLE"] = str(echo_tmp)  # curl_cffi (the LDS TLS proxy) trusts the echo's certificate

    real_host_info = DeviceLab.host_info

    async def demo_host(self: DeviceLab, *a: Any, **kw: Any) -> Any:
        h = await real_host_info(self, *a, **kw)
        h.name = "lds-demo"  # calibrations name the machine: the pictures carry no real host name
        return h

    DeviceLab.host_info = demo_host  # type: ignore[method-assign]

    port = free_port()
    settings = Settings(data_dir=out / "data", port=port, chromium_path=Path(CHROME), max_parallel_browsers=4,
                        start_timeout_s=90, min_free_disk_mb=10, min_free_ram_mb=64)  # fmt: skip
    c = Container(settings)
    await c.start()
    server = uvicorn.Server(uvicorn.Config(create_app(c, manage_lifecycle=False), host="127.0.0.1", port=port,
                                           log_config=None, log_level="warning"))  # fmt: skip
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    stub = DemoExit()
    await stub.start()
    base = f"http://127.0.0.1:{port}"
    password = secrets.token_urlsafe(18)
    token = (settings.data_dir / "cli-token").read_text().strip()
    api = httpx.AsyncClient(base_url=f"{base}/api/v1", headers={"Authorization": f"Bearer {token}"}, timeout=120)
    try:
        ok(await api.post("/auth/setup", json={"setup_token": c.setup_token, "username": USER, "password": password}))
        ids = await demo_data(api, stub, tmp, f"https://localhost:{echo.port}/api/all")
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            ctx = await browser.new_context(viewport=VIEWPORT, color_scheme="light", device_scale_factor=1)
            page = await ctx.new_page()
            await sign_in(page, base, password)
            shots = Shots(page, out / "png")
            if not only or "networks" in only:
                await networks(shots, base)
            if not only or "lab" in only:
                await capture(pw, base, password)
            if not only or "editor" in only:
                await editor(shots, base)
            if not only or "live" in only:
                await live_and_diagnostics(shots, api, base, ids["Checkout flow — Windows 11"])
            if not only or "lab" in only:
                await device_lab(shots, api, base)
            if hold:
                print(f"holding {base} (user {USER}, password {password}); Ctrl-C to stop", flush=True)
                await asyncio.Event().wait()
            await browser.close()
        optimize(out / "png")
    finally:
        await api.aclose()
        await c.browsers.stop_all()
        server.should_exit = True
        await task
        await c.stop()
        await stub.stop()
        print("demo network saw:", *stub.seen, sep="\n  ", flush=True)
        echo.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", type=Path, help="working directory: data/ (removed first) and png/")
    p.add_argument("--only", default="", help="comma-separated: networks, editor, live, lab (default: all)")
    p.add_argument("--hold", action="store_true", help="keep the instance running after the screenshots")
    p.add_argument("--optimize", type=Path, metavar="DIR", help="only make the PNGs in DIR palette PNGs (Pillow)")
    a = p.parse_args()
    if a.optimize:
        optimize(a.optimize)
    elif a.out:
        asyncio.run(main(a.out, {x for x in a.only.split(",") if x}, a.hold))
    else:
        p.error("--out or --optimize is required")
    sys.exit(0)
