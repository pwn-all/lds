"""Network protections without a browser: kill switch, SOCKS4 DNS warning, LocalForward, tracker block lists in the
gateway, QUIC switch, WebRTC policy in namespaces, STUN fallback resolvers and the network check on start."""

import asyncio
import hashlib
import json
import socket
import struct

import pytest

from lds.core.errors import LdsError
from lds.models.orm import BrowserBuild
from lds.network import blocklist
from lds.network.gateway import Socks5Gateway
from lds.network.proxies.dialers import DirectDialer, Socks4Dialer
from lds.runtime.browser.emulation import NATIVE_FEATURES
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import ProfileCreate
from lds.services.consistency import Context, validate


async def fake_build(container, tmp_path, features=NATIVE_FEATURES):  # every protection a new profile has
    """A build row LDS can plan a launch for (nothing is started)."""
    d = tmp_path / f"build{len(list(tmp_path.glob('build*')))}"
    d.mkdir()
    (d / "chrome").write_bytes(b"fake chrome")  # LDS trusts the manifest only for the binary it names
    sha = hashlib.sha256(b"fake chrome").hexdigest()
    (d / "lds-build.json").write_text(json.dumps({"patches": [], "chrome_sha256": sha, "features": sorted(features)}))
    async with container.db.session() as s:
        b = BrowserBuild(name="fake", path=str(d / "chrome"), version="157.0.8103.78", major=157, source="imported",
                         available=True, lds_patch={"patches": [], "features": sorted(features)})
        s.add(b)
        await s.commit()
        return b.id


