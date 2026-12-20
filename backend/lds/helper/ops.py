"""Privileged operations of lds-helper. Every command is a fixed argv; inputs are validated by the caller."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import time
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.network import tcpfp

PROFILE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NETNS_DIR = Path("/etc/netns")


def tool(name: str) -> str:
    path = shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin:/usr/local/sbin:/usr/local/bin")
    if not path:
        raise LdsError("tool_missing", f"{name} is not installed")
    return path


def run(*argv: str, check: bool = True, input_: str | None = None, timeout: float = 30) -> str:
    res = subprocess.run(list(argv), capture_output=True, text=True, input=input_, timeout=timeout, check=False)
    if check and res.returncode != 0:
        raise LdsError(
            "helper_command_failed",
            f"{Path(argv[0]).name} {' '.join(argv[1:4])}: {(res.stderr or res.stdout).strip()[:300]}",
        )
    return res.stdout


def names(profile_id: str) -> dict[str, str]:
    if not PROFILE_RE.match(profile_id):
        raise LdsError("bad_profile_id", "profile id must be a UUID")
    short = profile_id.replace("-", "")[:12]
    return {"ns": f"lds-{short}", "wg": f"lw{short}", "tun": f"lt{short}"}


def ns_exists(ns: str) -> bool:
    return Path(f"/run/netns/{ns}").exists()


def ip_ns(ns: str, *argv: str, check: bool = True) -> str:
    return run(tool("ip"), "-n", ns, *argv, check=check)


def route_snapshot(ns: str, allowed_interfaces: set[str]) -> dict[str, Any]:
    """Read both IP families and every table, including routes selected by policy rules."""
    families: dict[str, Any] = {}
    for family, flag in (("ipv4", "-4"), ("ipv6", "-6")):
        routes = json.loads(ip_ns(ns, "-j", flag, "route", "show", "table", "all"))
        rules = json.loads(ip_ns(ns, "-j", flag, "rule", "show"))
        unexpected = []
        for route in routes:
            if route.get("type", "unicast") != "unicast":
                continue
            devices = {route.get("dev"), *(hop.get("dev") for hop in route.get("nexthops", []))}
            if devices - allowed_interfaces - {None}:
                unexpected.append(route)
        families[family] = {"routes": routes, "rules": rules, "unexpected_routes": unexpected}
    return {"allowed_interfaces": sorted(allowed_interfaces), **families}


def create_ns(ns: str, dns: list[str]) -> None:
    if not ns_exists(ns):
        run(tool("ip"), "netns", "add", ns)
    ip_ns(ns, "link", "set", "lo", "up")
    d = NETNS_DIR / ns
    d.mkdir(parents=True, exist_ok=True)
    servers = [str(ipaddress.ip_address(s)) for s in dns]
    # An empty resolv.conf still shadows the host's: no DNS server is reachable unless a tunnel provides one.
    (d / "resolv.conf").write_text(
        "".join(f"nameserver {s}\n" for s in servers) or "# no resolver (LDS)\n", encoding="utf-8"
    )
    # Defense in depth: even if an interface appears, only lo and LDS tunnel devices may send.
    ruleset = """table inet lds_ks {
  chain out {
    type filter hook output priority 0; policy drop;
    oifname "lo" accept
    oifname "lw*" accept
    oifname "lt*" accept
  }
}
"""
    run(tool("ip"), "netns", "exec", ns, tool("nft"), "-f", "-", input_=ruleset)


def create_udp_tun(ns: str, tun: str, uid: int) -> None:
    """A tun device in the namespace that the profile's runtime (uid) attaches to and relays UDP from.

    Everything is routed to it; TCP leaving through it is reset, since Chromium's TCP goes to the
    loopback gateway and the relay only carries UDP.
    """
    ip_ns(ns, "tuntap", "add", "dev", tun, "mode", "tun", "user", str(int(uid)))
    # IPv4 only: without this the kernel sends IPv6 router solicitations into the relay
    run(tool("ip"), "netns", "exec", ns, tool("sysctl"), "-qw", f"net.ipv6.conf.{tun}.disable_ipv6=1")
    ip_ns(ns, "addr", "add", "198.18.0.1/15", "dev", tun)
    ip_ns(ns, "link", "set", tun, "up")
    ip_ns(ns, "route", "replace", "0.0.0.0/0", "dev", tun)
    rule = f'insert rule inet lds_ks out oifname "{tun}" meta l4proto tcp reject with tcp reset'
    run(tool("ip"), "netns", "exec", ns, tool("nft"), "-f", "-", input_=rule + "\n")


def delete_ns(ns: str) -> None:
    if ns_exists(ns):
        for pid in run(tool("ip"), "netns", "pids", ns, check=False).split():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid), 9)
        run(tool("ip"), "netns", "del", ns, check=False)
    shutil.rmtree(NETNS_DIR / ns, ignore_errors=True)


_NS_NAME = re.compile(r"^lds-[0-9a-f]{12}$")
_IFACE_NAME = re.compile(r"^(?:lw|lt)[0-9a-f]{12}$")


def reap_leftovers(state_dir: Path) -> None:
    """Drop namespaces, tunnel devices and OpenVPN processes a previous helper left behind.

    Sessions live in memory: after a crash or a stop that skipped teardown, `netns.teardown` is a no-op and
    OpenVPN (root namespace) keeps running. Only names recorded under `state_dir` are touched.
    """
    if not state_dir.is_dir():
        return
    for entry in list(state_dir.iterdir()):
        if not entry.is_dir() or not _NS_NAME.fullmatch(entry.name):
            continue
        pidfile = entry / "openvpn.pid"
        if pidfile.is_file():
            with contextlib.suppress(OSError, ValueError):
                pid = int(pidfile.read_text(encoding="utf-8").strip())
                comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
                if comm == "openvpn":
                    os.kill(pid, 15)
        delete_ns(entry.name)
        short = entry.name.removeprefix("lds-")
        for iface in (f"lw{short}", f"lt{short}"):
            if _IFACE_NAME.fullmatch(iface):
                run(tool("ip"), "link", "del", iface, check=False)
        shutil.rmtree(entry, ignore_errors=True)


def amneziawg_kind() -> str:
    """How this host runs AmneziaWG (tcp_ip-2): "kernel" (the amneziawg module), "go" (amneziawg-go, userspace), or ""
    for neither; both need `awg`, AmneziaWG's wg."""

    def found(name: str) -> str | None:
        return shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin:/usr/local/sbin:/usr/local/bin")

    if not found("awg"):
        return ""
    modprobe = found("modprobe")
    dry_run = [modprobe, "-q", "-n", "amneziawg"] if modprobe else None  # the module is installed (not loaded)
    if Path("/sys/module/amneziawg").exists() or (dry_run and subprocess.run(dry_run, check=False).returncode == 0):
        return "kernel"
    return "go" if found("amneziawg-go") else ""


