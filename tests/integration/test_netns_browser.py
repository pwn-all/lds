"""Chromium inside profile network namespaces, through a running lds-helper (the production path).

Setup (root): `python -m tests.network.netns_lab up` and `lds-helper --allow-user <test user>
--runtime-python <venv python>`; then run this file as that regular user. Skipped otherwise.
"""

import json
import os
from pathlib import Path

import pytest

from lds.runtime import control
from tests.conftest import UNLOCATED, allow_local_destinations, chromium_or_skip

LAB = Path("/tmp/lds-netns-lab/lab.json")
HELPER = Path(os.environ.get("LDS_HELPER_SOCKET", "/run/lds-helper.sock"))  # another helper: another runtime venv
pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not (LAB.exists() and HELPER.exists()),
                                                       reason="netns lab or lds-helper not running")]


@pytest.fixture
def settings(settings):
    settings.helper_socket = HELPER
    return settings


@pytest.fixture
def lab_info():
    chromium_or_skip()
    return json.loads(LAB.read_text())


async def import_net(api, path):
    r = await api.post("/networks/import", files={"file": (Path(path).name, Path(path).read_bytes())})
    assert r.status_code == 201, r.text
    return r.json()["networks"][0]["id"]


async def start_profile(api, body):
    # the lab's tunnels and proxies are not located: each profile keeps its own place (tests.conftest.UNLOCATED)
    body = {**body, "environment": {**UNLOCATED, **body.get("environment", {})}}
    p = (await api.post("/profiles", json=body)).json()
    assert p["validation_state"] != "invalid", p["validation"]
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200, r.text
    return r.json()


async def page_text(container, pid, url):
    sock = container.browsers.socket_path(pid)
    nav = await control.call(sock, "navigate", {"url": url, "timeout": 8}, timeout=30)
    if not nav["ok"]:
        return f"ERR {nav['error']}"
    return await control.call(sock, "evaluate", {"expression": "document.body.innerText"}, timeout=30)


@pytest.mark.parametrize("conf,echo,addr_prefix", [("wg_conf", "wg_echo", "10.77.0."),
                                                   ("ovpn_conf", "ovpn_echo", "10.88.0.")])
async def test_browser_in_tunnel_namespace(api, container, lab_info, conf, echo, addr_prefix):
    caps = {c["feature"]: c["status"] for c in (await api.get("/capabilities")).json()["capabilities"]}
    assert caps["network.os_isolation"] == "AVAILABLE"
    net = await import_net(api, lab_info[conf])
    p = await start_profile(api, {"name": f"tunnel {conf}", "isolation": "os", "network_id": net})
    assert p["isolation_effective"]["level"] == "os"
    assert "kill_switch" in p["isolation_effective"]
    # the echo server answers with the caller's address: the browser's egress is the tunnel address
    assert (await page_text(container, p["id"], f"http://{lab_info[echo]}/")).startswith(addr_prefix)
    # a service the host can reach directly is out of the profile's reach
    assert (await page_text(container, p["id"], f"http://{lab_info['host_echo']}/")).startswith("ERR")
    status = (await api.get(f"/networks/{net}/status")).json()
    assert status["tunnels"][p["id"]]["tunnel_up"] is True
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()
    assert rep["analysis"]["storage_persisted"] is False and rep["raw"]["navigator"]["userAgent"]
    await api.post(f"/profiles/{p['id']}/stop")
    ns = p["isolation_effective"]["namespace"]["ns"]
    assert not Path(f"/run/netns/{ns}").exists()


@pytest.mark.parametrize("conf,stun", [("wg_conf", "wg_stun"), ("ovpn_conf", "ovpn_stun")])
async def test_webrtc_in_tunnel_namespace_offers_no_host_address(api, container, lab_info, conf, stun):
    if stun not in lab_info:
        pytest.skip("this netns lab has no STUN server: bring it up again (python -m tests.network.netns_lab up)")
    net = await import_net(api, lab_info[conf])
    # WebRTC UDP through the tunnel (the default disable_non_proxied_udp sends none), carried into the namespace
    env = {"webrtc_policy": "default_public_interface_only"}
    p = await start_profile(api, {"name": f"webrtc {conf}", "isolation": "os", "network_id": net, "environment": env})
    assert p["environment"]["webrtc_policy"] == "default_public_interface_only"
    assert "webrtc_namespace_host_candidates" not in {i["code"] for i in p["validation"]["issues"]}
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"stun": lab_info[stun]})).json()
    cands = rep["raw"]["webrtc"]["candidates"]
    # gathering ran: the STUN answer came back through the tunnel (the lab does not NAT: it names the tunnel address)
    assert [c for c in cands if c["type"] == "srflx"], cands
    # no interface address of the namespace (tunnel device, loopback) and none of the host is offered
    assert not [c for c in cands if c["type"] == "host"], cands
    await api.post(f"/profiles/{p['id']}/stop")


