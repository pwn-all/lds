"""OpenVPN `.ovpn` import: directive allowlist, no scripts/plugins/includes, inline key material extracted."""

from __future__ import annotations

import re
from typing import Any

from lds.core.errors import LdsError

MAX_BYTES = 256 * 1024
# Client directives LDS accepts. Anything else (scripts, plugins, file paths, management, daemon,
# chroot, server-side options) is refused at import and again by lds-helper before start.
ALLOWED = {
    "client",
    "dev",
    "dev-type",
    "proto",
    "remote",
    "remote-random",
    "resolv-retry",
    "nobind",
    "persist-key",
    "persist-tun",
    "cipher",
    "data-ciphers",
    "data-ciphers-fallback",
    "auth",
    "auth-user-pass",
    "remote-cert-tls",
    "verify-x509-name",
    "tls-version-min",
    "tls-version-max",
    "tls-cipher",
    "tls-ciphersuites",
    "key-direction",
    "verb",
    "mute",
    "keepalive",
    "ping",
    "ping-restart",
    "ping-exit",
    "connect-retry",
    "connect-retry-max",
    "connect-timeout",
    "explicit-exit-notify",
    "tun-mtu",
    "mssfix",
    "redirect-gateway",
    "route",
    "route-ipv6",
    "pull",
    "pull-filter",
    "reneg-sec",
    "auth-nocache",
    "float",
    "sndbuf",
    "rcvbuf",
    "tls-client",
    "ns-cert-type",
    "compress",
    "comp-lzo",
    "allow-compression",
    "block-outside-dns",
    "setenv",
    "ignore-unknown-option",
    "server-poll-timeout",
    "hand-window",
    "tran-window",
    "mute-replay-warnings",
    "remote-cert-ku",
    "remote-cert-eku",
    "tun-ipv6",
    "route-delay",
    "route-metric",
    "inactive",
    "auth-retry",
    "push-peer-info",
    "peer-fingerprint",
    "tls-groups",
    "topology",
}
FORBIDDEN_HINT = {
    "up",
    "down",
    "ipchange",
    "route-up",
    "route-pre-down",
    "tls-verify",
    "auth-user-pass-verify",
    "client-connect",
    "client-disconnect",
    "learn-address",
    "plugin",
    "script-security",
    "config",
    "cd",
    "chroot",
    "daemon",
    "log",
    "log-append",
    "management",
    "writepid",
    "status",
    "user",
    "group",
    "iproute",
    "up-delay",
    "down-pre",
    "tls-export-cert",
    "dhcp-option-file",
    "auth-user-pass-optional",
    "client-cert-not-required",
}
INLINE_TAGS = {"ca", "cert", "key", "tls-auth", "tls-crypt", "tls-crypt-v2", "pkcs12", "extra-certs", "auth-user-pass"}
SECRET_TAGS = {"key", "tls-auth", "tls-crypt", "tls-crypt-v2", "pkcs12", "auth-user-pass"}
FILE_ARG = {"ca", "cert", "key", "tls-auth", "tls-crypt", "tls-crypt-v2", "pkcs12", "extra-certs"}
# PEM armour, base64, hex and the "#" comment lines of OpenVPN static keys.
_INLINE_LINE = re.compile(r"[A-Za-z0-9+/=:.,#\- ]{0,200}")
_TOKEN = re.compile(r'"([^"]*)"|(\S+)')


def _tokens(line: str) -> list[str]:
    return [a or b for a, b in _TOKEN.findall(line)]


