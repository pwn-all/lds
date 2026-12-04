"""The presented OS's TCP SYN on the wire (root only; lds.network.tcpfp, lds-helper ops.tcp_fingerprint).

A scratch namespace pair over a veth (IPv4 and IPv6; the sender's checksum offload off, so the kernel sums the packet
after the eBPF program from the skb's csum_start and the peer verifies it), and lds-helper's netns.prepare on the
lab's WireGuard and OpenVPN tunnels (the production path: L3 devices). Each SYN is captured with a raw socket on the
receiving side and compared with the signature's own p0f claim; a 4 MiB download over the same connection shows the
connection works with the window scale the kernel announced.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid

import pytest

if sys.platform == "win32":  # its POSIX-only modules (fcntl, grp, pwd) do not import there
    pytest.skip("lds-helper's network namespaces are Linux's", allow_module_level=True)

from lds.helper import ops
from lds.network import tcpfp
from lds.network.vpn import openvpn as ovpn
from lds.network.vpn import wireguard as wgconf
from tests.network import netns_lab
from tests.network.test_netns import helper, lab  # noqa: F401 - fixtures

pytestmark = [
    pytest.mark.root,
    pytest.mark.skipif(os.geteuid() != 0, reason="needs root"),
    pytest.mark.skipif(not (shutil.which("clang") and shutil.which("tc")), reason="needs clang and tc"),
]
NS, PEER = "lds-tcpfp-test", "lds-tcpfp-peer"
SIZE = 4 << 20
CAPTURE = r"""
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3))  # every protocol, link header stripped
s.bind((sys.argv[1], 0)); s.settimeout(15); port = int(sys.argv[2])
print("ready", flush=True)
while True:
    pkt, addr = s.recvfrom(65535)
    t = (pkt[0] & 15) * 4 if pkt[0] >> 4 == 4 and pkt[9] == 6 else 40 if pkt[0] >> 4 == 6 and pkt[6] == 6 else None
    if t is not None and int.from_bytes(pkt[t + 2:t + 4], "big") == port and pkt[t + 13] & 0x12 == 0x02:
        print(pkt.hex(), flush=True)
        break
"""
SERVER = r"""
import hashlib, socket, sys
host, port, size = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind((host, port)); s.listen(); s.settimeout(20)
print("ready", flush=True)
c, _ = s.accept()
c.sendall(hashlib.shake_256(b"lds").digest(size)); c.close()
"""
CLIENT = r"""
import hashlib, socket, sys
c = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=15); h = hashlib.sha256(); n = 0
while data := c.recv(1 << 16):
    h.update(data); n += len(data)
