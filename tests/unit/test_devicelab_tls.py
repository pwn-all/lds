"""Safari TLS/HTTP2 fingerprint of WebKit sessions without a browser: the fingerprint echo's JA3/JA4/Akamai math on a
recorded Safari handshake, the plan row, the report row and the reasons a session gets no route. The traffic itself
is checked in tests/integration/test_webkit_tls_session.py."""

import io
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lds.devicelab import engines, tls
from lds.devicelab.resolve import ON_DEVICE, HostInfo, resolve
from lds.devicelab.schemas import LabProfileCreate, ReportRow
from lds.diagnostics import tls_echo
from lds.runtime import tls_proxy
from lds.schemas.network import DiagnosticsSettings
from tests.unit.test_devicelab_engines import docs_of, env_of, safari_doc

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tls"
# curl_cffi 0.17 impersonate="safari270" as tls.peet.ws/api/all saw it, the same as this echo's answer
SAFARI270 = {
    "ja3_hash": "ecdf4f49dd59effc439639da29186671",
    "ja4": "t13d2013h2_a09f3c656075_7f0f34a4126d",
    "akamai": "2:0;3:100;4:2097152;9:1|10420225|0|m,s,a,p",
}


def fixture(name: str) -> bytes:
    return bytes.fromhex((FIXTURES / name).read_text().replace("\n", ""))


def test_echo_computes_ja3_and_ja4_of_a_safari_client_hello():
    """A recorded ClientHello of curl_cffi's safari270 (GREASE, ML-KEM key share): the JA3/JA4 tls.peet.ws gives."""
    h = tls_echo.parse_client_hello(fixture("safari270_client_hello.hex"))
    j3 = tls_echo.ja3(h)
    assert j3.startswith("771,4866-4867-4865-") and tls_echo.hashlib.md5(j3.encode()).hexdigest() == SAFARI270["ja3_hash"]
    assert tls_echo.ja4(h) == SAFARI270["ja4"]
    h1 = {**h, "alpn": [b"http/1.1"]}
    assert tls_echo.ja4(h1).startswith("t13d2013h1_")  # first and last character of the first ALPN
    assert tls_echo.ja4({**h, "alpn": [], "extensions": [e for e in h["extensions"] if e]})[3] == "i"  # no SNI


def test_echo_reads_the_http2_fingerprint_and_answers_over_http2():
    """The recorded h2 preface + SETTINGS + WINDOW_UPDATE + HEADERS of safari270: the Akamai fingerprint, answered
    on the request's stream as JSON in the tls.peet.ws shape."""
    sent = bytearray()
    conn = SimpleNamespace(sendall=sent.extend)
    echo = SimpleNamespace(requests=0)
    tls_echo._serve_h2(conn, io.BytesIO(fixture("safari270_h2_preface.hex")), {"ja3_hash": "x", "ja4": "y"}, echo)
    frames, p = [], 0
    while p < len(sent):
        size = int.from_bytes(sent[p : p + 3], "big")
        frames.append((sent[p + 3], struct.unpack(">I", sent[p + 5 : p + 9])[0], bytes(sent[p + 9 : p + 9 + size])))
        p += 9 + size
    data = next(payload for typ, _, payload in frames if typ == 0)
    answer = json.loads(data)
    assert answer["http2"]["akamai_fingerprint"] == SAFARI270["akamai"] and answer["http_version"] == "h2"
    assert answer["tls"] == {"ja3_hash": "x", "ja4": "y"} and echo.requests == 1
    assert (4, 0) in {(t, s) for t, s, _ in frames} and frames[-1][1] == 1  # SETTINGS; the answer on stream 1
    assert tls.fingerprint(data.decode()) == {"ja3_hash": "x", "ja4": "y", "http_version": "h2",
                                              "akamai_hash": answer["http2"]["akamai_fingerprint_hash"]}  # fmt: skip


def test_hpack_pseudo_header_order_from_the_static_table():
    # :method GET (2), :scheme https (7), :path / (4), :authority literal-indexed (1, "a.b") then a regular header
    block = bytes([0x82, 0x87, 0x84, 0x41, 0x03]) + b"a.b" + bytes([0x40 | 58 & 0x3F, 0x01]) + b"x"
    assert tls_echo.pseudo_order(block) == "m,s,p,a"


def test_fingerprint_reads_both_echo_shapes_and_says_what_is_wrong():
    flat = json.dumps({"ja3_hash": "a", "ja4": "b", "akamai_hash": "c"})  # a TLS echo's flat JSON
    assert tls.fingerprint(flat) == {"ja3_hash": "a", "ja4": "b", "akamai_hash": "c", "http_version": None}
    assert "not a fingerprint echo answer" in tls.fingerprint("<html>502</html>")["error"]
    assert "no ja3_hash/ja4" in tls.fingerprint('{"ip": "1.2.3.4"}')["error"]


def test_echo_url_is_https_and_empty_by_default():
    assert DiagnosticsSettings().tls_echo_url == ""  # offline: nothing is contacted unless set
    assert DiagnosticsSettings(tls_echo_url="https://tls.example.net/api/all").tls_echo_url
    with pytest.raises(ValueError, match="https"):
        DiagnosticsSettings(tls_echo_url="http://tls.example.net/api/all")


@pytest.fixture(autouse=True)
def curl_cffi_has_every_target(monkeypatch):
    """Hermetic in any venv (a venv without curl_cffi): every target exists unless a test says otherwise."""
    monkeypatch.setattr(tls_proxy, "supports", lambda _t: True)


def _plan(tls_here: bool, **profile):
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    host = HostInfo("linux", build, True, {"Arial"}, webkit=True, tls=tls_here, tls_reason="" if tls_here else tls.NEEDS)
    return resolve(LabProfileCreate(name="p", source_snapshot_id="s1", **profile), {"s1": safari_doc()}, host)


