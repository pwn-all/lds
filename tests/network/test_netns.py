"""lds-helper on real namespaces (root only): WireGuard and OpenVPN moved into a profile namespace, proxy
sockets handed over SCM_RIGHTS, UDP through the SOCKS5 relay, kill switch on tunnel failure, teardown."""

import asyncio
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

if sys.platform == "win32":  # its POSIX-only modules (fcntl, grp, pwd) do not import there
    pytest.skip("lds-helper's network namespaces are Linux's", allow_module_level=True)

from lds.core.errors import LdsError
from lds.helper.server import HelperConfig, serve
from lds.network.vpn import openvpn as ovpn
from lds.network.vpn import wireguard as wgconf
from lds.platform.linux.helper_client import HelperClient
from tests.network import netns_lab

pytestmark = [pytest.mark.root, pytest.mark.skipif(os.geteuid() != 0, reason="needs root")]

PROBE = r"""
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    s = socket.create_connection((host, port), timeout=3); s.sendall(b"lds-probe"); print(s.recv(100).decode())
except OSError as e:
    print("ERR", type(e).__name__, e.errno)
"""


def in_ns(ns: str, host_port: str) -> str:
    host, port = host_port.split(":")
    return subprocess.run(["ip", "netns", "exec", ns, sys.executable, "-c", PROBE, host, port],
                          capture_output=True, text=True, timeout=20).stdout.strip()


def probe_host(host_port: str) -> str:
    host, port = host_port.split(":")
    return subprocess.run([sys.executable, "-c", PROBE, host, port], capture_output=True, text=True,
                          timeout=20).stdout.strip()


def interfaces(ns: str) -> set[str]:
    import json

    out = subprocess.run(["ip", "-n", ns, "-j", "link"], capture_output=True, text=True).stdout
    return {link["ifname"] for link in json.loads(out)}


@pytest.fixture(scope="module")
def lab():
    existed = (netns_lab.OUT / "lab.json").exists()  # brought up by hand for the lds lane's test_netns_browser
    info = netns_lab.up()
    yield info
    netns_lab.down()
    if existed:  # give the next lane the lab it had, freshly built (up() writes a new lab.json)
        netns_lab.up()


@pytest.fixture
def helper(tmp_path):
    cfg = HelperConfig(socket=tmp_path / "helper.sock", allowed_uids={0}, runtime_python=sys.executable,
                       state_dir=tmp_path / "state")
    server = serve(cfg)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield HelperClient(cfg.socket), server
    for sess in list(server.helper.sessions.values()):
        server.helper._teardown(sess)
    server.shutdown()


async def test_route_snapshot_reads_the_profile_namespace(helper):
    client, _server = helper
    profile_id = str(uuid.uuid4())
    namespace = (await client.call("netns.prepare", {"profile_id": profile_id, "kind": "none"}))["ns"]
    params = {"profile_id": profile_id}
    try:
        clean = await client.call("netns.routes", params)
        assert clean["allowed_interfaces"] == ["lo"]
        assert clean["ipv4"]["routes"] and clean["ipv4"]["rules"]
        assert not clean["ipv4"]["unexpected_routes"] and not clean["ipv6"]["unexpected_routes"]

        subprocess.run(["ip", "-n", namespace, "link", "add", "audit0", "type", "veth", "peer", "name", "audit1"],
                       check=True, capture_output=True)  # fmt: skip
        subprocess.run(["ip", "-n", namespace, "link", "set", "audit0", "up"], check=True, capture_output=True)
        subprocess.run(["ip", "-n", namespace, "-4", "route", "add", "198.51.100.0/24", "dev", "audit0"],
                       check=True, capture_output=True)  # fmt: skip
        changed = await client.call("netns.routes", params)
        assert [route["dev"] for route in changed["ipv4"]["unexpected_routes"]] == ["audit0"]
    finally:
        await client.call("netns.teardown", params)
    with pytest.raises(LdsError, match="no prepared namespace"):
        await client.call("netns.routes", params)


