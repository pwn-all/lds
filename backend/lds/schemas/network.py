"""NetworkConfig documents. Write-only secret fields are moved into SecretManager on save."""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lds.schemas.environment import Strict

NetworkKind = Literal["direct", "http", "https", "socks4", "socks4a", "socks5", "ssh", "wireguard", "openvpn"]
PROXY_KINDS = frozenset({"http", "https", "socks4", "socks4a", "socks5"})
SOCKS4_LOCAL_DNS = (
    "SOCKS4 sends the proxy IP addresses: LDS resolves every site name on this machine instead of the proxy "
    "(a DNS leak); use SOCKS4a or SOCKS5 if the server supports them"
)
TUNNEL_KINDS = frozenset({"wireguard", "openvpn"})
_HOST = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*$"
)


def check_host(v: str) -> str:
    v = v.strip().strip("[]")
    try:
        ipaddress.ip_address(v)
        return v
    except ValueError:
        pass
    if not _HOST.match(v):
        raise ValueError(f"invalid host {v!r}")
    return v


class ProxySettings(Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=255, description="write-only")
    password_ref: str | None = None
    verify_tls: bool = True  # https proxies: verify the proxy's own certificate
    ca_file: str | None = None
    udp_associate: bool = False  # SOCKS5: user says the server relays UDP; network test verifies it

    _h = field_validator("host")(check_host)


class SshSettings(Strict):
    host: str
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=64)
    auth: Literal["password", "key", "agent"] = "key"
    password: str | None = Field(default=None, description="write-only")
    password_ref: str | None = None
    private_key: str | None = Field(default=None, description="write-only, OpenSSH/PEM text")
    private_key_ref: str | None = None
    passphrase: str | None = Field(default=None, description="write-only")
    passphrase_ref: str | None = None
    known_hosts: str = Field(default="", description="trusted host key lines (known_hosts format)")
    keepalive_s: int = Field(default=15, ge=0, le=600)

    _h = field_validator("host")(check_host)


class WireGuardPeer(Strict):
    public_key: str
    preshared_key: str | None = Field(default=None, description="write-only")
    preshared_key_ref: str | None = None
    endpoint: str | None = None
    allowed_ips: list[str] = Field(default_factory=lambda: ["0.0.0.0/0", "::/0"])
    persistent_keepalive: int | None = Field(default=None, ge=0, le=65535)


class WireGuardSettings(Strict):
    private_key: str | None = Field(default=None, description="write-only")
    private_key_ref: str | None = None
    addresses: list[str] = Field(min_length=1)
    dns: list[str] = Field(default_factory=list)
    mtu: int | None = Field(default=None, ge=1280, le=9000)
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    peers: list[WireGuardPeer] = Field(min_length=1)
    # AmneziaWG (tcp_ip-2): Jc, Jmin, Jmax, S1, S2, H1-H4 of its .conf in lower case; the tunnel then runs on amneziawg
    # (the kernel module, or amneziawg-go) with `awg`, as WireGuard otherwise. Passing DPI, not the site's fingerprint
    amnezia: dict[str, int] | None = None

    @field_validator("amnezia")
    @classmethod
    def _amnezia(cls, v: dict[str, int] | None) -> dict[str, int] | None:
        from lds.core.errors import LdsError
        from lds.network.vpn.wireguard import check_amnezia

        try:
            return (check_amnezia(v) or None) if v is not None else None
        except LdsError as e:
            raise ValueError(e.message) from e


class OpenVpnSettings(Strict):
    config: str = Field(description="sanitized .ovpn text; inline key material is stored as secrets")
    username: str | None = None
    password: str | None = Field(default=None, description="write-only")
    password_ref: str | None = None
    inline_refs: dict[str, str] = Field(default_factory=dict)  # tag -> secret ref (key, tls-auth, ...)
    remotes: list[dict[str, Any]] = Field(default_factory=list)  # parsed remote host/port/proto