def test_a_webkit_session_plans_the_safari_tls_fingerprint():
    """With curl_cffi: APPLY through the LDS TLS proxy, the curl_cffi target of the snapshot's Safari; without it
    UNSUPPORTED saying how to install it; with the browser adapter off: no row (its identity is not claimed)."""
    row = next(r for r in _plan(True).rows if r.parameter == tls.PARAMETER)
    # the fixture is Safari 17.1 on macOS: the closest curl_cffi profile not newer than it
    assert (row.plan, row.mechanism, row.requested) == ("APPLY", tls.MECHANISM, {"impersonate": "safari17_0"})
    assert "OS isolation" in row.reason and row.adapter == "browser"
    row = next(r for r in _plan(False).rows if r.parameter == tls.PARAMETER)
    assert (row.plan, row.mechanism, row.alternative) == ("UNSUPPORTED", "UNSUPPORTED", ON_DEVICE)
    assert "'tls' extra" in row.reason and "pip install" in row.reason
    off = _plan(True, enabled_adapters={"browser": False})
    assert all(r.parameter != tls.PARAMETER for r in off.rows)
    chromium_host = HostInfo("linux", {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}, True,
                             set(), webkit=False, tls=True)  # fmt: skip
    chromium = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": safari_doc()}, chromium_host)
    assert all(r.parameter != tls.PARAMETER for r in chromium.rows)  # only a WebKit session has the proxy


def test_a_chrome_on_ios_session_asks_its_proxy_for_chromes_header_order():
    """Chrome on iOS is Safari's TLS (Apple's stack) with its own fetch() header order: the plan's
    requested value names it (sessions.py hands it to tls.open_route, the proxy's header_order)."""
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    host = HostInfo("linux", build, True, {"Arial"}, webkit=True, tls=True)
    doc = safari_doc(**{"platform.os_family": "ios", "browser.family": "chrome", "browser.version": "158.0.8127.86"})
    row = next(r for r in resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, host).rows
               if r.parameter == tls.PARAMETER)  # fmt: skip
    assert row.requested == {"impersonate": "safari270_ios", "header_order": "ios_chrome"}


def test_the_report_carries_the_sessions_tls_row():
    r = _plan(True)
    planned = next(x for x in r.rows if x.parameter == tls.PARAMETER)
    expect = engines.webkit_expectations(docs_of(safari_doc()))
    unsupported = tls.report_row(planned, tls.OS_ISOLATION, "", {})
    rep = engines._report(r.rows, env_of(r), expect, {}, {}, tls_row=unsupported)
    row = {x["parameter"]: x for x in rep["rows"]}[tls.PARAMETER]
    assert (row["result"], row["mechanism"], row["reason"]) == ("UNSUPPORTED", "UNSUPPORTED", tls.OS_ISOLATION)
    assert rep["summary"]["UNSUPPORTED"] >= 1


def test_without_an_echo_the_row_is_applied_but_not_verified(monkeypatch):
    planned = next(x for x in _plan(True).rows if x.parameter == tls.PARAMETER)
    route = SimpleNamespace(proxy=SimpleNamespace(impersonate="safari270"), udp_none="proxy")
    row = tls.report_row(planned, route, "", {})  # type: ignore[arg-type]
    assert isinstance(row, ReportRow) and (row.result, row.mechanism) == ("INFO", tls.MECHANISM)
    for word in (tls.NO_ECHO, "HTTP/2 to the local proxy", "nextHopProtocol", "safari270"):
        assert word in row.reason, word
    # an echo the session's network cannot reach (a proxy refusing its port): not verified; one that curl_cffi read
    # through the network and WebKit's route did not: MISMATCH
    refused = {"error": "ProxyError: cannot complete SOCKS5 connection to e. (5)"}
    monkeypatch.setattr(tls, "_expected", lambda route, url: refused)
    monkeypatch.setattr(tls, "_observed", lambda route, url, env: refused)
    row = tls.report_row(planned, route, "https://e/", {})  # type: ignore[arg-type]
    assert row.result == "INFO" and "not reachable through the session's network" in row.reason, row.reason
    monkeypatch.setattr(tls, "_expected", lambda route, url: {"ja3_hash": "a", "ja4": "b", "http_version": "h2"})
    assert tls.report_row(planned, route, "https://e/", {}).result == "MISMATCH"  # type: ignore[arg-type]
    # an offline namespace (OS isolation without a network): nothing leaves, so nothing is checked
    offline = tls.report_row(planned, SimpleNamespace(proxy=route.proxy, udp_none="offline"), "https://e/", {})
    assert offline.result == "INFO" and tls.NO_UDP["offline"] in offline.reason


