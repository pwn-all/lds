"""Proxies that relay UDP only to web ports (80/443), like some residential proxies.

The network check sends a QUIC probe (a 1200-byte long header with a reserved version: any QUIC server answers Version
Negotiation) next to the STUN/DNS probe and classifies what the proxy relays: full | web_ports | none. A launch then
sends QUIC through the relay whenever 443 works and WebRTC UDP only when STUN/TURN ports work; the relay drops the
other ports itself. R3: webrtc_policy auto picks Chromium's policy by the route, since disable_non_proxied_udp sends no
WebRTC UDP at all. The test lab plays the proxy (TestLab.start_socks5(udp_ports=...)), the QUIC and STUN servers.
"""

import asyncio
import importlib.util
import json
import socket
from pathlib import Path

import pytest
import sqlalchemy as sa

from lds.core.config import Settings
from lds.core.errors import LdsError
from lds.network import udp_relay
from lds.network.manager import quic_probe, quic_versions, udp_class
from lds.network.proxies.dialers import encode_socks5_addr
from lds.network.proxies.socks5_udp import Socks5UdpSession, parse_udp_header
from lds.runtime.browser.manager import WEBRTC_UDP, quic_label, udp_relayed, webrtc_udp_label
from lds.schemas import network as network_schema
from tests.conftest import schema_env
from tests.network.test_network_protections import fake_build, network

FEATURES = ["udp_relay", "quic_udp_relay", "proxy_locked", "webrtc_off"]


def test_quic_probe_gets_version_negotiation():
    dcid, scid, packet = quic_probe()
    assert len(packet) == 1200 and packet[0] & 0x80 and packet[1:5] == b"\x1a\x2a\x3a\x4a"  # reserved version
    vn = b"\x80" + bytes(4) + bytes([8]) + scid + bytes([8]) + dcid + b"\x00\x00\x00\x01\xff\x00\x00\x1d"
    assert quic_versions(vn, dcid, scid) == ["0x00000001", "0xff00001d"]
    for bad in (
        b"\x80" + bytes(4) + bytes([8]) + dcid + bytes([8]) + scid,  # not this probe's IDs, swapped
        b"\x80" + bytes(4) + bytes([8]) + scid,  # truncated
        b"\xc0\x00\x00\x00\x01" + bytes(40),  # a long header of version 1, not Version Negotiation
        b"\x40" + bytes(20),  # a short header
        b"",
    ):
        with pytest.raises(LdsError) as e:
            quic_versions(bad, dcid, scid)
        assert e.value.code == "quic_bad_reply"


def test_udp_class_of_the_check_rows():
    ok, failed, skipped = {"status": "ok"}, {"status": "failed", "code": "udp_timeout"}, {"status": "skipped"}
    assert udp_class({"udp_associate": ok, "udp_quic": ok}) == "full"
    assert udp_class({"udp_associate": ok, "udp_quic": failed}) == "full"  # a STUN port answered: any port
    assert udp_class({"udp_associate": failed, "udp_quic": ok}) == "web_ports"  # STUN got no reply, 443 did
    # web_ports only when the STUN/DNS server was asked and got no reply: else the other ports are unknown
    assert udp_class({"udp_associate": skipped, "udp_quic": ok}) == "untested"
    assert udp_class({"udp_associate": {"status": "failed", "code": "stun_bad_reply"}, "udp_quic": ok}) == "untested"
    assert udp_class({"udp_associate": failed, "udp_quic": failed}) == "none"
    assert udp_class({"udp_associate": failed, "udp_quic": skipped}) == "none"
    assert udp_class({"udp_associate": skipped, "udp_quic": skipped}) == "untested"
    assert udp_class({"udp": {"status": "unsupported"}}) == "unsupported"
    assert udp_class({}) is None
    assert Settings().diag_quic_probe == ""  # no built-in third-party endpoint: the user sets one