async def network(api, kind="socks5", **extra):
    body = {"name": f"n-{kind}", "kind": kind, "proxy": {"host": "127.0.0.1", "port": 1}, **extra}
    r = await api.post("/networks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def test_kill_switch_is_always_on(api, container):
    body = {"name": "k", "kind": "socks5", "proxy": {"host": "127.0.0.1", "port": 1080}, "kill_switch": False}
    r = await api.post("/networks", json=body)
    assert r.status_code == 422 and r.json()["code"] == "kill_switch_always_on" and r.json()["hint"], r.text
    r = await api.post("/networks/check", json={"network": body})
    assert r.status_code == 422 and r.json()["code"] == "kill_switch_always_on"
    n = (await api.post("/networks", json={**body, "kill_switch": True})).json()  # old exports carry true
    assert "kill_switch" not in n["config"]
    r = await api.put(f"/networks/{n['id']}", json=body)
    assert r.status_code == 422 and r.json()["code"] == "kill_switch_always_on"


async def test_socks4_dns_leak_is_a_warning_on_the_network_and_its_profiles(api, container, tmp_path):
    s4 = await network(api, "socks4")
    assert s4["validation_state"] == "warning" and "DNS leak" in s4["compatibility"]["warnings"][0]
    assert (await network(api, "socks4a"))["compatibility"]["warnings"] == []
    listed = {n["id"]: n for n in (await api.get("/networks")).json()}
    assert listed[s4["id"]]["validation_state"] == "warning"
    build = await fake_build(container, tmp_path)
    p = (await api.post("/profiles", json={"name": "p", "network_id": s4["id"], "browser_build_id": build})).json()
    issues = {i["code"]: i for i in p["validation"]["issues"]}
    assert issues["socks4_local_dns"]["level"] == "warning" and p["validation_state"] == "warning"
    # a network changed to SOCKS4 later: its profiles are revalidated with it
    s5 = await network(api, "socks5")
    q = (await api.post("/profiles", json={"name": "q", "network_id": s5["id"], "browser_build_id": build})).json()
    assert "socks4_local_dns" not in {i["code"] for i in q["validation"]["issues"]}
    r = await api.put(f"/networks/{s5['id']}", json={**s5["config"], "name": "now 4", "kind": "socks4"})
    assert r.status_code == 200, r.text
    q = (await api.get(f"/profiles/{q['id']}")).json()
    assert "socks4_local_dns" in {i["code"] for i in q["validation"]["issues"]}


async def test_ssh_local_forward_is_not_imported(api):
    cfg = b"Host jump\n  HostName 192.0.2.7\n  User qa\n  LocalForward 9000 127.0.0.1:80\n"
    preview = (await api.post("/networks/import", files={"file": ("config", cfg)}, data={"dry_run": "true"})).json()
    assert any("LocalForward 9000 127.0.0.1:80 not imported" in w and "UNSUPPORTED" in w for w in preview["warnings"])
    res = (await api.post("/networks/import", files={"file": ("config", cfg)})).json()
    net = (await api.get(f"/networks/{res['networks'][0]['id']}")).json()
    assert "local_forwards" not in net["config"]["ssh"] and "not started (UNSUPPORTED)" in net["compatibility"]["notes"]


def test_blocklist_formats_and_matching():
    text = (
        "# hosts file\n127.0.0.1 localhost\n0.0.0.0 ads.example.com tracker.example.net # inline\n"
        ":: v6.example.org\n192.168.1.5 lan.example.com\n! adblock comment\n*.wild.example\nplain.example.io\n"
        "0.0.0.0 0.0.0.0\ncom\n||abp.example^\nnot a domain\n"
    )
    domains, skipped = blocklist.parse(text)
    assert domains == {"ads.example.com", "tracker.example.net", "v6.example.org", "wild.example", "plain.example.io"}
    assert skipped == 6  # localhost, the redirect to a LAN address, 0.0.0.0, a bare TLD, adblock syntax, junk
    blocked = frozenset(domains)
    assert blocklist.matches("x.ads.example.com", blocked) and blocklist.matches("ADS.example.com.", blocked)
    assert not blocklist.matches("example.com", blocked) and not blocklist.matches("badads.example.com", blocked)
    assert not blocklist.matches("127.0.0.1", blocked) and not blocklist.matches("[::1]", blocked)


async def socks5_connect(port, host, dport):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    name = host.encode()
    w.write(b"\x05\x01\x00" + b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", dport))
    await w.drain()
    await r.readexactly(2)
    reply = await r.readexactly(10)
    return reply[1], r, w


async def test_gateway_refuses_listed_domains_before_dialing(lab):
    await lab.start_tcp_echo()
    _h, port = lab.endpoints["tcp_echo"]
    gw = Socks5Gateway(DirectDialer(), blocked=frozenset({"tracker.lds.test"}), block_local=False)  # lab: loopback
    await gw.start()
    try:
        code, _r, w = await socks5_connect(gw.port, "pixel.tracker.lds.test", port)
        w.close()
        assert code == 2  # connection not allowed by ruleset
        code, r, w = await socks5_connect(gw.port, "localhost", port)
        assert code == 0
        w.write(b"ping")
        await w.drain()
        assert await r.readexactly(4) == b"ping"
        w.close()
        snap = gw.snapshot()
        assert snap["blocked"] == 1 and snap["blocklist_domains"] == 1 and snap["failed"] == 0
    finally:
        await gw.stop()


async def test_blocklists_api_and_profile_defaults(api, container, tmp_path):
    r = await api.post("/networks/blocklists", files={"file": ("hosts", b"0.0.0.0 tracker.lds.test\n")},
                       data={"name": "mine"})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["name"] == "mine" and item["domains"] == 1
    r = await api.post("/networks/blocklists", files={"file": ("x.txt", b"# nothing\n")})
    assert r.status_code == 422 and r.json()["code"] == "empty_blocklist"
    assert [b["id"] for b in (await api.get("/networks/blocklists")).json()] == [item["id"]]

    build = await fake_build(container, tmp_path)
    net = await network(api)
    new = (await api.post("/profiles", json={"name": "new", "network_id": net["id"], "browser_build_id": build,
                                             "environment": {"follow_exit": False}})).json()  # fmt: skip
    assert new["environment"]["block_trackers"] is True  # protective default of a new profile
    assert new["compatibility"]["params"]["block_trackers"] == "NATIVE"
    assert "block_trackers" in {i["code"] for i in new["validation"]["issues"]}
    spec, _ = await container.browsers._build_spec(await container.profiles.get(new["id"]))
    assert spec.blocklists and blocklist.load(spec.blocklists) == {"tracker.lds.test"}
    off = (await api.post("/profiles", json={"name": "off", "network_id": net["id"], "browser_build_id": build,
                                             "environment": {"block_trackers": False, "follow_exit": False}})).json()
    assert (await container.browsers._build_spec(await container.profiles.get(off["id"])))[0].blocklists == []
    # the host network has no LDS gateway: honestly unsupported, and nothing is handed to the runtime
    host = (await api.post("/profiles", json={"name": "host", "browser_build_id": build})).json()
    assert host["compatibility"]["params"]["block_trackers"] == "UNSUPPORTED"
    assert (await container.browsers._build_spec(await container.profiles.get(host["id"])))[0].blocklists == []
    # a profile stored before the setting existed, an import or a Device Lab profile keeps blocking off
    stored = await container.profiles.create(ProfileCreate(name="stored"))
    assert stored.environment["block_trackers"] is False

    assert (await api.delete(f"/networks/blocklists/{item['id']}")).status_code == 200
    assert (await api.get("/networks/blocklists")).json() == []
    again = (await api.get(f"/profiles/{new['id']}")).json()
    assert again["compatibility"]["params"]["block_trackers"] == "UNAVAILABLE"  # revalidated: nothing to block with
    # the default the user did not choose is not a warning: a new profile on a fresh install validates clean
    assert {i["code"]: i["level"] for i in again["validation"]["issues"]}["block_trackers_no_lists"] == "info"
    assert again["validation_state"] == "valid"


async def test_android_profiles_get_no_gateway_protections(api):
    """The emulator uses its own -http-proxy (no LDS gateway) and takes no Chromium switches."""
    net = await network(api, "http")
    a = (await api.post("/profiles", json={"name": "a", "runtime": "android_avd", "network_id": net["id"]})).json()
    assert a["environment"]["block_trackers"] is False  # no protective default where nothing would apply it
    params = a["compatibility"]["params"]
    assert params["block_trackers"] == params["quic"] == "UNSUPPORTED"
    assert "android_network_protections_unsupported" not in {i["code"] for i in a["validation"]["issues"]}
    b = (await api.post("/profiles", json={"name": "b", "runtime": "android_avd", "network_id": net["id"],
                                           "environment": {"block_trackers": True, "quic": False, "battery": "fixed",
                                                           "webrtc_policy": "off"},
                                           "storage": {"third_party_cookies": "block"}})).json()  # fmt: skip
    assert b["environment"]["block_trackers"] is True  # an explicit choice is stored, and reported as not applied
    issue = next(i for i in b["validation"]["issues"] if i["code"] == "android_network_protections_unsupported")
    assert issue["level"] == "info" and b["validation_state"] == "valid"  # no Chromium build to refuse it
    for k in ("block_trackers", "quic", "battery", "webrtc_policy", "storage.third_party_cookies"):
        assert k in issue["message"] and b["compatibility"]["params"][k.split(".")[-1]] == "UNSUPPORTED", k
    assert "ephemeral" not in issue["message"]  # not set: not listed


async def test_quic_switch(api, container, tmp_path):
    build = await fake_build(container, tmp_path)
    p = (await api.post("/profiles", json={"name": "q", "browser_build_id": build,
                                           "environment": {"quic": False}})).json()
    assert p["compatibility"]["params"]["quic"] == "NATIVE"
    assert "--disable-quic" in (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0].args
    p = (await api.post("/profiles", json={"name": "q2", "browser_build_id": build})).json()
    assert p["environment"]["quic"] is True  # a new profile leaves QUIC to Chromium; the toggle stays
    assert "--disable-quic" not in (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0].args


class FakeNamespaces:
    def __init__(self, kind):
        self.kind = kind

    async def plan(self, _p):
        return {"kind": self.kind, "gateway": False}

    async def available(self):
        return True

    async def feature(self, name):  # lds-helper's features (tcp_fingerprint): none here
        return False


@pytest.mark.parametrize("kind", ["wireguard", "openvpn"])
async def test_webrtc_policy_in_a_tunnel_namespace_is_the_profiles_own(api, container, tmp_path, kind):
    """The pref path (a netns browser test with ICE candidates is in tests/integration/test_netns_browser.py): the
    profile's choice reaches Chromium unchanged; an open one is a validator warning, not an override."""
    container.browsers.isolation = FakeNamespaces(kind)
    build = await fake_build(container, tmp_path)
    for policy in ("default", "default_public_interface_only", "disable_non_proxied_udp"):
        p = await container.profiles.create(ProfileCreate(name=policy, isolation="os", browser_build_id=build,
                                                          environment={"webrtc_policy": policy}))
        spec, netns = await container.browsers._build_spec(p)
        assert netns == kind and spec.prefs["webrtc"]["ip_handling_policy"] == policy
    ctx = Context(runtime="chromium", isolation="os", build_version="157.0.8103.78", network_kind=kind,
                  os_isolation_available=True)
    r = validate(BrowserEnvironmentConfig(webrtc_policy="default"), ctx)
    assert "webrtc_namespace_host_candidates" in {i["code"] for i in r.issues if i["level"] == "warning"}
    assert not {i["code"] for i in validate(BrowserEnvironmentConfig(), ctx).issues} & {
        "webrtc_namespace_host_candidates", "webrtc_forced"}


async def test_stun_fallback_resolvers_are_settings(api, container, tmp_path):
    assert (await api.get("/networks/settings")).json() == {  # what LDS always used; local destinations refused
        "stun_fallback_resolvers": ["https://1.1.1.1/dns-query", "1.1.1.1"], "block_local_destinations": True,
        "stun_redirect_servers": ["stun.nextcloud.com:443", "stun.cloudflare.com:443", "stun.relay.metered.ca:80"]}
    r = await api.put("/networks/settings", json={"stun_fallback_resolvers": ["dns.example"]})
    assert r.status_code == 422
    r = await api.put("/networks/settings", json={"stun_fallback_resolvers": ["9.9.9.9:53", "https://dns.quad9.net/dns-query"]})
    assert r.status_code == 200, r.text
    build = await fake_build(container, tmp_path)
    net = await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}, dns_servers=["10.0.0.53"])
    env = {"webrtc_policy": "default_public_interface_only", "follow_exit": False}  # WebRTC UDP: the default sends none
    p = (await api.post("/profiles", json={"name": "s", "network_id": net["id"], "browser_build_id": build,
                                           "environment": env})).json()  # fmt: skip
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.udp_relay == "relay" and spec.dns_servers == ["10.0.0.53", "9.9.9.9:53", "https://dns.quad9.net/dns-query"]
    await api.put("/networks/settings", json={"stun_fallback_resolvers": []})
    assert (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0].dns_servers == ["10.0.0.53"]