def test_the_http3_row_names_the_udp_path_or_why_there_is_none():
    planned = next(x for x in _plan(True).rows if x.parameter == tls.H3_PARAMETER)
    assert (planned.plan, planned.mechanism, planned.accuracy) == ("APPLY", tls.MECHANISM, tls.ACCURACY)
    proxy = SimpleNamespace(impersonate="safari270_ios")
    row = tls.h3_row(planned, SimpleNamespace(proxy=proxy, udp_path=tls.UDP_RELAY, udp_none="proxy"))  # type: ignore[arg-type]
    assert row.result == "INFO" and tls.UDP_RELAY in row.reason and "safari270_ios" in row.reason
    none = tls.h3_row(planned, SimpleNamespace(proxy=proxy, udp_path="", udp_none="proxy"))  # type: ignore[arg-type]
    assert (none.result, none.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and tls.NO_UDP["proxy"] in none.reason
    assert tls.h3_row(planned, tls.OS_ISOLATION).reason == tls.OS_ISOLATION


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper's network namespaces are Linux's")
async def test_os_isolation_routes_every_network_but_direct_and_says_why_not(monkeypatch, tmp_path):
    """OS isolation: a tunnel, a proxy or SSH network and no network each get the proxy in lds-helper's
    namespace of the session; a proxy network's spec (0600) carries its gateway (the resolved spec, lds-helper's
    socket, the namespace's tun relay), a tunnel's and an offline one's none; a direct network gets no route, nor does
    a tunnel network without OS isolation; a proxy that does not start there is said (and the namespace released);
    without curl_cffi the reason says how to install it."""
    import subprocess
    import sys

    nets = {"wg": SimpleNamespace(id="wg", kind="wireguard", config={}),
            "s5": SimpleNamespace(id="s5", kind="socks5", config={"dns_servers": ["9.9.9.9"]}),
            "d": SimpleNamespace(id="d", kind="direct", config={})}  # fmt: skip

    async def get(nid):
        return nets[nid]

    async def resolved_spec(nid):
        return {"kind": "socks5", "host": "203.0.113.5", "port": 1080, "password": "pw", "udp_associate": True}

    released: list[str] = []
    specs: list[tuple[str | None, dict, int]] = []
    paths: list[Path] = []

    class Iso:
        async def available(self):
            return True

        async def prepare(self, p):
            assert p.id == "0e5c1d7a-1c2b-4d3e-8f90-123456789abc"
            kind = {"wg": "wireguard", "s5": "proxy", None: "none"}[p.network_id]
            return {"namespace": {"kind": kind, **({"udp_tun": "ldsu1"} if kind == "proxy" else {})}}

        async def spawn(self, p, argv, log):
            assert argv[1:4] == ["-m", "lds.runtime.tls_proxy", "--spec"], argv
            spec = Path(argv[4])
            specs.append((p.network_id, json.loads(spec.read_text()), spec.stat().st_mode & 0o777))
            paths.append(spec)
            log.write_text("ModuleNotFoundError: No module named 'curl_cffi'\n")
            proc = subprocess.Popen([sys.executable, "-c", "pass"])
            proc.wait()  # the proxy's process ended before its socket appeared
            return proc.pid

        async def release(self, sid):
            released.append(sid)

    c = SimpleNamespace(networks=SimpleNamespace(get=get, resolved_spec=resolved_spec), extras={}, db=None,
                        settings=SimpleNamespace(helper_socket=tmp_path / "helper.sock", data_dir=tmp_path))  # fmt: skip
    monkeypatch.setattr(tls_proxy, "available", lambda: True)
    monkeypatch.setattr(tls.net_settings, "load", _settings)
    sid = "0e5c1d7a-1c2b-4d3e-8f90-123456789abc"
    assert await tls.open_route(c, {"isolation": "os", "network_id": "d"}, "safari270", session_id=sid) == tls.OS_ISOLATION
    why = await tls.open_route(c, {"isolation": "process", "network_id": "wg"}, "safari270")
    assert isinstance(why, str) and "needs OS isolation" in why
    why = await tls.open_route(c, {"isolation": "os", "network_id": "wg"}, "safari270", session_id=sid)
    assert isinstance(why, str) and "lds-helper is not running" in why  # no isolation subsystem
    c.extras["isolation"] = Iso()
    for browser in ({"isolation": "os", "network_id": "wg"}, {"isolation": "os", "network_id": "s5"},
                    {"isolation": "os"}):  # fmt: skip
        why = await tls.open_route(c, browser, "safari270", session_id=sid)
        assert isinstance(why, str) and "curl_cffi" in why and released[-1] == sid, why
    (wg, wg_spec, mode), (s5, s5_spec, _), (offline, none_spec, _) = specs
    assert (wg, s5, offline, mode) == ("wg", "s5", None, 0o600)
    assert "gateway" not in wg_spec and "gateway" not in none_spec and wg_spec["h3"] and not none_spec["h3"]
    gw = s5_spec["gateway"]
    assert gw["spec"]["host"] == "203.0.113.5" and gw["helper_socket"] == str(tmp_path / "helper.sock")
    assert (gw["profile_id"], gw["udp_tun"], gw["dns_servers"], s5_spec["h3"]) == (sid, "ldsu1", ["9.9.9.9"], True)
    assert not any(p.exists() for p in paths)  # each spec (the proxy's password) went with its route
    monkeypatch.setattr(tls_proxy, "available", lambda: False)
    why = await tls.open_route(c, {}, "safari270")
    assert isinstance(why, str) and tls.NEEDS in why and "pip install" in why


def test_capability_matrix_and_engine_warning_say_whether_the_fingerprint_is_applied():
    from lds.devicelab.capabilities import apply_rows

    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    group = "network: Safari TLS/HTTP2 fingerprint on WebKit"
    on = {r["group"]: r for r in apply_rows(HostInfo("linux", build, True, set(), webkit=True, tls=True))}[group]
    off = {r["group"]: r for r in apply_rows(HostInfo("linux", build, True, set(), webkit=True, tls_reason=tls.NEEDS))}
    assert (on["status"], on["mechanism"]) == ("partial", tls.MECHANISM) and "HTTP/3 with that model" in on["reason"]
    assert off[group]["status"] == "unsupported" and off[group]["reason"] == tls.NEEDS
    for here, word in ((True, "LDS TLS proxy"), (False, "'tls' extra")):
        issue = next(i for i in _plan(here).issues if i.code == "engine_not_reproducible")
        assert word in issue.message, issue.message


async def test_no_route_for_a_target_the_installed_curl_cffi_lacks(monkeypatch):
    # an older curl_cffi without e.g. safari270 would answer 502 to every request: UNSUPPORTED with the upgrade instead
    monkeypatch.setattr(tls_proxy, "available", lambda: True)
    monkeypatch.setattr(tls_proxy, "supports", lambda _t: False)
    why = await tls.open_route(SimpleNamespace(), {}, "safari270")
    assert why == tls.NO_TARGET.format(target="safari270") and "curl_cffi>=0.17" in why and "pip install -U" in why
    planned = next(x for x in _plan(True).rows if x.parameter == tls.PARAMETER)
    assert tls.report_row(planned, why, "", {}).result == "UNSUPPORTED"
    # the plan says so too: it does not promise the fingerprint the report will call UNSUPPORTED
    assert (planned.plan, planned.mechanism) == ("UNSUPPORTED", "UNSUPPORTED")
    assert planned.reason.startswith(tls.NO_TARGET.format(target="safari17_0")), planned.reason


async def _settings(_db):
    from lds.schemas.network import NetworkSettings

    return NetworkSettings()


async def test_a_failure_after_the_gateway_started_stops_it_and_removes_the_ca(monkeypatch):
    # the gateway holds the profile's dialer and secrets: it never outlives a route that failed to open
    monkeypatch.setattr(tls_proxy, "available", lambda: True)
    stopped, ca_dirs = [], []

    class Gateway:
        port = 1

        def __init__(self, _dialer, blocked=frozenset(), block_local=True, resolvers=()):
            pass

        async def start(self):
            pass

        async def stop(self):
            stopped.append(True)

        def refuses(self, _host, _port):
            return False

    def no_ca(*, ca_dir, impersonate):
        ca_dirs.append(ca_dir)
        raise OSError("cannot create the CA")

    monkeypatch.setattr(tls, "Socks5Gateway", Gateway)
    monkeypatch.setattr(tls_proxy, "TlsProxy", no_ca)
    monkeypatch.setattr(tls.net_settings, "load", _settings)
    with pytest.raises(OSError, match="CA"):
        await tls.open_route(SimpleNamespace(db=None), {}, "safari270")
    assert stopped == [True] and ca_dirs and not Path(ca_dirs[0]).exists()


async def test_the_route_blocks_trackers_where_the_chromium_gateway_does(monkeypatch, tmp_path):
    """The session's environment with block_trackers on a proxy network: the gateway gets the imported lists, as the
    Chromium runtime's gateway does; direct and no network get none (as for Chromium)."""
    monkeypatch.setattr(tls_proxy, "available", lambda: True)
    stored = tmp_path / "list.txt"
    stored.write_text("tracker.example\n")

    async def paths(_db, _data_dir):
        return [str(stored)]

    seen = []

    class Gateway:
        port = 1

        def __init__(self, _dialer, blocked=frozenset(), block_local=True, resolvers=()):
            seen.append(blocked)

        async def start(self):
            pass

        async def stop(self):
            pass

        def refuses(self, _host, _port):
            return False

    class Proxy:
        url = "http://127.0.0.1:2"

        def __init__(self, *, ca_dir, impersonate):
            self.impersonate = impersonate

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(tls.net_settings, "blocklist_paths", paths)
    monkeypatch.setattr(tls.net_settings, "load", _settings)
    monkeypatch.setattr(tls, "Socks5Gateway", Gateway)
    monkeypatch.setattr(tls, "build_dialer", lambda spec: spec)
    monkeypatch.setattr(tls_proxy, "TlsProxy", Proxy)
    nets = {"p": SimpleNamespace(id="p", kind="socks5", config={}), "d": SimpleNamespace(id="d", kind="direct", config={})}

    async def get(nid):
        return nets[nid]

    async def resolved_spec(nid):
        return {"kind": nets[nid].kind}

    async def exit_location(nid):  # never checked: no exit IP for the relay's STUN tier 3
        return None

    c = SimpleNamespace(networks=SimpleNamespace(get=get, resolved_spec=resolved_spec, exit_location=exit_location),
                        db=None,
                        settings=SimpleNamespace(data_dir=tmp_path))  # fmt: skip
    on = {"block_trackers": True}
    for browser, want in (({"network_id": "p", "environment": on}, {"tracker.example"}),
                          ({"network_id": "p", "environment": {}}, set()),
                          ({"network_id": "d", "environment": on}, set()),
                          ({"environment": on}, set())):  # fmt: skip
        route = await tls.open_route(c, browser, "safari270")
        assert isinstance(route, tls.Route) and seen[-1] == want, browser
        await route.close()


def test_the_echo_waits_for_a_client_hello_split_across_tcp_segments():
    # ~1.5 KB here, ~1.8 KB with a post-quantum share: more than one 1500-MTU segment on a LAN
    import socket
    import time

    hello = fixture("safari270_client_hello.hex")
    echo = tls_echo.TlsEcho("localhost")
    try:
        with socket.create_connection(("127.0.0.1", echo.port), timeout=10) as s:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.sendall(hello[:700])
            time.sleep(0.3)
            s.sendall(hello[700:])
            assert s.recv(1)[:1] == b"\x16"  # the server's handshake answer, not a dropped connection
    finally:
        echo.close()


async def test_the_route_refuses_local_destinations_in_the_proxy_and_the_gateway(monkeypatch, tmp_path):
    """Settings → Network block_local_destinations reaches the session's gateway, and the TLS proxy refuses a
    local destination before any upstream request (a CONNECT is closed without a tunnel, a plain-HTTP request without
    an answer)."""
    import socket

    from lds.schemas.network import NetworkSettings

    monkeypatch.setattr(tls_proxy, "available", lambda: True)
    monkeypatch.setattr(tls_proxy, "supports", lambda _t: True)
    for block in (True, False):

        async def load(_db, block=block):
            return NetworkSettings(block_local_destinations=block)

        monkeypatch.setattr(tls.net_settings, "load", load)
        route = await tls.open_route(SimpleNamespace(db=None), {}, "safari270")
        try:
            assert route.gateway.block_local is block and route.proxy.refuse == route.gateway.refuses
            with socket.create_connection(route.proxy.address, timeout=5) as s:
                s.sendall(b"CONNECT 127.0.0.1:22 HTTP/1.1\r\nHost: 127.0.0.1:22\r\n\r\n")
                answer = s.recv(64)
            assert (answer == b"") is block, answer  # refused: closed; allowed: the tunnel opens
            if block:  # a plain-HTTP request (absolute URI) to a local destination: closed, nothing goes upstream
                with socket.create_connection(route.proxy.address, timeout=5) as s:
                    s.sendall(b"GET http://127.0.0.1:22/ HTTP/1.1\r\nHost: 127.0.0.1:22\r\n\r\n")
                    assert s.recv(64) == b""
                assert route.gateway.snapshot()["connections"] == 0
            assert route.gateway.refuses("192.168.0.1", 80) is block  # the capture page skips the proxy (ignore-hosts)
        finally:
            await route.close()


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper's network namespaces are Linux's")
def test_only_this_users_connections_reach_the_namespaced_proxy(monkeypatch):
    """The listener on this host passes only this user's connections into the namespace, the proxy there serves
    only a control connection of its own user, and its socket appears only once it accepts (LDS connects at once)."""
    import os
    import socket
    import tempfile
    import threading
    import time

    with tempfile.TemporaryDirectory(prefix="lds-pass-") as d:
        ctl_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ctl_srv.bind(f"{d}/ctl")
        ctl_srv.listen(1)
        listener = tls_proxy.PassingListener(f"{d}/ctl")
        ctl, _ = ctl_srv.accept()
        ctl.settimeout(1)
        try:
            monkeypatch.setattr(tls_proxy, "peer_is_this_user", lambda peer, local: False)
            with socket.create_connection(("127.0.0.1", listener.port), timeout=5) as c:
                assert c.recv(1) == b""  # closed, not passed
            with pytest.raises(TimeoutError):
                socket.recv_fds(ctl, 1, 4)
            monkeypatch.setattr(tls_proxy, "peer_is_this_user", lambda peer, local: True)
            with socket.create_connection(("127.0.0.1", listener.port), timeout=5):
                msg, fds, _flags, _addr = socket.recv_fds(ctl, 1, 4)
                assert msg == b"c" and len(fds) == 1
                os.close(fds[0])
        finally:
            listener.close()
            ctl.close()
            ctl_srv.close()

        path, ended = Path(d) / "proxy.sock", []

        def serve():
            try:
                tls_proxy.serve_passed(None, path, accept_timeout=1)  # type: ignore[arg-type]
            except TimeoutError as e:
                ended.append(e)

        monkeypatch.setattr(tls_proxy.os, "getuid", lambda: os.geteuid() + 1)  # the caller is a stranger to it
        t = threading.Thread(target=serve)
        t.start()
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.005)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.connect(str(path))  # accepting as soon as it exists
            c.settimeout(5)
            assert c.recv(1) == b""  # a stranger's control connection is closed
        t.join(5)
        assert ended and not t.is_alive()  # and none of its own user came


