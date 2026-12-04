"""The TLS route of WebKit Device Lab sessions for profiles with OS isolation: the session's LDS TLS proxy
runs inside a network namespace of the session, which lds-helper prepares on the profile's network: a WireGuard or
OpenVPN tunnel, a proxy (its gateway in the namespace on lds-helper's sockets, UDP through the tun relay where the
proxy relays it) or none (offline). The session's WebRTC relay takes UDP sockets made in that namespace.

Setup as for tests/integration/test_netns_browser.py (root: `python -m tests.network.netns_lab up` and an lds-helper
whose --runtime-python venv has this checkout's lds and curl_cffi); run as that regular user. Skipped otherwise. The
WebKit and session checks also need the LDS-patched WebKitGTK and the built capture page."""

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from lds.devicelab import tls
from lds.diagnostics.browser import CAPTURE_PAGE
from lds.runtime import tls_proxy, webkit
from tests.conftest import UNLOCATED_LAB, allow_local_destinations, no_webkitgtk, webkit_or_fail
from tests.integration.test_devicelab_sessions import lab_profile, safari_doc

LAB = Path("/tmp/lds-netns-lab/lab.json")
HELPER = Path(os.environ.get("LDS_HELPER_SOCKET", "/run/lds-helper.sock"))
pytestmark = [
    pytest.mark.skipif(not (LAB.exists() and HELPER.exists()), reason="netns lab or lds-helper not running"),
    pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed"),
    # lds-helper does not serve uid 0: under root the route is never a namespace (netns lane, DEVELOPMENT.md)
    pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0,
                       reason="run as the user lds-helper serves (netns lane); see DEVELOPMENT.md"),
]
TUNNELS = [("wg_conf", "wg_echo", "10.77.0."), ("ovpn_conf", "ovpn_echo", "10.88.0.")]


@pytest.fixture
def settings(settings):
    settings.helper_socket = HELPER
    return settings


@pytest.fixture
def lab_info():
    return json.loads(LAB.read_text())


async def import_net(api, path):
    r = await api.post("/networks/import", files={"file": (Path(path).name, Path(path).read_bytes())})
    assert r.status_code == 201, r.text
    return r.json()["networks"][0]["id"]


def get(route, url, timeout=30):
    """A plain-HTTP request through the route (the proxy re-originates it with curl_cffi in the namespace): the
    page's text, or "ERR ..." when nothing came back."""
    from curl_cffi import requests as creq

    with creq.Session(proxies={"http": route.url}, trust_env=False) as s:
        try:
            r = s.get(url, timeout=timeout)
        except creq.RequestsError as e:
            return f"ERR {e}"
        return r.text if r.status_code == 200 else f"ERR {r.status_code}"


@pytest.mark.parametrize("conf,echo,prefix", TUNNELS)
async def test_the_route_leaves_through_the_profiles_tunnel(api, container, lab_info, conf, echo, prefix):
    """The proxy's requests leave through the tunnel (the echo sees the tunnel address), a service this host reaches
    directly is out of reach (kill switch), and the namespace goes with the route."""
    net = await import_net(api, lab_info[conf])
    sid = str(uuid.uuid4())
    route = await tls.open_route(container, {"isolation": "os", "network_id": net}, "safari270", session_id=sid)
    assert isinstance(route, tls.NetnsRoute), route
    ns = Path(f"/run/netns/lds-{sid.replace('-', '')[:12]}")
    try:
        assert ns.exists()
        assert (await asyncio.to_thread(get, route, f"http://{lab_info[echo]}/")).startswith(prefix)
        # a service this host reaches directly: no answer from the namespace (the tunnel does not route to it)
        assert (await asyncio.to_thread(get, route, f"http://{lab_info['host_echo']}/", 5)).startswith("ERR")
        if not no_webkitgtk():
            webkit_or_fail()
            out = await asyncio.to_thread(webkit.run, {}, f"http://{lab_info[echo]}/",
                                          script="document.body.innerText", proxy=route.url)  # fmt: skip
            assert out["result"].startswith(prefix), out
    finally:
        await route.close()
    assert not ns.exists()