async def test_check_tells_full_web_ports_and_none(api, lab, monkeypatch):
    """The same STUN and QUIC servers through three proxies: one relays every port, one only the QUIC server's (as a
    web-ports proxy relays 443 only), one refuses UDP ASSOCIATE. The history keeps the class."""
    await lab.start_stun()
    await lab.start_quic()
    quic_port = lab.endpoints["quic"][1]
    monkeypatch.setattr(network_schema, "QUIC_PORT", quic_port)  # the lab's QUIC server plays port 443
    stun = "{}:{}".format(*lab.endpoints["stun"])
    await lab.start_socks5(name="full")
    await lab.start_socks5(name="web", udp_ports=frozenset({quic_port}))
    await lab.start_socks5(name="none", udp=False)
    r = await api.put("/settings/diagnostics", json={"stun_server": stun, "quic_probe": f"127.0.0.1:{quic_port}"})
    assert r.status_code == 200 and r.json()["quic_probe"] == f"127.0.0.1:{quic_port}", r.text

    def body(name):
        h, p = lab.endpoints[name]
        return {"name": name, "kind": "socks5", "proxy": {"host": h, "port": p, "udp_associate": True}}

    reports = {}
    for name in ("full", "web", "none"):
        r = await api.post("/networks/check", json={"network": body(name)})
        assert r.status_code == 200, r.text
        reports[name] = r.json()
    assert {n: rep["summary"]["udp"] for n, rep in reports.items()} == {"full": "full", "web": "web_ports", "none": "none"}
    assert {n: rep["summary"]["quic"] for n, rep in reports.items()} == {"full": "ok", "web": "ok", "none": "failed"}

    full = {c["name"]: c for c in reports["full"]["checks"]}
    assert full["udp_associate"]["status"] == full["udp_quic"]["status"] == "ok" and reports["full"]["status"] == "ok"
    assert full["udp_quic"]["versions"] == ["0x00000001"] and full["udp_associate"]["udp_ip"] == "127.0.0.1"

    web = reports["web"]
    rows = {c["name"]: c for c in web["checks"]}
    assert rows["udp_quic"]["status"] == "ok" and rows["udp_quic"]["quic_server"] == f"127.0.0.1:{quic_port}"
    assert rows["udp_associate"]["status"] == "failed" and rows["udp_associate"]["code"] == "udp_timeout"
    assert stun in rows["udp_associate"]["message"] and "80/443" in rows["udp_associate"]["hint"]
    assert lab.stats.udp_refused_ports and set(lab.stats.udp_refused_ports) == {lab.endpoints["stun"][1]}
    assert web["status"] == "warning" and web["summary"]["valid"]  # usable; a UDP check off the TCP path failed
    assert any("only to web ports" in i and "443/udp" in i for i in web["summary"]["info"]), web["summary"]
    assert not web["summary"]["warnings"]  # udp_associate is on and the STUN port was tested

    rows = {c["name"]: c for c in reports["none"]["checks"]}
    assert rows["udp_associate"]["code"] == rows["udp_quic"]["code"] == "udp_associate_unsupported"
    assert "neither WebRTC UDP nor QUIC" in reports["none"]["summary"]["warnings"][0]

    # a saved network's check joins its history with the class
    r = await api.post("/networks", json=body("web"))
    net = r.json()["id"]
    assert (await api.post(f"/networks/{net}/test", json={})).status_code == 200
    history = (await api.get(f"/networks/{net}/checks")).json()
    assert history[0]["report"]["summary"]["udp"] == "web_ports"
    assert (await api.get(f"/networks/{net}")).json()["last_test"]["summary"]["udp"] == "web_ports"

    # no STUN server: 443 is proven, the other ports are untested (a launch relays them as for an unchecked network)
    # and the summary says so, without claiming the STUN server did not answer
    assert (await api.put("/settings/diagnostics", json={"quic_probe": f"127.0.0.1:{quic_port}"})).status_code == 200
    for name in ("full", "web"):
        rep = (await api.post("/networks/check", json={"network": body(name)})).json()
        assert (rep["summary"]["udp"], rep["summary"]["quic"]) == ("untested", "ok"), rep["summary"]
        assert "not tested" in rep["summary"]["warnings"][0] and not rep["summary"]["info"], rep["summary"]
        assert udp_relayed(rep) is None and udp_relayed(rep, key="quic") == "ok"
    assert (await api.put("/settings/diagnostics", json={})).status_code == 200
    rep = (await api.post("/networks/check", json={"network": body("full")})).json()
    assert (rep["summary"]["udp"], rep["summary"]["quic"], rep["status"]) == ("untested", "untested", "ok")
    assert {c["name"]: c["status"] for c in rep["checks"]}.keys() >= {"udp_associate", "udp_quic"}


async def test_quic_probe_setting_is_validated(api):
    """The probe proves port 443, which web_ports and the relay's 80/443 rest on: no other port; hosts as the probe
    splits them (split_target), so a bracketed IPv6 address with its port too."""
    bad = ("quic.example:99999", "bad host!", "https://quic.example/", "10.0.0.1:53", "quic.example:8443", "..:443")
    for v in (*bad, "-:1", "[2001:db8::1", "[quic.example]:443"):
        r = await api.put("/settings/diagnostics", json={"quic_probe": v})
        assert r.status_code == 422, (v, r.text)
    for good in ("cloudflare-quic.com", "cloudflare-quic.com:443", "192.0.2.1:443", "[2001:db8::1]:443", "::1", ""):
        r = await api.put("/settings/diagnostics", json={"quic_probe": good})
        assert r.status_code == 200 and r.json()["quic_probe"] == good, r.text
    r = await api.post("/networks/check", json={"network": {"name": "x", "kind": "direct"}, "quic_probe": "a b"})
    assert r.status_code == 422