def _upstream(kind: str) -> SimpleNamespace:
    """A loopback upstream: "poll" never answers; "ws" echoes one WebSocket message, then answers the page's close;
    "ws-closes" echoes one, then closes (1001) itself; "tls" accepts TCP and never answers the TLS handshake. Each
    reads until the route closes its connection."""
    import contextlib
    import socket
    import threading

    from lds.runtime.tls_proxy import websocket

    srv = socket.create_server(("127.0.0.1", 0))
    up = SimpleNamespace(port=srv.getsockname()[1], seen=threading.Event(), ended=threading.Event(), got=None)

    def serve():
        conn, _ = srv.accept()
        with conn, conn.makefile("rb") as fp, contextlib.suppress(OSError):
            if kind != "tls":
                head = tls_proxy._read_headers(fp)
            if kind.startswith("ws"):
                key = websocket.accept_key(tls_proxy._get(head, "sec-websocket-key") or "").encode()
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             b"Sec-WebSocket-Accept: " + key + b"\r\n\r\n")
                msg = websocket.read_message(fp)
                websocket.write_message(conn, 0x1, msg[1] if msg else b"")
            up.seen.set()
            if kind == "ws-closes":
                websocket.write_message(conn, 0x8, struct.pack(">H", 1001) + b"bye")
            if kind.startswith("ws"):
                up.got = websocket.read_message(fp)  # a close that came through the route (None: the route cut it)
                if up.got and kind == "ws":
                    websocket.write_message(conn, 0x8, up.got[1])
            while fp.read1(4096):  # until the route closes this connection
                pass
        up.ended.set()
        srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return up


