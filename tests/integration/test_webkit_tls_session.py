"""The Safari TLS/HTTP2 fingerprint of WebKit Device Lab sessions on real traffic: the session's LDS TLS
proxy dials the profile's network through LDS's dialers, so the testlab's fingerprint echo sees curl_cffi's Safari
(JA3, JA4, HTTP/2) from WebKit on a direct, SOCKS5 and HTTP-proxy network; a bad upstream certificate fails closed;
proxied names are resolved by the proxy, not on this host (neither by LDS nor by WebKit's DNS prefetch).

Needs curl_cffi (the 'tls' extra): as lds, a private copy of the venv with it (docs/DEVELOPMENT.md). The route tests
run without WebKit; the session and prefetch tests need the LDS-patched WebKitGTK and the built capture page."""

import asyncio
import shutil
import socket
import stat
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from lds.devicelab import tls, webrtc
from lds.diagnostics import tls_echo
from lds.diagnostics.browser import CAPTURE_PAGE
from lds.runtime import tls_proxy, webkit
from lds.runtime.tls_proxy import TlsProxy
from tests.conftest import LOOPBACK_NAME, allow_local_destinations, no_webkitgtk, webkit_or_fail
from tests.integration.test_devicelab_sessions import lab_profile, safari_doc

pytestmark = pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed")
needs_webkit = pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
needs_page = pytest.mark.skipif(not CAPTURE_PAGE.is_file(), reason="the capture page is not built (npm run build)")
FIELDS = set(tls.FIELDS)


