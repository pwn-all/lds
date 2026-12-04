"""NetworkManager: network configs, secret extraction, dialer specs and live connectivity tests."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import ipaddress
import json
import os
import re
import struct
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy import delete, select

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.events import EventBus
from lds.models.db import Database
from lds.models.orm import NetworkCheck, NetworkConfig, Profile
from lds.network.factory import build_dialer
from lds.network.proxies.dialers import Dialer, DialError, ssh_host_key_fingerprint
from lds.network.proxies.socks5_udp import Socks5UdpSession
from lds.schemas.network import PROXY_KINDS, SOCKS4_LOCAL_DNS, NetworkBody, NetworkTestRequest
from lds.security.secrets import REF_PREFIX, SecretManager, is_ref, ref_id
from lds.services.audit import AuditManager

# (section, write-only field, ref field, secret kind)
_SECRET_FIELDS = {
    "proxy": [("password", "password_ref", "password")],
    "ssh": [
        ("password", "password_ref", "password"),
        ("private_key", "private_key_ref", "private_key"),
        ("passphrase", "passphrase_ref", "passphrase"),
    ],
    "openvpn": [("password", "password_ref", "password")],
    "wireguard": [("private_key", "private_key_ref", "wg_private_key")],
}


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def split_target(value: str, default_port: int | None = None) -> tuple[str, int]:
    v = value.strip()
    if v.startswith("["):
        host, _, rest = v[1:].partition("]")
        port = rest.lstrip(":")
    elif v.count(":") == 1:
        host, port = v.split(":")
    else:
        host, port = v, ""
    if not port:
        if default_port is None:
            raise LdsError("bad_target", f"{value!r} needs host:port")
        return host, default_port
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise LdsError("bad_target", f"bad port in {value!r}")
    return host, int(port)


def dns_query(name: str, qtype: int = 1) -> tuple[int, bytes]:
    qid = struct.unpack("!H", os.urandom(2))[0]
    q = b"".join(bytes([len(p)]) + p.encode("idna") for p in name.rstrip(".").split(".")) + b"\x00"
    return qid, struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack("!HH", qtype, 1)


def stun_request() -> tuple[bytes, bytes]:
    """RFC 5389 Binding request: (transaction id, packet)."""
    tid = os.urandom(12)
    return tid, struct.pack("!HHI", 1, 0, 0x2112A442) + tid


def stun_mapped(packet: bytes, tid: bytes) -> tuple[str, int]:
    """XOR-MAPPED-ADDRESS of a Binding success response."""
    if len(packet) < 20 or packet[:2] != b"\x01\x01" or packet[8:20] != tid:
        raise LdsError("stun_bad_reply", "not a STUN Binding response to this request")
    pos = 20
    while pos + 4 <= len(packet):
        attr, size = struct.unpack("!HH", packet[pos : pos + 4])
        value = packet[pos + 4 : pos + 4 + size]
        if attr == 0x0020 and len(value) >= 8:
            port = struct.unpack("!H", value[2:4])[0] ^ 0x2112
            key = b"\x21\x12\xa4\x42" + tid
            raw = bytes(a ^ b for a, b in zip(value[4:], key, strict=False))
            return str(ipaddress.ip_address(raw[:4] if value[1] == 1 else raw[:16])), port
        pos += 4 + size + (-size % 4)
    raise LdsError("stun_bad_reply", "STUN response without XOR-MAPPED-ADDRESS")


def quic_probe() -> tuple[bytes, bytes, bytes]:
    """(dcid, scid, packet): a 1200-byte QUIC long-header packet with a reserved version (RFC 9000 §15, 0x?a?a?a?a).
    Any QUIC server answers it with Version Negotiation (§6) and opens nothing; 1200 bytes, as an Initial (§14.1)."""
    dcid, scid = os.urandom(8), os.urandom(8)
    head = b"\xc0\x1a\x2a\x3a\x4a" + bytes([8]) + dcid + bytes([8]) + scid
    return dcid, scid, head + bytes(1200 - len(head))


def quic_versions(packet: bytes, dcid: bytes, scid: bytes) -> list[str]:
    """The versions a Version Negotiation packet offers; it must echo the probe's connection IDs, swapped."""
    try:
        if not packet[0] & 0x80 or packet[1:5] != bytes(4):
            raise LdsError("quic_bad_reply", "not a QUIC Version Negotiation packet")
        n = packet[5]
        echoed_dcid, pos = packet[6 : 6 + n], 6 + n
        n = packet[pos]
        echoed_scid, pos = packet[pos + 1 : pos + 1 + n], pos + 1 + n
    except IndexError as e:
        raise LdsError("quic_bad_reply", "truncated QUIC Version Negotiation packet") from e
    if (echoed_dcid, echoed_scid) != (scid, dcid):
        raise LdsError("quic_bad_reply", "the Version Negotiation packet does not answer this probe")
    return [f"0x{v:08x}" for (v,) in struct.iter_unpack("!I", packet[pos : pos + (len(packet) - pos) // 4 * 4])]


def udp_class(rows: dict[str, dict[str, Any]]) -> str | None:
    """What the proxy relays (network check summary `udp`), from the UDP rows of a check: full (a STUN or DNS server
    answered on a port other than 80/443: any port; an answer on 80/443 says nothing of the others: untested),
    web_ports (the QUIC server on 443 answered, the STUN/DNS server got no reply: providers that relay UDP to 80/443
    only), none (nothing came back, or UDP ASSOCIATE was refused), untested (no STUN/DNS server asked, or it failed
    otherwise: other ports unknown), unsupported (the kind carries no UDP); None without UDP rows. The QUIC verdict
    itself is summary `quic`."""
    if rows.get("udp", {}).get("status") == "unsupported":
        return "unsupported"
    probes = [rows[n] for n in ("udp_associate", "udp_quic") if n in rows]
    if not probes:
        return None
    other = rows.get("udp_associate", {})
    if other.get("status") == "ok":
        server = str(other.get("stun_server") or other.get("dns_server") or "")
        return "untested" if server.rpartition(":")[2] in {"80", "443"} else "full"
    if rows.get("udp_quic", {}).get("status") == "ok":
        return "web_ports" if other.get("code") == "udp_timeout" else "untested"
    return "none" if any(r["status"] == "failed" for r in probes) else "untested"


def parse_geo(data: dict[str, Any]) -> dict[str, Any]:
    """Common fields of JSON IP-geolocation services (ipinfo.io, ip-api.com, ipapi.co, ipwho.is and alike)."""

    def first(*keys: str) -> Any:
        for k in keys:
            v = data.get(k)
            if v not in (None, ""):
                return v
        return None

    tz = first("timezone", "time_zone")
    if isinstance(tz, dict):
        tz = tz.get("id") or tz.get("name")
    try:
        ZoneInfo(str(tz))
    except (ZoneInfoNotFoundError, ValueError):
        tz = None  # offsets like "+02:00" are not usable as a profile timezone
    country = first("country_name", "country")
    code = first("country_code", "countryCode")
    if code is None and isinstance(country, str) and len(country) == 2:
        code, country = country, None
    lat, lon = first("latitude", "lat"), first("longitude", "lon")
    loc = data.get("loc")
    if lat is None and isinstance(loc, str) and "," in loc:
        lat, lon = loc.split(",", 1)
    org = first("org", "isp", "asn")
    asn, as_org = _asn(data)
    hosting = next((data[k] for k in ("hosting", "is_datacenter") if isinstance(data.get(k), bool)), None)
    return {
        "ip": first("ip", "query", "ip_address"),
        "country": country,
        "country_code": str(code).upper() if code else None,
        "region": first("region", "regionName", "region_name"),
        "city": first("city"),
        "timezone": tz,
        "latitude": float(lat) if lat is not None else None,
        "longitude": float(lon) if lon is not None else None,
        "org": org if isinstance(org, str) else None,
        "asn": asn,
        "as_org": as_org,
        "hosting": hosting,  # the service's own flag (ip-api "hosting", ipapi.is "is_datacenter"), else None
    }


_AS = re.compile(r"AS(\d{1,10})\b\s*(.*)", re.I)


def _asn(data: dict[str, Any]) -> tuple[int | None, str | None]:
    """AS number and organisation as services send them: ipinfo "org": "AS24940 Hetzner Online GmbH", ip-api "as",
    ipapi.co "asn": "AS24940" with "org", ipwho.is "connection": {"asn": 24940, "org": ...}."""
    conn: dict[str, Any] = data["connection"] if isinstance(data.get("connection"), dict) else {}
    nested: dict[str, Any] = data["asn"] if isinstance(data.get("asn"), dict) else {}  # ipapi.is
    for v in (data.get("as"), data.get("asn"), conn.get("asn"), nested.get("asn"), data.get("org")):
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            org = conn.get("org") or nested.get("org") or data.get("org") or data.get("isp")
            return v, org if isinstance(org, str) else None
        if isinstance(v, str) and (m := _AS.fullmatch(v.strip())):
            org = m[2] or (data.get("org") if not _AS.match(str(data.get("org") or "")) else None) or data.get("isp")
            return int(m[1]), org if isinstance(org, str) and org else None
    return None, None


def parse_ip(text: str, field: str | None = None) -> dict[str, Any]:
    """The answer of an IP check: the bare IP, or the IP in JSON `field` (dotted path, e.g. "ip" or "data.ip")."""
    text = text.strip()
    if field:
        try:
            value: Any = json.loads(text)
            for part in field.split("."):
                value = value[int(part)] if isinstance(value, list) else value[part]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LdsError("egress_unparsed", f"no field {field!r} in the answer: {text[:80]!r}") from e
        text = str(value).strip()
    ip = text.split()[0] if text else ""
    try:
        ipaddress.ip_address(ip)
    except ValueError as e:
        raise LdsError("egress_unparsed", f"endpoint did not return a bare IP: {text[:80]!r}") from e
    return {"ip": ip, "family": "ipv6" if ":" in ip else "ipv4"}


def network_location(net: NetworkConfig) -> dict[str, Any]:
    """Where the network's last check located its exit: what a profile takes its timezone, geolocation, languages and
    locale from (lds.services.exit_locale);
    and what UDP its proxy relayed (summary `udp`, `quic`), which picks the relay mode when no check runs on start."""
    s = (net.last_test or {}).get("summary") or {}
    at = net.last_test_at
    return {
        "network_id": net.id,
        "network": net.name,
        "checked_at": at.strftime("%Y-%m-%d %H:%M UTC") if at else None,
        **{
            k: s.get(k)
            for k in ("ip", "timezone", "latitude", "longitude", "geo_source", "country_code", "udp", "quic")
        },
    }


def dns_answers(packet: bytes, qid: int) -> list[str]:
    """Parse A/AAAA answers from a DNS response (enough for a connectivity check)."""
    if len(packet) < 12 or struct.unpack("!H", packet[:2])[0] != qid:
        raise LdsError("dns_bad_reply", "DNS reply does not match the query")
    _id, flags, qd, an, _ns, _ar = struct.unpack("!HHHHHH", packet[:12])
    if flags & 0x000F:
        raise LdsError("dns_error", f"DNS server answered rcode {flags & 0xF}")
    pos = 12

    def skip_name(p: int) -> int:
        while True:
            ln = packet[p]
            if ln & 0xC0 == 0xC0:
                return p + 2
            if ln == 0:
                return p + 1
            p += ln + 1

    for _ in range(qd):
        pos = skip_name(pos) + 4
    out = []
    for _ in range(an):
        pos = skip_name(pos)
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", packet[pos : pos + 10])
        pos += 10
        rdata = packet[pos : pos + rdlen]
        pos += rdlen
        if rtype == 1 and rdlen == 4:
            out.append(str(ipaddress.IPv4Address(rdata)))
        elif rtype == 28 and rdlen == 16:
            out.append(str(ipaddress.IPv6Address(rdata)))
    return out


HISTORY_KEEP = 50  # checks kept per network (and for this machine's exit)
HOSTING_INFO = (
    "a hosting/data-centre network (its AS is in LDS's hosting list or its organisation name says so): sites can "
    "tell this exit is not a consumer connection"
)
WEB_PORTS_INFO = (
    "the proxy relays UDP only to web ports (80/443; the QUIC server answered, the STUN/DNS server did not): profiles "
    "send QUIC/HTTP-3 through it, but WebRTC no UDP (STUN/TURN on their usual ports would get no reply); a TURN server "
    "on 443/udp would pass, with a webrtc_policy that allows UDP"
)
DNS_SERVER_DEAD = (
    "a DNS server of the network did not resolve {} through it, the others did: the profile's gateway asks the "
    "servers in order, so a page name waits out each one before the first that answers; remove or fix it ({})"
)


class NetworkManager:
    def __init__(self, db: Database, bus: EventBus, audit: AuditManager, secrets: SecretManager) -> None:
        self.db = db
        self.bus = bus
        self.audit = audit
        self.secrets = secrets

    async def _extract_secrets(self, body: NetworkBody, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        """Move write-only secret fields into the SecretManager; config keeps only references."""
        data = body.model_dump(mode="json", exclude_none=True, exclude={"kill_switch"})  # always on: not a setting
        refs: dict[str, Any] = dict(existing or {})
        for section, fields in _SECRET_FIELDS.items():
            sec = data.get(section)
            if not sec:
                continue
            for plain, ref_field, kind in fields:
                value = sec.pop(plain, None)
                if value:
                    old = refs.get(f"{section}.{ref_field}")
                    if old:
                        await self.secrets.update(ref_id(old), value)
                        sec[ref_field] = old
                    else:
                        secret = await self.secrets.create(f"{body.name}: {section}.{plain}", kind, value)
                        sec[ref_field] = REF_PREFIX + secret.id
                elif refs.get(f"{section}.{ref_field}") and ref_field not in sec:
                    sec[ref_field] = refs[f"{section}.{ref_field}"]
                if sec.get(ref_field):
                    refs[f"{section}.{ref_field}"] = sec[ref_field]
            if section == "wireguard":
                for i, peer in enumerate(sec.get("peers", [])):
                    psk = peer.pop("preshared_key", None)
                    key = f"wireguard.peers.{i}.preshared_key_ref"
                    if psk:
                        secret = await self.secrets.create(f"{body.name}: peer {i} psk", "wg_preshared_key", psk)
                        peer["preshared_key_ref"] = REF_PREFIX + secret.id
                    elif refs.get(key) and "preshared_key_ref" not in peer:
                        peer["preshared_key_ref"] = refs[key]
                    if peer.get("preshared_key_ref"):
                        refs[key] = peer["preshared_key_ref"]
        data["_refs"] = refs
        return data

    @staticmethod
    def _validate_semantics(body: NetworkBody) -> None:
        if body.kind == "openvpn" and body.openvpn is not None:
            from lds.network.vpn import openvpn as ovpn

            cfg = body.openvpn.config
            if "<" in cfg:
                raise LdsError("ovpn_inline", "inline blocks must be stored as secrets (use /networks/import)")
            refs = body.openvpn.inline_refs
            if set(refs) - ovpn.INLINE_TAGS or not all(is_ref(v) for v in refs.values()):
                raise LdsError("ovpn_inline", "inline_refs must map OpenVPN inline tags to secret references")
            parsed = ovpn.parse_ovpn(cfg + "".join(f"<{t}>\nx\n</{t}>\n" for t in refs))
            body.openvpn.remotes = parsed["remotes"]
        if body.kind == "wireguard" and body.wireguard is not None:
            from lds.network.vpn import wireguard as wg

            for peer in body.wireguard.peers:
                wg.check_key(peer.public_key, "peer public key")
                if peer.endpoint:
                    wg.parse_endpoint(peer.endpoint)
            if body.wireguard.private_key:
                wg.check_key(body.wireguard.private_key, "private key")

    async def create(self, body: NetworkBody, actor: str = "system") -> NetworkConfig:
        self._validate_semantics(body)
        data = await self._extract_secrets(body)
        refs = data.pop("_refs")
        row = NetworkConfig(
            name=body.name,
            kind=body.kind,
            config=data,
            secret_refs=refs,
            notes=body.notes,
            compatibility=self.compatibility(body.kind),
        )
        async with self.db.session() as s:
            s.add(row)
            await s.commit()
        await self.audit.record(
            "network.create",
            actor=actor,
            target_type="network",
            target_id=row.id,
            details={"name": body.name, "kind": body.kind},
        )
        self.bus.publish("network.created", id=row.id)
        return row

    async def update(self, network_id: str, body: NetworkBody, actor: str = "system") -> NetworkConfig:
        row = await self.get(network_id)
        self._validate_semantics(body)
        data = await self._extract_secrets(body, row.secret_refs)
        refs = data.pop("_refs")
        async with self.db.session() as s:
            r = await s.get(NetworkConfig, network_id)
            assert r is not None
            r.name, r.kind, r.config, r.secret_refs, r.notes = body.name, body.kind, data, refs, body.notes
            r.compatibility = self.compatibility(body.kind)
            r.last_test, r.last_test_at = None, None
            await s.commit()
        await self.audit.record("network.update", actor=actor, target_type="network", target_id=network_id)
        self.bus.publish("network.updated", id=network_id)
        return await self.get(network_id)

    async def get(self, network_id: str) -> NetworkConfig:
        async with self.db.session() as s:
            row = await s.get(NetworkConfig, network_id)
        if row is None:
            raise NotFound("network", network_id)
        return row

    async def list(self) -> builtins.list[NetworkConfig]:
        async with self.db.session() as s:
            return list((await s.scalars(select(NetworkConfig).order_by(NetworkConfig.name))).all())

    async def delete(self, network_id: str, actor: str = "system") -> None:
        row = await self.get(network_id)
        async with self.db.session() as s:
            used = (await s.scalars(select(Profile.name).where(Profile.network_id == network_id).limit(5))).all()
            if used:
                raise Conflict(
                    f"network is used by profiles: {', '.join(used)}",
                    hint="assign another network to these profiles first",
                )
            r = await s.get(NetworkConfig, network_id)
            if r is not None:
                await s.delete(r)
                await s.commit()
        for ref in row.secret_refs.values():
            if is_ref(ref):
                await self.secrets.delete(ref_id(ref))
        await self.audit.record("network.delete", actor=actor, target_type="network", target_id=network_id)
        self.bus.publish("network.deleted", id=network_id)

    @staticmethod
    def compatibility(kind: str) -> dict[str, Any]:
        tcp = kind not in {"wireguard", "openvpn"}
        return {
            "browser_proxy_mode": kind in PROXY_KINDS or kind in {"ssh", "direct"},
            "full_stack_mode": "linux",
            "tcp": True,
            "udp": {
                "direct": True,
                "socks5": "if the server supports UDP ASSOCIATE (verified by test)",
                "wireguard": True,
                "openvpn": True,
            }.get(kind, False),
            "requires_os_isolation": not tcp,
            "notes": {
                "http": "HTTP CONNECT carries TCP only",
                "https": "HTTP CONNECT over TLS carries TCP only",
                "ssh": "SSH dynamic forwarding carries TCP only; no UDP relay; LocalForward entries are not "
                "started (UNSUPPORTED)",
                "socks4": "SOCKS4 resolves names locally and carries TCP over IPv4 only",
                "socks4a": "SOCKS4a carries TCP only",
            }.get(kind, ""),
            "warnings": [SOCKS4_LOCAL_DNS] if kind == "socks4" else [],
        }

    async def resolved_spec(self, network_id: str) -> dict[str, Any]:
        """Dialer spec with secret values substituted. Never stored; handed to runtimes and tests only."""
        row = await self.get(network_id)
        cfg = row.config
        if row.kind == "direct":
            return {"kind": "direct"}
        if row.kind in PROXY_KINDS:
            p = cfg["proxy"]
            return {
                "kind": row.kind,
                "host": p["host"],
                "port": p["port"],
                "username": p.get("username"),
                "password": await self.secrets.resolve(p.get("password_ref")),
                "verify_tls": p.get("verify_tls", True),
                "ca_file": p.get("ca_file"),
                "udp_associate": p.get("udp_associate", False),
            }
        if row.kind == "ssh":
            p = cfg["ssh"]
            return {
                "kind": "ssh",
                "host": p["host"],
                "port": p["port"],
                "username": p["username"],
                "auth": p.get("auth", "key"),
                "password": await self.secrets.resolve(p.get("password_ref")),
                "private_key": await self.secrets.resolve(p.get("private_key_ref")),
                "passphrase": await self.secrets.resolve(p.get("passphrase_ref")),
                "known_hosts": p.get("known_hosts", ""),
                "keepalive_s": p.get("keepalive_s", 15),
            }
        raise LdsError("not_a_dialer", f"{row.kind} is a tunnel, not a proxy dialer")

    async def trust_host_key(self, network_id: str, known_hosts_line: str, actor: str) -> None:
        row = await self.get(network_id)
        if row.kind != "ssh":
            raise LdsError("not_ssh", "host keys apply to SSH networks only")
        line = known_hosts_line.strip()
        if "\n" in line or len(line.split()) < 3:
            raise LdsError("bad_host_key", "expected one known_hosts line: <host> <type> <base64-key>")
        async with self.db.session() as s:
            r = await s.get(NetworkConfig, network_id)
            assert r is not None
            cfg = dict(r.config)
            ssh = dict(cfg["ssh"])
            existing = [ln for ln in ssh.get("known_hosts", "").splitlines() if ln.strip()]
            if line not in existing:
                existing.append(line)
            ssh["known_hosts"] = "\n".join(existing)
            cfg["ssh"] = ssh
            r.config = cfg
            await s.commit()
        await self.audit.record(
            "network.trust_host_key",
            actor=actor,
            target_type="network",
            target_id=network_id,
            details={"key": line.split()[1]},
        )

    # ---- tests ---------------------------------------------------------------
    async def test(
        self,
        network_id: str,
        req: NetworkTestRequest,
        actor: str = "system",
        geoip_db: Path | None = None,
        asn_db: Path | None = None,
        trigger: str = "manual",
    ) -> dict[str, Any]:
        """`trigger` start: the check on start, which keeps the stored full check (history only)."""
        row = await self.get(network_id)
        if req.trust_host_key:
            await self.trust_host_key(network_id, req.trust_host_key, actor)
            row = await self.get(network_id)
        report: dict[str, Any] = {"network_id": network_id, "kind": row.kind, "started_at": time.time(), "checks": []}
        if row.kind in {"wireguard", "openvpn"}:
            report["checks"].append(
                {
                    "name": "tunnel",
                    "status": "skipped",
                    "message": "tunnels are tested inside a profile namespace (Network Center → "
                    "namespace test) because they change the whole network stack",
                }
            )
        else:
            spec = await self.resolved_spec(network_id)
            await self._test_dialer(row.kind, spec, req, report, geoip_db, asn_db, row.config.get("dns_servers"))
        self._finish(report)
        await self.store_test(network_id, report, trigger)
        return report

    async def test_host(
        self, req: NetworkTestRequest, geoip_db: Path | None = None, asn_db: Path | None = None
    ) -> dict[str, Any]:
        """This machine's own exit (what a profile without a network uses), checked directly; kept in the history
        with no network. Only on request: nothing is contacted on its own."""
        report: dict[str, Any] = {"network_id": None, "kind": "direct", "started_at": time.time(), "checks": []}
        await self._test_dialer("direct", {"kind": "direct"}, req, report, geoip_db, asn_db)
        self._finish(report)
        await self._record(None, report, "manual")
        self.bus.publish("network.tested", id=None, status=report["status"])
        return report

    async def history(self, network_id: str | None, limit: int = 20) -> builtins.list[NetworkCheck]:
        """Newest first; network_id None: this machine's exit checks."""
        cond = NetworkCheck.network_id.is_(None) if network_id is None else NetworkCheck.network_id == network_id
        async with self.db.session() as s:
            q = select(NetworkCheck).where(cond).order_by(NetworkCheck.created_at.desc()).limit(limit)
            return list((await s.scalars(q)).all())

    async def exit_location(self, network_id: str | None) -> dict[str, Any] | None:
        """network_location of a profile's route: its network's last check, or without a network this machine's last
        exit check (None when there is none)."""
        if network_id is not None:
            return network_location(await self.get(network_id))
        last = next(iter(await self.history(None, 1)), None)
        if last is None:
            return None
        s = last.report.get("summary") or {}
        return {
            "network_id": None,
            "network": None,
            "checked_at": last.created_at.strftime("%Y-%m-%d %H:%M UTC"),
            **{k: s.get(k) for k in ("ip", "timezone", "latitude", "longitude", "geo_source", "country_code")},
        }

    async def check(
        self,
        body: NetworkBody,
        req: NetworkTestRequest,
        network_id: str | None = None,
        geoip_db: Path | None = None,
        asn_db: Path | None = None,
    ) -> dict[str, Any]:
        """The network test on a configuration that is not saved yet; nothing is stored.

        `network_id`: the network being edited, whose stored secrets fill the fields left empty.
        """
        self._validate_semantics(body)
        report: dict[str, Any] = {"network_id": network_id, "kind": body.kind, "started_at": time.time(), "checks": []}
        if body.kind in {"wireguard", "openvpn"}:
            report["checks"].append(
                {"name": "tunnel", "status": "skipped", "message": "tunnels are tested inside a profile namespace"}
            )
        else:
            spec = await self._spec_from_body(body, network_id)
            if req.trust_host_key and spec["kind"] == "ssh":
                spec["known_hosts"] = f"{spec.get('known_hosts') or ''}\n{req.trust_host_key.strip()}".strip()
            await self._test_dialer(body.kind, spec, req, report, geoip_db, asn_db, body.dns_servers)
        self._finish(report)
        return report

    async def store_test(self, network_id: str, report: dict[str, Any], trigger: str = "manual") -> NetworkConfig:
        """The check becomes the network's last check and joins its history. A check on start (`trigger` start) or a
        running profile's exit re-check (recheck) is reduced (no location service, STUN or ping): it joins the history
        and never replaces a stored check."""
        async with self.db.session() as s:
            r = await s.get(NetworkConfig, network_id)
            if r is None:
                raise NotFound("network", network_id)
            if trigger not in ("start", "recheck") or r.last_test is None:
                r.last_test, r.last_test_at = report, datetime.now(UTC)
            await s.commit()
        await self._record(network_id, report, trigger)
        self.bus.publish("network.tested", id=network_id, status=report["status"])
        return await self.get(network_id)

    async def _record(self, network_id: str | None, report: dict[str, Any], trigger: str) -> None:
        """History row; only the newest HISTORY_KEEP checks of a network (or of this machine) are kept."""
        cond = NetworkCheck.network_id.is_(None) if network_id is None else NetworkCheck.network_id == network_id
        async with self.db.session() as s:
            s.add(NetworkCheck(network_id=network_id, trigger=trigger, status=report.get("status", ""), report=report))
            await s.flush()
            keep = select(NetworkCheck.id).where(cond).order_by(NetworkCheck.created_at.desc()).limit(HISTORY_KEEP)
            await s.execute(delete(NetworkCheck).where(cond, NetworkCheck.id.not_in(keep)))
            await s.commit()

    async def _spec_from_body(self, body: NetworkBody, network_id: str | None) -> dict[str, Any]:
        """Dialer spec of an unsaved configuration (like resolved_spec, values taken from the body)."""
        stored: dict[str, Any] = {}
        if network_id:
            with contextlib.suppress(LdsError):
                if (await self.get(network_id)).kind == body.kind:
                    stored = await self.resolved_spec(network_id)
        if body.kind == "direct":
            return {"kind": "direct"}
        if body.kind in PROXY_KINDS:
            p = body.proxy
            assert p is not None
            return {
                "kind": body.kind,
                "host": p.host,
                "port": p.port,
                "username": p.username,
                "password": p.password if p.password is not None else stored.get("password"),
                "verify_tls": p.verify_tls,
                "ca_file": p.ca_file,
                "udp_associate": p.udp_associate,
            }
        sh = body.ssh
        assert sh is not None
        return {
            "kind": "ssh",
            "host": sh.host,
            "port": sh.port,
            "username": sh.username,
            "auth": sh.auth,
            "password": sh.password if sh.password is not None else stored.get("password"),
            "private_key": sh.private_key if sh.private_key is not None else stored.get("private_key"),
            "passphrase": sh.passphrase if sh.passphrase is not None else stored.get("passphrase"),
            "known_hosts": sh.known_hosts,
            "keepalive_s": sh.keepalive_s,
        }

    @staticmethod
    def _finish(report: dict[str, Any]) -> None:
        statuses = {c["status"] for c in report["checks"]}
        report["finished_at"] = time.time()
        by = {c["name"]: c for c in report["checks"]}
        located = [by[n] for n in ("geoip", "geo") if by.get(n, {}).get("status") == "ok"]
        # the database's, unless only the service (its fallback) located the zone
        geo: dict[str, Any] = next((g for g in located if g.get("timezone")), located[0] if located else {})
        latency = by["latency"] if by.get("latency", {}).get("status") == "ok" else {}
        udp = by.get("udp_associate") or by.get("udp_quic") or by.get("udp") or {}
        udp_state = udp_class(by)
        quic_state = {"ok": "ok", "failed": "failed", "skipped": "untested"}.get(by.get("udp_quic", {}).get("status"))
        # Usable when nothing on the TCP path failed; UDP is reported, not required.
        tcp_path = {"endpoint_reachable", "host_key", "proxy_auth", "tcp_connect", "egress_ip", "dns_servers"}
        if by.get("geoip", {}).get("status") != "ok":  # the service only as the database's fallback: a warning
            tcp_path.add("geo")
        failed = [c["name"] for c in report["checks"] if c["status"] == "failed" and c["name"] in tcp_path]
        if {"endpoint_reachable", "proxy_auth", "host_key"} & set(failed):
            udp_state = quic_state = None  # UDP could not be tried: the proxy itself was not usable
        # failed: the network is not usable; warning: usable, but a check off the TCP path failed (UDP) or warns (a
        # DNS server of several that does not answer)
        report["status"] = (
            "failed" if failed else "warning" if statuses & {"failed", "warning"} else "ok" if "ok" in statuses
            else "skipped"
        )  # fmt: skip
        warnings = [c["message"] for c in report["checks"] if c["status"] == "warning" and c.get("message")]
        info: list[str] = []
        if udp.get("udp_associate_set") and udp_state == "none":
            warnings.append(
                "UDP ASSOCIATE is enabled for this network, but the proxy relayed no UDP: with the check on start, "
                "profiles get neither WebRTC UDP nor QUIC through it (names still resolve through the proxy)"
            )
        elif udp and not udp.get("udp_associate_set") and (udp_state in {"full", "web_ports"} or quic_state == "ok"):
            warnings.append(
                "the proxy relays UDP but udp_associate is off: turn it on so QUIC/HTTP-3 and WebRTC UDP go through "
                "the proxy (LDS Chromium build, proxy mode) or the namespace relay (OS isolation)"
            )
        if udp_state == "web_ports":
            info.append(WEB_PORTS_INFO)
        elif udp_state == "untested" and by.get("udp_associate", {}).get("status") == "ok":
            warnings.append(
                "the STUN/DNS server answered on port 80 or 443, which proxies that relay only web ports also carry: "
                "UDP to STUN/TURN ports was not tested. Set a STUN server on its usual port (3478, 19302) in "
                "Settings → Diagnostics; until then profiles send WebRTC UDP through the proxy to any port"
            )
        elif quic_state == "ok" and by.get("udp_associate", {}).get("status") == "skipped":
            warnings.append(
                "UDP to port 443 is relayed (the QUIC server answered), UDP to STUN/TURN ports was not tested: set a "
                "STUN server in Settings → Diagnostics; until then profiles send WebRTC UDP through the proxy to any "
                "port, as with an unchecked network"
            )
        asn = by["asn"] if by.get("asn", {}).get("status") == "ok" else {}
        if asn.get("hosting"):
            info.append(HOSTING_INFO)
        report["summary"] = {
            "valid": not failed and any(c["status"] == "ok" for c in report["checks"]),
            "failed": failed,
            "ip": geo.get("ip") or by.get("egress_ip", {}).get("ip"),
            "country": geo.get("country"),
            "country_code": geo.get("country_code"),
            "region": geo.get("region"),
            "city": geo.get("city"),
            "timezone": geo.get("timezone"),
            "latitude": geo.get("latitude"),
            "longitude": geo.get("longitude"),
            "org": geo.get("org"),
            "udp": udp_state,
            "quic": quic_state,  # QUIC to 443 through the proxy: ok, failed (no QUIC relay at launch), untested
            "udp_ip": udp.get("udp_ip"),
            "ping_ms": by.get("endpoint_reachable", {}).get("rtt_ms"),
            "ping_direct_ms": latency.get("direct_ms"),
            "ping_via_proxy_ms": latency.get("via_proxy_ms"),
            "exit_to_target_ms": latency.get("exit_to_target_ms"),
            "ping_target": latency.get("target"),
            "geo_source": geo.get("database") or geo.get("service"),
            "asn": asn.get("asn"),
            "as_org": asn.get("as_org"),
            "hosting": asn.get("hosting"),
            "warnings": warnings,
            "info": info,
        }

    @staticmethod
    async def _check(checks: builtins.list[dict[str, Any]], name: str, coro: Any) -> Any:
        """Run one check and append its row to `checks` (the report's, or a parallel group's own list)."""
        t0 = time.perf_counter()
        try:
            detail = await coro
            checks.append(
                {"name": name, "status": "ok", "ms": round((time.perf_counter() - t0) * 1000), **(detail or {})}
            )
            return detail
        except LdsError as e:
            checks.append(
                {
                    "name": name,
                    "status": "failed",
                    "ms": round((time.perf_counter() - t0) * 1000),
                    "code": e.code,
                    "message": e.message,
                    "hint": e.hint,
                }
            )
        return None

    async def _test_dialer(
        self,
        kind: str,
        spec: dict[str, Any],
        req: NetworkTestRequest,
        report: dict[str, Any],
        geoip_db: Path | None = None,
        asn_db: Path | None = None,
        dns_servers: builtins.list[str] | None = None,
    ) -> None:
        """Reachability, host key and credentials first (the rest needs them); then the independent checks run in
        parallel (exit IP → location → AS, latency, UDP, the network's `dns_servers`), each group's rows kept in
        order."""
        checks: builtins.list[dict[str, Any]] = report["checks"]
        if kind != "direct":
            await self._check(checks, "endpoint_reachable", self._reach(spec["host"], spec["port"]))
        if kind == "ssh":
            fp = await self._check(checks, "host_key", ssh_host_key_fingerprint(spec["host"], spec["port"]))
            if fp and not spec.get("known_hosts"):
                checks[-1].update(
                    status="failed",
                    code="ssh_host_key_unknown",
                    message="host key not trusted yet; confirm the fingerprint to trust it",
                )
                report["ssh_host_key"] = fp
                return
        dialer = build_dialer(spec)
        try:
            if req.tcp_target:
                host, port = split_target(req.tcp_target)
                by_name = not _is_ip(host)
                label = "connected; the name was resolved by the proxy" if by_name and kind != "direct" else None
                await self._check(checks, "tcp_connect", self._tcp(dialer, host, port, label=label))
            elif kind in {"http", "https"}:
                await self._check(checks, "proxy_auth", self._http_auth_probe(dialer))
            elif kind == "socks5":
                await self._check(checks, "proxy_auth", self._socks5_auth_probe(spec))
            proxy_ms = next((c.get("rtt_ms") for c in checks if c["name"] == "endpoint_reachable"), None)

            async def place() -> builtins.list[dict[str, Any]]:
                out: builtins.list[dict[str, Any]] = []
                egress = geo = None
                if req.ip_echo_url:
                    egress = await self._check(
                        out, "egress_ip", self._egress_ip(dialer, req.ip_echo_url, req.ip_echo_field)
                    )
                if geoip_db is not None:  # local: nothing but the IP check leaves the machine
                    if egress:
                        geo = await self._check(
                            out, "geoip", asyncio.to_thread(self._geo_local, geoip_db, egress["ip"])
                        )
                    elif not req.ip_echo_url and not req.geo_url:
                        out.append(
                            {
                                "name": "geoip",
                                "status": "skipped",
                                "message": "set an IP-check URL to locate the exit IP",
                            }
                        )
                # the service where there is no database, or where it located no zone (DB-IP Lite has
                # none, and a country of several zones gets none from country_zone)
                if req.geo_url and not (geo or {}).get("timezone"):
                    geo = await self._check(out, "geo", self._geo(dialer, req.geo_url))
                ip = (geo or {}).get("ip") or (egress or {}).get("ip")
                if ip:
                    await self._asn_check(out, ip, geo or {}, asn_db)
                return out

            async def latency() -> builtins.list[dict[str, Any]]:
                out: builtins.list[dict[str, Any]] = []
                if req.ping_url:
                    await self._check(out, "latency", self._latency(dialer, req.ping_url, proxy_ms))
                return out

            async def udp() -> builtins.list[dict[str, Any]]:
                out: builtins.list[dict[str, Any]] = []
                if kind == "socks5":  # a STUN/DNS port and QUIC on 443, in parallel: some proxies relay only web ports
                    other: builtins.list[dict[str, Any]] = []
                    quic: builtins.list[dict[str, Any]] = []
                    probes = []
                    if req.udp_dns_server:
                        probes.append(self._check(other, "udp_associate", self._udp(spec, req)))
                    elif req.stun_server:
                        probes.append(self._check(other, "udp_associate", self._udp_stun(spec, req.stun_server)))
                    else:
                        other.append(
                            {
                                "name": "udp_associate",
                                "status": "skipped",
                                "message": "set stun_server (host:port) or udp_dns_server (ip:port) to test UDP to "
                                "STUN/TURN ports",
                            }
                        )
                    if req.quic_probe:
                        probes.append(self._check(quic, "udp_quic", self._udp_quic(spec, req.quic_probe)))
                    else:
                        quic.append(
                            {
                                "name": "udp_quic",
                                "status": "skipped",
                                "message": "set a QUIC probe host in Settings → Diagnostics to test UDP to port 443",
                            }
                        )
                    await asyncio.gather(*probes)
                    out = other + quic
                    for row in out:
                        row["udp_associate_set"] = bool(spec.get("udp_associate"))
                elif kind in {"http", "https", "ssh", "socks4", "socks4a"}:
                    out.append({"name": "udp", "status": "unsupported", "message": self.compatibility(kind)["notes"]})
                return out

            async def names() -> builtins.list[dict[str, Any]]:
                out: builtins.list[dict[str, Any]] = []
                if dns_servers:
                    host = urlsplit(req.ip_echo_url or "").hostname
                    name = host if host and not _is_ip(host) else "example.com"
                    await self._check(out, "dns_servers", self._dns_servers(dialer, dns_servers, name))
                return out

            async with asyncio.TaskGroup() as tg:  # one failing unexpectedly cancels the others
                groups = [tg.create_task(g()) for g in (place, latency, udp, names)]
            for g in groups:
                checks.extend(g.result())
        finally:
            await dialer.close()

    @staticmethod
    async def _dns_servers(dialer: Dialer, servers: builtins.list[str], name: str) -> dict[str, Any]:
        """tcp_ip-4: `name` from each of the network's DNS servers through the network, as the profile's gateway asks
        them for every page name, in order; none answering means no page loads, one not answering a warning: every
        name the gateway resolves waits for it first (udp_relay.resolve_through_proxy)."""
        from lds.network.udp_relay import DNS_ERRORS, resolve_one

        rows: builtins.list[dict[str, Any]] = []
        for server in servers:
            t0 = time.perf_counter()
            try:
                addresses = await asyncio.wait_for(resolve_one(dialer, server, name), 15)
                row: dict[str, Any] = {"server": server, "addresses": addresses} if addresses else {
                    "server": server, "error": "no IPv4 address"}  # fmt: skip
            except DNS_ERRORS as e:
                row = {"server": server, "error": (getattr(e, "message", "") or f"{type(e).__name__}: {e}")[:200]}
            rows.append({**row, "ms": round((time.perf_counter() - t0) * 1000)})
        if not any(r.get("addresses") for r in rows):
            raise LdsError(
                "dns_servers_failed",
                f"none of the network's DNS servers resolved {name} through it, so no page name resolves: "
                + "; ".join(f"{r['server']}: {r['error']}" for r in rows),
                hint="proxies often refuse DNS over TCP to port 53: give the resolver's DoH URL (https://…/dns-query)",
            )
        if dead := [r for r in rows if not r.get("addresses")]:
            return {"resolved": name, "servers": rows, "status": "warning", "message": DNS_SERVER_DEAD.format(
                name, "; ".join(f"{r['server']}: {r['error']}" for r in dead))}  # fmt: skip
        return {"resolved": name, "servers": rows}

    async def _asn_check(
        self, out: builtins.list[dict[str, Any]], ip: str, geo: dict[str, Any], asn_db: Path | None
    ) -> None:
        """The exit's autonomous system (number, organisation) and whether it is a hosting/data-centre network:
        from the GeoLite2-ASN database when one is set, else from what the location lookup told; otherwise the
        row says that nothing tells it."""
        from lds.network.geoip import is_hosting, lookup_asn

        if asn_db is not None:
            found = await self._check(out, "asn", asyncio.to_thread(lookup_asn, asn_db, ip))
            if found is None:
                return
            source = found["database"]
            if not found["found"]:
                out[-1].update(status="skipped", message=f"{ip} is not in {source}")
                return
            asn, org, flag = found["asn"], found["as_org"], None
        elif geo.get("asn") or geo.get("org"):
            asn, org, flag = geo.get("asn"), geo.get("as_org") or geo.get("org"), geo.get("hosting")
            source = geo.get("service") or geo.get("database")
        else:
            out.append(
                {
                    "name": "asn",
                    "status": "skipped",
                    "message": "no AS data for the exit: set a GeoLite2-ASN database in Settings → Diagnostics "
                    "(or use a geolocation service that reports the AS)",
                }
            )
            return
        hosting = flag if isinstance(flag, bool) else is_hosting(asn, org)
        label = " ".join(x for x in (f"AS{asn}" if asn else "", org or "") if x)
        row = {"asn": asn, "as_org": org, "hosting": hosting, "source": source}
        row["message"] = f"{label} — {HOSTING_INFO}" if hosting else f"{label} (not a known hosting network)"
        if asn_db is not None:
            out[-1].update(row)
        else:
            out.append({"name": "asn", "status": "ok", **row})

    @staticmethod
    async def _reach(host: str, port: int, samples: int = 3) -> dict[str, Any]:
        """TCP connects to the endpoint; their time is the ping (ICMP would need privileges)."""
        rtts: list[float] = []
        peer = None
        for _ in range(samples):
            t0 = time.perf_counter()
            try:
                _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
            except (OSError, TimeoutError) as e:
                if rtts:
                    break
                raise DialError("unreachable", f"{host}:{port} is unreachable: {e}") from e
            rtts.append((time.perf_counter() - t0) * 1000)
            peer = w.get_extra_info("peername")
            w.close()
        return {
            "address": peer[0] if peer else None,
            "family": "ipv6" if peer and ":" in peer[0] else "ipv4",
            "rtt_ms": round(min(rtts), 1),
            "rtt_avg_ms": round(sum(rtts) / len(rtts), 1),
        }

    @staticmethod
    async def _tcp(dialer: Dialer, host: str, port: int, label: str | None = None) -> dict[str, Any]:
        _r, w = await dialer.open_tcp(host, port)
        w.close()
        return {"target": f"{host}:{port}", "message": label or "connected"}

    @staticmethod
    async def _http_auth_probe(dialer: Dialer) -> dict[str, Any]:
        """CONNECT to an unroutable port: 407 means bad credentials, any other refusal means auth passed."""
        try:
            _r, w = await dialer.open_tcp("127.0.0.1", 9)
            w.close()
        except DialError as e:
            if e.code in {"proxy_auth", "proxy_tls", "connect_failed", "timeout", "proxy_closed"}:
                raise
        return {"message": "proxy accepted the credentials"}

    @staticmethod
    async def _socks5_auth_probe(spec: dict[str, Any]) -> dict[str, Any]:
        from lds.network.proxies.dialers import socks5_handshake

        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(spec["host"], spec["port"]), 10)
        except (OSError, TimeoutError) as e:  # reported as a failed check, like the other probes
            raise DialError("connect_failed", f"socks5: {e or 'timed out'}") from e
        try:
            await asyncio.wait_for(socks5_handshake(r, w, spec.get("username"), spec.get("password")), 10)
        except TimeoutError as e:
            raise DialError("timeout", "socks5: no answer to the greeting") from e
        finally:
            w.close()
        return {"message": "SOCKS5 greeting and authentication succeeded"}

    @staticmethod
    async def _http_get(dialer: Dialer, url: str) -> tuple[bytes, bytes]:
        """GET through the network: (head, body); Connection: close, so the body ends with the stream."""
        import ssl as _ssl

        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise LdsError("bad_url", f"{url!r} must be an http(s) URL")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        r, w = await dialer.open_tcp(parts.hostname, port)
        chunks: list[bytes] = []
        try:
            if parts.scheme == "https":
                ctx = _ssl.create_default_context()
                ctx.set_alpn_protocols(["http/1.1"])  # some front ends (Google's) answer 406 without ALPN
                await w.start_tls(ctx, server_hostname=parts.hostname)
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            w.write(
                f"GET {path} HTTP/1.1\r\nHost: {parts.hostname}\r\nUser-Agent: lds-diagnostics\r\n"
                "Accept: application/json, text/plain\r\nConnection: close\r\n\r\n".encode()
            )
            await w.drain()
            size = 0
            while size < 262144 and (chunk := await asyncio.wait_for(r.read(65536), 15)):
                chunks.append(chunk)
                size += len(chunk)
        except (OSError, _ssl.SSLError) as e:
            raise LdsError("http_failed", f"{parts.hostname}: {e}") from e
        finally:
            w.close()
        head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
        return head, body

    async def _geo(self, dialer: Dialer, url: str) -> dict[str, Any]:
        head, body = await self._http_get(dialer, url)
        status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if status_line.split(" ")[1:2] != ["200"]:
            raise LdsError("geo_failed", f"geolocation service answered {status_line!r}")
        if b"transfer-encoding: chunked" in head.lower():
            raise LdsError("geo_unparsed", "chunked answers are not supported; use a service that sends Content-Length")
        try:
            geo = parse_geo(json.loads(body))
        except (ValueError, AttributeError, TypeError) as e:
            raise LdsError("geo_unparsed", f"not a JSON geolocation answer: {body[:80]!r}") from e
        if not geo["ip"]:
            raise LdsError("geo_unparsed", "the geolocation answer has no IP address")
        where = ", ".join(x for x in (geo["city"], geo["country"] or geo["country_code"]) if x)
        return {**geo, "service": urlsplit(url).hostname, "message": f"{geo['ip']} — {where or 'location unknown'}"}

    @staticmethod
    def _geo_local(db: Path, ip: str) -> dict[str, Any]:
        from lds.network.geoip import lookup

        geo = lookup(db, ip)
        where = ", ".join(x for x in (geo["city"], geo["country"] or geo["country_code"]) if x)
        if not geo["found"]:
            return {**geo, "message": f"{ip} is not in {geo['database']}"}
        if geo["timezone_source"] == "derived":
            tz = f"{geo['timezone']} (the database has no timezones; the country has one)"
        else:
            tz = (
                geo["timezone"]
                or "no timezone: the database has none and the country has several (a geolocation URL or a City "
                "database from MaxMind names it)"
            )
        return {**geo, "message": f"{ip} — {where or 'location unknown'} · {tz}"}

    @staticmethod
    async def _http_rtts(open_conn: Any, url: str, samples: int = 3) -> builtins.list[float]:
        """Request → first response byte on an open connection (HEAD, keep-alive): the round trip without
        connection or TLS setup, so a proxy's handshake does not count."""
        import ssl as _ssl

        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise LdsError("bad_url", f"{url!r} must be an http(s) URL")
        host, tls = parts.hostname, parts.scheme == "https"
        port = parts.port or (443 if tls else 80)
        request = f"HEAD {parts.path or '/'} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: lds-diagnostics\r\n\r\n".encode()
        rtts: builtins.list[float] = []
        conn: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        try:
            for _ in range(samples):
                if conn is None:
                    r, w = await asyncio.wait_for(open_conn(host, port), 15)
                    conn = (r, w)
                    if tls:
                        ctx = _ssl.create_default_context()
                        ctx.set_alpn_protocols(["http/1.1"])
                        await w.start_tls(ctx, server_hostname=host)
                r, w = conn
                t0 = time.perf_counter()
                w.write(request)
                await w.drain()
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
                rtts.append((time.perf_counter() - t0) * 1000)
                if b"connection: close" in head.lower():
                    w.close()
                    conn = None
        except (OSError, _ssl.SSLError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            if not rtts:
                raise LdsError("latency_failed", f"{host}: {e}") from e
        finally:
            if conn is not None:
                conn[1].close()
        return rtts

    async def _latency(self, dialer: Dialer, url: str, proxy_ms: float | None) -> dict[str, Any]:
        """Latency to a fixed-location server directly and through the network; the difference estimates
        exit → server (meaningless for anycast targets, which answer from the nearest data centre)."""
        via = min(await self._http_rtts(dialer.open_tcp, url))
        try:
            direct: float | None = min(await self._http_rtts(asyncio.open_connection, url))
        except (LdsError, TimeoutError):
            direct = None
        out: dict[str, Any] = {"target": urlsplit(url).hostname, "via_proxy_ms": round(via, 1)}
        msg = f"through the network {via:.0f} ms"
        if direct is not None:
            out["direct_ms"] = round(direct, 1)
            msg = f"direct {direct:.0f} ms, " + msg
        if proxy_ms is not None:
            out["exit_to_target_ms"] = round(max(0.0, via - proxy_ms), 1)
            msg += f" (exit → server ≈ {out['exit_to_target_ms']:.0f} ms)"
        return {**out, "message": msg}

    async def _egress_ip(self, dialer: Dialer, url: str, field: str | None = None) -> dict[str, Any]:
        _head, body = await self._http_get(dialer, url)
        return parse_ip(body.decode(errors="replace"), field)

    @staticmethod
    async def _udp_ask(spec: dict[str, Any], host: str, port: int, packet: bytes) -> tuple[str, bytes]:
        """One request through SOCKS5 UDP ASSOCIATE, retried as UDP clients do: (the proxy's relay, the reply)."""
        sess = await Socks5UdpSession.open(spec["host"], spec["port"], spec.get("username"), spec.get("password"))
        try:
            for _ in range(3):
                sess.send(host, port, packet)  # a name goes to the proxy as is (SOCKS5 resolves it)
                try:
                    _h, _p, payload = await sess.recv(3)
                    return f"{sess.relay[0]}:{sess.relay[1]}", payload
                except DialError as e:
                    if e.code == "udp_closed":  # the proxy ended the association: a retry cannot get a reply
                        raise
        finally:
            await sess.close()
        raise DialError(
            "udp_timeout",
            f"no UDP reply from {host}:{port} through the SOCKS5 relay",
            hint="the proxy accepts UDP ASSOCIATE but does not relay datagrams to this port, or the server is down "
            "(some providers relay UDP to ports 80/443 only, or enable UDP separately or on another entry point)",
        )

    @classmethod
    async def _udp_stun(cls, spec: dict[str, Any], stun_server: str) -> dict[str, Any]:
        """UDP through SOCKS5 UDP ASSOCIATE to a STUN server; the mapped address is the UDP exit."""
        host, port = split_target(stun_server, 3478)
        tid, packet = stun_request()
        relay, payload = await cls._udp_ask(spec, host, port, packet)
        ip, mapped_port = stun_mapped(payload, tid)
        return {
            "relay": relay,
            "stun_server": f"{host}:{port}",
            "udp_ip": ip,
            "udp_port": mapped_port,
            "message": f"UDP relayed both ways; the STUN server sees {ip}",
        }

    @classmethod
    async def _udp_quic(cls, spec: dict[str, Any], target: str) -> dict[str, Any]:
        """UDP through SOCKS5 UDP ASSOCIATE to a QUIC server on 443: its Version Negotiation reply."""
        host, port = split_target(target, 443)
        dcid, scid, packet = quic_probe()
        relay, payload = await cls._udp_ask(spec, host, port, packet)
        versions = quic_versions(payload, dcid, scid)
        return {
            "relay": relay,
            "quic_server": f"{host}:{port}",
            "versions": versions,
            "message": f"UDP to port {port} relayed both ways: {host} answered QUIC version negotiation",
        }

    @classmethod
    async def _udp(cls, spec: dict[str, Any], req: NetworkTestRequest) -> dict[str, Any]:
        assert req.udp_dns_server
        host, port = split_target(req.udp_dns_server, 53)
        name = req.dns_name or "localhost"
        qid, packet = dns_query(name)
        relay, payload = await cls._udp_ask(spec, host, port, packet)
        return {
            "relay": relay,
            "dns_server": f"{host}:{port}",
            "query": name,
            "answers": dns_answers(payload, qid),
            "message": "UDP datagram relayed both ways",
        }


def validate_body(data: dict[str, Any]) -> NetworkBody:
    try:
        return NetworkBody.model_validate(data)
    except ValidationError as e:
        raise LdsError(
            "invalid_network",
            "invalid network config",
            status=422,
            details=e.errors(include_url=False, include_context=False),
        ) from e