async def test_wireguard_namespace_has_no_way_around_the_tunnel(lab, helper):
    client, _server = helper
    pid = str(uuid.uuid4())
    settings = wgconf.parse_conf(open(lab["wg_conf"]).read())["settings"]
    info = await client.call("netns.prepare", {"profile_id": pid, "kind": "wireguard", "wireguard": settings,
                                               "dns": settings["dns"]})
    ns = info["ns"]
    try:
        assert in_ns(ns, lab["wg_echo"]) == "lds-probe"
        assert interfaces(ns) == {"lo", info["interface"]}
        # reachable from the host, but the profile has no path to it except through the tunnel
        assert probe_host(lab["host_echo"]) == "lds-probe"
        assert in_ns(ns, lab["host_echo"]).startswith("ERR")
        st = await client.call("netns.status", {"profile_id": pid})
        assert st["wireguard"]["peers"][0]["latest_handshake"] and st["wireguard"]["peers"][0]["rx_bytes"] > 0
        mtu = await client.call("netns.mtu", {"profile_id": pid, "host": "10.77.0.1"})
        assert mtu["reachable"] and mtu["path_mtu"] == 1420, mtu  # WireGuard's default interface MTU
        netns_lab.wg_server_down()
        try:
            assert in_ns(ns, lab["wg_echo"]).startswith("ERR")  # tunnel down: fail closed, no fallback
            assert in_ns(ns, lab["host_echo"]).startswith("ERR")
        finally:
            netns_lab.wg_server_up()
        assert open(f"/etc/netns/{ns}/resolv.conf").read().strip() == "nameserver 10.77.0.1"
    finally:
        await client.call("netns.teardown", {"profile_id": pid})
    assert not os.path.exists(f"/run/netns/{ns}")


async def test_openvpn_tun_moved_into_namespace(lab, helper):
    client, _server = helper
    parsed = ovpn.parse_ovpn(open(lab["ovpn_conf"]).read())
    pid = str(uuid.uuid4())
    info = await client.call("netns.prepare", {"profile_id": pid, "kind": "openvpn",
                                               "openvpn": {"config": parsed["config"], "inline": parsed["inline"]}})
    ns = info["ns"]
    try:
        assert info["address"].startswith("10.88.0.")
        assert in_ns(ns, lab["ovpn_echo"]) == "lds-probe"
        assert interfaces(ns) == {"lo", info["interface"]}
        assert in_ns(ns, lab["host_echo"]).startswith("ERR")
        assert open(f"/etc/netns/{ns}/resolv.conf").read().strip() == "nameserver 10.88.0.1"
        st = await client.call("netns.status", {"profile_id": pid})
        assert st["tunnel_up"] and st["link"]["rx_bytes"] > 0
    finally:
        await client.call("netns.teardown", {"profile_id": pid})


async def test_openvpn_config_is_validated_again_by_the_helper(helper):
    client, _server = helper
    with pytest.raises(LdsError) as e:
        await client.call("netns.prepare", {"profile_id": str(uuid.uuid4()), "kind": "openvpn",
                                            "openvpn": {"config": "client\nremote x 1\nup /bin/sh\n<ca>\nx\n</ca>\n"}})
    assert e.value.code == "ovpn_forbidden"


async def test_proxy_namespace_reaches_only_registered_endpoints(lab, helper):
    from lds.diagnostics.testlab import TestLab
    from lds.network.factory import build_dialer

    client, _server = helper
    tl = TestLab()
    await tl.start_tcp_echo()
    await tl.start_socks5()
    sh, sp = tl.endpoints["socks5"]
    pid = str(uuid.uuid4())
    info = await client.call("netns.prepare", {"profile_id": pid, "kind": "proxy",
                                               "endpoints": [{"host": sh, "port": sp}]})
    try:
        # a process in the namespace has only loopback ...
        assert in_ns(info["ns"], "{}:{}".format(*tl.endpoints["tcp_echo"])).startswith("ERR")
        # ... while its gateway reaches the upstream proxy through sockets opened by the helper
        dialer = build_dialer({"kind": "socks5", "host": sh, "port": sp},
                              lambda h, p: client.connect(pid, h, p))
        r, w = await dialer.open_tcp(*tl.endpoints["tcp_echo"])
        w.write(b"through-helper")
        await w.drain()
        assert await asyncio.wait_for(r.readexactly(14), 5) == b"through-helper"
        w.close()
        with pytest.raises(LdsError) as e:
            await client.connect(pid, *tl.endpoints["tcp_echo"])  # not a registered endpoint
        assert e.value.code == "forbidden"
    finally:
        await client.call("netns.teardown", {"profile_id": pid})
        await tl.stop()


async def test_helper_rejects_foreign_runtime_and_unknown_uid(helper, tmp_path):
    client, server = helper
    pid = str(uuid.uuid4())
    await client.call("netns.prepare", {"profile_id": pid, "kind": "none"})
    try:
        with pytest.raises(LdsError) as e:
            await client.call("netns.spawn_runtime", {"profile_id": pid, "argv": ["/bin/sh", "-c", "id"],
                                                      "log_path": str(tmp_path / "log")})
        assert e.value.code == "forbidden"
        spec = tmp_path / "spec.json"
        spec.write_text("{}")
        for module in ("lds.cli", "lds.helper.server"):  # the runtime interpreter, but no LDS runtime module
            with pytest.raises(LdsError) as e:
                await client.call("netns.spawn_runtime", {"profile_id": pid, "log_path": str(tmp_path / "log"),
                                                          "argv": [sys.executable, "-m", module, "--spec", str(spec)]})
            assert e.value.code == "forbidden", module
        server.helper.cfg.allowed_uids = {12345}
        with pytest.raises(LdsError) as e:
            await client.call("ping")
        assert e.value.code == "forbidden"
    finally:
        server.helper.cfg.allowed_uids = {0}
        await client.call("netns.teardown", {"profile_id": pid})