def _ws_open(browser, port):
    """The page opens a WebSocket to the upstream at `port` through the route and gets one echo back. Returns the
    page's reader: it may hold what came after the echo."""
    from lds.runtime.tls_proxy import websocket

    browser.sendall(f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
                    "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                    "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n".encode())
    fp = browser.makefile("rb")
    assert b" 101 " in fp.readline()
    tls_proxy._read_headers(fp)
    websocket.write_message(browser, 0x1, b"lds-ping")
    assert websocket.read_message(fp) == (0x1, b"lds-ping")  # the WebSocket is live through the route
    return fp


def _leak_check():
    """What a test leaves behind: the threads (the proxy's handlers, the WebSocket pump, the upstreams) and file
    descriptors opened after this call; another test's leftovers closing meanwhile do not count."""
    import contextlib
    import os
    import threading

    import psutil

    def fds():
        if not os.path.isdir("/proc/self/fd"):  # Windows, macOS: the sockets and files open in this process
            me = psutil.Process()
            return {f"{c.laddr} {c.raddr}" for c in me.net_connections("all")} | {f.path for f in me.open_files()}
        out = set()
        for fd in os.listdir("/proc/self/fd"):
            with contextlib.suppress(OSError):
                out.add((fd, os.readlink(f"/proc/self/fd/{fd}")))
        return {(fd, what) for fd, what in out if not what.startswith("/proc/")}  # listdir's own

    before, threads = fds(), set(threading.enumerate())

    def leaked():
        new = [t.name for t in threading.enumerate() if t not in threads and not t.name.startswith("asyncio_")]
        return new, sorted(fds() - before)

    return leaked


async def _settles(cond, wait: float = 5) -> bool:
    import asyncio
    import gc
    import time

    deadline = time.monotonic() + wait
    while not cond() and time.monotonic() < deadline:
        gc.collect()  # curl_cffi leaves the handle of a failed streamed request in a reference cycle
        await asyncio.sleep(0.05)
    return cond()


def _loopback_route(monkeypatch):
    from lds.schemas.network import NetworkSettings

    async def load(_db):
        return NetworkSettings(block_local_destinations=False)  # the upstreams are on loopback

    monkeypatch.setattr(tls.net_settings, "load", load)
    return tls.open_route(SimpleNamespace(db=None), {}, "safari270")


@pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the JA3 engine) is not installed")
async def test_closing_the_route_ends_a_websocket_and_a_hanging_upstream_at_once(monkeypatch):
    """Route.close() waited minutes while a handler read its upstream (a WebSocket after
    networktest.twilio.com). Closing cuts in-flight connections on both sides within a bound: the browser's sockets
    and the upstreams' close, the gateway's relays and the proxy's handler threads end. Plain-HTTP requests and CONNECT
    tunnels (how HTTPS and WSS pages come): TLS terminates there, wrap_socket detaches the browser's socket and the
    proxy must still reach it."""
    import asyncio
    import contextlib
    import socket
    import ssl
    import time

    leaked = _leak_check()
    up = {name: _upstream(name) for name in ("poll", "ws", "tls")}
    route = await _loopback_route(monkeypatch)
    assert isinstance(route, tls.Route)
    browser = [socket.create_connection(route.proxy.address, timeout=10) for _ in range(4)]

    def tunnel(i):  # CONNECT, then TLS with the proxy (the browser's end: the test trusts any certificate)
        browser[i].sendall(f"CONNECT 127.0.0.1:{up['tls'].port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):  # the proxy says nothing more until the ClientHello
            head += browser[i].recv(4096)
        assert b" 200 " in head
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        browser[i] = ctx.wrap_socket(browser[i], server_hostname="127.0.0.1")  # the proxy's wrap_socket detached its own

    def open_all():
        browser[0].sendall(f"GET http://127.0.0.1:{up['poll'].port}/poll HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        _ws_open(browser[1], up["ws"].port)
        tunnel(2)
        browser[2].sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")  # its upstream hangs in the TLS handshake
        tunnel(3)  # an idle keep-alive tunnel: no request, no upstream
        assert all(u.seen.wait(10) for u in up.values())

    try:
        await asyncio.to_thread(open_all)
        assert route.gateway.snapshot()["active"] == 3
        start = time.monotonic()
        await asyncio.wait_for(route.close(), 10)
        assert time.monotonic() - start < 3
        for s in browser:  # the browser's side: closed, no answer is coming (not a late 502)
            assert await asyncio.to_thread(s.recv, 1) == b""
        assert time.monotonic() - start < 4
        for name, u in up.items():  # the upstream's side: closed by the gateway
            assert await asyncio.to_thread(u.ended.wait, 3), name
        assert route.gateway.snapshot()["active"] == 0 and not route.gateway._open
    finally:
        for s in browser:
            s.close()
        with contextlib.suppress(TimeoutError):  # a close that hangs fails above, not here
            await asyncio.wait_for(route.close(), 10)
    # the handlers blocked in curl end once the gateway cut their connections
    assert await _settles(lambda: leaked() == ([], [])), leaked()


@pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the JA3 engine) is not installed")
@pytest.mark.parametrize("closer", ["page", "page-eof", "upstream"])
async def test_a_closed_websocket_ends_without_the_route_closing(monkeypatch, closer):
    """A close goes through the route. The page's (a close frame, or only the end of its connection) goes upstream as
    sent; the server answers with its own and the relay ends. The upstream's goes to the page and the relay answers
    it with its code. The upstream WebSocket, its gateway relay and the handler thread do not wait for Route.close()."""
    import asyncio
    import socket

    from lds.runtime.tls_proxy import websocket

    page_close = struct.pack(">H", 1000) + b"bye"
    leaked = _leak_check()
    up = _upstream("ws-closes" if closer == "upstream" else "ws")
    route = await _loopback_route(monkeypatch)
    served = _leak_check()  # what serving the connection adds to the open route
    browser = socket.create_connection(route.proxy.address, timeout=10)

    def close():
        fp = _ws_open(browser, up.port)
        if closer == "page":
            websocket.write_message(browser, 0x8, page_close)  # unmasked: read_message accepts both
        if closer != "upstream":
            browser.shutdown(socket.SHUT_WR)
        with fp:
            assert websocket.read_message(fp) == (0x8, b"")  # the proxy's close to the page, then the end
            assert fp.read() == b""
        browser.close()  # as a browser does then; the pump reading the page ends

    try:
        await asyncio.to_thread(close)
        assert await asyncio.to_thread(up.ended.wait, 5)
        sent = {"page": page_close, "page-eof": b"", "upstream": struct.pack(">H", 1001)}[closer]
        assert up.got == (0x8, sent)
        # before Route.close(): no handler thread, WebSocket pump or gateway relay is left
        assert await _settles(lambda: not served()[0] and route.gateway.snapshot()["active"] == 0), served()
    finally:
        browser.close()
        await asyncio.wait_for(route.close(), 10)
    assert await _settles(lambda: leaked() == ([], [])), leaked()


# ---- the capture page's network echo ------------------------------------------------------------------------------
def _syn(ttl: int = 64, df: bool = True, ip_id: int = 0, window: int = 64240, options: bytes = b"", dport: int = 8443):
    """An IPv4 TCP SYN from 192.0.2.7:51000 as a raw socket hands it over (IP header on)."""
    options += b"\0" * (-len(options) % 4)
    tcp = struct.pack(">HHIIBBHHH", 51000, dport, 1, 0, (20 + len(options)) // 4 << 4, 0x02, window, 0, 0) + options
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), ip_id, 0x4000 if df else 0, ttl, 6, 0,
                     bytes([192, 0, 2, 7]), bytes([198, 51, 100, 1]))  # fmt: skip
    return ip + tcp