@pytest.mark.parametrize("conf,stun,prefix", [("wg_conf", "wg_stun", "10.77.0."), ("ovpn_conf", "ovpn_stun", "10.88.0.")])
async def test_webrtc_of_a_tunnel_route_reaches_stun_through_the_tunnel(api, container, lab_info, conf, stun, prefix):
    """The route's WebRTC relay sends from UDP sockets made in the session's namespace: the tunnel's STUN
    server sees the tunnel address."""
    from lds.devicelab import webrtc

    net = await import_net(api, lab_info[conf])
    route = await tls.open_route(container, {"isolation": "os", "network_id": net}, "safari270", session_id=str(uuid.uuid4()))
    assert isinstance(route, tls.NetnsRoute) and route.udp_path == tls.UDP_NAMESPACE, route
    try:
        seen = await webrtc.exit_through(route, lab_info[stun])
    finally:
        await route.close()
    assert seen is not None and seen.startswith(prefix), seen


@pytest.mark.parametrize("kind", ["socks5", "http"])
async def test_the_route_of_a_proxy_network_leaves_through_its_proxy(api, container, lab_info, kind):
    """On a proxy network: the proxy in the session's namespace dials the network's proxy through the gateway
    there (lds-helper's sockets), every request goes through it, and with SOCKS5 UDP the namespace's UDP (WebRTC's,
    QUIC's) leaves through the proxy's relay; an HTTP proxy carries no UDP. The namespace goes with the route."""
    from lds.devicelab import webrtc
    from lds.diagnostics.testlab import TestLab

    await allow_local_destinations(api)
    tl = TestLab(host=lab_info["host_echo"].split(":")[0])  # not loopback: seen from the namespace
    await tl.start_stun()
    await tl.start_ip_echo()
    if kind == "socks5":
        await tl.start_socks5()
        h, p = tl.endpoints["socks5"]
        spec = {"name": "ns s5", "kind": "socks5", "proxy": {"host": h, "port": p, "udp_associate": True}}
    else:
        await tl.start_http_proxy()
        h, p = tl.endpoints["http_proxy"]
        spec = {"name": "ns http", "kind": "http", "proxy": {"host": h, "port": p}}
    net = (await api.post("/networks", json=spec)).json()["id"]
    sid = str(uuid.uuid4())
    route = await tls.open_route(container, {"isolation": "os", "network_id": net}, "safari270", session_id=sid)
    assert isinstance(route, tls.NetnsRoute), route
    ns = Path(f"/run/netns/lds-{sid.replace('-', '')[:12]}")
    target = "{}:{}".format(*tl.endpoints["http_ip_echo"])
    try:
        assert ns.exists()
        assert not (await asyncio.to_thread(get, route, f"http://{target}/")).startswith("ERR")
        assert target in tl.stats.tcp_connects  # through the network's proxy
        seen = await webrtc.exit_through(route, "{}:{}".format(*tl.endpoints["stun"]))
    finally:
        await route.close()
        await tl.stop()
    assert not ns.exists()
    if kind == "http":
        assert route.udp_path == "" and seen is None and not tl.stats.stun_from
    else:
        assert route.udp_path == tls.UDP_NAMESPACE and seen is not None
        assert {port for _h, port in tl.stats.stun_from} <= set(tl.stats.udp_relay_ports)  # only the proxy's relay


async def test_the_route_of_an_offline_profile_sends_nothing(api, container, lab_info):
    """Without a network: the proxy runs in an empty namespace, every request fails (fail closed), the
    session's UDP has no way out; the TLS row says the session is offline."""
    from lds.devicelab import webrtc

    sid = str(uuid.uuid4())
    route = await tls.open_route(container, {"isolation": "os"}, "safari270", session_id=sid)
    assert isinstance(route, tls.NetnsRoute) and route.udp_none == "offline" and route.udp_path == "", route
    try:
        assert (await asyncio.to_thread(get, route, f"http://{lab_info['host_echo']}/", 5)).startswith("ERR")
        assert await webrtc.exit_through(route, lab_info["wg_stun"]) is None
    finally:
        await route.close()


