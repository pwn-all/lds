"""`lds-helper`: the only LDS component that runs as root.

One JSON request per connection over a unix socket; callers are identified by SO_PEERCRED and must be in
the configured allow-list. Methods are fixed; arguments are re-validated here regardless of the caller.
"""

from __future__ import annotations

import argparse
import contextlib
import grp
import hashlib
import ipaddress
import json
import os
import pwd
import re
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lds import __version__
from lds.core.errors import LdsError
from lds.helper import ops
from lds.network import tcpfp
from lds.network.vpn import openvpn as ovpn
from lds.network.vpn import wireguard as wgconf

MAX_REQUEST = 1024 * 1024
_SHARED = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT and VPN overlays (Tailscale): not is_private
# What netns.spawn_runtime starts in a namespace: a profile's runtime (Chromium), a WebKit session's TLS proxy
RUNTIME_MODULES = ("lds.runtime.host", "lds.runtime.tls_proxy")


@dataclass
class HelperConfig:
    socket: Path = Path("/run/lds-helper.sock")
    allowed_uids: set[int] = field(default_factory=set)
    runtime_python: str = ""
    state_dir: Path = Path("/run/lds-helper")
    socket_group: str | None = None
    apparmor_prefixes: list[str] = field(default_factory=list)  # empty: apparmor.allow_userns refused


@dataclass
class Session:
    profile_id: str
    uid: int
    kind: str
    names: dict[str, str]
    endpoints: set[tuple[str, int]] = field(default_factory=set)
    procs: list[subprocess.Popen[bytes]] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)


def _nobody_group() -> str:
    for name in ("nogroup", "nobody"):
        try:
            grp.getgrnam(name)
            return name
        except KeyError:
            continue
    return "nobody"


def _peer(sock: socket.socket) -> tuple[int, int, int]:
    pid, uid, gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return pid, uid, gid


def _ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    addr = ipaddress.ip_address(raw.split("%")[0])
    if addr.version == 6 and addr.ipv4_mapped:  # ::ffff:a.b.c.d is the IPv4 address
        return addr.ipv4_mapped
    return addr


def _forbidden_proxy_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(addr.is_link_local or addr.is_multicast or addr.is_unspecified or addr.is_reserved)


def _local_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(addr.is_loopback or addr.is_private or addr in _SHARED)


def _owned_file(path: str, uid: int, *, must_exist: bool = True) -> Path:
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts:
        raise LdsError("bad_path", f"{path} must be an absolute path")
    try:
        st = os.lstat(p if must_exist else p.parent)
    except FileNotFoundError as e:
        raise LdsError("bad_path", f"{path} does not exist") from e
    kind_ok = stat.S_ISREG(st.st_mode) if must_exist else stat.S_ISDIR(st.st_mode)
    if st.st_uid != uid or not kind_ok:
        raise LdsError("bad_path", f"{path} must be a regular file/directory owned by the caller")
    return p