@pytest.fixture
def resolved(monkeypatch):
    """Names this process resolves itself (the gateway's dialers, anything in Python): a proxied name must not."""
    seen: list[str] = []
    real = socket.getaddrinfo

    def spy(host, *a, **kw):
        seen.append(host.decode() if isinstance(host, bytes) else str(host))
        return real(host, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", spy)
    return seen


async def echo_lab(lab, monkeypatch, tmp_path, kind, trusted=True):
    """The testlab's echo (certificate for lds.test, which only the lab's DNS answers) and a network of `kind` to it;
    curl_cffi trusts the echo's certificate (CURL_CA_BUNDLE) unless `trusted` is False. Returns (echo, url, spec)."""
    await lab.start_dns()
    host = "lds.test" if kind != "direct" else LOOPBACK_NAME
    echo = await lab.start_tls_echo(host)
    if trusted:
        cert = tmp_path / "echo.pem"
        cert.write_bytes(echo.cert_pem)
        monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    spec = None
    if kind == "socks5":
        await lab.start_socks5()
        spec = {"name": "lab", "kind": "socks5", "proxy": dict(zip(("host", "port"), lab.endpoints["socks5"], strict=True))}
    elif kind == "http":
        await lab.start_http_proxy()
        spec = {"name": "lab", "kind": "http", "proxy": dict(zip(("host", "port"), lab.endpoints["http_proxy"], strict=True))}
    return echo, f"https://{host}:{echo.port}/api/all", spec


async def network(api, spec):
    r = await api.post("/networks", json=spec)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def through(route, url):
    """A client behind the route (as the browser is): its own TLS ends at the proxy, which re-originates it."""
    from curl_cffi import requests as creq

    with creq.Session(proxies={"https": route.url}, verify=str(route.proxy.ca_cert_path), trust_env=False) as s:
        return s.get(url, timeout=30)


@pytest.mark.parametrize("kind", ["socks5", "http"])
async def test_the_route_dials_the_profiles_network_and_resolves_names_there(api, container, lab, monkeypatch,
                                                                              tmp_path, resolved, kind):  # fmt: skip
    echo, url, spec = await echo_lab(lab, monkeypatch, tmp_path, kind)
    route = await tls.open_route(container, {"network_id": await network(api, spec)}, "safari270")
    assert isinstance(route, tls.Route), route
    try:
        resp = await asyncio.to_thread(through, route, url)
        expected = await asyncio.to_thread(tls._expected, route, url)
    finally:
        await route.close()
    seen = tls.fingerprint(resp.text)
    assert "error" not in expected and seen == expected and seen["http_version"] == "h2", (seen, expected)
    assert f"lds.test:{echo.port}" in lab.stats.tcp_connects  # through the network's proxy
    assert ("lds.test", "127.0.0.1") in lab.stats.dns_from and "lds.test" not in resolved  # resolved by the proxy
    assert echo.requests == 2


class LocalNamespace:
    """lds-helper's netns calls for a route test without root: the proxy's process starts here, in this namespace, as
    the helper starts it in the profile's (same argv, spec and log); release only records the call (the namespace's
    teardown would kill the process: the test checks that it ends by itself)."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.released: list[str] = []

    async def available(self) -> bool:
        return True

    async def prepare(self, p) -> dict:
        return {"namespace": {"kind": "wireguard"}}  # a tunnel: the namespace's own UDP

    async def spawn(self, p, argv, log) -> int:
        assert argv[1:4] == ["-m", "lds.runtime.tls_proxy", "--spec"], argv
        with log.open("ab") as f:
            self.proc = subprocess.Popen(argv, stdout=f, stderr=f, cwd="/")
        return self.proc.pid

    async def release(self, sid: str) -> None:
        self.released.append(sid)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a network namespace's route (lds-helper, SCM_RIGHTS)")
async def test_a_namespace_route_passes_each_connection_to_its_proxy(monkeypatch, tmp_path):
    """Without a namespace: the route's proxy runs in its own process (python -m lds.runtime.tls_proxy, as
    lds-helper starts it in the profile's namespace); LDS's loopback listener passes it each connection, the
    certificate LDS trusts for a host is the one that process presents (one CA directory), and the proxy ends when
    the route closes. WebKit through the route sees the same fingerprint as curl_cffi. The session's WebRTC relay
    takes its UDP sockets and names from that process: a STUN server answers through them."""
    from lds.devicelab import webrtc
    from lds.diagnostics.testlab import TestLab

    echo = tls_echo.TlsEcho("localhost")
    cert = tmp_path / "echo.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))  # the proxy's process inherits it here
    url = f"https://localhost:{echo.port}/api/all"
    ns = LocalNamespace()
    nets = {"wg": SimpleNamespace(id="wg", kind="wireguard", config={})}

    async def get(nid):
        return nets[nid]

    c = SimpleNamespace(networks=SimpleNamespace(get=get), extras={"isolation": ns})
    sid = str(uuid.uuid4())
    route = await tls.open_route(c, {"isolation": "os", "network_id": "wg"}, "safari270", session_id=sid)
    assert isinstance(route, tls.NetnsRoute), route
    try:
        resp = await asyncio.to_thread(through, route, url)
        expected = await asyncio.to_thread(tls._expected, route, url)
        seen = tls.fingerprint(resp.text)
        assert "error" not in expected and seen == expected and seen["http_version"] == "h2", (seen, expected)
        if not no_webkitgtk():
            webkit_or_fail()
            out = await asyncio.to_thread(webkit.run, {}, url, script="document.documentElement.innerText",
                                          proxy=route.url, trust=route.trust(url))  # fmt: skip
            assert tls.fingerprint(out["result"]) == expected
        stunlab = TestLab()
        await stunlab.start_stun()
        try:
            assert route.udp_path == tls.UDP_NAMESPACE and route.proxy is not None
            assert await webrtc.exit_through(route, "localhost:{}".format(stunlab.endpoints["stun"][1])) == "127.0.0.1"
            assert stunlab.stats.stun_from  # a socket the proxy's process made, its name resolved there
        finally:
            await stunlab.stop()
    finally:
        await route.close()
        echo.close()
    assert ns.released == [sid] and ns.proc is not None
    try:
        assert await asyncio.to_thread(ns.proc.wait, 10) == 0  # the proxy ended with its control socket
    finally:
        if ns.proc.poll() is None:
            ns.proc.kill()


async def test_a_bad_upstream_certificate_fails_closed(api, container, lab, monkeypatch, tmp_path):
    """The echo's self-signed certificate is not trusted: the proxy answers 502 and the upstream gets no request."""
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    echo, url, spec = await echo_lab(lab, monkeypatch, tmp_path, "socks5", trusted=False)
    route = await tls.open_route(container, {"network_id": await network(api, spec)}, "safari270")
    try:
        resp = await asyncio.to_thread(through, route, url)
    finally:
        await route.close()
    assert resp.status_code == 502 and resp.headers.get("X-LDS-TLS-Error"), resp.headers
    assert "certificate" in route.proxy.last_error.lower() and echo.requests == 0, route.proxy.last_error


async def webkit_tls_session(api, container, monkeypatch, url, net_id=None):
    await allow_local_destinations(api)  # lds.test is the lab on loopback (a direct route resolves it here)
    monkeypatch.setattr("lds.platform.linux.cgroup.status", lambda *a: (False, "not delegated (test)"))
    r = await api.put("/settings/diagnostics", json={"tls_echo_url": url})
    assert r.status_code == 200, r.text
    prof = await lab_profile(api, safari_doc(), configuration_settings={"browser": {"follow_exit": False}})  # unlocated
    body = {"profile_id": prof["id"]}
    if net_id:
        body["base_profile_id"] = (await api.post("/profiles", json={"name": "base", "network_id": net_id})).json()["id"]
    r = await api.post("/device-lab/sessions", json=body)
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=300)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status"], s.get("status_reason"))
    assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "stopped"  # its route goes
    plan = {x["parameter"]: x for x in s["profile_doc"]["resolved"]["rows"]}[tls.PARAMETER]
    assert (plan["plan"], plan["mechanism"]) == ("APPLY", tls.MECHANISM)
    rows = {x["parameter"]: x for x in s["validation_report"]["rows"]}
    rows[tls.PARAMETER]["_rows"] = rows  # the session's other network rows (HTTP/3, WebRTC), for the callers
    return rows[tls.PARAMETER]