LINUX_OPTS = bytes([2, 4, 0x05, 0xB4, 4, 2, 8, 10]) + struct.pack(">II", 12345, 0) + bytes([1, 3, 3, 7])
MAC_OPTS = (bytes([2, 4, 0x05, 0xB4, 1, 3, 3, 6, 1, 1, 8, 10]) + struct.pack(">II", 777, 0) + bytes([4, 2, 0, 0]))


def test_the_echo_reads_a_syn_as_p0f_and_ja4t_do():
    (peer, linux) = tls_echo.parse_syn(_syn(options=LINUX_OPTS), 8443)
    assert peer == ("192.0.2.7", 51000)
    assert linux["options"] == ["mss", "sok", "ts", "nop", "ws"] and (linux["mss"], linux["window_scale"]) == (1460, 7)
    assert linux["p0f"] == "4:64+0:0:1460:64240,7:mss,sok,ts,nop,ws:df:0" and linux["ja4t"] == "64240_2-4-8-1-3_1460_7"
    _, mac = tls_echo.parse_syn(_syn(ttl=62, ip_id=4242, window=65535, options=MAC_OPTS), 8443)
    assert (mac["initial_ttl"], mac["distance"]) == (64, 2) and mac["options"][-1] == "eol+1"
    assert mac["p0f"] == "4:64+2:0:1460:65535,6:mss,nop,ws,nop,nop,ts,sok,eol+1:df,id+:0"
    assert mac["ja4t"] == "65535_2-1-3-1-1-8-4-0-0_1460_6"  # FoxIO's 'Mac OSX/iPhone' (lds.network.tcpfp)
    assert tls_echo.parse_syn(_syn(options=LINUX_OPTS, dport=443), 8443) is None  # another port
    assert tls_echo.parse_syn(_syn(options=LINUX_OPTS)[:30], 8443) is None  # cut short


