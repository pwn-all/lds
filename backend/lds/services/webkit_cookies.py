"""JSON backup and restore of both jars of a stopped WebKitGTK cookie profile."""

from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from lds.services.cookies import cookie_param

_SAME_SITE = ("None", "Lax", "Strict")  # SoupSameSitePolicy
_FORMAT = "webkit-cookies-v1"


@contextmanager
def _jars(profile: Path) -> Iterator[sqlite3.Connection]:
    import fcntl

    directory = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ordinary, chips = profile / "cookies.sqlite", profile / "cookies.sqlite.chips"
        for jar in (ordinary, chips):
            if jar.is_symlink() or not jar.is_file():
                raise ValueError("expected both jars of an initialized WebKit cookie profile")
        # One transaction spans both databases. Fail on an unknown schema.
        with closing(sqlite3.connect(ordinary, timeout=0)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("ATTACH DATABASE ? AS partitions", (str(chips),))
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        os.close(directory)


def export_profile(profile: Path) -> str:
    """Include HttpOnly and partition information. The returned JSON is sensitive."""
    with _jars(profile) as db:
        rows = db.execute(
            """SELECT name,value,host,path,expiry,isSecure,isHttpOnly,sameSite,NULL,0 FROM main.moz_cookies
               WHERE expiry > unixepoch()
               UNION ALL
               SELECT name,value,domain,path,expires,1,httpOnly,sameSite,top,script FROM partitions.chips
               WHERE expires > unixepoch()"""
        )
        cookies = [
            {
                "name": name, "value": value, "domain": host, "path": path, "expires": expiry,
                "secure": bool(secure), "httpOnly": bool(http), "sameSite": _SAME_SITE[policy],
                "partitioned": top is not None, "partitionKey": {"topLevelSite": top} if top is not None else None,
                "script": bool(script),
            }
            for name, value, host, path, expiry, secure, http, policy, top, script in rows
        ]  # fmt: skip
    return json.dumps({"format": _FORMAT, "cookies": cookies}, ensure_ascii=False)


def clear_profile(profile: Path) -> None:
    with _jars(profile) as db:
        db.execute("DELETE FROM main.moz_cookies")
        db.execute("DELETE FROM partitions.chips")


def _site(soup: ctypes.CDLL, domain: str) -> str:
    host = domain.removeprefix(".")
    if not host or ".." in domain or domain.endswith(".") or host != host.lower():
        raise ValueError("invalid cookie domain")
    raw = host.encode("ascii")
    if domain.startswith(".") and soup.soup_tld_domain_is_public_suffix(raw):
        raise ValueError("public suffix in Domain")
    return str((soup.soup_tld_get_base_domain(raw, None) or raw).decode("ascii"))


def import_profile(profile: Path, data: str) -> int:
    """Merge an export into a stopped profile: how many cookies it took. The ones that have expired since the export are
    left out; any ambiguous scope rejects the whole file."""
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get("format") != _FORMAT or not isinstance(doc.get("cookies"), list):
        raise ValueError("expected a WebKit cookie backup")
    soup = ctypes.CDLL("libsoup-3.0.so.0")
    soup.soup_tld_get_base_domain.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
    soup.soup_tld_get_base_domain.restype = ctypes.c_char_p
    soup.soup_tld_domain_is_public_suffix.argtypes = [ctypes.c_char_p]
    now, taken = int(time.time()), 0
    with _jars(profile) as db:
        db.execute("DELETE FROM partitions.chips WHERE expires<=?", (now,))
        for row in doc["cookies"]:
            cookie = cookie_param(row, 0)
            partition = cookie.get("partitionKey")
            if row.get("partitioned") is not (partition is not None) or row.get("partitionKeyOpaque"):
                raise ValueError("ambiguous cookie partition")
            name, value, domain, path = (cookie[k] for k in ("name", "value", "domain", "path"))
            site = _site(soup, domain)
            secure, http = cookie["secure"], cookie["httpOnly"]
            prefix = (name or value).lower()
            if (
                any(c in name + value + path for c in "\x00\r\n;")
                or "=" in name
                or len((name + value).encode()) > 4096
                or len(path.encode()) > 1024
                or not isinstance(row.get("secure"), bool)
                or not isinstance(row.get("httpOnly"), bool)
                or not isinstance(row.get("script"), bool)
                or not isinstance(row.get("path"), str)
                or not row.get("path")
                or "expires" not in cookie
                or (prefix.startswith(("__host-", "__secure-", "__http-")) and (not name or not secure))
                or (prefix.startswith("__host-") and (domain.startswith(".") or path != "/"))
                or (prefix.startswith(("__http-", "__host-http-")) and not http)
            ):
                raise ValueError("invalid cookie in WebKit backup")
            if cookie["expires"] <= now:
                continue
            taken += 1
            policy = _SAME_SITE.index(cookie.get("sameSite", ""))
            script = row["script"]
            expiry = min(int(cookie["expires"]), now + (7 if script else 400) * 86400)
            if partition is None:
                db.execute("DELETE FROM main.moz_cookies WHERE host=? AND path=? AND name=?", (domain, path, name))
                db.execute(
                    "INSERT INTO main.moz_cookies(name,value,host,path,expiry,isSecure,isHttpOnly,sameSite) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (name, value, domain, path, expiry, secure, http, policy),
                )
                continue
            top = partition["topLevelSite"]
            scheme, _, host = top.partition("://")
            if (
                not secure
                or (script and http)
                or scheme not in ("https", "http")
                or host.startswith(".")
                or row["partitionKey"] != {"topLevelSite": top}
                or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-[]:" for c in host)
                or host != _site(soup, host)
                or (":" in host and not (host.startswith("[") and host.endswith("]")))
            ):
                raise ValueError("invalid top site or partition attributes")
            db.execute(
                "INSERT OR REPLACE INTO partitions.chips(top,site,domain,path,name,value,expires,httpOnly,"
                "sameSite,modified,script) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (top, site, domain, path, name, value, expiry, http, policy, now, script),
            )
        if (
            db.execute("SELECT count(*) FROM partitions.chips").fetchone()[0] > 3000
            or db.execute(
                "SELECT 1 FROM partitions.chips GROUP BY top,site HAVING count(*)>180 OR "
                "sum(length(cast(name||value AS BLOB)))>10240 LIMIT 1"
            ).fetchone()
        ):
            raise ValueError("WebKit partitioned cookie quota exceeded")
    return taken