async def test_check_on_start_fails_closed(api, container, tmp_path, lab, monkeypatch):
    r = await api.post("/networks", json={"name": "wg", "kind": "wireguard", "check_on_start": True, "wireguard": {
        "addresses": ["10.0.0.2/32"], "peers": [{"public_key": "x" * 43 + "="}]}})
    assert r.status_code == 422  # tunnels are checked in the namespace, not before start
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    build = await fake_build(container, tmp_path)
    net = await network(api, proxy={"host": "127.0.0.1", "port": dead}, check_on_start=True)
    assert net["config"]["check_on_start"] is True
    p = (await api.post("/profiles", json={"name": "c", "network_id": net["id"], "browser_build_id": build})).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 422 and r.json()["code"] == "network_check_failed", r.text
    got = (await api.get(f"/profiles/{p['id']}")).json()
    assert got["status"] == "ERROR" and "endpoint_reachable" in got["status_reason"]
    assert (await api.get(f"/networks/{net['id']}")).json()["last_test"]["status"] == "failed"

    # a working proxy passes, and the start goes on to the launch
    await lab.start_socks5()
    h, port = lab.endpoints["socks5"]
    await api.put(f"/networks/{net['id']}", json={"name": "n", "kind": "socks5", "check_on_start": True,
                                                   "proxy": {"host": h, "port": port}})

    async def launched(_p, _start_check=None):
        raise LdsError("launch_reached", "the check passed")

    monkeypatch.setattr(container.browsers, "_build_spec", launched)
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["code"] == "launch_reached", r.text