print(n, h.hexdigest())
"""
NAMES = {0: "eol", 1: "nop", 2: "mss", 3: "ws", 4: "sok", 8: "ts"}


def sh(*argv: str) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def in_ns(ns: str, script: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(["ip", "netns", "exec", ns, sys.executable, "-c", script, *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)  # fmt: skip


def csum(data: bytes) -> int:
    data += b"\0" * (len(data) % 2)
    total = sum(int.from_bytes(data[i : i + 2], "big") for i in range(0, len(data), 2))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total


def parse_syn(packet: str) -> dict:
    p = bytes.fromhex(packet)
    if p[0] >> 4 == 4:
        ihl = (p[0] & 15) * 4
        seg, ttl, df = p[ihl : int.from_bytes(p[2:4], "big")], p[8], bool(p[6] & 0x40)
        pseudo = p[12:20] + b"\0\x06" + len(seg).to_bytes(2, "big")
        ip_id, ip_ok = int.from_bytes(p[4:6], "big"), csum(p[:ihl]) == 0xFFFF
    else:
        seg, ttl, df = p[40 : 40 + int.from_bytes(p[4:6], "big")], p[7], True  # IPv6 never fragments in transit
        pseudo = p[8:40] + len(seg).to_bytes(4, "big") + b"\0\0\0\x06"
        ip_id, ip_ok = None, True  # IPv6 has no ID
    opts, layout, i, mss, ws = seg[20 : (seg[12] >> 4) * 4], [], 0, None, None
    while i < len(opts):
        kind = opts[i]
        if kind == 0:
            layout.append(f"eol+{len(opts) - i - 1}")
            break
        layout.append(NAMES[kind])
        if kind == 1:
            i += 1
            continue
        mss = int.from_bytes(opts[i + 2 : i + 4], "big") if kind == 2 else mss
        ws = opts[i + 2] if kind == 3 else ws
        i += opts[i + 1]
    return {"ttl": ttl, "df": df, "window": int.from_bytes(seg[14:16], "big"), "mss": mss, "ws": ws,
            "layout": ",".join(layout), "checksum_ok": csum(pseudo + seg) == 0xFFFF and ip_ok, "ip_id": ip_id,
            "ecn": seg[13] & 0xC0 == 0xC0}  # fmt: skip


def expect(key: str, seen: dict) -> None:
    """The SYN is the signature's p0f claim: initial TTL, DF, window (fixed or an MSS multiple), scale, layout."""
    _v, ttl, _olen, _mss, wsize, layout, quirks, _pclass = tcpfp.SIGNATURES[key]["p0f"].split(":")
    quirks = quirks.split(",")
    assert seen["ecn"] == ("ecn" in quirks), (key, seen)  # ECE and CWR: the SYN requests ECN
    if seen["ip_id"] is not None:  # IPv4: id+ is a nonzero ID with DF (Linux, Windows); Apple's is 0
        assert (seen["ip_id"] != 0) == ("id+" in quirks), (key, seen)
    window, scale = wsize.split(",")
    want = (65535 // seen["mss"]) * seen["mss"] if window.startswith("mss*") else int(window)
    assert seen["checksum_ok"], seen
    assert (seen["ttl"], seen["df"], seen["window"], seen["ws"], seen["layout"]) == (
        int(ttl), True, want, int(scale), layout), (key, seen)  # fmt: skip


def transfer(client_ns: str, server_ns: str, cap_dev: str, host: str, port: int) -> dict:
    """A download from `host` in `server_ns` to `client_ns`, and the client's SYN captured on `cap_dev`."""
    srv, cap = in_ns(server_ns, SERVER, host, str(port), str(SIZE)), in_ns(server_ns, CAPTURE, cap_dev, str(port))
    try:
        assert srv.stdout.readline().strip() == "ready", srv.stderr.read()
        assert cap.stdout.readline().strip() == "ready", cap.stderr.read()
        out = subprocess.run(["ip", "netns", "exec", client_ns, sys.executable, "-c", CLIENT, host, str(port)],
                             capture_output=True, text=True, timeout=60)  # fmt: skip
        n, digest = out.stdout.split()
        assert int(n) == SIZE and digest == hashlib.sha256(hashlib.shake_256(b"lds").digest(SIZE)).hexdigest()
        return parse_syn(cap.communicate(timeout=20)[0].strip())
    finally:
        for proc in (srv, cap):
            proc.kill()
            proc.wait()


@pytest.fixture
def veth_pair():
    for ns in (NS, PEER):
        subprocess.run(["ip", "netns", "del", ns], capture_output=True)
        sh("ip", "netns", "add", ns)
    try:
        sh("ip", "-n", NS, "link", "add", "tfp0", "type", "veth", "peer", "name", "tfp1", "netns", PEER)
        for ns, dev, v4, v6 in ((NS, "tfp0", "10.251.0.1/30", "fd00:7c9::1/64"),
                                (PEER, "tfp1", "10.251.0.2/30", "fd00:7c9::2/64")):  # fmt: skip
            sh("ip", "-n", ns, "addr", "add", v4, "dev", dev)
            sh("ip", "-n", ns, "addr", "add", v6, "dev", dev, "nodad")
            sh("ip", "-n", ns, "link", "set", dev, "up")
            sh("ip", "-n", ns, "link", "set", "lo", "up")
        # no checksum offload: the stack sums the SYN after tc egress from csum_start, the peer verifies it
        sh("ip", "netns", "exec", NS, "ethtool", "-K", "tfp0", "tx", "off")
        yield
    finally:
        for ns in (NS, PEER):
            subprocess.run(["ip", "netns", "del", ns], capture_output=True)


@pytest.mark.skipif(not shutil.which("ethtool"), reason="needs ethtool")
@pytest.mark.parametrize("key", ["windows", "macos", "android-wifi", "android-cellular"])
def test_the_syn_on_a_veth_is_the_presented_os(veth_pair, tmp_path, key):
    """Ethernet build of the program (-DLDS_L2=14); the verifier accepts it when tc loads it."""
    info = ops.tcp_fingerprint(NS, "tfp0", key, tmp_path / "cache", l2=14)
    assert info["window_scale"] == tcpfp.wscale(key) and info["option_layout"] == (
        "ebpf" if tcpfp.SIGNATURES[key]["layout"] else "kernel")  # fmt: skip
    routes = json.loads(sh("ip", "-n", NS, "-j", "-d", "-4", "route", "show", "dev", "tfp0"))
    assert all(r["metrics"][0]["window"] == tcpfp.route_window(key) for r in routes), routes
    for i, host in enumerate(("10.251.0.2", "fd00:7c9::2")):
        seen = transfer(NS, PEER, "tfp1", host, 7400 + i)
        assert seen["mss"] == (1460 if ":" not in host else 1440)
        expect(key, seen)


@pytest.mark.parametrize("kind,key", [("wireguard", "macos"), ("wireguard", "windows"), ("openvpn", "macos"),
                                      ("openvpn", "android-cellular")])  # fmt: skip
async def test_the_helper_sets_the_syn_of_a_tunnel_namespace(lab, helper, kind, key):  # noqa: F811
    """netns.prepare with tcp_fingerprint: what the tunnel carries to the exit is the presented OS's SYN, on WireGuard
    (whose driver re-derives the checksum offsets) and on OpenVPN's tun (summed from the skb's csum_start)."""
    client, _server = helper
    pid = str(uuid.uuid4())
    if kind == "wireguard":
        settings = wgconf.parse_conf(open(lab["wg_conf"]).read())["settings"]
        params = {"wireguard": settings, "dns": settings["dns"]}
        host, dev = netns_lab.WG_SRV, "wgs"
    else:
        parsed = ovpn.parse_ovpn(open(lab["ovpn_conf"]).read())
        params = {"openvpn": {"config": parsed["config"], "inline": parsed["inline"]}}
        host = "10.88.0.1"
        addrs = json.loads(sh("ip", "-n", netns_lab.SRV, "-j", "addr"))
        dev = next(a["ifname"] for a in addrs if any(i.get("local") == host for i in a.get("addr_info", [])))
    info = await client.call("netns.prepare", {"profile_id": pid, "kind": kind, "tcp_fingerprint": key, **params})
    try:
        assert info["tcp_fingerprint"]["p0f"] == tcpfp.SIGNATURES[key]["p0f"]
        st = await client.call("netns.status", {"profile_id": pid})
        assert st["tcp_fingerprint"]["interface"] == info["interface"]
        seen = transfer(info["ns"], netns_lab.SRV, dev, host, 7500)
        expect(key, seen)
    finally:
        await client.call("netns.teardown", {"profile_id": pid})