@pytest.mark.skipif(no_webkitgtk() or not CAPTURE_PAGE.is_file(), reason="needs WebKitGTK and the capture page")
async def test_a_webkit_session_of_a_tunnel_profile_has_its_tls_route(api, container, lab_info, monkeypatch):
    """The session's TLS row is the proxy's (no echo set: INFO, not verified), no longer UNSUPPORTED."""
    webkit_or_fail()
    monkeypatch.setattr("lds.platform.linux.cgroup.status", lambda *a: (False, "not delegated (test)"))
    net = await import_net(api, lab_info["wg_conf"])
    base = (await api.post("/profiles", json={"name": "base", "isolation": "os", "network_id": net})).json()["id"]
    prof = await lab_profile(api, safari_doc(), configuration_settings=UNLOCATED_LAB)  # the lab tunnel: unlocated
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "base_profile_id": base})
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=300)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s.get("status_reason"))
    assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "stopped"  # its route goes
    row = {x["parameter"]: x for x in s["validation_report"]["rows"]}[tls.PARAMETER]
    assert (row["result"], row["mechanism"]) == ("INFO", tls.MECHANISM) and tls.NO_ECHO in row["reason"], row
    assert not Path(f"/run/netns/lds-{r.json()['id'].replace('-', '')[:12]}").exists()


@pytest.mark.skipif(no_webkitgtk() or not CAPTURE_PAGE.is_file(), reason="needs WebKitGTK and the capture page")
async def test_a_webkit_session_of_a_proxy_profile_has_its_routes(api, container, lab_info, monkeypatch):
    """On a SOCKS5 network with UDP in a Device Lab session: the TLS row is the proxy's (INFO, no echo set), HTTP/3
    and WebRTC take the namespace's UDP (the proxy's relay), WebRTC's host candidate is an mDNS name."""
    from lds.devicelab import webrtc
    from lds.diagnostics.testlab import TestLab

    webkit_or_fail()
    await allow_local_destinations(api)
    monkeypatch.setattr("lds.platform.linux.cgroup.status", lambda *a: (False, "not delegated (test)"))
    tl = TestLab(host=lab_info["host_echo"].split(":")[0])
    await tl.start_socks5()
    try:
        h, p = tl.endpoints["socks5"]
        net = (await api.post("/networks", json={"name": "ns s5 session", "kind": "socks5",
                                                 "proxy": {"host": h, "port": p, "udp_associate": True}})).json()["id"]
        base = (await api.post("/profiles", json={"name": "base", "isolation": "os", "network_id": net})).json()["id"]
        prof = await lab_profile(api, safari_doc(), configuration_settings=UNLOCATED_LAB)
        r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "base_profile_id": base})
        assert r.status_code == 202, r.text
        job = await container.jobs.wait(r.json()["job_id"], timeout=300)
        s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
        assert job.status == "succeeded" and s["status"] == "running", (job.error, s.get("status_reason"))
        assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "stopped"
    finally:
        await tl.stop()
    rows = {x["parameter"]: x for x in s["validation_report"]["rows"]}
    assert (rows[tls.PARAMETER]["result"], rows[tls.PARAMETER]["mechanism"]) == ("INFO", tls.MECHANISM), rows[tls.PARAMETER]
    assert rows[tls.H3_PARAMETER]["result"] == "INFO" and tls.UDP_NAMESPACE in rows[tls.H3_PARAMETER]["reason"]
    ice = rows[webrtc.PARAMETER]
    assert ice["result"] == "APPLIED" and ice["observed"]["host"] == ["mdns"] and tls.UDP_NAMESPACE in ice["reason"], ice
    assert not Path(f"/run/netns/lds-{r.json()['id'].replace('-', '')[:12]}").exists()