async def test_gateway_refuses_this_hosts_loopback_and_local_network(lab, monkeypatch):
    """A page cannot reach this machine or its LAN through the profile's gateway: local addresses and localhost
    names are refused before any dial, a direct dialer also checks what a name resolves to (and dials the checked
    address), LDS's own endpoints (local_bypass) still pass, and the setting off restores plain forwarding."""
    from lds.network.gateway import is_local_destination

    for host in ("127.0.0.1", "::1", "[::1]", "localhost", "a.localhost.", "10.1.2.3", "172.16.0.1", "192.168.1.1",
                 "169.254.169.254", "fe80::1", "fd00::1", "100.64.0.1", "0.0.0.0", "224.0.0.251", "::ffff:127.0.0.1"):
        assert is_local_destination(host), host
    for host in ("8.8.8.8", "2001:4860::8888", "example.com", "localhost.example.com"):
        assert not is_local_destination(host), host

    await lab.start_tcp_echo()
    _h, port = lab.endpoints["tcp_echo"]
    gw = Socks5Gateway(DirectDialer())
    await gw.start()
    loop = asyncio.get_running_loop()
    real = loop.getaddrinfo

    async def rebinding(host, port_, **kw):  # a public-looking name that resolves to loopback (DNS rebinding)
        return await real("127.0.0.1" if host == "rebind.lds.test" else host, port_, **kw)

    monkeypatch.setattr(loop, "getaddrinfo", rebinding)
    try:
        for host in ("127.0.0.1", "localhost", "192.168.1.1", "rebind.lds.test"):
            code, _r, w = await socks5_connect(gw.port, host, port)
            w.close()
            assert code == 2, host  # connection not allowed by ruleset, at once
        snap = gw.snapshot()
        assert snap["blocked_local"] == 4 and snap["failed"] == 0 and snap["block_local"] is True
        gw.local_bypass.add(("127.0.0.1", port))  # an LDS page: reached directly
        code, r, w = await socks5_connect(gw.port, "127.0.0.1", port)
        assert code == 0
        w.write(b"ping")
        await w.drain()
        assert await r.readexactly(4) == b"ping"
        w.close()
        assert gw.refuses("127.0.0.1", port + 1) and not gw.refuses("127.0.0.1", port)
        gw.block_local = False  # Settings → Network: off
        code, _r, w = await socks5_connect(gw.port, "localhost", port)
        w.close()
        assert code == 0 and not gw.refuses("127.0.0.1", port + 1)
    finally:
        await gw.stop()
    # plain SOCKS4 resolves names here and hands the proxy an address: checked as for direct, never dialed
    gw = Socks5Gateway(Socks4Dialer("127.0.0.1", 9, remote_dns=False))
    await gw.start()
    try:
        code, _r, w = await socks5_connect(gw.port, "rebind.lds.test", port)
        w.close()
        assert code == 2 and gw.snapshot()["blocked_local"] == 1 and gw.snapshot()["failed"] == 0
    finally:
        await gw.stop()


