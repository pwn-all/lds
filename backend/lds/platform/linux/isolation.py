"""OS isolation on Linux: one network namespace per profile, prepared by lds-helper."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.models.orm import Profile
from lds.network.manager import NetworkManager
from lds.platform.linux.helper_client import HelperClient
from lds.runtime.browser.emulation import tcp_signature
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.network import PROXY_KINDS, TUNNEL_KINDS
from lds.services.capabilities import cap

_PASS_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR")


class NetnsIsolation:
    def __init__(self, helper: HelperClient, networks: NetworkManager) -> None:
        self.helper = helper
        self.networks = networks
        self._ping: tuple[float, dict[str, Any] | None] = (0.0, None)

    async def ping(self) -> dict[str, Any] | None:
        ts, cached = self._ping
        if time.monotonic() - ts < 5:
            return cached
        info = None
        if self.helper.exists():
            try:
                info = await self.helper.call("ping", timeout=5)
            except LdsError:
                info = None
        self._ping = (time.monotonic(), info)
        return info

    async def available(self) -> bool:
        info = await self.ping()
        return bool(info and info["features"].get("netns"))

    async def feature(self, name: str) -> bool:
        info = await self.ping()
        return bool(info and info["features"].get(name))

    async def plan(self, p: Profile) -> dict[str, Any]:
        """Which namespace kind a profile gets, and whether its runtime needs the proxy gateway."""
        if not p.network_id:
            return {"kind": "none", "gateway": False}
        net = await self.networks.get(p.network_id)
        if net.kind in {"wireguard", "openvpn"}:
            return {"kind": net.kind, "gateway": False}
        if net.kind in PROXY_KINDS or net.kind == "ssh":
            # SOCKS5 with UDP ASSOCIATE: the runtime also relays the namespace's UDP (lds.network.udp_relay).
            udp = net.kind == "socks5" and bool(net.config["proxy"].get("udp_associate"))
            return {"kind": "proxy", "gateway": True, "udp": udp}
        raise LdsError(
            "os_isolation_direct",
            "a 'direct' network has no egress in OS isolation",
            hint="use process isolation for direct access, or no network for an offline profile",
        )

    async def prepare(self, p: Profile, *, udp: bool = True) -> dict[str, Any]:
        """`udp` False: the check on start saw the SOCKS5 proxy relay no UDP, so the namespace gets no relay device."""
        plan = await self.plan(p)
        kind = plan["kind"]
        params: dict[str, Any] = {"profile_id": p.id, "kind": kind}
        if p.network_id:
            net = await self.networks.get(p.network_id)
            # resolv.conf takes addresses; a DoH URL among them is the gateway's and the TLS proxy's (tcp_ip-4)
            params["dns"] = [s for s in net.config.get("dns_servers") or [] if not s.startswith("https://")]
            sec = self.networks.secrets
            if kind == "wireguard":
                w = net.config["wireguard"]
                peers = []
                for peer in w["peers"]:
                    item = dict(peer)
                    item["preshared_key"] = await sec.resolve(peer.get("preshared_key_ref"))
                    item.pop("preshared_key_ref", None)
                    peers.append(item)
                params["wireguard"] = {**w, "private_key": await sec.resolve(w.get("private_key_ref")), "peers": peers}
                params["wireguard"].pop("private_key_ref", None)
                params["dns"] = params["dns"] or list(w.get("dns", []))
            elif kind == "openvpn":
                o = net.config["openvpn"]
                params["openvpn"] = {
                    "config": o["config"],
                    "username": o.get("username"),
                    "password": await sec.resolve(o.get("password_ref")),
                    "inline": {tag: await sec.resolve(ref) for tag, ref in o.get("inline_refs", {}).items()},
                }
            elif kind == "proxy":
                spec = await self.networks.resolved_spec(net.id)
                params["endpoints"] = [{"host": spec["host"], "port": spec["port"]}]
                params["udp"] = plan["udp"] and udp
            if kind in TUNNEL_KINDS and await self.feature("tcp_fingerprint"):  # the presented OS's SYN
                env = BrowserEnvironmentConfig.model_validate(p.environment or {})
                if env.tcp_fingerprint == "auto" and (key := tcp_signature(env)):
                    params["tcp_fingerprint"] = key
        info: dict[str, Any] = await self.helper.call("netns.prepare", params)
        return {
            "level": "os",
            "process": True,
            "filesystem": "per-profile directory (0700)",
            "network": f"network namespace {info['ns']} ({kind})",
            "pid_namespace": False,
            "kill_switch": "by construction: the namespace has only loopback"
            + (
                " and the UDP relay device"
                if info.get("udp_tun")
                else ""
                if kind in {"none", "proxy"}
                else " and the tunnel interface"
            ),
            "namespace": info,
        }

    async def spawn(self, p: Profile, argv: list[str], log_path: Path) -> int:
        log_path.touch(mode=0o600, exist_ok=True)
        env = {k: os.environ[k] for k in _PASS_ENV if k in os.environ}
        res = await self.helper.call(
            "netns.spawn_runtime", {"profile_id": p.id, "argv": argv, "log_path": str(log_path), "env": env}
        )
        return int(res["pid"])

    async def release(self, profile_id: str) -> None:
        await self.helper.call("netns.teardown", {"profile_id": profile_id})

    async def status(self, profile_id: str) -> dict[str, Any]:
        try:
            result: dict[str, Any] = await self.helper.call("netns.status", {"profile_id": profile_id})
            return result
        except LdsError as e:
            return {"error": e.message}

    async def routes(self, profile_id: str) -> dict[str, Any]:
        if not await self.feature("netns_routes"):
            raise LdsError(
                "route_diagnostics_unavailable",
                "the active lds-helper does not provide route diagnostics",
                status=503,
                hint="use the lds-helper from this LDS version",
            )
        result: dict[str, Any] = await self.helper.call("netns.routes", {"profile_id": profile_id})
        return result

    async def mtu(self, profile_id: str, host: str) -> dict[str, Any]:
        result: dict[str, Any] = await self.helper.call("netns.mtu", {"profile_id": profile_id, "host": host})
        return result

    async def capabilities(self) -> list[dict[str, Any]]:
        info = await self.ping()
        if info is None:
            reason = "lds-helper is not running" if not self.helper.exists() else "lds-helper refused the connection"
            return [
                cap(f, "UNAVAILABLE", "lds-helper", reason)
                for f in (
                    "network.os_isolation",
                    "network.wireguard",
                    "network.amneziawg",
                    "network.openvpn",
                    "network.socks5_udp",
                    "network.tcp_fingerprint",
                )
            ]
        f = info["features"]

        def st(ok: bool) -> str:
            return "AVAILABLE" if ok else "UNAVAILABLE"

        return [
            cap("network.os_isolation", st(f["netns"]), "network namespace per profile (lds-helper)"),
            cap("network.kill_switch", st(f["netns"]), "namespace without a route except the tunnel"),
            cap(
                "network.wireguard",
                st(f["netns"] and f["wireguard"]),
                "kernel WireGuard moved into the namespace",
                "" if f["wireguard"] else "wireguard-tools (wg) not installed",
            ),
            cap(
                "network.amneziawg",
                st(f["netns"] and bool(f.get("amneziawg"))),
                "AmneziaWG (a WireGuard network with Jc/S1/H1-H4 obfuscation): the amneziawg module or amneziawg-go, "
                "set with awg, moved into the namespace",
                "" if f.get("amneziawg") else "awg with the amneziawg kernel module or amneziawg-go not installed",
            ),
            cap(
                "network.openvpn",
                st(f["netns"] and f["openvpn"]),
                "openvpn with its tun device in the namespace",
                "" if f["openvpn"] else "openvpn not installed",
            ),
            cap(
                "network.socks5_udp",
                st(f["netns"]),
                "UDP of the namespace through SOCKS5 UDP ASSOCIATE (built-in relay)",
            ),
            cap(
                "network.tcp_fingerprint",
                st(f["netns"] and bool(f.get("tcp_fingerprint"))),
                "the presented OS's TCP SYN on a WireGuard/OpenVPN namespace (sysctls, route clamp, tc eBPF)",
                "" if f.get("tcp_fingerprint") else "lds-helper needs tc (iproute2) and clang, and this LDS version",
            ),
        ]

    async def doctor(self) -> list[dict[str, Any]]:
        info = await self.ping()
        if info is None:
            return [
                {
                    "name": "lds-helper",
                    "status": "missing",
                    "message": f"not reachable at {self.helper.path}",
                    "hint": "start lds-helper as root to enable OS isolation and virtual cameras",
                }
            ]
        return [
            {
                "name": "lds-helper",
                "status": "ok",
                "message": f"version {info['version']}",
                "hint": None,
                "features": info["features"],
            }
        ]