@pytest.mark.skipif(no_webkitgtk(), reason="needs WebKitGTK")
@pytest.mark.parametrize("transport", ["tcp", "tls"])
@pytest.mark.parametrize("kind", ["wg", "http"])
async def test_turn_over_tcp_and_tls_leaves_through_the_sessions_namespace(
    api, container, lab_info, tmp_path, monkeypatch, kind, transport
):
    """With OS isolation: TURN over TCP (turn:...?transport=tcp) and TLS (turns:) gives the page relay
    candidates; the session's relay asks the proxy in the namespace for each connection (b"t"), made there: through
    the WireGuard tunnel (the lab's coturn behind it sees only the tunnel address, nothing on this host's network
    reaches it) or through the namespace's gateway to an HTTP proxy network (the proxy CONNECTs to coturn, the only
    connection to it; no UDP at all). No WebKit process holds TCP off loopback; the namespace goes with the route."""
    import re
    import threading

    import curl_cffi.curl

    from lds.devicelab import webrtc
    from lds.diagnostics.testlab import TestLab
    from tests.integration.test_webkit_webrtc import TURN_STREAM, coturn, tcp_peers_of

    webkit_or_fail()
    if not {"webrtc_tcp_relay", "webrtc_turn_tls"} <= webkit.features():
        pytest.fail("this LDS WebKit has no webrtc_tcp_relay or webrtc_turn_tls (patches 0082, 0083): rebuild it")
    proc, tl = None, None
    if kind == "wg":
        if "wg_turn" not in lab_info:
            pytest.skip("the netns lab has no coturn: apt install coturn, then netns_lab up again")
        host, port, tls_port = lab_info["wg_turn"].split(":")
        cert, log = lab_info["turn_ca"], Path(lab_info["turn_log"])
        start = log.stat().st_size
        net = await import_net(api, lab_info["wg_conf"])
    else:
        await allow_local_destinations(api)
        host = lab_info["host_echo"].split(":")[0]  # not loopback: the proxy reaches it, the namespace does not
        proc, port, tls_port, cert = coturn(tmp_path, host)
        log, start = tmp_path / "turn.log", 0
        tl = TestLab(host=host)
        await tl.start_http_proxy()
        h, p = tl.endpoints["http_proxy"]
        net = (await api.post("/networks", json={"name": "ns http turn", "kind": "http",
                                                 "proxy": {"host": h, "port": p}})).json()["id"]  # fmt: skip
    sid = str(uuid.uuid4())
    route = await tls.open_route(container, {"isolation": "os", "network_id": net}, "safari270", session_id=sid)
    assert isinstance(route, tls.NetnsRoute), route
    target = int(tls_port if transport == "tls" else port)
    url = f"turns:{host}:{tls_port}" if transport == "tls" else f"turn:{host}:{port}?transport=tcp"
    monkeypatch.setattr(curl_cffi.curl, "DEFAULT_CACERT", cert)  # the relay's TLS (0083, this process) trusts coturn
    found: dict[int, set[str]] = {}
    off: set[str] = set()
    watcher = threading.Thread(target=tcp_peers_of, args=({(host, target)}, found, off, 14))
    script = TURN_STREAM.replace("__URLS__", json.dumps([url])).replace("__USER__", '"lds"').replace("__PASS__", '"pw"')
    try:
        await asyncio.sleep(1)  # the listeners open
        watcher.start()
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                      timeout_ms=30000)  # fmt: skip
        stats = route.udp.snapshot()
        watcher.join()
    finally:
        await route.close()
        if tl is not None:
            await tl.stop()
        if proc is not None:
            proc.terminate()
            proc.wait(10)
    lines = json.loads(out["result"])
    relays = [c for c in webrtc.parse(lines) if c["type"] == "relay"]
    seen = re.findall(r"tcp or tls connected to: ([\d.]+):\d+", log.read_bytes()[start:].decode(errors="replace"))
    assert relays and {c["address"] for c in relays} == {host}, (lines, stats, seen)
    assert stats["tcp_opened"] >= 1 and stats["tcp_bytes_down"] > 0 and stats["datagrams_up"] == 0, stats
    assert not off, off  # no WebKit process held TCP off loopback
    assert not Path(f"/run/netns/lds-{sid.replace('-', '')[:12]}").exists()
    if kind == "wg":
        assert seen and all(a.startswith("10.77.0.") for a in seen), seen  # only through the tunnel
        assert not found, found  # nothing on this host's network connected to it
    else:
        assert f"{host}:{target}" in tl.stats.tcp_connects, tl.stats.tcp_connects  # through the network's proxy
        assert set(found) == {os.getpid()}, found  # the lab's proxy (in this process) holds the only connection