class NetworkBody(Strict):
    name: str = Field(min_length=1, max_length=128)
    kind: NetworkKind
    proxy: ProxySettings | None = None
    ssh: SshSettings | None = None
    wireguard: WireGuardSettings | None = None
    openvpn: OpenVpnSettings | None = None
    kill_switch: bool = Field(
        default=True,
        description="always on, by construction (namespace without other routes; the gateway never dials directly): "
        "true or left out; false is refused (not a setting, never stored)",
    )
    check_on_start: bool = Field(
        default=False,
        description="run the network check before every browser profile starts; a failed check, or an exit it "
        "never reached, stops the start (Android devices start without it). Off (the default): "
        "a profile that follows the exit still checks it at each start when Settings → Diagnostics has an IP-check or "
        "geolocation URL; only a failed connection stops that start",
    )
    exit_recheck_s: int | None = Field(
        default=None,
        ge=60,
        le=86400,
        description="a rotating proxy: while a profile runs on it, LDS checks its exit every N seconds (IP check and "
        "the local GeoIP database) and moves the time zone of a profile that follows the exit to a new exit's "
        "(Chromium with patch 0091, feature timezone_live), its languages too (patch 0094, languages_live; the "
        "Intl locale and the speech voices, as in Chrome, at the next start); an explicit time zone stays",
    )
    dns_servers: list[str] = Field(default_factory=list, max_length=4)
    expected_exit_ipv4: ipaddress.IPv4Address | None = None
    expected_exit_ipv6: ipaddress.IPv6Address | None = None
    notes: str = Field(default="", max_length=4000)

    @field_validator("dns_servers")
    @classmethod
    def _dns(cls, v: list[str]) -> list[str]:
        for s in v:  # an IP address (DNS over UDP/TCP) or a DoH URL template (RFC 8484, Chromium's {?dns} form)
            if s.startswith("https://"):
                u = urlsplit(s)
                if not u.hostname or any(c.isspace() for c in s):
                    raise ValueError(f"not a DoH URL template: {s!r}")
            else:
                ipaddress.ip_address(s)
        return v

    @field_validator("expected_exit_ipv6")
    @classmethod
    def _unscoped_exit(cls, value: ipaddress.IPv6Address | None) -> ipaddress.IPv6Address | None:
        if value is not None and value.scope_id:
            raise ValueError("an exit address cannot include an interface scope")
        return value

    @model_validator(mode="after")
    def _sections(self) -> NetworkBody:
        need = {
            **dict.fromkeys(PROXY_KINDS, "proxy"),
            "ssh": "ssh",
            "wireguard": "wireguard",
            "openvpn": "openvpn",
        }.get(self.kind)
        for section in ("proxy", "ssh", "wireguard", "openvpn"):
            present = getattr(self, section) is not None
            if section == need and not present:
                raise ValueError(f"kind {self.kind} needs a '{section}' section")
            if section != need and present:
                raise ValueError(f"section '{section}' does not belong to kind {self.kind}")
        if self.check_on_start and self.kind not in PROXY_KINDS | {"ssh"}:
            raise ValueError("check_on_start applies to proxies and SSH (tunnels are checked in the profile namespace)")
        if self.exit_recheck_s and self.kind not in PROXY_KINDS | {"ssh"}:
            raise ValueError("exit_recheck_s applies to proxies and SSH (a tunnel's exit is checked in its namespace)")
        return self


class NetworkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    schema_version: int
    name: str
    kind: str
    config: dict[str, Any]
    secret_refs: dict[str, Any]
    notes: str
    validation_state: str
    compatibility: dict[str, Any]
    last_test: dict[str, Any] | None
    last_test_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NetworkTestRequest(Strict):
    tcp_target: str | None = Field(default=None, description="host:port to CONNECT to")
    udp_dns_server: str | None = Field(default=None, description="ip:port of a DNS server for the UDP test")
    dns_name: str | None = None
    ip_echo_url: str | None = Field(default=None, description="explicit URL returning the client IP")
    trust_host_key: str | None = Field(default=None, description="SSH: known_hosts line approved by the user")
    geo_url: str | None = Field(
        default=None,
        description="JSON IP-geolocation URL (e.g. https://ipinfo.io/json) requested through the network: "
        "exit IP, country, city, timezone; nothing is contacted unless set",
    )
    stun_server: str | None = Field(
        default=None, description="host:port of a STUN server: checks SOCKS5 UDP and shows the UDP exit address"
    )
    ip_echo_field: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.\-]{1,64}$",
        description="JSON field of the IP-check answer holding the IP (dotted path); empty: the body is the IP",
    )
    ping_url: str | None = Field(
        default=None,
        description="http(s) URL of a server with a fixed location: latency directly and through the network",
    )
    quic_probe: str | None = Field(
        default=None,
        description="host (or host:443) of a QUIC server: SOCKS5 UDP to port 443 (some proxies relay UDP to web "
        "ports only)",
    )

    @field_validator("quic_probe")
    @classmethod
    def _quic(cls, v: str | None) -> str | None:
        return _quic_target(v) if v else v


