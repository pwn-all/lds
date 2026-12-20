"""LDS-patched Chromium, network side: --lds-proxy-locked (patch 0015: policy, an extension or
the system settings cannot replace the command line's proxy), --lds-ipv4-only (patch 0015: no IPv6 lookup or
socket) and the check that the stock --host-resolver-rules alone keeps DNS-over-HTTPS from going around the proxy,
even when DoH is forced on as a host policy would. Launched directly with Playwright, without LDS profiles.

Needs a build installed by native/chromium/build.sh; LDS_NATIVE_CHROME names its `chrome`. Each test skips when the
build's lds-build.json does not list its feature. Runs as a regular user (sandbox).
"""

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_native_switches import FEATURES, NATIVE, needs

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

RULES = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"  # as LDS passes it to proxy profiles


def serve(name: str, host: str = "127.0.0.1", family: socket.AddressFamily = socket.AF_INET) -> ThreadingHTTPServer:
    """An HTTP server that answers every request, plain or as a proxy (absolute URL), with its own `name`."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = name.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        address_family = family

    server = Server((host, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def servers() -> Iterator[dict[str, ThreadingHTTPServer]]:
    started = {name: serve(name) for name in ("page", "lds-proxy", "extension-proxy")}
    yield started
    for s in started.values():
        s.shutdown()


async def run(user_data: Path, url: str, expression: str | None, *args: str, extension: Path | None = None) -> Any:
    """Opens `url` in the build (headless, profile `user_data`) and returns the page's text, or `expression`'s value;
    with `extension`, loads it first and waits until its proxy setting is in Chromium's preferences."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        extra = [f"--disable-extensions-except={extension}", f"--load-extension={extension}"] if extension else []
        context = await pw.chromium.launch_persistent_context(
            str(user_data), executable_path=str(NATIVE), headless=True, args=[*args, *extra],
            ignore_default_args=["--disable-extensions"] if extension else None,
        )  # fmt: skip
        try:
            if extension:
                worker = (
                    context.service_workers[0]
                    if context.service_workers
                    else await context.wait_for_event("serviceworker")
                )
                setting = await worker.evaluate(
                    """() => new Promise(done => { const poll = () => chrome.proxy.settings.get({}, d =>
                         d.value.mode === 'fixed_servers' ? done(d) : setTimeout(poll, 100)); poll(); })"""
                )
                assert setting["levelOfControl"] == "controlled_by_this_extension", setting
            page = await context.new_page()
            try:
                await page.goto(url)
            except Exception as e:  # a navigation that fails is a result here
                return f"failed: {e}".splitlines()[0]
            return await page.evaluate(expression) if expression else await page.inner_text("body")
        finally:
            await context.close()


async def test_locked_proxy_is_not_replaced_by_an_extension(servers, tmp_path):
    """An extension with the proxy permission replaces --proxy-server in stock Chromium (the extension pref store
    outranks the command line's); with --lds-proxy-locked the command line's proxy stays."""
    needs("proxy_locked")
    ext = tmp_path / "ext"
    ext.mkdir()
    (ext / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "LDS proxy override test", "version": "1", "permissions": ["proxy"],
        "background": {"service_worker": "background.js"},
    }))  # fmt: skip
    rules = {"singleProxy": {"scheme": "http", "host": "127.0.0.1", "port": servers["extension-proxy"].server_port}}
    (ext / "background.js").write_text(
        "chrome.proxy.settings.set({value: {mode: 'fixed_servers', rules: RULES}, scope: 'regular'});".replace(
            "RULES", json.dumps(rules)
        )
    )
    proxy = [f"--proxy-server=http://127.0.0.1:{servers['lds-proxy'].server_port}", "--proxy-bypass-list=<-loopback>"]
    url = "http://lds-proxy-probe.test/"
    assert await run(tmp_path / "stock", url, None, *proxy, extension=ext) == "extension-proxy"
    assert await run(tmp_path / "locked", url, None, *proxy, "--lds-proxy-locked", extension=ext) == "lds-proxy"
    assert await run(tmp_path / "plain", url, None, *proxy, "--lds-proxy-locked") == "lds-proxy"


def _ipv6_loopback() -> ThreadingHTTPServer:
    try:
        return serve("ipv6", "::1", socket.AF_INET6)
    except OSError as e:
        pytest.skip(f"no IPv6 loopback here: {e}")


