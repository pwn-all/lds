"""WireGuard `.conf` import: parse, validate keys/addresses, refuse wg-quick command hooks."""

from __future__ import annotations

import base64
import ipaddress
from typing import Any

from lds.core.errors import LdsError

# wg-quick runs these through a shell: importing them would execute code from the file.
FORBIDDEN = {"preup", "postup", "predown", "postdown"}
INTERFACE_KEYS = {"privatekey", "address", "dns", "mtu", "listenport", "table", "saveconfig", "fwmark"}
PEER_KEYS = {"publickey", "presharedkey", "endpoint", "allowedips", "persistentkeepalive"}
MAX_BYTES = 64 * 1024
# AmneziaWG 1.0's [Interface] obfuscation (github.com/amnezia-vpn/amneziawg-linux-kernel-module, README): junk packets
# before the handshake (Jc of Jmin..Jmax bytes), junk prepended to the init and response messages (S1, S2), the four
# message type headers (H1-H4). A network with them runs on amneziawg instead of wireguard (lds-helper).
AMNEZIA_LIMITS = {"jc": (0, 128), "jmin": (0, 1280), "jmax": (0, 1280), "s1": (0, 1132), "s2": (0, 1188),
                  "h1": (1, 2**32 - 1), "h2": (1, 2**32 - 1), "h3": (1, 2**32 - 1), "h4": (1, 2**32 - 1)}  # fmt: skip
AMNEZIA_NAMES = {"jc": "Jc", "jmin": "Jmin", "jmax": "Jmax", "s1": "S1", "s2": "S2", "h1": "H1", "h2": "H2", "h3": "H3",
                 "h4": "H4"}  # fmt: skip


def check_amnezia(params: dict[str, Any]) -> dict[str, int]:
    """AmneziaWG's obfuscation parameters, validated as amneziawg's tools do (names in lower case, integers)."""
    out: dict[str, int] = {}
    for k, v in params.items():
        if k not in AMNEZIA_LIMITS:
            raise LdsError("wg_parse", f"unknown AmneziaWG parameter {k!r} (1.0: Jc, Jmin, Jmax, S1, S2, H1-H4)")
        low, high = AMNEZIA_LIMITS[k]
        if isinstance(v, bool) or not str(v).strip().isdigit() or not low <= int(v) <= high:
            raise LdsError("wg_parse", f"AmneziaWG {AMNEZIA_NAMES[k]} must be an integer in {low}..{high}")
        out[k] = int(v)
    if out.get("jmin", 0) > out.get("jmax", 0):  # amneziawg-go refuses it with Jc 0 too
        raise LdsError("wg_parse", "AmneziaWG Jmin must not exceed Jmax")
    if "s1" in out and out["s1"] + 56 == out.get("s2"):
        raise LdsError("wg_parse", "AmneziaWG S1 + 56 must differ from S2 (the init and response would share a size)")
    # an H not given keeps WireGuard's own message type (1-4), which a given one must not reuse either
    headers = [out.get(h, n) for n, h in enumerate(("h1", "h2", "h3", "h4"), 1)]
    if len(set(headers)) != len(headers):
        raise LdsError("wg_parse", "AmneziaWG H1-H4 must differ from each other and from WireGuard's types 1-4 "
                       "of the H not given")  # fmt: skip
    return out