async def test_web_ports_relay_drops_other_ports(lab):
    """The relay of a web-ports proxy forwards only to its ports: a datagram to any other port is counted and dropped
    here, never sent to the proxy (where it would wait for a reply that never comes)."""
    await lab.start_socks5()
    await lab.start_udp_echo()
    sh, sp = lab.endpoints["socks5"]
    eh, ep = lab.endpoints["udp_echo"]
    relay = udp_relay.LoopbackUdpRelay(
        lambda: Socks5UdpSession.open(sh, sp), block_local=False, ports=frozenset({ep})  # lab: the echo's port
    )
    port = await relay.start()
    loop = asyncio.get_running_loop()
    chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chrome.setblocking(False)
    try:
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr(eh, 3478) + b"stun", ("127.0.0.1", port))
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr(eh, ep) + b"quic", ("127.0.0.1", port))
        data = await asyncio.wait_for(loop.sock_recv(chrome, 65535), 5)
        assert parse_udp_header(data) == (eh, ep, b"quic")
        snap = relay.snapshot()
        assert (snap["mode"], snap["ports"], snap["blocked_port"], snap["datagrams_up"]) == ("web_ports", [ep], 1, 1)
        assert lab.stats.udp_datagrams == 2  # the SOCKS relay and the echo saw only the allowed datagram
    finally:
        chrome.close()
        await relay.stop()
    assert frozenset({80, 443}) == udp_relay.WEB_PORTS