def parse_ovpn(text: str) -> dict[str, Any]:
    """Return {config (sanitized text without inline blocks), inline {tag: pem}, remotes, warnings}."""
    if len(text.encode()) > MAX_BYTES:
        raise LdsError("too_large", "OpenVPN config too large")
    out_lines: list[str] = []
    inline: dict[str, str] = {}
    remotes: list[dict[str, Any]] = []
    warnings: list[str] = []
    default_proto, default_port = "udp", 1194
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i].strip()
        i += 1
        if not raw or raw.startswith(("#", ";")):
            continue
        m = re.fullmatch(r"<([a-z0-9\-]+)>", raw)
        if m:
            tag = m.group(1)
            if tag not in INLINE_TAGS:
                raise LdsError("ovpn_forbidden", f"inline <{tag}> is not accepted")
            body = []
            while i < len(lines) and lines[i].strip() != f"</{tag}>":
                line = lines[i]
                # OpenVPN ends a block on any line that *starts* with "</tag>"; anything after it on that
                # line or later would be read as directives this parser never saw. Accept only key material.
                if "<" in line or ">" in line or not _INLINE_LINE.fullmatch(line.strip()):
                    raise LdsError(
                        "ovpn_inline_content",
                        f"unexpected content inside <{tag}>",
                        hint="inline blocks may hold PEM, base64 or hex key material only",
                    )
                body.append(line)
                i += 1
            if i >= len(lines):
                raise LdsError("ovpn_parse", f"<{tag}> is not closed")
            i += 1
            inline[tag] = "\n".join(body).strip() + "\n"
            continue
        toks = _tokens(raw.lstrip("-"))
        name, args = toks[0].lower(), toks[1:]
        if name in FORBIDDEN_HINT or (name not in ALLOWED and name not in FILE_ARG):
            raise LdsError(
                "ovpn_forbidden",
                f"directive '{name}' is not accepted",
                hint="LDS refuses scripts, plugins, includes, file paths and server options",
            )
        if name == "script-security":
            raise LdsError("ovpn_forbidden", "script-security is set by LDS (scripts are disabled)")
        if name in FILE_ARG:
            raise LdsError(
                "ovpn_file_reference",
                f"'{name} {' '.join(args)}' points to a file; embed it inline "
                f"as <{name}>...</{name}> or import a ZIP with the referenced files",
            )
        if name == "auth-user-pass" and args:
            raise LdsError(
                "ovpn_file_reference",
                "auth-user-pass with a file is not accepted; enter the username and password in LDS",
            )
        if name == "dev" and args and not args[0].startswith("tun"):
            raise LdsError("ovpn_unsupported", "only 'dev tun' is supported (tap needs a bridge)")
        if name == "setenv" and args and args[0].upper() not in {"CLIENT_CERT", "FORWARD_COMPATIBLE"}:
            raise LdsError("ovpn_forbidden", f"setenv {args[0]} is not accepted")
        if name in {"comp-lzo", "compress"}:
            warnings.append("compression is enabled in this config (VORACLE risk); consider removing it")
        if name == "block-outside-dns":
            warnings.append("block-outside-dns is Windows-only and ignored")
            continue
        if name == "proto" and args:
            default_proto = args[0].lower()
        if name == "remote":
            if not args:
                raise LdsError("ovpn_parse", "remote without host")
            remotes.append(
                {
                    "host": args[0],
                    "port": int(args[1]) if len(args) > 1 else None,
                    "proto": args[2].lower() if len(args) > 2 else None,
                }
            )
        out_lines.append(" ".join(toks))
    if not remotes:
        raise LdsError("ovpn_parse", "no 'remote' directive")
    for r in remotes:
        r["port"] = r["port"] or default_port
        r["proto"] = (r["proto"] or default_proto).replace("-client", "")
        if r["proto"] not in {"udp", "tcp", "udp4", "udp6", "tcp4", "tcp6"}:
            raise LdsError("ovpn_parse", f"unsupported proto {r['proto']}")
    if "ca" not in inline and "pkcs12" not in inline and not any(ln.startswith("peer-fingerprint") for ln in out_lines):
        raise LdsError("ovpn_parse", "no CA: embed <ca> (or use peer-fingerprint)")
    return {"config": "\n".join(out_lines) + "\n", "inline": inline, "remotes": remotes, "warnings": warnings}


def render(config: str, inline: dict[str, str], auth_file: str | None = None) -> str:
    """Rebuild the config for lds-helper: validated directives, inline blocks, then helper-owned lines."""
    text = config + "".join(f"<{tag}>\n{pem.strip()}\n</{tag}>\n" for tag, pem in inline.items())
    parse_ovpn(text)  # the helper validates again whatever it is handed
    lines = [ln for ln in text.splitlines() if ln.strip() != "auth-user-pass"]
    if auth_file:
        lines.append(f"auth-user-pass {auth_file}")
    lines.append("script-security 1")  # never run external scripts
    return "\n".join(lines) + "\n"