async def test_local_destinations_are_this_hosts_only_for_an_upstream_here(monkeypatch):
    """Through a remote proxy or SSH server, 10.x and its localhost are that server's network (an intranet
    behind a bastion) and pass; a direct network, a server on this host or its LAN, or one that does not resolve
    keeps them refused."""
    from lds.network.gateway import upstream_is_local

    loop = asyncio.get_running_loop()
    real = loop.getaddrinfo

    async def fake(host, port, **kw):
        if host == "lan-proxy.lds.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", 0))]
        if host == "remote-proxy.lds.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0))]
        if host == "gone.lds.test":
            raise socket.gaierror("no such name")
        return await real(host, port, **kw)

    monkeypatch.setattr(loop, "getaddrinfo", fake)
    for spec in ({"kind": "direct"}, {"kind": "socks5", "host": "127.0.0.1"}, {"kind": "ssh", "host": "localhost"},
                 {"kind": "http", "host": "10.0.0.2"}, {"kind": "socks5", "host": "100.64.0.7"},
                 {"kind": "socks5", "host": "lan-proxy.lds.test"}, {"kind": "ssh", "host": "gone.lds.test"}):
        assert await upstream_is_local(spec), spec
    # a global address: Python counts the documentation ranges (203.0.113.0/24 and others) as private
    for spec in ({"kind": "socks5", "host": "93.184.215.14"}, {"kind": "ssh", "host": "remote-proxy.lds.test"}):
        assert not await upstream_is_local(spec), spec


