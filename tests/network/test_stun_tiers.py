"""A page's STUN through a proxy that carries no UDP, or UDP to some ports only: the LDS relay's
tiers (lds.network.udp_relay.StunPlan). 1: the server asked, through the proxy; 2: a STUN server on a port the proxy
carries, its real mapped address given from the address the page asked; 3: the exit IP of the exit check, answered by
the relay. The test lab plays the proxies (with UDP to some ports, without UDP) and the STUN server."""

import asyncio
import socket

from lds.network.manager import stun_mapped, stun_request
from lds.network.proxies.dialers import encode_socks5_addr
from lds.network.proxies.socks5_udp import Socks5UdpSession, parse_udp_header
from lds.network.udp_relay import LoopbackUdpRelay, StunPlan, stun_answer, stun_binding

PAGE_STUN = ("198.51.100.20", 19302)  # the page's STUN server: no proxy here carries its port
CHECK = b"\x00\x06\x00\x04user" + b"\x00\x08\x00\x14" + bytes(20)  # USERNAME and MESSAGE-INTEGRITY: an ICE check


def binding(attrs: bytes = b"") -> tuple[bytes, bytes]:
    tid, packet = stun_request()
    return tid, packet[:2] + len(attrs).to_bytes(2, "big") + packet[4:] + attrs


def test_only_a_binding_request_to_a_server_is_one():
    tid, packet = binding()
    assert stun_binding(packet) == tid
    assert stun_binding(binding(b"\x80\x22\x00\x03lds\x00")[1]) is not None  # SOFTWARE: still a server's
    assert stun_binding(binding(CHECK)[1]) is None  # a connectivity check to a peer
    assert stun_binding(packet[:-1]) is None and stun_binding(b"\x01\x01" + packet[2:]) is None  # cut, a response
    assert stun_binding(b"\x00\x01\x00\x00" + bytes(16)) is None  # RFC 3489, no magic cookie
    assert stun_mapped(stun_answer(tid, "203.0.113.5", 40001), tid) == ("203.0.113.5", 40001)


async def ask(relay_port, packet, dst=PAGE_STUN, sock=None, timeout=3.0):
    """A Chromium P2P socket's STUN request through the relay (patch 0003's framing); (source, payload) or None."""
    loop = asyncio.get_running_loop()
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
    try:
        sock.sendto(b"\x00\x00\x00" + encode_socks5_addr(*dst) + packet, ("127.0.0.1", relay_port))
        try:
            data = await asyncio.wait_for(loop.sock_recv(sock, 2048), timeout)
        except TimeoutError:
            return None
        host, port, payload = parse_udp_header(data)
        return (host, port), payload
    finally:
        if own:
            sock.close()


async def test_tier_3_answers_with_the_exit_ip_and_a_port_kept_per_socket(lab):
    """No UDP through the proxy (resolve only): the relay answers with the exit IP, from the server the page asked, a
    port that stays the socket's; an ICE check to a peer and an IPv6 server get nothing; hide answers nothing."""
    relay = LoopbackUdpRelay(None, stun=StunPlan(exit_ip="203.0.113.5", delay=0.05))
    port = await relay.start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        tid, packet = binding()
        src, reply = await ask(port, packet, sock=sock)
        assert src == PAGE_STUN
        ip, mapped = stun_mapped(reply, tid)
        assert ip == "203.0.113.5" and 1024 <= mapped <= 65535
        tid2, packet2 = binding()
        assert stun_mapped((await ask(port, packet2, sock=sock))[1], tid2) == (ip, mapped)  # the same socket's port
        assert await ask(port, binding(CHECK)[1], sock=sock, timeout=0.5) is None
        assert await ask(port, binding()[1], ("2001:db8::1", 3478), timeout=0.5) is None
        snap = relay.snapshot()
        assert snap["stun_tier3"] == 2 and snap["blocked"] == 2 and snap["stun"]["exit_ip"], snap
        assert lab.stats.udp_datagrams == 0
    finally:
        sock.close()
        await relay.stop()
    hidden = LoopbackUdpRelay(None)  # webrtc_no_udp hide: the earlier behaviour
    port = await hidden.start()
    try:
        assert await ask(port, binding()[1], timeout=0.5) is None
        assert hidden.snapshot()["blocked"] == 1 and hidden.snapshot()["stun"] is None
    finally:
        await hidden.stop()


