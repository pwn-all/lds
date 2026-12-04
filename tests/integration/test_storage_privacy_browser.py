"""Real Chromium: third-party cookie blocking and bounce tracking mitigation (HTTPS, two sites), ephemeral profiles,
cookie export/import. Run as a regular user."""

import asyncio
import base64
import hashlib
import json
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from lds.diagnostics.testlab import server_ssl
from lds.runtime import control
from lds.runtime.browser import emulation
from tests.conftest import chromium_or_skip

pytestmark = pytest.mark.chromium


@pytest.fixture(autouse=True)
def _need_chromium():
    chromium_or_skip()


class TwoSites:
    """HTTPS on loopback with the test lab's certificate: https://127.0.0.1:<port> and https://localhost:<port> are two
    sites. Records (host, path, Cookie header) of every request."""

    def __init__(self, lab):
        self.lab = lab
        self.seen: list[tuple[str, str, str]] = []
        self.transport: dict[tuple[str, str], tuple[str | None, str | None]] = {}

    async def start(self, *, max_tls: ssl.TLSVersion | None = None):
        tls = server_ssl(self.lab.cert_pem, self.lab.key_pem)
        if max_tls is not None:
            tls.maximum_version = max_tls
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, ssl=tls)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def url(self, host, path):
        return f"https://{host}:{self.port}{path}"

    async def handle(self, r, w):
        try:
            head = (await r.readuntil(b"\r\n\r\n")).decode()
        except (asyncio.IncompleteReadError, ConnectionError):
            w.close()
            return
        lines = head.split("\r\n")
        path = lines[0].split(" ")[1]
        headers = {k.lower(): v for k, _, v in (ln.partition(": ") for ln in lines[1:] if ln)}
        host = headers.get("host", "").rsplit(":", 1)[0]
        self.seen.append((host, path, headers.get("cookie", "")))
        tls = w.get_extra_info("ssl_object")
        self.transport[host, path] = (headers.get("sec-ch-ua"), tls.version())
        status, extra, body = "200 OK", [], "<!doctype html><title>ok</title>ok"
        if path == "/top":
            body = f'<!doctype html><iframe src="{self.url("localhost", "/frame")}"></iframe>'
        elif path == "/frame":
            extra = ["Set-Cookie: tp=1; SameSite=None; Secure; Path=/"]
        elif path == "/bounce":  # a tracker the user passes through: sets state, redirects at once
            status = "302 Found"
            extra = ["Set-Cookie: bt=1; SameSite=Lax; Secure; Path=/; Max-Age=3600",
                     f"Location: {self.url('127.0.0.1', '/landed')}"]  # fmt: skip
        data = body.encode()
        resp = [f"HTTP/1.1 {status}", "Content-Type: text/html", f"Content-Length: {len(data)}", "Connection: close"]
        w.write(("\r\n".join(resp + extra) + "\r\n\r\n").encode() + data)
        await w.drain()
        w.close()

    def stop(self):
        self.server.close()


@pytest.fixture
async def sites(lab, monkeypatch):
    """The sites, and Chromium trusting their certificate by its key (switch honoured with --user-data-dir)."""
    cert = x509.load_pem_x509_certificate(lab.cert_pem)
    spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
    flags = emulation.chromium_flags
    monkeypatch.setattr(
        emulation, "chromium_flags", lambda *args: [*flags(*args), f"--ignore-certificate-errors-spki-list={pin}"]
    )
    s = await TwoSites(lab).start()
    yield s
    s.stop()


async def start(api, body):
    p = (await api.post("/profiles", json=body)).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    return p


async def call(container, pid, method, **params):
    return await control.call(container.browsers.socket_path(pid), method, params, timeout=60)


async def cdp(container, pid, method, params=None, session_id=None):
    req = {"method": method, "params": params or {}, "session_id": session_id}
    return await control.call(container.browsers.socket_path(pid), "cdp", req, timeout=60)


async def test_new_profiles_block_third_party_cookies_and_an_allowing_one_sends_them(api, container, sites):
    sent = {}
    for name, body in (
        ("new", {"name": "3pc new"}),
        ("allow", {"name": "3pc allow", "storage": {"third_party_cookies": "allow"}}),
    ):
        p = await start(api, body)
        prefs = json.loads((container.profiles.paths(p["id"]).user_data / "Default" / "Preferences").read_text())
        assert prefs["profile"]["cookie_controls_mode"] == (1 if name == "new" else 2)
        sites.seen.clear()
        for _ in range(2):  # the first load sets the iframe's cookie, the second would send it back
            assert (await call(container, p["id"], "navigate", url=sites.url("127.0.0.1", "/top")))["ok"]
        frames = [c for host, path, c in sites.seen if (host, path) == ("localhost", "/frame")]
        assert len(frames) == 2, sites.seen  # the cross-site iframe loaded both times
        sent[name] = frames[1]
        await api.post(f"/profiles/{p['id']}/stop")
    assert sent == {"new": "", "allow": "tp=1"}