async def lab_network(api, lab, kind):
    """A proxy network of `kind` on the test lab (loopback of the root namespace, reached through lds-helper)."""
    if kind == "socks5":
        await lab.start_socks5()
        h, p = lab.endpoints["socks5"]
        body = {"kind": "socks5", "proxy": {"host": h, "port": p}}
    elif kind == "http":
        await lab.start_http_proxy(users={"qa": "pw"})
        h, p = lab.endpoints["http_proxy"]
        body = {"kind": "http", "proxy": {"host": h, "port": p, "username": "qa", "password": "pw"}}
    else:
        await lab.start_ssh({"qa": "pw"})
        h, p = lab.endpoints["ssh"]
        body = {"kind": "ssh", "ssh": {"host": h, "port": p, "username": "qa", "auth": "password", "password": "pw"}}
    net = (await api.post("/networks", json={"name": f"lab {kind}", **body})).json()["id"]
    if kind == "ssh":  # pin the host key the way the UI does: test, then trust what the server presented
        rep = (await api.post(f"/networks/{net}/test", json={})).json()
        line = rep["ssh_host_key"]["known_hosts_line"]
        assert (await api.post(f"/networks/{net}/test", json={"trust_host_key": line})).json()["status"] == "ok"
    return net


@pytest.mark.parametrize("kind", ["socks5", "http", "ssh"])
async def test_browser_in_proxy_namespace_uses_helper_sockets(api, container, lab_info, lab, kind):
    await allow_local_destinations(api)  # the lab's echo servers are on loopback and the lab's private network
    await lab.start_ip_echo()
    net = await lab_network(api, lab, kind)
    p = await start_profile(api, {"name": f"ns {kind}", "isolation": "os", "network_id": net})
    assert p["isolation_effective"]["namespace"]["kind"] == "proxy"
    target = "{}:{}".format(*lab.endpoints["http_ip_echo"])
    assert (await page_text(container, p["id"], f"http://{target}/")) == "127.0.0.1"
    assert target in lab.stats.tcp_connects
    # every destination, even one the host reaches directly, goes through the upstream
    assert (await page_text(container, p["id"], f"http://{lab_info['host_echo']}/")) == "10.250.0.1"
    assert lab_info["host_echo"] in lab.stats.tcp_connects
    gw = (await api.get(f"/profiles/{p['id']}/runtime")).json()["gateway"]
    assert gw["upstream"]["kind"] == kind and gw["failed"] == 0
    await lab.stop()  # upstream gone: nothing else is reachable from the namespace
    assert (await page_text(container, p["id"], f"http://{lab_info['host_echo']}/")).startswith("ERR")
    await api.post(f"/profiles/{p['id']}/stop")


async def test_browser_udp_goes_through_the_socks5_relay(api, container, lab_info):
    from lds.diagnostics.testlab import TestLab

    await allow_local_destinations(api)  # the lab's STUN server is on its private network
    tl = TestLab(host=lab_info["host_echo"].split(":")[0])  # not loopback: seen from the namespace
    await tl.start_socks5()
    await tl.start_stun()
    try:
        sh, sp = tl.endpoints["socks5"]
        net = (await api.post("/networks", json={"name": "socks udp", "kind": "socks5", "proxy": {
            "host": sh, "port": sp, "udp_associate": True}})).json()["id"]
        env = {"webrtc_policy": "default_public_interface_only"}  # WebRTC UDP: the default sends none
        p = await start_profile(api, {"name": "udp via socks", "isolation": "os", "network_id": net, "environment": env})
        ns = p["isolation_effective"]["namespace"]
        assert ns["kind"] == "proxy" and ns["udp_tun"]
        stun = "{}:{}".format(*tl.endpoints["stun"])
        rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"stun": stun})).json()
        srflx = [c for c in rep["raw"]["webrtc"]["candidates"] if c["type"] == "srflx"]
        assert srflx and srflx[0]["protocol"] == "udp", rep["raw"]["webrtc"]
        assert tl.stats.udp_datagrams >= 1  # the STUN request crossed the SOCKS5 UDP relay
        # the only host candidate is the relay device's address: no host address leaks to WebRTC
        hosts = {c["address"] for c in rep["raw"]["webrtc"]["candidates"] if c["type"] == "host" and c.get("address")}
        assert hosts <= {"198.18.0.1"}, rep["raw"]["webrtc"]
        relay = (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
        assert relay["opened"] >= 1 and relay["datagrams_down"] >= 1 and relay["failed"] == 0
        await api.post(f"/profiles/{p['id']}/stop")
    finally:
        await tl.stop()