class Helper:
    def __init__(self, cfg: HelperConfig) -> None:
        self.cfg = cfg
        self.sessions: dict[str, Session] = {}
        self.locks: dict[str, threading.Lock] = {}
        self._global = threading.Lock()
        cfg.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def lock(self, profile_id: str) -> threading.Lock:
        with self._global:
            return self.locks.setdefault(profile_id, threading.Lock())

    # ---- dispatch -----------------------------------------------------------------------------
    def handle(self, uid: int, gid: int, req: dict[str, Any]) -> tuple[Any, int | None]:
        method, params = req.get("method", ""), req.get("params") or {}
        if not isinstance(params, dict):
            raise LdsError("bad_request", "params must be an object")
        fn = {
            "ping": self.ping,
            "netns.prepare": self.netns_prepare,
            "netns.spawn_runtime": self.netns_spawn_runtime,
            "netns.connect": self.netns_connect,
            "netns.udp": self.netns_udp,
            "netns.status": self.netns_status,
            "netns.mtu": self.netns_mtu,
            "netns.routes": self.netns_routes,
            "netns.teardown": self.netns_teardown,
            "v4l2.add": self.v4l2_add,
            "v4l2.remove": self.v4l2_remove,
            "apparmor.allow_userns": self.apparmor_allow,
            "apparmor.remove": self.apparmor_remove,
        }.get(method)
        if fn is None:
            raise LdsError("unknown_method", method)
        return fn(uid, gid, params)  # type: ignore[operator]

    def ping(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        def has(t: str) -> bool:
            try:
                ops.tool(t)
                return True
            except LdsError:
                return False

        return {
            "version": __version__,
            "uid": uid,
            "features": {
                "netns": has("ip") and has("nft"),
                "netns_routes": has("ip"),
                "wireguard": has("wg"),
                "amneziawg": bool(ops.amneziawg_kind()),  # tcp_ip-2: awg with the module or amneziawg-go
                "openvpn": has("openvpn"),
                "v4l2loopback": Path("/dev/v4l2loopback").exists() or has("modprobe"),
                "apparmor": Path("/sys/kernel/security/apparmor").exists(),
                "tcp_fingerprint": has("ip") and has("tc") and has("clang"),  # netns.prepare tcp_fingerprint
            },
        }, None

    def _session(self, uid: int, profile_id: str) -> Session:
        s = self.sessions.get(profile_id)
        if s is None or s.uid != uid:
            raise LdsError("no_session", "this profile has no prepared namespace for the caller")
        return s

    # ---- namespaces ---------------------------------------------------------------------------
    def netns_prepare(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        profile_id = str(p.get("profile_id", ""))
        kind = str(p.get("kind", "none"))
        names = ops.names(profile_id)
        dns = [str(ipaddress.ip_address(d)) for d in p.get("dns", [])][:4]
        fingerprint = p.get("tcp_fingerprint")  # the presented OS's SYN on the tunnel (lds.network.tcpfp)
        if fingerprint is not None and (fingerprint not in tcpfp.SIGNATURES or kind not in {"wireguard", "openvpn"}):
            raise LdsError("bad_tcp_fingerprint", f"no TCP fingerprint {fingerprint!r} for a {kind} namespace")
        with self.lock(profile_id):
            old = self.sessions.get(profile_id)
            if old is not None:
                if old.uid != uid:
                    raise LdsError("forbidden", "profile namespace belongs to another user", status=403)
                self._teardown(old)
            # Names use 12 hex digits of the id: refuse a second profile whose names collide with a live one.
            if any(s.names["ns"] == names["ns"] and s.profile_id != profile_id for s in self.sessions.values()):
                raise LdsError("namespace_conflict", "another profile uses the same namespace name", status=409)
            ns = names["ns"]
            ops.delete_ns(ns)
            sess = Session(profile_id, uid, kind, names)
            state = self.cfg.state_dir / ns  # recorded first: a helper that dies here reaps the namespace at start
            state.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                ops.create_ns(ns, dns)  # a failure halfway (no nft) must not leave it without its rules
                if kind == "wireguard":
                    sess.info = self._wireguard(sess, p.get("wireguard") or {}, state)
                elif kind == "openvpn":
                    sess.info = self._openvpn(sess, p.get("openvpn") or {}, state, dns)
                elif kind == "proxy":
                    for ep in p.get("endpoints", [])[:8]:
                        port = int(ep["port"])
                        if not 0 < port < 65536:
                            raise LdsError("bad_endpoint", f"bad port {port}")
                        for info in socket.getaddrinfo(str(ep["host"]), port, type=socket.SOCK_STREAM):
                            addr = _ip(str(info[4][0]))
                            # The helper connects as root: never towards link-local (cloud metadata), multicast
                            # or unspecified addresses, whatever the network config says.
                            if _forbidden_proxy_address(addr):
                                raise LdsError("forbidden_endpoint", f"{addr} cannot be a proxy endpoint", status=403)
                            sess.endpoints.add((str(addr), port))
                        sess.endpoints.add((str(ep["host"]), port))
                    sess.info = {"endpoints": sorted(f"{h}:{pt}" for h, pt in sess.endpoints)}
                    if p.get("udp"):  # UDP through the profile's SOCKS5 relay (lds.network.udp_relay)
                        ops.create_udp_tun(ns, sess.names["tun"], uid)
                        sess.info["udp_tun"] = sess.names["tun"]
                elif kind != "none":
                    raise LdsError("bad_kind", f"unknown namespace kind {kind}")
                if fingerprint is not None:  # before the runtime starts: its first SYN already has it
                    sess.info["tcp_fingerprint"] = ops.tcp_fingerprint(
                        ns, sess.info["interface"], fingerprint, self.cfg.state_dir / "tcpfp"
                    )
            except BaseException:
                self._teardown(sess)
                raise
            self.sessions[profile_id] = sess
        return {"ns": ns, "kind": kind, **sess.info}, None

    def _wireguard(self, sess: Session, w: dict[str, Any], state: Path) -> dict[str, Any]:
        key = wgconf.check_key(str(w.get("private_key", "")), "PrivateKey")
        peers = []
        for peer in w.get("peers", [])[:16]:
            item: dict[str, Any] = {
                "public_key": wgconf.check_key(str(peer["public_key"]), "PublicKey"),
                "allowed_ips": [str(ipaddress.ip_network(a, strict=False)) for a in peer.get("allowed_ips", [])],
            }
            if peer.get("preshared_key"):
                item["preshared_key"] = wgconf.check_key(str(peer["preshared_key"]), "PresharedKey")
            if peer.get("endpoint"):
                host, port = wgconf.parse_endpoint(str(peer["endpoint"]))
                item["endpoint"] = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            if peer.get("persistent_keepalive"):
                item["persistent_keepalive"] = int(peer["persistent_keepalive"])
            peers.append(item)
        if not peers:
            raise LdsError("wg_no_peer", "WireGuard needs at least one peer")
        addresses = [str(ipaddress.ip_interface(a)) for a in w.get("addresses", [])]
        allowed = [a for peer in peers for a in peer["allowed_ips"]]
        iface = sess.names["wg"]
        # tcp_ip-2: AmneziaWG's obfuscation, checked here too (root takes nothing unvalidated from its caller)
        amnezia = wgconf.check_amnezia(dict(w["amnezia"])) if isinstance(w.get("amnezia"), dict) else {}
        ops.wireguard_up(
            sess.names["ns"],
            iface,
            wgconf.render_wg_setconf(key, peers, w.get("listen_port"), amnezia),
            addresses,
            w.get("mtu"),
            allowed,
            state,
            amnezia=bool(amnezia),
        )
        return {"interface": iface, "addresses": addresses, **({"amneziawg": ops.amneziawg_kind()} if amnezia else {})}

    def _spawn_logged(self, argv: list[str], log: Path) -> subprocess.Popen[bytes]:
        logf = log.open("ab")
        try:
            return subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, start_new_session=True, close_fds=True
            )
        finally:
            logf.close()

    def _openvpn(self, sess: Session, o: dict[str, Any], state: Path, dns: list[str]) -> dict[str, Any]:
        parsed = ovpn.parse_ovpn(
            str(o.get("config", ""))
            + "".join(f"<{t}>\n{b.strip()}\n</{t}>\n" for t, b in (o.get("inline") or {}).items())
        )
        auth_file = None
        if o.get("username"):
            auth_file = state / "auth"
            fd = os.open(auth_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"{o['username']}\n{o.get('password') or ''}\n")
        text = ovpn.render(parsed["config"], parsed["inline"], str(auth_file) if auth_file else None)
        tun = sess.names["tun"]
        lines = [ln for ln in text.splitlines() if not ln.startswith(("dev ", "dev-type"))]
        # The tun device is created here (root namespace, where the encrypted UDP/TCP socket lives) and then
        # moved into the profile namespace; openvpn must not configure addresses/routes itself.
        lines += [
            f"dev {tun}",
            "dev-type tun",
            "ifconfig-noexec",
            "route-noexec",
            "persist-tun",
            "persist-key",
            # Defense in depth: after opening the tun device and reading keys, openvpn runs unprivileged.
            "user nobody",
            f"group {_nobody_group()}",
            "verb 3",
            f"log {state / 'openvpn.log'}",
            f"writepid {state / 'openvpn.pid'}",
        ]
        conf = state / "client.ovpn"
        fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        log = state / "openvpn.log"
        log.unlink(missing_ok=True)
        proc = self._spawn_logged([ops.tool("openvpn"), "--config", str(conf)], state / "openvpn.stdout")
        sess.procs.append(proc)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            text_log = log.read_text(errors="replace", encoding="utf-8") if log.exists() else ""
            if "Initialization Sequence Completed" in text_log:
                break
            if proc.poll() is not None:
                raise LdsError("openvpn_failed", "openvpn exited: " + text_log[-600:])
            if "AUTH_FAILED" in text_log:
                raise LdsError("openvpn_auth", "OpenVPN authentication failed")
            time.sleep(0.3)
        else:
            raise LdsError("openvpn_timeout", "OpenVPN did not connect within 45 s: " + text_log[-400:])
        pushed = parse_push_reply(text_log)
        ops.move_tun(
            sess.names["ns"],
            tun,
            pushed["addr"],
            pushed.get("peer"),
            pushed.get("ipv6"),
            pushed.get("mtu"),
            ["0.0.0.0/0"],
        )
        servers = dns or pushed.get("dns", [])
        (ops.NETNS_DIR / sess.names["ns"] / "resolv.conf").write_text(
            "".join(f"nameserver {s}\n" for s in servers) or "# no resolver pushed\n", encoding="utf-8"
        )
        return {"interface": tun, "address": pushed["addr"], "dns": servers}

    def netns_spawn_runtime(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        sess = self._session(uid, str(p.get("profile_id", "")))
        argv = [str(a) for a in p.get("argv", [])]
        if (
            len(argv) != 5
            or not self._is_runtime_python(argv[0])
            or argv[1:4] not in (["-m", m, "--spec"] for m in RUNTIME_MODULES)
        ):
            raise LdsError("forbidden", "only the configured LDS runtime may be started in a namespace", status=403)
        _owned_file(argv[4], uid)
        log = Path(str(p.get("log_path", "")))
        if not log.is_absolute() or ".." in log.parts or not log.name:
            raise LdsError("bad_path", "log_path must be an absolute file path")
        pw = pwd.getpwuid(uid)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": pw.pw_dir, "LANG": "C.UTF-8", "USER": pw.pw_name}
        for k, v in (p.get("env") or {}).items():
            if k in {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "LDS_DATA_DIR"} and "\n" not in v:
                env[k] = str(v)
        # Open the parent directory without following links and check its owner on the open fd, then create
        # the log relative to that fd: no window for swapping a component for a symlink.
        dir_fd = os.open(log.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(dir_fd).st_uid != uid:
                raise LdsError("bad_path", "log directory is not owned by the caller")
            fd = os.open(log.name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
        try:
            if os.fstat(fd).st_uid != uid:
                raise LdsError("bad_path", "log file is not owned by the caller")
            cmd = [
                ops.tool("ip"),
                "netns",
                "exec",
                sess.names["ns"],
                ops.tool("setpriv"),
                f"--reuid={uid}",
                f"--regid={gid}",
                "--init-groups",
                "--inh-caps=-all",
                "--",
                *argv,
            ]
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=fd,
                stderr=fd,
                env=env,
                start_new_session=True,
                close_fds=True,
                cwd="/",
            )  # no cwd on sys.path
        finally:
            os.close(fd)
        threading.Thread(target=proc.wait, daemon=True).start()  # reap
        return {"pid": proc.pid}, None

    def _is_runtime_python(self, exe: str) -> bool:
        """Any python* entry of the configured virtualenv's bin directory (python, python3, python3.12...)."""
        if not self.cfg.runtime_python:
            return False
        p, cfg = Path(exe), Path(self.cfg.runtime_python)
        return p.is_absolute() and p.name.startswith("python") and p.parent == cfg.parent

    def netns_connect(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, int]:
        sess = self._session(uid, str(p.get("profile_id", "")))
        host, port = str(p.get("host", "")), int(p.get("port", 0))
        if (host, port) not in sess.endpoints:
            raise LdsError("forbidden", f"{host}:{port} is not an endpoint of this profile's network", status=403)
        # Resolve here and dial the checked address: create_connection(hostname) would look the name up again
        # and a later answer (link-local, another LAN host) would be reached as root.
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as e:
            raise LdsError("connect_failed", f"{host}:{port}: {e}") from e
        prepared = set()
        for registered, _port in sess.endpoints:
            with contextlib.suppress(ValueError):
                prepared.add(str(_ip(registered)))
        allowed: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
        refused: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
        for info in infos:
            addr = _ip(str(info[4][0]))
            if _forbidden_proxy_address(addr) or (_local_address(addr) and str(addr) not in prepared):
                refused = addr
            elif addr not in allowed:
                allowed.append(addr)
        if not allowed:
            raise LdsError("forbidden_endpoint", f"{refused or host} cannot be a proxy endpoint", status=403)
        failed = ""
        for addr in allowed:  # each checked address in turn, as create_connection tries every answer
            try:
                s = ops.connect_tcp(str(addr), port)
            except OSError as e:
                failed = f"{addr}:{port}: {e}"
                continue
            return {"connected": f"{addr}:{port}"}, s.detach()
        raise LdsError("connect_failed", failed)

    def netns_udp(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, int]:
        """A UDP socket in the root namespace, connected to the SOCKS5 relay address the proxy announced.

        The relay address comes from the proxy at run time (often another host of the provider), so it is not
        limited to the configured endpoints. As root, the helper never connects it to this machine or its local
        network (loopback, private, link-local, 100.64/10) unless it is the proxy's own address (a proxy on loopback
        or the LAN), nor to the address classes refused for proxies. A name is resolved here, outside the profile's
        namespace.
        """
        sess = self._session(uid, str(p.get("profile_id", "")))
        if "udp_tun" not in sess.info:
            raise LdsError("forbidden", "this profile's namespace has no UDP relay", status=403)
        port, host = int(p.get("port", 0)), str(p.get("host", ""))
        if not 0 < port < 65536:
            raise LdsError("bad_endpoint", f"bad port {port}")
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
        except (OSError, UnicodeError) as e:
            raise LdsError("bad_endpoint", f"the UDP relay {host!r} does not resolve: {e}") from e
        proxies = set()
        for registered, _port in sess.endpoints:
            proxies.add(registered)
            with contextlib.suppress(ValueError):
                proxies.add(str(_ip(registered)))
        addr = _ip(str(infos[0][4][0]))
        if _forbidden_proxy_address(addr):
            raise LdsError("forbidden_endpoint", f"{addr} cannot be a UDP relay", status=403)
        if _local_address(addr) and str(addr) not in proxies:
            raise LdsError(
                "forbidden_endpoint",
                f"{addr} is on this machine or its local network and is not the proxy's own address",
                status=403,
            )
        s = socket.socket(socket.AF_INET6 if addr.version == 6 else socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((str(addr), port))
        except OSError as e:
            s.close()
            raise LdsError("connect_failed", f"{addr}:{port}: {e}") from e
        return {"connected": f"{addr}:{port}"}, s.detach()

    def netns_status(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        sess = self._session(uid, str(p.get("profile_id", "")))
        ns = sess.names["ns"]
        out: dict[str, Any] = {"ns": ns, "kind": sess.kind, "exists": ops.ns_exists(ns), **sess.info}
        if sess.kind == "wireguard":
            out["wireguard"] = ops.wireguard_status(ns, sess.names["wg"], awg=bool(sess.info.get("amneziawg")))
        if sess.kind == "openvpn":
            out["link"] = ops.link_stats(ns, sess.names["tun"])
            out["processes"] = [{"pid": pr.pid, "alive": pr.poll() is None} for pr in sess.procs]
            log = self.cfg.state_dir / ns / "openvpn.log"
            if log.exists():
                out["log_tail"] = log.read_text(errors="replace", encoding="utf-8")[-2000:]
            out["tunnel_up"] = bool(out["link"] and out["link"].get("operstate") in {"UNKNOWN", "UP"})
        elif "udp_tun" in sess.info:
            out["udp_link"] = ops.link_stats(ns, sess.names["tun"])
        elif sess.kind == "wireguard":
            out["tunnel_up"] = out["wireguard"]["up"]
        return out, None

    def netns_routes(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        profile_id = str(p.get("profile_id", ""))
        self._session(uid, profile_id)
        with self.lock(profile_id):
            sess = self._session(uid, profile_id)
            allowed = {"lo"}
            if sess.kind == "wireguard":
                allowed.add(sess.names["wg"])
            if sess.kind == "openvpn" or sess.info.get("udp_tun"):
                allowed.add(sess.names["tun"])
            snapshot = ops.route_snapshot(sess.names["ns"], allowed)
            return {"ns": sess.names["ns"], "kind": sess.kind, **snapshot}, None

    def netns_mtu(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        sess = self._session(uid, str(p.get("profile_id", "")))
        return ops.mtu_probe(sess.names["ns"], str(p.get("host", ""))), None

    def netns_teardown(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        profile_id = str(p.get("profile_id", ""))
        with self.lock(profile_id):
            sess = self.sessions.get(profile_id)
            if sess is None:
                return {"removed": False}, None
            if sess.uid != uid:
                raise LdsError("forbidden", "profile namespace belongs to another user", status=403)
            self._teardown(sess)
            del self.sessions[profile_id]
        return {"removed": True}, None

    def _teardown(self, sess: Session) -> None:
        for proc in sess.procs:
            if proc.poll() is None:
                proc.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(5)
                if proc.poll() is None:
                    proc.kill()
        ops.delete_ns(sess.names["ns"])
        for iface in (sess.names["wg"], sess.names["tun"]):
            ops.run(ops.tool("ip"), "link", "del", iface, check=False)
        shutil.rmtree(self.cfg.state_dir / sess.names["ns"], ignore_errors=True)

    # ---- cameras / sandbox --------------------------------------------------------------------
    def v4l2_add(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        label = str(p.get("label", "LDS Camera"))
        if not re.fullmatch(r"[\w .()\-]{1,31}", label):
            raise LdsError("bad_label", "camera name: 1-31 letters, digits, spaces, . ( ) -")
        nr = ops.v4l2_add(label, int(p.get("max_width", 1920)), int(p.get("max_height", 1080)))
        dev = f"/dev/video{nr}"
        for _ in range(50):
            if Path(dev).exists():
                break
            time.sleep(0.05)
        os.chown(dev, uid, -1)  # the caller's ffmpeg writes frames; Chromium (same user) reads them
        Path(dev).chmod(0o660)
        return {"device": dev, "nr": nr, "label": label}, None

    def v4l2_remove(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        dev = str(p.get("device", ""))
        m = re.fullmatch(r"/dev/video(\d{1,3})", dev)
        if not m or not Path(dev).exists() or Path(dev).stat().st_uid != uid:
            raise LdsError("forbidden", "not a camera device of the caller", status=403)
        ops.v4l2_remove(int(m.group(1)))
        return {"removed": dev}, None

    def _apparmor_target(self, raw: str) -> Path:
        path = Path(raw).resolve()
        if not self.cfg.apparmor_prefixes:
            raise LdsError(
                "apparmor_disabled",
                "apparmor.allow_userns is off",
                status=403,
                hint="list allowed browser directories in apparmor_prefixes (helper.toml)",
            )
        if not any(path.is_relative_to(Path(pref).resolve()) for pref in self.cfg.apparmor_prefixes):
            raise LdsError("forbidden", f"{path} is outside the configured browser directories", status=403)
        if path.name not in {"chrome", "chromium", "chromium-browser", "chrome-wrapper", "headless_shell"}:
            raise LdsError("forbidden", "only Chromium binaries can get a userns profile", status=403)
        if not re.fullmatch(r"[\w/.\-]+", str(path)):
            raise LdsError("bad_path", "unsupported characters in path")
        return path

    def apparmor_allow(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        path = self._apparmor_target(str(p.get("path", "")))
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or not os.access(path, os.X_OK) or st.st_mode & (stat.S_ISUID | stat.S_ISGID):
            raise LdsError("bad_path", "path must be a regular, non-setuid executable")
        with path.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                raise LdsError("bad_path", "not an ELF binary")
        name = "lds-chromium-" + hashlib.sha256(str(path).encode()).hexdigest()[:12]
        profile = (
            f"abi <abi/4.0>,\ninclude <tunables/global>\n\nprofile {name} {path} flags=(unconfined) {{\n  userns,\n}}\n"
        )
        dest = Path("/etc/apparmor.d") / name
        dest.write_text(profile, encoding="utf-8")
        ops.run(ops.tool("apparmor_parser"), "-r", str(dest))
        return {"profile": str(dest), "binary": str(path)}, None

    def apparmor_remove(self, uid: int, gid: int, p: dict[str, Any]) -> tuple[Any, None]:
        path = self._apparmor_target(str(p.get("path", "")))
        dest = Path("/etc/apparmor.d") / ("lds-chromium-" + hashlib.sha256(str(path).encode()).hexdigest()[:12])
        if dest.exists():
            ops.run(ops.tool("apparmor_parser"), "-R", str(dest), check=False)
            dest.unlink()
        return {"removed": str(dest)}, None


def parse_push_reply(log_text: str) -> dict[str, Any]:
    """Extract ifconfig/DNS/MTU from the last PUSH_REPLY in an OpenVPN log (verb 3)."""
    idx = log_text.rfind("PUSH_REPLY,")
    if idx < 0:
        raise LdsError("openvpn_no_push", "server pushed no configuration (PUSH_REPLY missing)")
    msg = log_text[idx + len("PUSH_REPLY,") :].split("'", 1)[0]
    opts = [o.strip() for o in msg.split(",")]
    out: dict[str, Any] = {"dns": []}
    topology = "net30"
    for o in opts:
        parts = o.split()
        if not parts:
            continue
        if parts[0] == "topology" and len(parts) > 1:
            topology = parts[1]
        elif parts[0] == "ifconfig" and len(parts) >= 3:
            out["_ifconfig"] = (parts[1], parts[2])
        elif parts[0] == "ifconfig-ipv6" and len(parts) >= 2:
            out["ipv6"] = str(ipaddress.ip_interface(parts[1]))
        elif parts[0] == "dhcp-option" and len(parts) >= 3 and parts[1].upper() in {"DNS", "DNS6"}:
            out["dns"].append(str(ipaddress.ip_address(parts[2])))
        elif parts[0] == "tun-mtu" and len(parts) >= 2:
            out["mtu"] = int(parts[1])
    if "_ifconfig" not in out:
        raise LdsError("openvpn_no_ifconfig", "server pushed no ifconfig")
    local, second = out.pop("_ifconfig")
    ipaddress.ip_address(local)
    if topology == "subnet":
        out["addr"] = str(ipaddress.ip_interface(f"{local}/{second}"))
    else:
        out["addr"], out["peer"] = local, str(ipaddress.ip_address(second))
    return out


class _Handler(socketserver.BaseRequestHandler):
    server: _Server

    def handle(self) -> None:
        sock: socket.socket = self.request
        _pid, uid, gid = _peer(sock)
        helper = self.server.helper
        if uid not in helper.cfg.allowed_uids:
            sock.sendall(
                json.dumps({"error": {"code": "forbidden", "message": f"uid {uid} is not allowed"}}).encode() + b"\n"
            )
            return
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < MAX_REQUEST:
            chunk = sock.recv(65536)
            if not chunk:
                return
            buf += chunk
        fd: int | None = None
        try:
            req = json.loads(buf)
            result, fd = helper.handle(uid, gid, req)
            resp = {"result": result}
        except LdsError as e:
            resp = {"error": e.to_dict()}
        except (ValueError, KeyError, TypeError) as e:
            resp = {"error": {"code": "bad_request", "message": str(e)}}
        except Exception as e:  # noqa: BLE001 - report instead of dropping the connection
            resp = {"error": {"code": "helper_error", "message": f"{type(e).__name__}: {e}"}}
        data = json.dumps(resp, default=str).encode() + b"\n"
        if fd is not None:
            socket.send_fds(sock, [data], [fd])
            os.close(fd)
        else:
            sock.sendall(data)


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    # Each proxied connection of a runtime is a request; a client connects with a timeout, which on a unix socket
    # fails at once (EAGAIN) when the backlog is full: socketserver's 5 dropped calls of concurrent page loads.
    request_queue_size = socket.SOMAXCONN
    helper: Helper


def load_config(path: Path | None, args: argparse.Namespace) -> HelperConfig:
    cfg = HelperConfig()
    if path and path.is_file():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        cfg.socket = Path(data.get("socket", cfg.socket))
        cfg.allowed_uids = {int(u) for u in data.get("allowed_uids", [])}
        cfg.runtime_python = str(data.get("runtime_python", ""))
        cfg.socket_group = data.get("socket_group")
        cfg.state_dir = Path(data.get("state_dir", cfg.state_dir))
        cfg.apparmor_prefixes = [str(x) for x in data.get("apparmor_prefixes", [])]
    if args.socket:
        cfg.socket = Path(args.socket)
    for u in args.allow_user or []:
        cfg.allowed_uids.add(pwd.getpwnam(u).pw_uid if not u.isdigit() else int(u))
    if args.runtime_python:
        cfg.runtime_python = args.runtime_python
    if args.socket_group:
        cfg.socket_group = args.socket_group
    return cfg


def serve(cfg: HelperConfig) -> _Server:
    cfg.socket.unlink(missing_ok=True)
    server = _Server(str(cfg.socket), _Handler)
    server.helper = Helper(cfg)
    cfg.socket.chmod(0o660 if cfg.socket_group else 0o666)  # access control is SO_PEERCRED, not the mode
    if cfg.socket_group:
        os.chown(cfg.socket, 0, grp.getgrnam(cfg.socket_group).gr_gid)
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lds-helper", description="LDS privileged helper (run as root)")
    ap.add_argument("--config", type=Path, default=Path("/etc/lds/helper.toml"))
    ap.add_argument("--socket")
    ap.add_argument("--allow-user", action="append", help="user name or uid allowed to call the helper")
    ap.add_argument("--runtime-python", help="the only interpreter allowed to start lds.runtime.host in a namespace")
    ap.add_argument("--socket-group")
    args = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("lds-helper must run as root", file=sys.stderr)
        return 1
    cfg = load_config(args.config, args)
    if not cfg.allowed_uids:
        print("no allowed users configured (--allow-user or allowed_uids)", file=sys.stderr)
        return 1
    ops.reap_leftovers(cfg.state_dir)
    server = serve(cfg)
    print(f"lds-helper {__version__} on {cfg.socket}; allowed uids {sorted(cfg.allowed_uids)}", file=sys.stderr)

    def stop(_signum: int, _frame: object) -> None:
        # serve_forever runs on this thread: shutdown() from the handler would deadlock
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        for sess in list(server.helper.sessions.values()):
            server.helper._teardown(sess)
        cfg.socket.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