async def test_tier_2_gives_a_servers_real_mapping_from_the_server_asked(lab):
    """A proxy that relays UDP only to the STUN server's port (as some residential proxies to 443): with `ports` known the page's request
    goes to that server through the proxy at once; its real mapped address comes back from the page's server."""
    await lab.start_stun()
    stun_host, stun_port = lab.endpoints["stun"]
    await lab.start_socks5(udp_ports=frozenset({stun_port}))
    sh, sp = lab.endpoints["socks5"]
    asked = []

    async def resolve(name):
        asked.append(name)
        return [stun_host]

    plan = StunPlan(exit_ip="203.0.113.5", servers=[f"stun.lds.test:{stun_port}", "stun.lds.test:9"], resolve=resolve)
    relay = LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp), block_local=False,
                             ports=frozenset({stun_port}), stun=plan)  # fmt: skip
    port = await relay.start()
    try:
        tid, packet = binding()
        got = await ask(port, packet, timeout=5)
        assert got is not None and got[0] == PAGE_STUN, got
        assert stun_mapped(got[1], tid) == ("127.0.0.1", lab.stats.stun_from[-1][1])  # what the server saw
        assert lab.stats.stun_from[-1][1] in lab.stats.udp_relay_ports  # through the proxy's relay
        assert asked == ["stun.lds.test"] and lab.stats.udp_refused_ports == []  # :9 is not a port the proxy carries
        snap = relay.snapshot()
        assert snap["stun_tier2"] == 1 and snap["stun_tier3"] == 0 and snap["blocked_port"] == 0, snap
    finally:
        await relay.stop()


async def test_unanswered_tiers_fall_through_to_the_next(lab):
    """Ports unknown (no check): the page's server gets the first send and one retransmission through the proxy, the
    next go to tier 2's server, and when that does not answer either, tier 3 answers with the port tier 2 saw."""
    await lab.start_stun()
    stun_host, stun_port = lab.endpoints["stun"]
    await lab.start_socks5(udp_ports=frozenset({stun_port}))
    sh, sp = lab.endpoints["socks5"]
    plan = StunPlan(exit_ip="203.0.113.5", servers=[f"{stun_host}:{stun_port}"], delay=0.01)
    relay = LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp), block_local=False, stun=plan)
    port = await relay.start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        tid, packet = binding()
        page = (stun_host, 3478)  # the proxy drops this port without a word
        assert await ask(port, packet, page, sock, 0.3) is None
        assert await ask(port, packet, page, sock, 0.3) is None  # the retransmission: tier 1 again
        src, reply = await ask(port, packet, page, sock)  # the next: tier 2
        assert src == page and relay.stats["stun_tier2"] == 1
        mapped = stun_mapped(reply, tid)
        relay._stun_servers = [("127.0.0.1", 9)]  # tier 2's server stops answering
        tid2, packet2 = binding()
        for _ in range(2):
            assert await ask(port, packet2, page, sock, 0.3) is None
        assert await ask(port, packet2, page, sock, 0.3) is None  # tier 2, unanswered
        src, reply = await ask(port, packet2, page, sock)  # tier 3, the port tier 2 saw on this socket
        assert src == page and stun_mapped(reply, tid2) == ("203.0.113.5", mapped[1])
        assert relay.stats["stun_tier3"] == 1 and relay.stats["stun_tier1"] == 0
    finally:
        sock.close()
        await relay.stop()


async def test_a_full_relay_keeps_tier_1(lab):
    """A proxy that carries every port: the server asked answers through it, the relay changes nothing."""
    await lab.start_stun()
    await lab.start_socks5()
    sh, sp = lab.endpoints["socks5"]
    relay = LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp), block_local=False,
                             stun=StunPlan(exit_ip="203.0.113.5", servers=["192.0.2.9:443"]))  # fmt: skip
    port = await relay.start()
    try:
        tid, packet = binding()
        src, reply = await ask(port, packet, lab.endpoints["stun"], timeout=5)
        assert src == tuple(lab.endpoints["stun"]) and stun_mapped(reply, tid)[0] == "127.0.0.1"
        assert relay.stats["stun_tier1"] == 1 and not relay.stats["stun_tier2"] and not relay.stats["stun_tier3"]
    finally:
        await relay.stop()