def _http_url(v: str) -> str:
    if v and not re.match(r"^https?://[^\s/]+", v):
        raise ValueError("must be an http(s) URL")
    return v


QUIC_PORT = 443  # what the QUIC probe tests: summary web_ports and the relay's 80/443 rest on this port's reply


def _quic_target(v: str) -> str:
    """A QUIC server for the web-ports UDP probe: a host name, IP or [IPv6], with no port or QUIC_PORT, split as
    network.manager.split_target splits it for the probe."""
    v = v.strip()
    if v.startswith("["):
        host, sep, port = v[1:].partition("]")
        if not sep or ":" not in host or port[:1] not in {"", ":"}:
            raise ValueError(f"bad [IPv6 address] in {v!r}")
        port = port[1:]
    else:
        host, _, port = v.partition(":") if v.count(":") == 1 else (v, "", "")
    check_host(host)
    if port and port != str(QUIC_PORT):
        raise ValueError(f"the probe tests port {QUIC_PORT}, where QUIC servers answer: leave the port out")
    return v


class DiagnosticsSettings(Strict):
    """Endpoints the user chose for network checks (Settings → Diagnostics); empty = not used."""

    ip_echo_url: str = Field(default="", description="answers with the caller's IP (plain text or JSON)")
    ip_echo_field: str = Field(default="", pattern=r"^[A-Za-z0-9_.\-]{0,64}$", description="JSON field with the IP")
    geoip_db: str = Field(default="", description="MaxMind DB file (.mmdb) on the LDS host: city, country, timezone")
    geoip_asn_db: str = Field(
        default="",
        description="MaxMind GeoLite2-ASN file (.mmdb) on the LDS host: AS number and organisation of the exit IP; "
        "empty: only what the City database or geolocation service tells",
    )
    geo_url: str = Field(default="", description="alternative: a JSON geolocation service (through the network)")
    ping_url: str = Field(default="", description="http(s) URL of a server with a fixed location (not an anycast CDN)")
    stun_server: str = Field(default="", description="host:port of a STUN server for the SOCKS5 UDP check")
    quic_probe: str = Field(
        default="",
        description="QUIC server (host or host:443, e.g. cloudflare-quic.com) for the SOCKS5 UDP check of port 443, "
        "reached only through the proxy: a proxy that relays it but gives the STUN server no reply relays web ports "
        "only (QUIC yes, WebRTC UDP no); empty (the default, config diag_quic_probe): not tested",
    )
    ip6_echo_url: str = Field(
        default="", description="IPv6-only IP check, requested by the profile's diagnostics page (CORS needed)"
    )
    dns_beacon_url: str = Field(
        default="",
        description="DNS leak beacon requested by the diagnostics page: http(s) URL with {token} in the host name; "
        "it answers (with CORS) a JSON list of the resolvers that asked for that name",
    )
    tls_echo_url: str = Field(
        default="",
        description="TLS/HTTP2 fingerprint echo for WebKit Device Lab sessions: an https URL answering JSON with "
        "tls.ja3_hash, tls.ja4, http2.akamai_fingerprint_hash and http_version (the tls.peet.ws /api/all shape; "
        "`lds testlab` runs one); requested through the session's network",
    )

    _u = field_validator("ip_echo_url", "geo_url", "ping_url", "ip6_echo_url", "dns_beacon_url", "tls_echo_url")(
        _http_url
    )

    @field_validator("quic_probe")
    @classmethod
    def _quic(cls, v: str) -> str:
        return _quic_target(v) if v else v

    @field_validator("tls_echo_url")
    @classmethod
    def _https(cls, v: str) -> str:
        if v and urlsplit(v).scheme != "https":
            raise ValueError("needs https: the echo reports the TLS handshake")
        return v

    @field_validator("dns_beacon_url")
    @classmethod
    def _token_in_host(cls, v: str) -> str:
        if v and "{token}" not in urlsplit(v).netloc:
            raise ValueError("needs {token} in the host name, e.g. https://{token}.dnsleak.example.net/")
        return v