def wireguard_up(
    ns: str,
    iface: str,
    setconf: str,
    addresses: list[str],
    mtu: int | None,
    allowed_ips: list[str],
    state_dir: Path,
    *,
    amnezia: bool = False,
) -> None:
    """Create the interface in the root namespace (its UDP socket stays there), then move it into the profile
    namespace, where it is the only way out (wireguard.com/netns). `amnezia`: an AmneziaWG interface (the amneziawg
    module's, or amneziawg-go's tun) set by `awg`, which takes the obfuscation lines of `setconf`."""
    run(tool("ip"), "link", "del", iface, check=False)
    wg = "wg"
    if amnezia:
        how, wg = amneziawg_kind(), "awg"
        if how == "kernel":
            run(tool("ip"), "link", "add", iface, "type", "amneziawg")
        elif how == "go":  # its tun in the root namespace; it ends when the namespace (and so the tun) goes
            subprocess.Popen([tool("amneziawg-go"), iface], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)  # fmt: skip
            for _ in range(50):
                if Path(f"/sys/class/net/{iface}").exists():
                    break
                time.sleep(0.1)
        else:
            raise LdsError("amneziawg_missing", "AmneziaWG needs awg and the amneziawg module or amneziawg-go")
    else:
        run(tool("ip"), "link", "add", iface, "type", "wireguard")
    # Ubuntu's AppArmor profile for wg only lets it read /etc/wireguard/**; the file lives there for one call.
    wg_dir = Path("/etc/wireguard")
    wg_dir.mkdir(mode=0o700, exist_ok=True)
    conf = wg_dir / f"{iface}.lds-tmp.conf"
    fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(setconf)
    try:
        run(tool(wg), "setconf", iface, str(conf))
    finally:
        conf.unlink(missing_ok=True)
    run(tool("ip"), "link", "set", iface, "netns", ns)
    for a in addresses:
        ip_ns(ns, "addr", "add", str(ipaddress.ip_interface(a)), "dev", iface)
    if mtu:
        ip_ns(ns, "link", "set", iface, "mtu", str(int(mtu)))
    ip_ns(ns, "link", "set", iface, "up")
    nets = [ipaddress.ip_network(n, strict=False) for n in allowed_ips]
    for fam, default in ((4, "0.0.0.0/0"), (6, "::/0")):
        fam_nets = [n for n in nets if n.version == fam]
        if any(n.prefixlen == 0 for n in fam_nets):
            ip_ns(ns, f"-{fam}", "route", "add", default, "dev", iface)
        else:
            for n in fam_nets:
                ip_ns(ns, f"-{fam}", "route", "add", str(n), "dev", iface)