def check_key(value: str, what: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError as e:
        raise LdsError("wg_bad_key", f"{what} is not base64") from e
    if len(raw) != 32:
        raise LdsError("wg_bad_key", f"{what} must decode to 32 bytes")
    return value


def public_key(private_key_b64: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    key = X25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def _split(v: str) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()]


def parse_endpoint(v: str) -> tuple[str, int]:
    host, _, port = v.strip().rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise LdsError("wg_bad_endpoint", f"bad Endpoint {v!r}")
    return host, int(port)


def parse_conf(text: str) -> dict[str, Any]:
    """Returns a WireGuardSettings-shaped dict (private keys still in clear: caller moves them to secrets)."""
    if len(text.encode()) > MAX_BYTES:
        raise LdsError("too_large", "WireGuard config too large")
    section: str | None = None
    iface: dict[str, Any] = {}
    peers: list[dict[str, Any]] = []
    amnezia: dict[str, str] = {}
    warnings: list[str] = []
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            if section == "peer":
                peers.append({})
            elif section != "interface":
                raise LdsError("wg_parse", f"line {n}: unknown section [{section}]")
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise LdsError("wg_parse", f"line {n}: expected key = value")
        k, v = key.strip().lower(), value.strip()
        if k in FORBIDDEN:
            raise LdsError(
                "wg_forbidden",
                f"line {n}: {key.strip()} runs shell commands and is not accepted",
                hint="remove PreUp/PostUp/PreDown/PostDown; LDS sets routes and DNS itself",
            )
        if section == "interface":
            if k in AMNEZIA_LIMITS:
                amnezia[k] = v
                continue
            if k not in INTERFACE_KEYS:
                raise LdsError("wg_parse", f"line {n}: unknown [Interface] key {key.strip()}")
            if k in {"table", "saveconfig", "fwmark"}:
                warnings.append(f"{key.strip()} is ignored: LDS manages routing inside the profile namespace")
                continue
            iface[k] = v
        elif section == "peer":
            if k not in PEER_KEYS:
                raise LdsError("wg_parse", f"line {n}: unknown [Peer] key {key.strip()}")
            peers[-1][k] = v
        else:
            raise LdsError("wg_parse", f"line {n}: key outside a section")
    if "privatekey" not in iface:
        raise LdsError("wg_parse", "[Interface] PrivateKey is missing")
    if not iface.get("address"):
        raise LdsError("wg_parse", "[Interface] Address is missing")
    if not peers:
        raise LdsError("wg_parse", "no [Peer] section")
    out_peers = []
    for i, p in enumerate(peers):
        if "publickey" not in p:
            raise LdsError("wg_parse", f"peer {i + 1}: PublicKey is missing")
        peer: dict[str, Any] = {
            "public_key": check_key(p["publickey"], f"peer {i + 1} PublicKey"),
            "allowed_ips": [
                str(ipaddress.ip_network(a, strict=False)) for a in _split(p.get("allowedips", "0.0.0.0/0, ::/0"))
            ],
        }
        if p.get("presharedkey"):
            peer["preshared_key"] = check_key(p["presharedkey"], f"peer {i + 1} PresharedKey")
        if p.get("endpoint"):
            parse_endpoint(p["endpoint"])
            peer["endpoint"] = p["endpoint"]
        if p.get("persistentkeepalive"):
            ka = p["persistentkeepalive"]
            peer["persistent_keepalive"] = 0 if ka == "off" else int(ka)
        out_peers.append(peer)
    addresses = [str(ipaddress.ip_interface(a)) for a in _split(iface["address"])]
    dns, search = [], []
    for d in _split(iface.get("dns", "")):
        try:
            dns.append(str(ipaddress.ip_address(d)))
        except ValueError:
            search.append(d)  # wg-quick treats non-IP DNS entries as search domains
    if search:
        warnings.append(f"DNS search domains {search} are ignored")
    settings: dict[str, Any] = {
        "private_key": check_key(iface["privatekey"], "PrivateKey"),
        "addresses": addresses,
        "dns": dns,
        "peers": out_peers,
    }
    if iface.get("mtu"):
        settings["mtu"] = int(iface["mtu"])
    if iface.get("listenport"):
        settings["listen_port"] = int(iface["listenport"])
    if amnezia:
        settings["amnezia"] = check_amnezia(amnezia)
    return {"settings": settings, "warnings": warnings, "public_key": public_key(settings["private_key"])}


def render_wg_setconf(
    private_key: str, peers: list[dict[str, Any]], listen_port: int | None, amnezia: dict[str, int] | None = None
) -> str:
    """Config for `wg setconf` (no wg-quick keys: addresses, DNS and routes are applied by the helper); with
    `amnezia` (check_amnezia) for `awg setconf`, AmneziaWG's obfuscation in [Interface]."""
    lines = ["[Interface]", f"PrivateKey = {private_key}"]
    if listen_port:
        lines.append(f"ListenPort = {listen_port}")
    lines += [f"{AMNEZIA_NAMES[k]} = {v}" for k, v in (amnezia or {}).items()]
    for p in peers:
        lines += ["", "[Peer]", f"PublicKey = {p['public_key']}", f"AllowedIPs = {', '.join(p['allowed_ips'])}"]
        if p.get("preshared_key"):
            lines.append(f"PresharedKey = {p['preshared_key']}")
        if p.get("endpoint"):
            lines.append(f"Endpoint = {p['endpoint']}")
        if p.get("persistent_keepalive"):
            lines.append(f"PersistentKeepalive = {p['persistent_keepalive']}")
    return "\n".join(lines) + "\n"
