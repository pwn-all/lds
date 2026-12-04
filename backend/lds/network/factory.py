"""Build dialers from a *resolved* dialer spec (secrets already substituted, never persisted)."""

from __future__ import annotations

from typing import Any

from lds.core.errors import LdsError
from lds.network.proxies.dialers import (
    Connector,
    Dialer,
    DirectDialer,
    HttpProxyDialer,
    Socks4Dialer,
    Socks5Dialer,
    SshDialer,
)


def build_dialer(spec: dict[str, Any], connector: Connector | None = None) -> Dialer:
    dialer = _build(spec)
    dialer.ipv4_only = spec.get("ip_family") == "ipv4"
    if connector is not None and dialer.kind != "direct":
        dialer.connector = connector
    return dialer


def _build(spec: dict[str, Any]) -> Dialer:
    kind = spec.get("kind", "direct")
    if kind == "direct":
        return DirectDialer()
    if kind in {"http", "https"}:
        return HttpProxyDialer(
            spec["host"],
            spec["port"],
            spec.get("username"),
            spec.get("password"),
            tls=kind == "https",
            verify_tls=spec.get("verify_tls", True),
            ca_file=spec.get("ca_file"),
        )
    if kind in {"socks4", "socks4a"}:
        return Socks4Dialer(spec["host"], spec["port"], spec.get("username") or "", remote_dns=kind == "socks4a")
    if kind == "socks5":
        return Socks5Dialer(spec["host"], spec["port"], spec.get("username"), spec.get("password"))
    if kind == "ssh":
        return SshDialer(
            spec["host"],
            spec["port"],
            spec["username"],
            password=spec.get("password"),
            private_key=spec.get("private_key"),
            passphrase=spec.get("passphrase"),
            use_agent=spec.get("auth") == "agent",
            known_hosts=spec.get("known_hosts") or None,
            keepalive_s=spec.get("keepalive_s", 15),
        )
    raise LdsError("unsupported_dialer", f"network kind {kind} is not a TCP dialer")
