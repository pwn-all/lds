"""Cookie export and import of a running browser profile: JSON (CDP cookie objects) and Netscape cookies.txt.

Chromium itself reads and writes its encrypted cookie store (CDP Storage.getCookies / Storage.setCookies through the
runtime's control socket), so this works with either password store. The files are NOT encrypted.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from lds.core.errors import LdsError
from lds.runtime import control

MAX_FILE = 5 * 1024 * 1024
MAX_COOKIES = 10000  # Chromium keeps at most 3300 per profile
WARNING = "cookie files are not encrypted: anyone who has the file can use these sessions; delete it after use"
DOMAIN = re.compile(r"\.?[\w.\-\[\]:]{1,253}")
SAME_SITE = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None"}
REFUSED = (
    "not in the cookie store after import: Chromium refused it (e.g. SameSite=None without Secure, or an insecure"
    " cookie over a secure one) or a later row of the file replaced it"
)


def _key(c: dict[str, Any]) -> tuple[Any, ...]:
    """A cookie as Storage.getCookies reports it: a leading dot marks a domain cookie, none a host-only one."""
    key = c.get("partitionKey") or {}
    partition = key.get("topLevelSite"), key.get("hasCrossSiteAncestor", False), bool(c.get("partitionKeyOpaque"))
    return c["name"], c["value"], c["domain"].lower(), c.get("path", "/"), partition


def cookie_param(d: Any, now: float) -> dict[str, Any]:
    """One cookie of an imported file as a CDP CookieParam; ValueError says why it is skipped. Accepts CDP objects
    (`expires`) and browser-extension exports (`expirationDate`, `session`, sameSite `no_restriction`)."""
    if not isinstance(d, dict):
        raise ValueError("not an object")
    name, value, domain, path = d.get("name"), d.get("value", ""), d.get("domain"), d.get("path") or "/"
    if not isinstance(name, str) or not isinstance(value, str) or len(name) + len(value) > 4096:
        raise ValueError("name and value must be strings of at most 4096 characters together")
    if not isinstance(domain, str) or not DOMAIN.fullmatch(domain):
        raise ValueError(f"bad domain {domain!r}")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 1024:
        raise ValueError("path must start with /")
    out: dict[str, Any] = {
        "name": name,
        "value": value,
        "domain": domain,  # a leading dot: a domain cookie; none: host-only (as Storage.getCookies reports them)
        "path": path,
        "secure": d.get("secure") is True,
        "httpOnly": d.get("httpOnly") is True,
    }
    expires = d.get("expires", d.get("expirationDate"))
    if expires is not None and (isinstance(expires, bool) or not isinstance(expires, int | float)):
        raise ValueError("expires must be a number of seconds since 1970")
    if expires is not None and expires > 0 and d.get("session") is not True:  # -1, 0 or none: a session cookie
        if expires < now:
            raise ValueError("expired")
        out["expires"] = float(expires)
    same = d.get("sameSite")
    if isinstance(same, str) and same.lower() in SAME_SITE:
        out["sameSite"] = SAME_SITE[same.lower()]
    elif same not in (None, "unspecified"):
        raise ValueError(f"bad sameSite {same!r}")
    key = d.get("partitionKey")  # CHIPS: kept, a partitioned cookie must not become a cross-site one
    if isinstance(key, dict) and isinstance(key.get("topLevelSite"), str):
        out["partitionKey"] = {
            "topLevelSite": key["topLevelSite"],
            "hasCrossSiteAncestor": key.get("hasCrossSiteAncestor") is True,
        }
    elif key is not None or d.get("partitioned") or d.get("partitionKeyOpaque"):
        raise ValueError("missing or invalid partitionKey")
    return out


def parse(data: bytes) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """(format, CookieParams, skipped rows with the reason). JSON: a list of cookies or {"cookies": [...]}."""
    if len(data) > MAX_FILE:
        raise LdsError("too_large", f"cookie file larger than {MAX_FILE >> 20} MiB", status=413)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise LdsError("bad_cookie_file", "the cookie file is not UTF-8 text", status=422) from e
    now = time.time()
    rows: list[tuple[int, Any]] = []
    if text.lstrip()[:1] in ("[", "{"):
        fmt = "json"
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise LdsError("bad_cookie_file", f"not valid JSON: {e}", status=422) from e
        items = doc.get("cookies") if isinstance(doc, dict) else doc
        if not isinstance(items, list):
            raise LdsError("bad_cookie_file", 'expected a list of cookies or {"cookies": [...]}', status=422)
        rows = list(enumerate(items, start=1))
    else:
        fmt = "netscape"
        for n, line in enumerate(text.splitlines(), start=1):
            http_only = line.startswith("#HttpOnly_")
            if http_only:
                line = line.removeprefix("#HttpOnly_")
            elif not line.strip() or line.startswith("#"):
                continue
            parts = line.rstrip("\r").split("\t")
            if len(parts) != 7:
                rows.append((n, "expected 7 tab-separated fields"))
                continue
            domain, subdomains, path, secure, expires, name, value = parts
            domain = "." + domain.lstrip(".") if subdomains.upper() == "TRUE" else domain.lstrip(".")
            exp = expires.strip()
            rows.append((n, {
                "domain": domain, "path": path, "secure": secure.upper() == "TRUE", "httpOnly": http_only,
                "expires": int(exp) if re.fullmatch(r"-1|[0-9]{1,19}", exp) else expires, "name": name, "value": value,
            }))  # fmt: skip
    if len(rows) > MAX_COOKIES:
        raise LdsError("too_many_cookies", f"more than {MAX_COOKIES} cookies in the file", status=413)
    cookies, skipped = [], []
    for n, item in rows:
        try:
            if isinstance(item, str):
                raise ValueError(item)
            cookies.append(cookie_param(item, now))
        except ValueError as e:
            skipped.append({"row": n, "reason": str(e)})
    return fmt, cookies, skipped


def to_netscape(cookies: list[dict[str, Any]]) -> tuple[str, int]:
    """cookies.txt and how many partitioned (CHIPS) cookies it leaves out: the format cannot mark them."""
    lines = ["# Netscape HTTP Cookie File", f"# LDS export. WARNING: {WARNING}."]
    omitted = 0
    for c in cookies:
        if c.get("partitionKey") or c.get("partitionKeyOpaque") or c.get("partitioned"):
            omitted += 1
            continue
        domain = c["domain"]
        expires = 0 if c.get("session") or c.get("expires", -1) < 0 else int(c["expires"])
        lines.append(
            "\t".join(
                [
                    ("#HttpOnly_" if c.get("httpOnly") else "") + domain,
                    "TRUE" if domain.startswith(".") else "FALSE",
                    c.get("path", "/"),
                    "TRUE" if c.get("secure") else "FALSE",
                    str(expires),
                    c["name"],
                    c["value"],
                ]
            )
        )
    if omitted:
        lines.insert(2, f"# {omitted} partitioned (CHIPS) cookie(s) left out: export JSON to keep them.")
    return "\n".join(lines) + "\n", omitted


class CookieManager:
    def __init__(self, c: Any) -> None:
        self.c = c

    async def _running(self, profile_id: str) -> Any:
        p = await self.c.profiles.get(profile_id)
        if p.runtime == "android_avd":
            raise LdsError("wrong_runtime", "cookie import and export are for browser profiles", status=409)
        if p.status != "RUNNING":
            raise LdsError(
                "not_running",
                f"profile is {p.status}",
                status=409,
                hint="start the profile: its running Chromium reads and writes the encrypted cookie store",
            )
        return p

    async def _cdp(self, profile_id: str, method: str, params: dict[str, Any]) -> Any:
        sock = self.c.browsers.socket_path(profile_id)
        return await control.call(sock, "cdp", {"method": method, "params": params}, timeout=60)

    async def export(self, profile_id: str, fmt: str, actor: str = "system") -> tuple[str, int]:
        """(file text, number of cookies in it)."""
        if fmt not in {"json", "netscape"}:
            raise LdsError("bad_format", "format is json or netscape", status=422)
        await self._running(profile_id)
        cookies = (await self._cdp(profile_id, "Storage.getCookies", {})).get("cookies", [])
        if fmt == "json":
            text, count = json.dumps(cookies, indent=2, ensure_ascii=False), len(cookies)
        else:
            text, omitted = to_netscape(cookies)
            count = len(cookies) - omitted
        await self.c.audit.record(
            "profile.cookies_export",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"format": fmt, "cookies": count},
        )
        return text, count

    async def import_file(
        self, profile_id: str, data: bytes, *, dry_run: bool = False, actor: str = "system"
    ) -> dict[str, Any]:
        """Preview (dry_run: no profile state needed) or set the file's cookies in the running browser."""
        p = await self.c.profiles.get(profile_id) if dry_run else await self._running(profile_id)
        fmt, cookies, skipped = parse(data)
        domains: dict[str, int] = {}
        for ck in cookies:
            domains[ck["domain"].lstrip(".")] = domains.get(ck["domain"].lstrip("."), 0) + 1
        result: dict[str, Any] = {
            "format": fmt,
            "cookies": len(cookies),
            "domains": dict(sorted(domains.items(), key=lambda kv: -kv[1])[:50]),
            "skipped": skipped[:100],
            "skipped_count": len(skipped),
            "warnings": [WARNING]
            + (["the profile does not keep site data: imported cookies last until it stops"]
               if (p.storage or {}).get("ephemeral") else []),
            "dry_run": dry_run,
        }  # fmt: skip
        if dry_run:
            return result
        reasons: dict[int, str] = {}
        if cookies:
            try:
                await self._cdp(profile_id, "Storage.setCookies", {"cookies": cookies})
            except LdsError:  # Chromium refuses the whole call for one bad cookie: find which, keep the others
                for i, ck in enumerate(cookies):
                    try:
                        await self._cdp(profile_id, "Storage.setCookies", {"cookies": [ck]})
                    except LdsError as e:
                        if e.code != "cdp_error":
                            raise
                        reasons[i] = e.message
        # Chromium reports success also for cookies its store then refuses (SameSite=None without Secure, an
        # insecure cookie over a secure one): a cookie counts as imported only if it reads back.
        stored = {_key(ck) for ck in (await self._cdp(profile_id, "Storage.getCookies", {})).get("cookies", [])}
        for i, ck in enumerate(cookies):
            if i not in reasons and _key(ck) not in stored:
                reasons[i] = REFUSED
        failed = [
            {"name": cookies[i]["name"], "domain": cookies[i]["domain"], "reason": r}
            for i, r in sorted(reasons.items())
        ]
        result.update(imported=len(cookies) - len(failed), failed=failed[:100], failed_count=len(failed))
        await self.c.audit.record(
            "profile.cookies_import",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"format": fmt, "imported": result["imported"], "skipped": len(skipped), "failed": len(failed)},
        )
        return result