def wireguard_status(ns: str, iface: str, awg: bool = False) -> dict[str, Any]:
    """The interface's peers (`wg show dump`); `awg`: an AmneziaWG interface, which only awg reaches (amneziawg-go's
    UAPI socket is under /var/run/amneziawg, the module has its own genetlink family); the dump has wg's fields."""
    out = run(tool("ip"), "netns", "exec", ns, tool("awg" if awg else "wg"), "show", iface, "dump", check=False)
    peers = []
    for line in out.splitlines()[1:]:
        f = line.split("\t")
        if len(f) >= 8:
            hs = int(f[4])
            peers.append(
                {
                    "public_key": f[0],
                    "endpoint": f[2],
                    "allowed_ips": f[3].split(","),
                    "latest_handshake": hs or None,
                    "handshake_age_s": int(time.time()) - hs if hs else None,
                    "rx_bytes": int(f[5]),
                    "tx_bytes": int(f[6]),
                }
            )
    return {"interface": iface, "peers": peers, "up": bool(out)}


def link_stats(ns: str, iface: str) -> dict[str, Any] | None:
    out = run(tool("ip"), "-n", ns, "-j", "-s", "link", "show", iface, check=False)
    try:
        info = json.loads(out)[0]
    except (ValueError, IndexError):
        return None
    st = info.get("stats64", {})
    return {
        "interface": iface,
        "operstate": info.get("operstate"),
        "mtu": info.get("mtu"),
        "rx_bytes": st.get("rx", {}).get("bytes"),
        "tx_bytes": st.get("tx", {}).get("bytes"),
    }


def move_tun(
    ns: str, iface: str, addr: str, peer: str | None, ipv6: str | None, mtu: int | None, routes: list[str]
) -> None:
    """Move an existing tun device (opened by openvpn in the root namespace) into the profile ns."""
    if ip_ns(ns, "link", "show", iface, check=False).strip() == "":
        run(tool("ip"), "link", "set", iface, "netns", ns)
    ip_ns(ns, "addr", "flush", "dev", iface)
    if peer:
        ip_ns(ns, "addr", "add", addr, "peer", peer, "dev", iface)
    else:
        ip_ns(ns, "addr", "add", addr, "dev", iface)
    if ipv6:
        ip_ns(ns, "-6", "addr", "add", ipv6, "dev", iface)
    if mtu:
        ip_ns(ns, "link", "set", iface, "mtu", str(int(mtu)))
    ip_ns(ns, "link", "set", iface, "up")
    for r in routes or ["0.0.0.0/0"]:
        ip_ns(ns, "route", "replace", r, "dev", iface)
    if ipv6:
        ip_ns(ns, "-6", "route", "replace", "::/0", "dev", iface)