DEFAULT_STUN_RESOLVERS = ["https://1.1.1.1/dns-query", "1.1.1.1"]  # Cloudflare: what LDS always used
# public STUN servers that answer on a web port (for proxies that relay UDP to 80/443 only)
DEFAULT_STUN_REDIRECT = ["stun.nextcloud.com:443", "stun.cloudflare.com:443", "stun.relay.metered.ca:80"]


def _resolver(v: str) -> str:
    """'ip', 'ipv4:port' (DNS over TCP) or an https:// DoH URL, as udp_relay.resolve_through_proxy takes them."""
    if v.startswith("https://"):
        return _http_url(v)
    host, _, port = v.rpartition(":") if v.count(":") == 1 else (v, "", "")
    ipaddress.ip_address(host)
    if port and not (port.isdigit() and 0 < int(port) < 65536):
        raise ValueError(f"bad port in {v!r}")
    return v


class NetworkSettings(Strict):
    """Settings → Network: applies to every profile's network."""

    stun_fallback_resolvers: list[str] = Field(
        default_factory=lambda: list(DEFAULT_STUN_RESOLVERS),
        max_length=8,
        description="third-party resolvers for STUN/TURN names (LDS patch 0003, proxy mode), reached through the "
        "profile's proxy after the network's own DNS servers: 'ip', 'ip:port' (DNS over TCP) or an https:// DoH URL; "
        "empty: only the network's DNS servers, names may then fail to resolve",
    )

    stun_redirect_servers: list[str] = Field(
        default_factory=lambda: list(DEFAULT_STUN_REDIRECT),
        max_length=8,
        description="STUN servers ('host:port') on a port a proxy that relays UDP only to some ports carries (80/443): "
        "a page's STUN request the proxy does not carry goes to them through the proxy, and the page gets the real "
        "address they see (profiles with webrtc_no_udp exit_ip); empty: such requests get the exit IP from LDS",
    )

    block_local_destinations: bool = Field(
        default=True,
        description="profile gateways and the TLS route of WebKit sessions refuse loopback, link-local and private "
        "destinations (LDS's own endpoints excepted) on a direct network or through a proxy or SSH server on this "
        "machine or its LAN, so a page cannot reach this machine or its local network; through a remote server they "
        "are that server's network and pass. The WebRTC UDP relays drop them through any proxy (the network's own DNS "
        "servers excepted). Off: such destinations go to the network like any other",
    )

    @field_validator("stun_fallback_resolvers")
    @classmethod
    def _resolvers(cls, v: list[str]) -> list[str]:
        return [_resolver(x.strip()) for x in v]

    @field_validator("stun_redirect_servers")
    @classmethod
    def _stun_servers(cls, v: list[str]) -> list[str]:
        out = []
        for x in (x.strip().removeprefix("stun:") for x in v):
            host, _, port = x.rpartition(":")
            if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host) or not port.isdigit() or not 0 < int(port) < 65536:
                raise ValueError(f"{x!r}: a STUN server is host:port (an IPv4 address or a name)")
            out.append(x)
        return out


class NetworkCheckRequest(NetworkTestRequest):
    """Check a configuration before it is saved; `network_id` reuses the stored secrets of a network being edited."""

    network: NetworkBody
    network_id: str | None = None


class ProxyImportRequest(Strict):
    """Bulk proxy import (POST /networks/import-proxies): one proxy per line; `kind` is the type of lines without a
    scheme (host:port, host:port:user:pass, user:pass@host:port). Dry run (the default) only previews."""

    text: str = Field(max_length=262144)
    kind: Literal["http", "https", "socks4", "socks4a", "socks5"] = "http"
    name_prefix: str = Field(default="", max_length=64, pattern=r"^[^\x00-\x1f\x7f]*$")
    dry_run: bool = True