async def test_proxy_profiles_keep_dns_and_webrtc_inside_the_proxy(api, container, tmp_path):
    """A proxy profile in process isolation writes Local State dns_over_https.mode=off and passes the stock
    --host-resolver-rules (no DoH patch); --lds-proxy-locked only when the build lists it; with udp_relay every
    gateway gets the relay, "resolve only" unless the SOCKS5 proxy relays UDP; Settings → Network reaches the spec."""
    from lds.runtime.browser.manager import HOST_RESOLVER_RULES, webrtc_udp_label

    base = sorted(NATIVE_FEATURES - {"udp_relay", "proxy_locked"})
    plain = await fake_build(container, tmp_path, [*base, "udp_relay"])
    full = await fake_build(container, tmp_path, [*base, "udp_relay", "proxy_locked"])
    old = await fake_build(container, tmp_path, base)  # no udp_relay
    on = {"webrtc_policy": "default_public_interface_only", "follow_exit": False}  # unlocated test networks

    async def spec(net_id, build, env=on, start_check=None):
        p = (await api.post("/profiles", json={"name": "s", "network_id": net_id, "browser_build_id": build,
                                               "environment": env})).json()  # fmt: skip
        return (await container.browsers._build_spec(await container.profiles.get(p["id"]), start_check))[0]

    http = (await network(api, kind="http"))["id"]
    s = await spec(http, plain)
    assert s.local_state == {"dns_over_https": {"mode": "off"}} and HOST_RESOLVER_RULES in s.args
    assert "--lds-proxy-locked" not in s.args
    assert s.udp_relay == "resolve_only" and s.prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert s.dns_servers == ["https://1.1.1.1/dns-query", "1.1.1.1"]  # names through the proxy need resolvers
    assert s.block_local_destinations is True and s.upstream_local is True  # the proxy is on this host
    s = await spec(http, full)
    assert "--lds-proxy-locked" in s.args
    assert "no WebRTC UDP (the proxy carries none)" in webrtc_udp_label(s)
    s = await spec(http, old)
    assert s.udp_relay is None and HOST_RESOLVER_RULES in s.args  # the pref alone
    assert "has no udp_relay feature" in webrtc_udp_label(s)
    s = await spec(http, plain, {**on, "webrtc_policy": "off"})
    assert s.udp_relay is None and webrtc_udp_label(s).startswith("NATIVE (LDS patch, --lds-webrtc-off)")
    remote = (await network(api, kind="http", proxy={"host": "93.184.215.14", "port": 3128}))["id"]
    s = await spec(remote, plain)  # its 10.x is the proxy's network: the gateway passes it, the UDP relay does not
    assert s.upstream_local is False and s.block_local_destinations is True

    socks_udp = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]
    s = await spec(socks_udp, plain)
    assert s.udp_relay == "relay" and s.prefs["webrtc"]["ip_handling_policy"] == "default_public_interface_only"
    assert webrtc_udp_label(s).startswith("NATIVE (LDS patch, --lds-udp-relay): WebRTC UDP through the SOCKS5 proxy")
    no_udp = {"summary": {"udp": "none"}}  # the check on start saw no UDP: fail closed, resolve only
    s = await spec(socks_udp, plain, start_check=no_udp)
    assert s.udp_relay == "resolve_only" and s.prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    s = await spec(socks_udp, plain, {**on, "webrtc_policy": "disable_non_proxied_udp"})  # sends no UDP at all
    assert s.udp_relay == "relay" and s.prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert "WebRTC sends no UDP" in webrtc_udp_label(s)  # the relay runs, but the port allocator sends no UDP

    no_net = (await api.post("/profiles", json={"name": "n", "browser_build_id": full})).json()
    s, _ = await container.browsers._build_spec(await container.profiles.get(no_net["id"]))
    assert not s.local_state and HOST_RESOLVER_RULES not in s.args and "--lds-proxy-locked" not in s.args
    assert s.udp_relay is None

    r = await api.put("/networks/settings", json={"block_local_destinations": False})
    assert r.status_code == 200 and r.json()["stun_fallback_resolvers"]  # the other settings keep their defaults
    assert (await spec(http, plain)).block_local_destinations is False


async def test_check_on_start_picks_the_udp_relay_mode(api, container, tmp_path, monkeypatch):
    """With a STUN server set, the check on start tests UDP through the SOCKS5 proxy; a proxy that relays none
    starts the profile in resolve-only mode (no UDP) instead of a relay that would fail."""
    from lds.diagnostics.testlab import TestLab
    from lds.runtime.browser.manager import udp_relayed

    build = await fake_build(container, tmp_path)
    seen = []

    async def launched(p, start_check=None):
        seen.append(udp_relayed(start_check))
        raise LdsError("launch_reached", "the check passed")

    monkeypatch.setattr(container.browsers, "_build_spec", launched)
    for udp in (False, True):
        lab = TestLab()
        await lab.start_socks5(udp=udp)
        await lab.start_stun()
        h, port = lab.endpoints["socks5"]
        try:
            r = await api.put("/settings/diagnostics", json={"stun_server": "{}:{}".format(*lab.endpoints["stun"])})
            assert r.status_code == 200, r.text
            net = await network(api, proxy={"host": h, "port": port, "udp_associate": True}, check_on_start=True)
            p = (await api.post("/profiles", json={"name": "c", "network_id": net["id"],
                                                   "browser_build_id": build})).json()  # fmt: skip
            r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
            assert r.json()["code"] == "launch_reached", r.text
            assert seen[-1] == ("full" if udp else "none")
            summary = (await api.get(f"/networks/{net['id']}")).json()["last_test"]["summary"]
            assert summary["udp"] == ("full" if udp else "none"), summary
        finally:
            await lab.stop()