async def test_ipv4_only_uses_no_ipv6_address(servers, tmp_path):
    """With --lds-ipv4-only an IPv6 literal does not connect (a server on ::1 only is out of reach) and WebRTC
    gathers no IPv6 candidate; stock reaches ::1 and, on a host with IPv6, offers IPv6 candidates. Host candidates
    are shown unobfuscated (WebRtcHideLocalIpsWithMdns off) to see them. The fetch of localhost does not show
    whether ::1 was in the answer: the IPv6 socket is refused either way."""
    needs("ipv4_only")
    v6 = _ipv6_loopback()
    try:
        expression = """async () => { const reach = async u => { try { await fetch(u, {mode: 'no-cors'}); return true; }
            catch (e) { return false; } };
          const pc = new RTCPeerConnection(); pc.createDataChannel('x'); const addresses = [];
          const gathered = new Promise(done => { pc.onicecandidate = e => e.candidate ? addresses.push(e.candidate.address)
            : done(); setTimeout(done, 5000); });
          await pc.setLocalDescription(await pc.createOffer()); await gathered; pc.close();
          return {localhost: await reach('http://localhost:PORT/'), literal: await reach('http://[::1]:PORT/'),
                  ipv6: addresses.filter(a => a && a.includes(':')), ipv4: addresses.filter(a => a && a.includes('.'))}; }
        """.replace("PORT", str(v6.server_port))
        url = f"http://127.0.0.1:{servers['page'].server_port}/"
        mdns = "--disable-features=WebRtcHideLocalIpsWithMdns"
        stock = await run(tmp_path / "stock", url, expression, mdns)
        only4 = await run(tmp_path / "ipv4", url, expression, mdns, "--lds-ipv4-only")
    finally:
        v6.shutdown()
    assert stock["localhost"] and stock["literal"], stock
    assert not only4["localhost"] and not only4["literal"], only4
    assert only4["ipv6"] == [] and only4["ipv4"], only4
    if not stock["ipv6"]:
        pytest.skip(f"this host offers no IPv6 WebRTC candidate to compare: {stock}")


def _global_ipv4() -> str:
    """A non-private IPv4 address of this host, or skip: a TURN server on a private address hides the error address."""
    import ipaddress

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("1.1.1.1", 53))
        address = probe.getsockname()[0]
    except OSError as e:
        pytest.skip(f"no route for a global address: {e}")
    finally:
        probe.close()
    if ipaddress.ip_address(address).is_private or ipaddress.ip_address(address).is_loopback:
        pytest.skip("this host has no global IPv4 address")
    return address


async def test_placeholder_tcp_turn_error_hides_the_host_address(tmp_path):
    """TURN over TCP reports the socket's local address in icecandidateerror. With the placeholder network that
    address is the one WebRTC asked for (192.0.2.1), not the address this machine bound."""
    needs("webrtc_mdns_direct")
    host = _global_ipv4()
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, 0))
    listener.listen(8)
    port = listener.getsockname()[1]

    def accept() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            conn.close()

    threading.Thread(target=accept, daemon=True).start()
    server = serve("page")
    try:
        expression = """async () => { const errors = [];
          const pc = new RTCPeerConnection({iceServers: [{urls: 'turn:HOST:PORT?transport=tcp',
            username: 'u', credential: 'p'}]});
          pc.onicecandidateerror = e => errors.push(e.address || '');
          pc.createDataChannel('x');
          await pc.setLocalDescription(await pc.createOffer());
          await new Promise(r => setTimeout(r, 4000));
          pc.close();
          return errors; }""".replace("HOST", host).replace("PORT", str(port))
        errors = await run(
            tmp_path / "profile",
            f"http://127.0.0.1:{server.server_port}/",
            expression,
            "--lds-webrtc-placeholder",
        )
    finally:
        listener.close()
        server.shutdown()
    assert errors, "TURN over TCP raised no icecandidateerror"
    assert set(errors) <= {"", "192.0.2.1"}, errors
    assert host not in errors


class _Listener:
    """Counts TCP connections to an address that stands for a remote DNS-over-HTTPS server."""

    def __init__(self, host: str) -> None:
        self.sock = socket.socket()
        self.sock.bind((host, 0))
        self.sock.listen(16)
        self.connections = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            conn.close()


async def test_host_resolver_rules_keep_forced_doh_inside_the_proxy(servers, tmp_path):
    """DoH requests carry LOAD_BYPASS_PROXY, so with DoH on (here forced in Local State, as a host policy
    would force it over LDS's mode=off) a proxy profile connects straight to the DoH server for WebRTC's names. The
    stock --host-resolver-rules LDS passes ("MAP * ~NOTFOUND , EXCLUDE 127.0.0.1") maps the DoH server's address too,
    so nothing reaches it: no --lds-doh-off patch is needed."""
    needs("switch_validation")  # any LDS build; the rules are stock
    try:
        doh = _Listener("127.0.0.2")  # not 127.0.0.1, which the rules leave alone: a remote server's IP literal
    except OSError as e:  # macOS' loopback has 127.0.0.1 only (an alias needs root)
        pytest.skip(f"no 127.0.0.2 on this host's loopback: {e}")
    try:
        expression = """async () => { const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:stun-probe.lds.test:3478'}]});
          pc.createDataChannel('x'); await pc.setLocalDescription(await pc.createOffer());
          try { await fetch('http://name-probe.lds.test/', {mode: 'no-cors'}); } catch (e) {}
          await new Promise(r => setTimeout(r, 4000)); pc.close(); return true; }"""
        proxy = f"--proxy-server=http://127.0.0.1:{servers['lds-proxy'].server_port}"
        seen = {}
        for name, args in (("stock", [proxy]), ("rules", [proxy, RULES])):
            user_data = tmp_path / name
            user_data.mkdir()
            template = f"https://127.0.0.2:{doh.sock.getsockname()[1]}/dns-query"
            (user_data / "Local State").write_text(
                json.dumps({"dns_over_https": {"mode": "secure", "templates": template}})
            )
            before = doh.connections
            url = f"http://127.0.0.1:{servers['page'].server_port}/"
            assert await run(user_data, url, expression, *args) is True
            seen[name] = doh.connections - before
    finally:
        doh.sock.close()
    assert seen["stock"] > 0, f"DoH never went around the proxy, the check proves nothing: {seen}"
    assert seen["rules"] == 0, seen