RELAY = r"""
import asyncio, sys
from lds.network.proxies.socks5_udp import Socks5UdpSession
from lds.network.udp_relay import TunUdpRelay, open_tun
from lds.platform.linux.helper_client import HelperClient

helper_sock, pid, tun, host, port = sys.argv[1:]

async def main():
    h = HelperClient(helper_sock)
    async def tcp(hh, pp): return await h.connect(pid, hh, pp)
    async def udp(hh, pp): return await h.connect(pid, hh, pp, udp=True)
    relay = TunUdpRelay(open_tun(tun), lambda: Socks5UdpSession.open(
        host, int(port), tcp_connector=tcp, udp_connector=udp), block_local=False)  # the lab's private network
    relay.start()
    print("ready", flush=True)
    await asyncio.sleep(60)

asyncio.run(main())
"""


async def test_udp_of_the_namespace_goes_through_the_socks5_relay(lab, helper):
    from lds.diagnostics.testlab import TestLab
    from lds.network.manager import dns_answers, dns_query

    client, server = helper
    tl = TestLab(host=netns_lab.HOST_IP)  # not loopback: inside the namespace 127.0.0.1 is the namespace itself
    await tl.start_socks5()
    await tl.start_dns()
    sh, sp = tl.endpoints["socks5"]
    pid = str(uuid.uuid4())
    info = await client.call("netns.prepare", {"profile_id": pid, "kind": "proxy", "udp": True,
                                               "endpoints": [{"host": sh, "port": sp}]})
    ns, tun = info["ns"], info["udp_tun"]
    relay = None
    try:
        assert interfaces(ns) == {"lo", tun}
        # the runtime attaches as the profile's user: the device belongs to the caller (uid 0 here)
        owner = await asyncio.to_thread(subprocess.run, ["ip", "netns", "exec", ns, "cat",
                                                         f"/sys/class/net/{tun}/owner"], capture_output=True, text=True)
        assert owner.stdout.strip() == "0"
        v6 = await asyncio.to_thread(subprocess.run, ["ip", "netns", "exec", ns, "cat",
                                                      f"/proc/sys/net/ipv6/conf/{tun}/disable_ipv6"],
                                     capture_output=True, text=True)
        assert v6.stdout.strip() == "1"  # IPv4 only: no router solicitations into the relay
        relay = await asyncio.create_subprocess_exec(
            "ip", "netns", "exec", ns, sys.executable, "-c", RELAY, str(server.helper.cfg.socket), pid, tun, sh,
            str(sp), stdout=asyncio.subprocess.PIPE)
        assert relay.stdout is not None
        assert (await asyncio.wait_for(relay.stdout.readline(), 15)).strip() == b"ready"
        qid, packet = dns_query("lds.test")
        dh, dp = tl.endpoints["dns"]
        probe = ("import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(5);"
                 f"s.sendto(bytes.fromhex('{packet.hex()}'), ('{dh}', {dp})); print(s.recv(512).hex())")
        out = (await asyncio.to_thread(subprocess.run, ["ip", "netns", "exec", ns, sys.executable, "-c", probe],
                                       capture_output=True, text=True, timeout=20)).stdout.strip()
        assert dns_answers(bytes.fromhex(out), qid) == ["127.0.0.1"]
        assert tl.stats.udp_datagrams >= 1  # the query crossed the SOCKS5 UDP relay
        # TCP has no way out through the relay device: reset at once, not a hanging SYN
        assert (await asyncio.to_thread(in_ns, ns, "{}:{}".format(*tl.endpoints["socks5"]))).startswith(
            "ERR ConnectionRefusedError")
        with pytest.raises(LdsError) as e:  # root never sends a profile's UDP to link-local addresses
            await client.call("netns.udp", {"profile_id": pid, "host": "169.254.169.254", "port": 53})
        assert e.value.code == "forbidden_endpoint"
        # nor to this host's network, unless it is the proxy's own address (J2: a proxy-announced BND)
        for bnd in ("10.250.0.2", "127.0.0.1"):
            with pytest.raises(LdsError) as e:
                await client.call("netns.udp", {"profile_id": pid, "host": bnd, "port": 53})
            assert e.value.code == "forbidden_endpoint", bnd
    finally:
        if relay is not None and relay.returncode is None:
            relay.kill()
            await relay.wait()
        await client.call("netns.teardown", {"profile_id": pid})
        await tl.stop()
    assert tun not in interfaces_root()
    other = str(uuid.uuid4())
    await client.call("netns.prepare", {"profile_id": other, "kind": "proxy", "endpoints": [{"host": sh, "port": sp}]})
    try:
        with pytest.raises(LdsError) as e:  # a proxy namespace without UDP gets no UDP sockets
            await client.call("netns.udp", {"profile_id": other, "host": sh, "port": 53})
        assert e.value.code == "forbidden"
    finally:
        await client.call("netns.teardown", {"profile_id": other})