@needs_webkit
@needs_page
@pytest.mark.parametrize("kind", ["direct", "socks5", "http"])
async def test_a_webkit_session_sends_the_snapshots_safari_fingerprint(api, container, lab, monkeypatch, tmp_path,
                                                                       resolved, kind):  # fmt: skip
    """The echo sees the same JA3, JA4, HTTP/2 (Akamai) fingerprint and h2 from WebKit through the session as from
    curl_cffi's model of the snapshot's Safari (17.1: safari17_0), not WebKitGTK's GnuTLS one."""
    webkit_or_fail()
    echo, url, spec = await echo_lab(lab, monkeypatch, tmp_path, kind)
    row = await webkit_tls_session(api, container, monkeypatch, url, await network(api, spec) if spec else None)
    assert (row["result"], row["mechanism"]) == ("APPLIED", tls.MECHANISM), row
    assert row["requested"]["impersonate"] == "safari17_0" and set(row["observed"]) == FIELDS
    assert row["observed"] == {k: row["requested"][k] for k in FIELDS} and row["observed"]["http_version"] == "h2"
    # curl_cffi's reference, WebKit's load, the capture page's read of the echo through the route (0e63bcb9)
    assert "HTTP/2 to the local proxy" in row["reason"] and echo.requests == 3
    rows = row.pop("_rows")
    h3, ice, rtc = rows[tls.H3_PARAMETER], rows[webrtc.PARAMETER], rows["capabilities.apis.webrtc"]
    if kind != "direct":  # the lab's proxies here relay no UDP: TCP only, ICE without a way out (host candidates only)
        assert h3["result"] == "UNSUPPORTED" and tls.NO_UDP["proxy"] in h3["reason"], h3
        assert ice["observed"]["srflx"] == [], ice
    else:
        assert h3["result"] == "INFO" and tls.UDP_DIRECT in h3["reason"], h3
    assert (ice["result"], ice["mechanism"]) == ("APPLIED", webrtc.MECHANISM) and ice["observed"]["host"] == ["mdns"]
    assert (rtc["result"], rtc["observed"]) == ("APPLIED", True), rtc  # RTCPeerConnection, as the Safari
    if kind == "direct":  # WebKitGTK's own handshake (no proxy) is another fingerprint
        cert = {LOOPBACK_NAME: echo.cert_pem.decode()}
        out = await asyncio.to_thread(webkit.run, {}, url, script="document.documentElement.innerText", trust=cert)
        own = tls.fingerprint(out["result"])
        assert own["ja3_hash"] != row["observed"]["ja3_hash"] and own["ja4"] != row["observed"]["ja4"], own
    else:
        assert f"lds.test:{echo.port}" in lab.stats.tcp_connects and "lds.test" not in resolved


