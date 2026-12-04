"""Bulk proxy import: one proxy per line, `host:port`, `host:port:user:pass`, `user:pass@host:port` or a URL
(http, https, socks4, socks4a, socks5, socks5h). Each line is validated as a network on its own; passwords go to the
SecretManager through NetworkManager.create and are never echoed back."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

from lds.core.errors import LdsError
from lds.network.manager import NetworkManager, validate_body

MAX_TEXT = 256 * 1024
MAX_LINES = 1000
# socks5h (the proxy resolves names) is what LDS's SOCKS5 always does; a socks5:// URL gets the same (no DNS leak)
SCHEMES = {"http": "http", "https": "https", "socks4": "socks4", "socks4a": "socks4a", "socks5": "socks5",
           "socks5h": "socks5"}  # fmt: skip
_HOST_PORT_FIRST = re.compile(r"[^:@/\[\]]+:\d{1,5}:")  # host:port:user:pass, whatever '@' the credentials hold


def parse_line(line: str, default_kind: str) -> dict[str, Any]:
    """One line -> {kind, host, port, username, password}; LdsError with a message that never holds the password."""
    if "://" not in line and "@" in line and not _HOST_PORT_FIRST.match(line):  # host:port:user:p@ss stays as is
        line = f"{default_kind}://{line}"
    if "://" in line:
        parts = urlsplit(line)
        kind = SCHEMES.get(parts.scheme.lower())
        if kind is None:
            raise LdsError("bad_proxy_line", f"unknown scheme {parts.scheme!r}: {', '.join(SCHEMES)}")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise LdsError("bad_proxy_line", "a proxy URL has no path, query or fragment")
        try:
            port = parts.port
        except ValueError as e:
            raise LdsError("bad_proxy_line", "bad port") from e
        host = parts.hostname or ""
        user = unquote(parts.username) if parts.username else None
        password = unquote(parts.password) if parts.password is not None else None
    else:
        fields = line.split(":")
        if len(fields) < 2 or len(fields) == 3:
            raise LdsError("bad_proxy_line", "expected host:port, host:port:user:pass or a proxy URL")
        kind, host, raw_port = default_kind, fields[0], fields[1]
        user = fields[2] if len(fields) >= 4 else None
        password = ":".join(fields[3:]) if len(fields) >= 4 else None  # a password may hold ':'
        if not raw_port.isdigit():
            raise LdsError("bad_proxy_line", "bad port (an IPv6 proxy needs the URL form: socks5://[2001:db8::1]:1080)")
        port = int(raw_port)
    if not host or port is None:
        raise LdsError("bad_proxy_line", "needs a host and a port")
    if kind in {"socks4", "socks4a"} and password:
        raise LdsError("bad_proxy_line", "SOCKS4 has a user id but no password")
    return {"kind": kind, "host": host, "port": port, "username": user or None, "password": password or None}


def _key(kind: str, proxy: dict[str, Any]) -> tuple[Any, ...]:
    return kind, str(proxy.get("host", "")).lower(), proxy.get("port"), proxy.get("username") or None


async def import_proxies(
    nm: NetworkManager, text: str, default_kind: str, prefix: str, actor: str, *, dry_run: bool = True
) -> dict[str, Any]:
    """Preview (dry run) or create: every line gets ok/error; only valid lines become networks."""
    if len(text.encode()) > MAX_TEXT:
        raise LdsError("too_large", "proxy lists are limited to 256 KiB", status=413)
    lines = [(n, ln.strip()) for n, ln in enumerate(text.splitlines(), 1)]
    lines = [(n, ln) for n, ln in lines if ln and not ln.startswith("#")]
    if len(lines) > MAX_LINES:
        raise LdsError("too_many_lines", f"at most {MAX_LINES} proxies per import", status=413)
    existing = {_key(n.kind, n.config.get("proxy") or {}): n.name for n in await nm.list() if n.config.get("proxy")}
    seen: dict[tuple[Any, ...], int] = {}
    items: list[dict[str, Any]] = []
    for n, line in lines:
        item: dict[str, Any] = {"line": n, "ok": False, "error": None}
        try:
            p = parse_line(line, default_kind)
            name = f"{prefix}{p['host']}:{p['port']}" + (f" {p['username']}" if p["username"] else "")
            proxy = {k: v for k, v in p.items() if k != "kind" and v is not None}
            body = validate_body({"name": name[:128], "kind": p["kind"], "proxy": proxy})
            assert body.proxy is not None
            key = _key(body.kind, body.proxy.model_dump())
            item.update(name=body.name, kind=body.kind, host=body.proxy.host, port=body.proxy.port,
                        username=body.proxy.username, password=bool(body.proxy.password))  # fmt: skip
            if key in existing:
                raise LdsError("duplicate", f"already exists as network {existing[key]!r}")
            if key in seen:
                raise LdsError("duplicate", f"the same proxy as line {seen[key]}")
            seen[key] = n
            item.update(ok=True, _body=body)
        except LdsError as e:
            details = e.details if isinstance(e.details, list) else []
            msgs = [f"{'.'.join(str(x) for x in d.get('loc', ())[1:])}: {d.get('msg')}" for d in details]
            item["error"] = "; ".join(msgs) or e.message
        items.append(item)
    created = []
    if not dry_run:
        for item in items:
            if item["ok"]:
                row = await nm.create(item["_body"], actor)
                created.append({"line": item["line"], "id": row.id, "name": row.name})
    for item in items:
        item.pop("_body", None)
    return {
        "dry_run": dry_run,
        "items": items,
        "valid": sum(i["ok"] for i in items),
        "errors": sum(not i["ok"] for i in items),
        "created": created,
    }