async def test_launch_follows_the_udp_class(api, container, tmp_path):
    """full: QUIC and WebRTC UDP through the relay; web_ports: QUIC through it, WebRTC resolve only (auto) or to
    80/443 only (an explicit policy that allows UDP); none: resolve only, QUIC over TCP. Without a check on start the
    network's last check decides, as validation says."""
    build = await fake_build(container, tmp_path, FEATURES)
    net = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]

    async def launch(start_check=None, **env):
        env = schema_env(follow_exit=False, **env)  # the exit's place is not this test's (an unlocated proxy)
        body = {"name": "u", "network_id": net, "browser_build_id": build, "environment": env}
        p = (await api.post("/profiles", json=body)).json()
        spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]), start_check)
        return spec, p

    def check(udp):
        return {"summary": {"udp": udp}}

    def policy(spec):
        return spec.prefs["webrtc"]["ip_handling_policy"]

    spec, _ = await launch(check("full"))
    assert (spec.udp_relay, policy(spec)) == ("relay", "default_public_interface_only")  # auto: UDP via the relay
    assert "--lds-quic-relay" in spec.args and webrtc_udp_label(spec).startswith(WEBRTC_UDP["relay"])
    assert "where the server does not answer through the proxy: tier 2" in webrtc_udp_label(spec)  # the STUN tiers

    spec, p = await launch(check("web_ports"))
    assert (spec.udp_relay, policy(spec)) == ("web_ports", "disable_non_proxied_udp")
    assert "--lds-quic-relay" in spec.args and "80/443 only" in quic_label(spec)
    label = webrtc_udp_label(spec)
    assert label == WEBRTC_UDP["web_ports_no_udp"].format(quic=" and QUIC") and "TURN server on 443/udp would pass" in label

    spec, _ = await launch(check("web_ports"), webrtc_policy="default_public_interface_only")
    assert (spec.udp_relay, policy(spec)) == ("web_ports", "default_public_interface_only")
    assert webrtc_udp_label(spec).startswith(WEBRTC_UDP["web_ports"]) and "443/udp works" in webrtc_udp_label(spec)
    assert "where to another port: tier 2: through the proxy to stun.nextcloud.com:443" in webrtc_udp_label(spec)
    spec, _ = await launch(check("web_ports"), webrtc_policy="disable_non_proxied_udp")
    assert (spec.udp_relay, policy(spec)) == ("web_ports", "disable_non_proxied_udp")

    spec, _ = await launch(check("none"))
    assert (spec.udp_relay, policy(spec)) == ("resolve_only", "disable_non_proxied_udp")
    assert "--lds-quic-relay" not in spec.args

    # QUIC only where no check disproved it: STUN answered but the QUIC probe did not, so WebRTC UDP goes through the
    # relay and HTTP/3 over TCP
    spec, _ = await launch({"summary": {"udp": "full", "quic": "failed"}})
    assert spec.udp_relay == "relay" and "--lds-quic-relay" not in spec.args
    assert "no QUIC reply" in quic_label(spec)
    spec, _ = await launch(check("web_ports"), quic=False)  # no QUIC: the labels do not claim the relay carries it
    assert "--lds-quic-relay" not in spec.args and "the relay carries names through the proxy" in webrtc_udp_label(spec)

    # no check on start: the stored check of the network, the same one validation reads
    spec, p = await launch()
    assert spec.udp_relay == "relay" and "quic_relayed" in {i["code"] for i in p["validation"]["issues"]}
    from lds.models.orm import NetworkConfig

    async with container.db.session() as s:
        (await s.get(NetworkConfig, net)).last_test = check("web_ports")
        await s.commit()
    assert udp_relayed(None, await container.networks.get(net)) == "web_ports"
    assert udp_relayed(check("full"), await container.networks.get(net)) == "full"  # the check on start first
    spec, p = await launch()
    assert spec.udp_relay == "web_ports" and "--lds-quic-relay" in spec.args
    issues = {i["code"]: i["message"] for i in p["validation"]["issues"]}
    assert "quic_relayed" in issues and "auto resolves to disable_non_proxied_udp" in issues["webrtc_web_ports"]
    assert "443/udp would pass" in issues["webrtc_web_ports"]
    _, p = await launch(webrtc_policy="default")
    msg = {i["code"]: i["message"] for i in p["validation"]["issues"]}["webrtc_web_ports"]
    assert "to ports 80/443 only" in msg and "443/udp works" in msg and "QUIC goes through it" in msg
    _, p = await launch(quic=False)
    issues = {i["code"]: i["message"] for i in p["validation"]["issues"]}
    assert "quic_relayed" not in issues and "QUIC is not relayed" in issues["webrtc_web_ports"]

    async with container.db.session() as s:
        (await s.get(NetworkConfig, net)).last_test = {"summary": {"udp": "full", "quic": "failed"}}
        await s.commit()
    spec, p = await launch()
    assert spec.udp_relay == "relay" and "--lds-quic-relay" not in spec.args
    issues = {i["code"]: i["message"] for i in p["validation"]["issues"]}
    assert "quic_relayed" not in issues and "no QUIC reply" in issues["quic_tcp_in_proxy_mode"]

    async with container.db.session() as s:
        (await s.get(NetworkConfig, net)).last_test = check("none")
        await s.commit()
    spec, p = await launch()
    assert spec.udp_relay == "resolve_only" and "--lds-quic-relay" not in spec.args
    issues = {i["code"]: i["message"] for i in p["validation"]["issues"]}
    assert "quic_relayed" not in issues and "relays no UDP" in issues["webrtc_forced"]


async def test_auto_webrtc_policy_follows_the_route(api, container, tmp_path):
    """Chromium's disable_non_proxied_udp disables WebRTC UDP whether there is a proxy or not (P2PPortAllocator:
    PORTALLOCATOR_DISABLE_UDP | _STUN | _UDP_RELAY), so auto keeps it only where UDP cannot take TCP's route: a proxy
    whose UDP LDS does not carry. Direct and VPN routes get the default route only (no local addresses)."""
    build = await fake_build(container, tmp_path, FEATURES)
    http = (await network(api, kind="http"))["id"]
    direct = (await api.post("/networks", json={"name": "d", "kind": "direct"})).json()["id"]

    async def policy(net=None, isolation="process", **env):
        env = schema_env(follow_exit=False, **env)  # unlocated networks: the exit's place is not this test's
        body = {"name": "r3", "browser_build_id": build, "environment": env, "isolation": isolation}
        p = (await api.post("/profiles", json={**body, **({"network_id": net} if net else {})})).json()
        spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        return spec.prefs["webrtc"]["ip_handling_policy"], p

    got, p = await policy()
    assert p["environment"]["webrtc_policy"] == "auto" and got == "default_public_interface_only"
    assert (await policy(direct))[0] == "default_public_interface_only"
    got, p = await policy(http)
    assert got == "disable_non_proxied_udp"
    assert "auto resolves to disable_non_proxied_udp" in {i["code"]: i["message"] for i in p["validation"]["issues"]}[
        "webrtc_forced"
    ]
    assert (await policy(None, webrtc_policy="disable_non_proxied_udp"))[0] == "disable_non_proxied_udp"  # explicit
    assert (await policy(None, webrtc_policy="default"))[0] == "default"