@needs_webkit
@needs_page
async def test_a_session_whose_upstream_certificate_is_bad_reports_it_and_loads_nothing(api, container, lab,
                                                                                         monkeypatch, tmp_path):  # fmt: skip
    webkit_or_fail()
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    echo, url, spec = await echo_lab(lab, monkeypatch, tmp_path, "socks5", trusted=False)
    row = await webkit_tls_session(api, container, monkeypatch, url, await network(api, spec))
    # curl_cffi cannot read the echo either: not verified (INFO), the proxy refused it (fail closed)
    assert row["result"] == "INFO" and "not reachable" in row["reason"] and "certificate" in row["reason"].lower(), row
    assert "refused the upstream" in row["observed"]["error"], row
    assert echo.requests == 0  # neither the reference nor WebKit's load reached the echo


@needs_webkit
def test_webkit_allows_only_the_proxys_certificate_for_the_given_host(tmp_path, monkeypatch):
    """No TLS-errors IGNORE: through the proxy WebKit loads a host only with that host's proxy certificate allowed
    (webkit.run `trust`); the same certificate given for another host, or none, fails and nothing is re-originated."""
    webkit_or_fail()
    echo = tls_echo.TlsEcho(LOOPBACK_NAME)
    cert = tmp_path / "echo.pem"
    cert.write_bytes(echo.cert_pem)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(cert))
    url = f"https://{LOOPBACK_NAME}:{echo.port}/api/all"
    try:
        with TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy:

            def page(trust):
                out = webkit.run({}, url, script="document.documentElement.innerText", proxy=proxy.url, trust=trust)
                return tls.fingerprint(str(out.get("result") or ""))

            leaf = proxy.leaf_pem(LOOPBACK_NAME)
            for trust in (None, {"other.lds.test": leaf}):  # the runner reports the failed load, runs nothing
                with pytest.raises(RuntimeError, match=r"load failed: .*TLS certificate"):
                    page(trust)
            assert echo.requests == 0  # WebKit refused the proxy's certificate: no request reached the proxy's outbound
            assert "error" not in page({LOOPBACK_NAME: leaf}) and echo.requests == 1
    finally:
        echo.close()


PREFETCH ="""const add = (h) => { const l = document.createElement('link'); l.rel = 'dns-prefetch';
  l.href = 'https://' + h + '/'; document.head.append(l); };
add('lds-prefetch-1.invalid'); await new Promise((r) => setTimeout(r, 1500));
add('lds-prefetch-2.invalid'); await new Promise((r) => setTimeout(r, 1500)); return 'done';"""


@needs_webkit
@pytest.mark.skipif(not shutil.which("strace"), reason="strace is not installed")
def test_webkit_behind_the_proxy_resolves_no_names_on_this_host(tmp_path, monkeypatch):
    """WebKit decides DNS prefetching from the default proxy resolver, not its WebContext's proxy: the runner gets the
    proxy in http(s)_proxy too, so no process of the runner resolves a name here (strace: no connect to port 53 or a
    resolver socket). Without a proxy the same page does: the check sees prefetching."""
    webkit_or_fail()
    log = tmp_path / "connect.log"
    wrapper = tmp_path / "python3"
    wrapper.write_text(f'#!/bin/sh\nexec strace -f -qq -e trace=connect -o {log} {webkit.SYS_PY} "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(webkit, "SYS_PY", str(wrapper))

    def lookups(proxy):
        log.unlink(missing_ok=True)
        webkit.run({}, "data:text/html,<p>x</p>", action="call_async", script=PREFETCH, proxy=proxy, timeout_ms=20000)
        return [ln for ln in log.read_text().splitlines() if "htons(53)" in ln or "resolve" in ln or "nscd" in ln]

    assert lookups(None)  # the check works: WebKit's own prefetch resolves on this host without a proxy
    with TlsProxy(ca_dir=tmp_path / "ca") as proxy:
        assert lookups(proxy.url) == []