async def _bounce_and_mitigate(api, container, sites, body):
    """A -> (navigate) tracker that sets a cookie and 302s back -> next page; then Chromium's bounce tracking
    mitigation runs at once (CDP Storage.runBounceTrackingMitigations; normally after its 1 h grace period)."""
    p = await start(api, body)
    pid = p["id"]
    for path in ("/a", None, "/end"):
        url = sites.url("localhost", "/bounce") if path is None else sites.url("127.0.0.1", path)
        assert (await call(container, pid, "navigate", url=url))["ok"]
    cookies = (await cdp(container, pid, "Storage.getCookies"))["cookies"]
    assert any(c["name"] == "bt" and c["domain"] == "localhost" for c in cookies)  # the tracker did store state
    await asyncio.sleep(2.5)  # BTM handles a redirect chain 1 s after it ends
    target = (await container.browsers.runtime_status(pid))["pages"][0]["id"]
    session = (await cdp(container, pid, "Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
    deleted = (await cdp(container, pid, "Storage.runBounceTrackingMitigations", session_id=session))["deletedSites"]
    await asyncio.sleep(1)
    left = [c["name"] for c in (await cdp(container, pid, "Storage.getCookies"))["cookies"] if c["name"] == "bt"]
    await api.post(f"/profiles/{pid}/stop")
    return deleted, left


async def test_bounce_tracking_mitigation_acts_only_while_third_party_cookies_are_blocked(api, container, sites):
    assert await _bounce_and_mitigate(api, container, sites, {"name": "btm block"}) == (["localhost"], [])
    allow = {"name": "btm allow", "storage": {"third_party_cookies": "allow"}}
    assert await _bounce_and_mitigate(api, container, sites, allow) == ([], ["bt"])


async def test_ephemeral_profile_forgets_site_data_but_keeps_its_identity(api, container, lab):
    await lab.start_ip_echo()
    origin = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    p = await start(api, {"name": "eph", "storage": {"ephemeral": True}})
    paths = container.profiles.paths(p["id"])
    assert (await call(container, p["id"], "navigate", url=origin))["ok"]
    await call(container, p["id"], "evaluate", expression="localStorage.setItem('k','run1');"
               "document.cookie='c=run1; max-age=3600'; true")  # fmt: skip
    assert paths.ephemeral.is_dir()
    await api.post(f"/profiles/{p['id']}/stop")
    assert not paths.ephemeral.exists() and not (paths.user_data / "Default").exists()

    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    assert (await call(container, p["id"], "navigate", url=origin))["ok"]
    assert await call(container, p["id"], "evaluate", expression="[localStorage.getItem('k'), document.cookie]") == [
        None, ""
    ]  # fmt: skip
    after = (await api.get(f"/profiles/{p['id']}")).json()
    assert after["environment"]["noise_seed"] == p["environment"]["noise_seed"]
    await api.post(f"/profiles/{p['id']}/stop")


async def test_cookie_export_and_import_through_the_running_browser(api, container, lab):
    await lab.start_ip_echo()
    origin = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    src = await start(api, {"name": "cookie src"})
    assert (await call(container, src["id"], "navigate", url=origin))["ok"]
    await call(container, src["id"], "evaluate", expression="document.cookie='c1=v1; max-age=3600';"
               "document.cookie='c2=v2'; true")  # fmt: skip
    r = await api.get(f"/profiles/{src['id']}/cookies", params={"format": "json"})
    assert r.headers["cache-control"] == "no-store" and "not encrypted" in r.headers["x-lds-warning"]
    assert "attachment" in r.headers["content-disposition"]
    exported = r.json()
    assert {(c["name"], c["value"], c["domain"]) for c in exported} == {("c1", "v1", "127.0.0.1"),
                                                                         ("c2", "v2", "127.0.0.1")}  # fmt: skip
    txt = (await api.get(f"/profiles/{src['id']}/cookies", params={"format": "netscape"})).text
    assert "127.0.0.1\tFALSE\t/\tFALSE\t0\tc2\tv2" in txt and "not encrypted" in txt

    # Chromium refuses a __Host- cookie that is not Secure (the call fails) and SameSite=None without Secure (the call
    # succeeds, the store drops it): both are reported, the others are set
    bad = [{"name": "__Host-bad", "value": "x", "domain": "127.0.0.1"},
           {"name": "none", "value": "x", "domain": "127.0.0.1", "sameSite": "None"}]  # fmt: skip
    for fmt, data in (("json", json.dumps([*exported, *bad]).encode()), ("netscape", txt.encode())):
        dst = await start(api, {"name": f"cookie {fmt}"})
        url = f"/profiles/{dst['id']}/cookies/import"
        preview = (await api.post(url, files={"file": ("c", data)}, data={"dry_run": "true"})).json()
        assert preview["format"] == fmt and preview["dry_run"] is True
        sorted_cookies = "document.cookie.split('; ').sort().join('; ')"
        assert (await call(container, dst["id"], "navigate", url=origin))["ok"]
        assert await call(container, dst["id"], "evaluate", expression=sorted_cookies) == ""  # a preview sets nothing
        res = (await api.post(url, files={"file": ("c", data)})).json()
        assert res["imported"] == 2 and [f["name"] for f in res["failed"]] == (
            ["__Host-bad", "none"] if fmt == "json" else []
        )
        assert (await call(container, dst["id"], "navigate", url=origin))["ok"]
        assert await call(container, dst["id"], "evaluate", expression=sorted_cookies) == "c1=v1; c2=v2"
        await api.post(f"/profiles/{dst['id']}/stop")
    await api.post(f"/profiles/{src['id']}/stop")