async def test_auto_webrtc_policy_in_a_vpn_namespace(api, container, tmp_path, monkeypatch):
    """A WireGuard/OpenVPN namespace sends UDP the way TCP goes, so auto is the default route only there too."""

    class Iso:
        async def plan(self, p):
            return {"kind": "wireguard", "gateway": False, "udp": False}

        async def available(self):
            return True

        async def feature(self, name):  # lds-helper's features (validation: tcp_fingerprint)
            return False

    monkeypatch.setattr(container.browsers, "isolation", Iso())
    build = await fake_build(container, tmp_path, FEATURES)
    wg = {"addresses": ["10.0.0.2/32"], "peers": [{"public_key": "x" * 43 + "=", "endpoint": "192.0.2.1:51820"}]}
    r = await api.post("/networks", json={"name": "wg", "kind": "wireguard", "wireguard": wg})
    assert r.status_code == 201, r.text
    p = (
        await api.post(
            "/profiles",
            json={"name": "v", "network_id": r.json()["id"], "isolation": "os", "browser_build_id": build,
                  "environment": schema_env(follow_exit=False)},
        )
    ).json()
    spec, netns = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert netns == "wireguard" and spec.prefs["webrtc"]["ip_handling_policy"] == "default_public_interface_only"


async def test_proxy_namespace_gets_a_udp_device_only_for_a_full_udp_proxy(api, container, tmp_path, monkeypatch):
    """OS isolation behind SOCKS5 with UDP ASSOCIATE: a tun relays the namespace's UDP when the check found the proxy
    relays any port (or nothing was checked); web_ports or none: no tun, WebRTC without UDP (in a namespace only WebRTC
    would use 80/443). The launch spec carries the decision to isolation.prepare, which does not read the check again."""

    class Iso:
        async def plan(self, p):
            return {"kind": "proxy", "gateway": True, "udp": True}

        async def available(self):
            return True

        async def feature(self, name):
            return False

    monkeypatch.setattr(container.browsers, "isolation", Iso())
    build = await fake_build(container, tmp_path, FEATURES)
    net = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]
    body = {"name": "ns", "network_id": net, "isolation": "os", "browser_build_id": build,
            "environment": schema_env(follow_exit=False)}
    p = (await api.post("/profiles", json=body)).json()
    got = {}
    for udp in (None, "full", "web_ports", "none"):
        start = {"summary": {"udp": udp}} if udp else None
        spec, netns = await container.browsers._build_spec(await container.profiles.get(p["id"]), start)
        got[udp] = (netns, spec.namespace_udp, spec.udp_relay, spec.prefs["webrtc"]["ip_handling_policy"])
    tun = ("proxy", True, None, "default_public_interface_only")
    no_tun = ("proxy", False, "resolve_only", "disable_non_proxied_udp")
    assert got == {None: tun, "full": tun, "web_ports": no_tun, "none": no_tun}


def test_migration_0009_moves_stored_webrtc_policy_to_auto():
    """For stored data: disable_non_proxied_udp, the old schema default migration 0003 wrote everywhere, becomes
    auto in profiles and templates; any other policy stays."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).parents[2] / "backend" / "migrations" / "versions" / "0009_webrtc_auto.py"
    spec = importlib.util.spec_from_file_location("lds_migration_0009", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old, kept = {"webrtc_policy": "disable_non_proxied_udp", "quic": True}, {"webrtc_policy": "default"}
    rows = {
        "profiles": ("environment", [old, kept, {"noise": "device"}]),
        "device_templates": ("data", [{"name": "t", "environment": old}, {"name": "u"}]),
    }
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for table, (column, docs) in rows.items():
            conn.execute(sa.text(f"CREATE TABLE {table} (id TEXT, {column} JSON)"))
            for i, doc in enumerate(docs):
                conn.execute(sa.text(f"INSERT INTO {table} VALUES (:i, :d)"), {"i": str(i), "d": json.dumps(doc)})
        with Operations.context(MigrationContext.configure(conn)):
            mod.upgrade()
        got = {
            t: [json.loads(v) for (v,) in conn.execute(sa.text(f"SELECT {c} FROM {t} ORDER BY id"))]
            for t, (c, _) in rows.items()
        }
    new = {"webrtc_policy": "auto", "quic": True}
    assert got["profiles"] == [new, kept, {"noise": "device"}]
    assert got["device_templates"] == [{"name": "t", "environment": new}, {"name": "u"}]