def test_the_echo_lists_the_client_hello_in_the_order_sent():
    h = tls_echo.parse_client_hello(fixture("safari270_client_hello.hex"))
    f = tls_echo.hello_fields(h)
    assert f["alpn"] == ["h2", "http/1.1"] and f["key_shares"] and set(f["key_shares"]) <= set(f["groups"])
    assert f["extensions"] == h["extensions"] and any(tls_echo._grease(c) for c in f["ciphers"])  # GREASE kept
    assert tls_echo.ja4_r(h).startswith(SAFARI270["ja4"].split("_")[0] + "_")
    json.dumps(f)  # JSON as it is


def test_the_echo_decodes_the_http2_headers_and_answers_cors():
    pytest.importorskip("hpack")
    sent = bytearray()
    echo = SimpleNamespace(requests=0, cors_origins=("https://capture.example",))
    tls_echo._serve_h2(SimpleNamespace(sendall=sent.extend), io.BytesIO(fixture("safari270_h2_preface.hex")),
                       {"ja3_hash": "x"}, echo, lambda: {"tcp": None})  # fmt: skip
    data = sent[sent.rindex(b'{"http_version"') :]
    answer = json.loads(bytes(data))
    names = [k for k, _ in answer["http2"]["headers"]]
    assert names[:4] == [":method", ":scheme", ":authority", ":path"] and "user-agent" in names  # curl_cffi's Safari
    assert answer["http2"]["pseudo_order"] == "m,s,a,p" and answer["tcp"] is None
    assert b"cache-control" in sent and b"access-control-allow-origin" not in sent  # no Origin in this request


def test_the_capture_echo_answers_http1_and_http2_with_cors(tmp_path):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("h2")
    from lds.diagnostics.testlab import self_signed

    cert, key = self_signed("localhost")
    (tmp_path / "c.pem").write_bytes(cert)
    (tmp_path / "k.pem").write_bytes(key)
    ctx = __import__("ssl").create_default_context(cadata=cert.decode())
    try:
        echo = tls_echo.TlsEcho(cert_file=str(tmp_path / "c.pem"), key_file=str(tmp_path / "k.pem"),
                                cors_origins=("https://page.example",), syn=True)  # fmt: skip
    except PermissionError:  # no CAP_NET_RAW: the rest without the SYN
        echo = tls_echo.TlsEcho(cert_file=str(tmp_path / "c.pem"), key_file=str(tmp_path / "k.pem"),
                                cors_origins=("https://page.example",))  # fmt: skip
    try:
        for http2 in (False, True):
            with httpx.Client(verify=ctx, http2=http2) as c:
                r = c.get(f"https://localhost:{echo.port}/fp", headers={"Origin": "https://page.example", "X-A": "1"})
            got = r.json()
            assert r.headers["access-control-allow-origin"] == "https://page.example"
            assert got["tls"]["ja4"].startswith("t13") and ("h2" in got["tls"]["alpn"]) == http2  # as httpcore sent
            headers = (got["http2"] if http2 else got["http1"])["headers"]
            assert [k.lower() for k, _ in headers].index("origin") < [k.lower() for k, _ in headers].index("x-a")
            assert got["http_version"] == ("h2" if http2 else "HTTP/1.1") and "quic" in got
        r = httpx.get(f"https://localhost:{echo.port}/fp", verify=ctx, headers={"Origin": "https://other.example"})
        assert "access-control-allow-origin" not in r.headers  # only the capture page's origin
    finally:
        echo.close()


