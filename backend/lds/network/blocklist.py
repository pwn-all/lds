"""Domain block lists for the profile gateway: hosts files and plain domain lists, matched with subdomains."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from pathlib import Path

from lds.core.errors import LdsError

# A list entry: dotted labels of letters, digits, "-" and "_" (some tracker hosts use it); one label alone
# (e.g. "com") would block a whole top-level domain, so at least one dot is required.
_DOMAIN = re.compile(r"^(?=.{4,253}$)[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$")
# names hosts files map to themselves; blocking them would cut the browser off from this machine
_LOCAL = {"localhost.localdomain", "ip6-localhost", "ip6-loopback", "ip6-localnet", "ip6-mcastprefix",
          "ip6-allnodes", "ip6-allrouters", "ip6-allhosts"}  # fmt: skip


def _ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def parse(text: str) -> tuple[set[str], int]:
    """(domains, lines skipped). Hosts format ("0.0.0.0 ads.example.com"; other addresses are redirects, not
    blocks) and plain lists (one domain per line, "*." prefix allowed); comments start with "#" or "!"."""
    domains: set[str] = set()
    skipped = 0
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().lower()
        if not line or line.startswith("!"):
            continue
        parts = line.split()
        addr = _ip(parts[0])
        if addr is not None:  # hosts format: 0.0.0.0, ::, 127.0.0.0/8 and ::1 block; other addresses redirect
            names = parts[1:] if addr.is_unspecified or addr.is_loopback else []
        else:
            names = parts if len(parts) == 1 else []
        ok = [
            n
            for n in (p.removeprefix("*.").rstrip(".") for p in names)
            if _DOMAIN.match(n) and n not in _LOCAL and _ip(n) is None
        ]
        domains.update(ok)
        skipped += not ok
    return domains, skipped


def load(paths: Iterable[str | Path]) -> frozenset[str]:
    """Domains of stored lists (one normalized domain per line, written by the import)."""
    out: set[str] = set()
    for p in paths:
        try:
            out.update(Path(p).read_text(encoding="utf-8").split())
        except OSError as e:  # the profile wants blocking: it does not start without its lists
            raise LdsError("blocklist_unreadable", f"block list {p}: {e.strerror}", hint="import it again") from e
    return frozenset(out)


def matches(host: str, domains: frozenset[str]) -> bool:
    """`host` or one of its parent domains is listed (as uBlock Origin treats hosts files); IPs never match."""
    if _ip(host.strip("[]")) is not None:
        return False
    labels = host.lower().rstrip(".").split(".")
    return any(".".join(labels[i:]) in domains for i in range(len(labels) - 1))