def mtu_probe(ns: str, host: str) -> dict[str, Any]:
    """Path MTU from inside the namespace: largest ICMP echo that passes with Don't Fragment set."""
    ip = ipaddress.ip_address(host)
    fam, overhead = ("-4", 28) if ip.version == 4 else ("-6", 48)

    def ok(payload: int) -> bool:
        res = subprocess.run(
            [
                tool("ip"),
                "netns",
                "exec",
                ns,
                tool("ping"),
                fam,
                "-M",
                "do",
                "-c",
                "1",
                "-W",
                "1",
                "-s",
                str(payload),
                str(ip),
            ],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return res.returncode == 0

    if not ok(64):
        return {"host": str(ip), "reachable": False}
    lo, hi = 64, 9000 - overhead
    while lo < hi:  # largest payload that gets through
        mid = (lo + hi + 1) // 2
        if ok(mid):
            lo = mid
        else:
            hi = mid - 1
    return {"host": str(ip), "reachable": True, "path_mtu": lo + overhead}


TCPFP_SOURCE = Path(__file__).with_name("tcpfp.bpf.c")


def tcpfp_object(layout: int, cache: Path, l2: int = 0) -> Path:
    """The eBPF object of a SYN option layout, compiled once per source and layout (`l2`: bytes before the IP header,
    0 on WireGuard and tun devices)."""
    src = TCPFP_SOURCE.read_bytes()
    obj = cache / f"tcpfp-{hashlib.sha256(src).hexdigest()[:16]}-{int(layout)}-{int(l2)}.o"
    if not obj.exists():
        cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = obj.with_suffix(f".{os.getpid()}.tmp")
        run(tool("clang"), "-O2", "-g", "-target", "bpf", f"-DLDS_LAYOUT={int(layout)}", f"-DLDS_L2={int(l2)}",
            "-c", str(TCPFP_SOURCE), "-o", str(tmp))  # fmt: skip
        tmp.replace(obj)
    return obj


def tcp_fingerprint(ns: str, iface: str, key: str, cache: Path, l2: int = 0) -> dict[str, Any]:
    """The presented OS's SYN for what leaves the namespace through `iface` (lds.network.tcpfp): the kernel's own
    values from sysctls and a window clamp on the device's routes, the option layout from tc eBPF on its egress."""
    sig = tcpfp.SIGNATURES[key]
    ipv6 = Path("/proc/sys/net/ipv6").exists()  # a kernel booted with ipv6.disable=1 has neither sysctls nor routes
    hop = {f"net.ipv6.conf.{c}.hop_limit": str(sig["ttl"]) for c in ("all", "default", iface)} if ipv6 else {}
    values = {**tcpfp.sysctls(key), **hop}
    run(tool("ip"), "netns", "exec", ns, tool("sysctl"), "-qw", *(f"{k}={v}" for k, v in values.items()))
    window = str(tcpfp.route_window(key))
    for fam in ("-4", "-6") if ipv6 else ("-4",):
        for r in json.loads(ip_ns(ns, "-j", fam, "route", "show", "table", "all", "dev", iface)):
            if r.get("type", "unicast") != "unicast":
                continue
            dst = {"default": "0.0.0.0/0" if fam == "-4" else "::/0"}.get(r["dst"], r["dst"])
            argv = [dst, "dev", iface, "table", str(r.get("table", "main"))]
            for k, opt in (("gateway", "via"), ("protocol", "proto"), ("scope", "scope"), ("prefsrc", "src"),
                           ("metric", "metric")):  # fmt: skip
                if k in r:
                    argv += [opt, str(r[k])]
            ip_ns(ns, fam, "route", "replace", *argv, "window", window)  # the same route, clamped
    if sig["layout"]:
        obj = tcpfp_object(sig["layout"], cache, l2)
        run(tool("tc"), "-n", ns, "qdisc", "replace", "dev", iface, "clsact")
        run(tool("tc"), "-n", ns, "filter", "replace", "dev", iface, "egress", "pref", "1", "handle", "1",
            "bpf", "direct-action", "obj", str(obj), "sec", "tc")  # fmt: skip
    return {"os": key, "label": sig["label"], "p0f": sig["p0f"], "ja4t": sig["ja4t"], "interface": iface,
            "ttl": sig["ttl"], "window_scale": tcpfp.wscale(key), "timestamps": sig["timestamps"],
            "option_layout": "ebpf" if sig["layout"] else "kernel"}  # fmt: skip


def connect_tcp(host: str, port: int, timeout: float = 15) -> socket.socket:
    """Open a TCP connection in the root namespace (handed to a runtime inside a profile namespace)."""
    return socket.create_connection((host, port), timeout=timeout)


# ---- v4l2loopback ---------------------------------------------------------------------
# v4l2loopback.h 0.13+: _IOW('~', 1, struct v4l2_loopback_config) and _IOW('~', 2, __u32) (value, not pointer).
_V4L2LOOPBACK_CTL_ADD = 0x40487E01
_V4L2LOOPBACK_CTL_REMOVE = 0x40047E02
# struct v4l2_loopback_config (v4l2loopback.h, 0.13+): output_nr, unused, card_label[32], min/max w/h,
# max_buffers, max_openers, debug, announce_all_caps.
_CFG = struct.Struct("ii32sIIIIiiii")


def v4l2_add(label: str, width: int = 1920, height: int = 1080) -> int:
    ctl = Path("/dev/v4l2loopback")
    if not ctl.exists():
        run(tool("modprobe"), "v4l2loopback", "devices=0", check=False)
    if not ctl.exists():
        raise LdsError(
            "v4l2loopback_missing",
            "v4l2loopback is not available",
            hint="install v4l2loopback-dkms (version 0.12.6 or newer)",
        )
    raw_label = label.encode()[:31]
    # announce_all_caps=0 is exclusive_caps=1: Chromium only lists devices with CAPTURE-only caps.
    cfg = bytearray(_CFG.pack(-1, -1, raw_label, 0, width, 0, height, 4, 10, 0, 0))
    with ctl.open("rb") as f:
        nr = fcntl.ioctl(f.fileno(), _V4L2LOOPBACK_CTL_ADD, cfg)
    return int(nr)


def v4l2_remove(nr: int) -> None:
    with Path("/dev/v4l2loopback").open("rb") as f:
        fcntl.ioctl(f.fileno(), _V4L2LOOPBACK_CTL_REMOVE, int(nr))