def test_the_echo_answers_a_loopback_verify_page_only_when_told_to():
    # a Device Lab session's capture page is http://127.0.0.1:<port>/lab.html: it reads the device's echo
    page = SimpleNamespace(cors_origins=("https://capture.example",), loopback_origins=True)
    assert ("access-control-allow-origin", "http://127.0.0.1:20417") in tls_echo._cors(page, "http://127.0.0.1:20417")
    assert ("access-control-allow-origin", "http://localhost:8790") in tls_echo._cors(page, "http://localhost:8790")
    for other in ("http://127.0.0.1.evil.example", "https://127.0.0.1:1", "http://10.0.0.1:80", "null"):
        assert len(tls_echo._cors(page, other)) == 1, other  # cache-control only
    page.loopback_origins = False
    assert len(tls_echo._cors(page, "http://127.0.0.1:20417")) == 1


def test_the_verify_page_names_the_echo_with_the_capture_servers_referrer_policy(tmp_path, monkeypatch):
    from lds.diagnostics import browser as diag_browser

    # the built page's inline script carries "</head>" in its own text before the document's
    (tmp_path / "capture.html").write_bytes(b"<html><head><script>x='</head>'</script></head><body></body></html>")
    monkeypatch.setattr(diag_browser, "CAPTURE_PAGE", tmp_path / "capture.html")
    assert diag_browser.capture_page("") == (tmp_path / "capture.html").read_bytes()
    assert diag_browser.capture_page("http://plain.example/") == (tmp_path / "capture.html").read_bytes()
    page = diag_browser.capture_page('https://echo.example:8443/fp"><script>')
    head = b'<head>\n<meta name="lds-echo" content="https://echo.example:8443/fp&quot;&gt;&lt;script&gt;">\n'
    assert page.startswith(b"<html>" + head + b'<meta name="referrer" content="no-referrer"><script>x=')


def test_the_pseudo_header_order_follows_the_decoded_names_on_a_reused_connection():
    """A second request on a connection names :authority from the dynamic table (index 62): the static-table
    reading stops there, the decoded list does not."""
    hpack = pytest.importorskip("hpack")
    first = [(":method", "GET"), (":authority", "a.example:8443"), (":scheme", "https"), (":path", "/fp")]
    second = [*first[:3], (":path", "/x")]
    enc = hpack.Encoder()
    blocks = [enc.encode(first), enc.encode(second)]
    assert tls_echo.pseudo_order(blocks[1]) == "m"  # the limit of the static table
    stream = tls_echo._PREFACE + tls_echo._frame(4, 0, 0, struct.pack(">HI", 1, 65536))
    stream += tls_echo._frame(1, 0x5, 1, blocks[0]) + tls_echo._frame(1, 0x5, 3, blocks[1])
    sent = bytearray()
    tls_echo._serve_h2(SimpleNamespace(sendall=sent.extend), io.BytesIO(stream), {}, SimpleNamespace(requests=0))
    answers, p = [], 0
    while p < len(sent):
        size = int.from_bytes(sent[p : p + 3], "big")
        if sent[p + 3] == 0:  # DATA
            answers.append(json.loads(bytes(sent[p + 9 : p + 9 + size])))
        p += 9 + size
    assert [a["http2"]["pseudo_order"] for a in answers] == ["m,a,s,p", "m,a,s,p"]
    assert all(a["http2"]["akamai_fingerprint"].endswith("|m,a,s,p") for a in answers)


def test_a_quic_hello_from_before_the_connection_began_is_not_its_own():
    """A QUIC Initial is matched by address only: one that arrived before the connection began (an earlier browser
    behind the same home network's address) is not taken for it."""
    recent = tls_echo._Recent()
    recent.put("198.51.100.7", {"ja4": "q13d0313h3"})
    arrived = recent._seen["198.51.100.7"][0]
    assert recent.get("198.51.100.7", since=arrived + 0.5) is None
    assert recent.get("198.51.100.7", since=arrived) == {"ja4": "q13d0313h3"}


def test_http2_padding_follows_the_header_block():
    sent = bytearray()
    headers = bytes([2, 0x82, 0x87, 0x84, 0, 0])
    stream = tls_echo._PREFACE + tls_echo._frame(1, 0x0D, 1, headers)
    tls_echo._serve_h2(SimpleNamespace(sendall=sent.extend), io.BytesIO(stream), {}, SimpleNamespace(requests=0))
    assert b"|m,s,p" in sent


def test_partial_fingerprint_does_not_verify_http2(monkeypatch):
    planned = next(x for x in _plan(True).rows if x.parameter == tls.PARAMETER)
    route = SimpleNamespace(proxy=SimpleNamespace(impersonate="safari270"), udp_none="proxy")
    echo = {"ja3_hash": "a", "ja4": "b", "http_version": "h2", "akamai_hash": None}
    monkeypatch.setattr(tls, "_expected", lambda *args: echo)
    monkeypatch.setattr(tls, "_observed", lambda *args: echo.copy())
    assert tls.report_row(planned, route, "https://echo.example/", {}).result == "INFO"
    echo["akamai_hash"] = "c"
    assert tls.report_row(planned, route, "https://echo.example/", {}).result == "APPLIED"