async def test_the_launch_plans_the_tiers_from_the_profile_and_the_exit_check(api, container, lab, tmp_path):
    """A profile behind a proxy without UDP: its relay gets the plan with the exit IP of the network's check and the
    servers of Settings → Network; webrtc_no_udp hide and a policy that sends no UDP get none. The launch's
    webrtc_udp label names the tiers."""
    from lds.runtime.browser.emulation import NATIVE_FEATURES
    from lds.runtime.browser.manager import webrtc_udp_label
    from tests.network.test_network_protections import fake_build

    await lab.start_socks5(udp=False)
    await lab.start_ip_echo()
    sh, sp = lab.endpoints["socks5"]
    build = await fake_build(container, tmp_path, NATIVE_FEATURES | {"webrtc_mdns_host"})
    net = (await api.post("/networks", json={"name": "no udp", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()["id"]  # fmt: skip
    assert (await api.get("/networks/settings")).json()["stun_redirect_servers"] == [
        "stun.nextcloud.com:443", "stun.cloudflare.com:443", "stun.relay.metered.ca:80"]  # fmt: skip

    async def spec(**env):
        p = (await api.post("/profiles", json={"name": "rtc", "network_id": net, "browser_build_id": build,
                                               "environment": {"follow_exit": False, **env}})).json()  # fmt: skip
        return (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0]

    s = await spec()
    assert s.udp_relay == "resolve_only" and s.stun_plan == {"exit_ip": None, "servers": [
        "stun.nextcloud.com:443", "stun.cloudflare.com:443", "stun.relay.metered.ca:80"]}, s.stun_plan  # fmt: skip
    assert "no tier 3: no exit check saw the exit's IP" in webrtc_udp_label(s)
    echo = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    assert (await api.post(f"/networks/{net}/test", json={"ip_echo_url": echo})).status_code == 200
    s = await spec()
    assert s.stun_plan["exit_ip"] == "127.0.0.1"  # what the stored check saw through the proxy
    assert "tier 3: the relay answers with the exit check's IP" in webrtc_udp_label(s)
    fresh = await container.browsers._build_spec(await container.profiles.get(s.profile_id),
                                                 {"summary": {"ip": "203.0.113.9"}})  # fmt: skip
    assert fresh[0].stun_plan["exit_ip"] == "203.0.113.9"  # the check on start's wins
    s = await spec(webrtc_no_udp="hide")
    assert s.stun_plan is None and "webrtc_no_udp hide" in webrtc_udp_label(s)
    assert (await spec(webrtc_policy="disable_non_proxied_udp")).stun_plan is None  # no WebRTC UDP to answer
    r = await api.put("/networks/settings", json={**(await api.get("/networks/settings")).json(),
                                                  "stun_redirect_servers": ["stun:stun.example:443", "192.0.2.1:80"]})  # fmt: skip
    assert r.status_code == 200 and r.json()["stun_redirect_servers"] == ["stun.example:443", "192.0.2.1:80"]
    for bad in (["stun.example"], ["stun.example:0"], ["[2001:db8::1]:443"], ["a b:443"]):
        r = await api.put("/networks/settings", json={"stun_redirect_servers": bad})
        assert r.status_code == 422, (bad, r.text)


def test_a_chromium_sessions_ice_row_names_the_tiers_used():
    """The Device Lab report of a Chromium session: its network.webrtc_ice row says which tiers answered."""
    from lds.devicelab.report import stun_tiers

    def report():
        return {"rows": [{"parameter": "network.webrtc_ice", "reason": "plan"}, {"parameter": "x", "reason": "y"}]}

    r = report()
    stun_tiers(r, {"stun": {"servers": [], "exit_ip": True}, "stun_tier1": 0, "stun_tier2": 3, "stun_tier3": 1})
    assert r["rows"][0]["reason"] == "plan; STUN answered by tier 2 ×3, tier 3 ×1" and r["rows"][1]["reason"] == "y"
    r = report()
    stun_tiers(r, {"stun": None, "stun_tier1": 0})
    assert r["rows"][0]["reason"].endswith("STUN tiers off (webrtc_no_udp hide)")
    r = report()
    stun_tiers(r, None)  # no relay (WebRTC off, a direct network): the row stays
    assert r["rows"][0]["reason"] == "plan"


async def test_googles_stun_name_is_resolved_at_start_and_an_expired_name_answers_at_once():
    """With a plan the relay resolves Google's STUN name when it starts (a page's first gathering waits for no lookup
    through the proxy); an expired name is answered at once with its last addresses and looked up again behind."""
    from lds.network import udp_relay

    asked = []

    async def resolve(name):
        asked.append(name)
        return ["203.0.113.40"]

    relay = LoopbackUdpRelay(None, resolve, stun=StunPlan(exit_ip="203.0.113.5"))
    port = await relay.start()
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        await asyncio.sleep(0.05)
        assert asked == list(udp_relay.WARM_NAMES)
        name = b"stun.l.google.com"
        sock.sendto(b"\x00\x00\xfe\x03" + bytes([len(name)]) + name + b"\x00\x00", ("127.0.0.1", port))
        assert await asyncio.wait_for(loop.sock_recv(sock, 512), 2) == b"\x00\x00\xfe\x01\x01" + socket.inet_aton("203.0.113.40")
        assert asked == ["stun.l.google.com"]  # from the cache
        relay._names[("stun.l.google.com", 1)] = (0.0, ["203.0.113.41"])  # expired
        sock.sendto(b"\x00\x00\xfe\x03" + bytes([len(name)]) + name + b"\x00\x00", ("127.0.0.1", port))
        assert await asyncio.wait_for(loop.sock_recv(sock, 512), 2) == b"\x00\x00\xfe\x01\x01" + socket.inet_aton("203.0.113.41")
        await asyncio.sleep(0.05)
        assert asked == ["stun.l.google.com"] * 2 and relay._names[("stun.l.google.com", 1)][1] == ["203.0.113.40"]
    finally:
        sock.close()
        await relay.stop()
    hidden = LoopbackUdpRelay(None, resolve)  # hide: no lookup it was not asked for
    await hidden.start()
    await asyncio.sleep(0.05)
    await hidden.stop()
    assert asked == ["stun.l.google.com"] * 2


async def test_a_device_lab_session_takes_the_base_profiles_choice(api, container, lab, monkeypatch):
    """A Device Lab session's environment is its lab profile's; what a page's STUN gets that the proxy does not carry
    is a network choice, the base profile's (hide there: the session's relay gets no plan)."""
    from lds.devicelab import engines, sessions, tls
    from tests.integration.test_devicelab_sessions import lab_profile, safari_doc

    seen = []

    async def no_route(c, browser, target, **kw):  # what the session's route would be opened with
        seen.append((browser.get("environment") or {}).get("webrtc_no_udp"))
        return "no TLS route (test)"

    monkeypatch.setattr(sessions, "_page_built", lambda: None)
    monkeypatch.setattr(sessions.webkit, "available", lambda: True)
    monkeypatch.setattr(engines, "webkit_verify", lambda *a, **kw: {"summary": {}, "rows": []})
    monkeypatch.setattr(tls, "open_route", no_route)
    await lab.start_socks5(udp=False)
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "s", "kind": "socks5", "proxy": {"host": sh, "port": sp}})).json()
    prof = await lab_profile(api, safari_doc())
    for env, want in (({"webrtc_no_udp": "hide"}, "hide"), ({}, "exit_ip")):
        base = (await api.post("/profiles", json={"name": "base", "network_id": net["id"], "environment": env})).json()
        r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "base_profile_id": base["id"]})
        assert r.status_code == 202, r.text
        await container.jobs.wait(r.json()["job_id"], timeout=60)  # fails: no route here (network_unrouted)
        assert seen[-1] == want, seen