def interfaces_root() -> set[str]:
    import json

    out = subprocess.run(["ip", "-j", "link"], capture_output=True, text=True).stdout
    return {link["ifname"] for link in json.loads(out)}


async def test_helper_hardening(helper, tmp_path):
    client, server = helper
    a = "abcdef12-3456-4abc-8def-000000000001"
    b = "abcdef12-3456-4abc-8def-000000000002"  # same 12-hex prefix -> same namespace name
    await client.call("netns.prepare", {"profile_id": a, "kind": "none"})
    try:
        with pytest.raises(LdsError) as e:
            await client.call("netns.prepare", {"profile_id": b, "kind": "none"})
        assert e.value.code == "namespace_conflict"
        with pytest.raises(LdsError) as e:  # root never dials link-local (cloud metadata) for a profile
            await client.call("netns.prepare", {"profile_id": str(uuid.uuid4()), "kind": "proxy",
                                                "endpoints": [{"host": "169.254.169.254", "port": 80}]})
        assert e.value.code == "forbidden_endpoint"
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "logs"
        link.symlink_to(real)
        spec = tmp_path / "spec.json"
        spec.write_text("{}")
        with pytest.raises(LdsError):  # a symlinked log directory is refused, nothing is created
            await client.call("netns.spawn_runtime", {
                "profile_id": a, "argv": [sys.executable, "-m", "lds.runtime.host", "--spec", str(spec)],
                "log_path": str(link / "host.log")})
        assert not (real / "host.log").exists()
    finally:
        await client.call("netns.teardown", {"profile_id": a})
    with pytest.raises(LdsError) as e:
        await client.call("apparmor.allow_userns", {"path": "/usr/bin/python3"})
    assert e.value.code == "apparmor_disabled"
    server.helper.cfg.apparmor_prefixes = ["/usr/bin"]
    try:
        with pytest.raises(LdsError) as e:
            await client.call("apparmor.allow_userns", {"path": "/usr/bin/python3"})
        assert e.value.code == "forbidden"
    finally:
        server.helper.cfg.apparmor_prefixes = []


def test_helper_sigterm_tears_namespaces_down(tmp_path):
    """systemd stops the helper with SIGTERM: the process must run its teardown, not leave the namespace."""
    import signal
    import time

    cfg_path = tmp_path / "helper.toml"
    sock = tmp_path / "helper.sock"
    state = tmp_path / "state"
    cfg_path.write_text(
        f'socket = "{sock}"\nallowed_uids = [0]\nruntime_python = "{sys.executable}"\nstate_dir = "{state}"\n',
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "lds.helper.server", "--config", str(cfg_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        client = HelperClient(sock)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not sock.exists():
            if proc.poll() is not None:
                err = proc.stderr.read().decode() if proc.stderr else ""
                raise AssertionError(f"helper exited {proc.returncode}: {err}")
            time.sleep(0.05)
        assert sock.exists()
        profile_id = str(uuid.uuid4())
        ns = asyncio.run(client.call("netns.prepare", {"profile_id": profile_id, "kind": "none"}))["ns"]
        assert Path(f"/run/netns/{ns}").exists()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert not Path(f"/run/netns/{ns}").exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_helper_start_reaps_a_namespace_left_in_its_state_dir(tmp_path):
    """After a crash the session table is empty: the next start removes namespaces recorded in state_dir."""
    from lds.helper import ops

    profile_id = str(uuid.uuid4())
    ns = ops.names(profile_id)["ns"]
    state = tmp_path / "state"
    (state / ns).mkdir(parents=True)
    ops.create_ns(ns, [])
    try:
        assert ops.ns_exists(ns)
        ops.reap_leftovers(state)
        assert not ops.ns_exists(ns) and not (state / ns).exists()
    finally:
        ops.delete_ns(ns)
