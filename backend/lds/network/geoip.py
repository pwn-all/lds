"""Local IP geolocation from a MaxMind DB file (GeoLite2/GeoIP2 City, or a compatible DB-IP City Lite).

Nothing leaves the machine: the exit IP comes from the user's IP-check URL, the location from this file.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import re
import threading
import zoneinfo
from pathlib import Path
from typing import Any

import maxminddb

from lds.core.errors import LdsError

_lock = threading.Lock()
_open: dict[str, tuple[float, Any]] = {}  # path -> (mtime, reader)


def _reader(path: Path) -> Any:
    try:
        mtime = path.stat().st_mtime
    except OSError as e:
        raise LdsError(
            "geoip_missing", f"GeoIP database {path} is not readable: {e}", hint="Settings → Diagnostics"
        ) from e
    key = str(path)
    with _lock:
        cached = _open.get(key)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            reader = maxminddb.open_database(key)
        except (OSError, maxminddb.InvalidDatabaseError, ValueError) as e:
            raise LdsError("geoip_invalid", f"{path.name} is not a MaxMind DB file: {e}") from e
        if cached:
            cached[1].close()
        _open[key] = (mtime, reader)
        return reader


def forget(path: Path) -> None:
    """Close and drop the cached reader of `path` (an upload's temporary file)."""
    with _lock:
        cached = _open.pop(str(path), None)
    if cached:
        cached[1].close()


@functools.cache
def _zones() -> list[tuple[str, str]]:
    """tzdata's zone.tab: (country, zone)."""
    candidates = [Path(base) / "zone.tab" for base in zoneinfo.TZPATH]
    with contextlib.suppress(ImportError):
        import importlib.resources

        candidates.append(Path(str(importlib.resources.files("tzdata").joinpath("zoneinfo/zone.tab"))))
    for path in candidates:
        if path.is_file():
            rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
            return [(r[0], r[2]) for r in rows if len(r) >= 3 and not r[0].startswith("#")]
    return []


def country_zone(country_code: str) -> str | None:
    """A timezone for a database without them, only where it is unambiguous: the country has one zone in tzdata.
    A country of several gets None, also where they share the offsets (the nearest zone.tab city put
    Frankfurt in Europe/Busingen, Rosario in Buenos Aires, Tashkent's west in Samarkand): the geolocation service
    then names the exit's zone."""
    zones = [zone for country, zone in _zones() if country == country_code.upper()]
    return zones[0] if len(zones) == 1 else None


def describe(path: Path) -> dict[str, Any]:
    meta = _reader(path).metadata()
    return {
        "path": str(path),
        "database_type": meta.database_type,
        "built": dt.datetime.fromtimestamp(meta.build_epoch, dt.UTC).date().isoformat(),
        "ip_version": meta.ip_version,
        "size_mb": round(path.stat().st_size / 1048576, 1),
    }


def _name(node: Any) -> str | None:
    names = node.get("names") if isinstance(node, dict) else None
    return names.get("en") or next(iter(names.values()), None) if names else None


def lookup(path: Path, ip: str) -> dict[str, Any]:
    """Location of `ip`: the same fields as a geolocation service answer (see network.manager.parse_geo)."""
    try:
        rec = _reader(path).get(ip) or {}
    except ValueError as e:
        raise LdsError("geoip_bad_ip", f"{ip!r} is not an IP address") from e
    country = rec.get("country") or rec.get("registered_country") or {}
    location = rec.get("location") or {}
    subdivisions = rec.get("subdivisions") or [{}]
    meta = _reader(path).metadata()
    timezone, tz_source = location.get("time_zone"), "database"
    if not timezone and country.get("iso_code"):  # DB-IP Lite has no time zones
        timezone, tz_source = (
            country_zone(country["iso_code"]),
            "derived",
        )
    return {
        "ip": ip,
        "country": _name(country),
        "country_code": country.get("iso_code"),
        "region": _name(subdivisions[0]),
        "city": _name(rec.get("city") or {}),
        "timezone": timezone,
        "timezone_source": tz_source if timezone else None,
        "latitude": location.get("latitude"),
        "longitude": location.get("longitude"),
        "org": (rec.get("traits") or {}).get("autonomous_system_organization"),
        "asn": (rec.get("traits") or {}).get("autonomous_system_number"),  # GeoIP2 Enterprise/ISP only
        "found": bool(rec),
        "database": f"{meta.database_type} ({dt.datetime.fromtimestamp(meta.build_epoch, dt.UTC).date()})",
    }


# Autonomous systems of the largest hosting, cloud and data-centre providers: fingerprinting services
# classify their addresses as "hosting" / data-centre proxies. Information for the user, never a refusal.
# shortcut: a hand-kept list plus organisation-name words, not an IP-type database; upgrade when one is configured.
HOSTING_ASNS = frozenset({
    16509, 14618, 8987,  # Amazon (AWS)
    15169, 396982,  # Google, Google Cloud
    8075,  # Microsoft (Azure)
    31898,  # Oracle Cloud
    24940, 213230, 212317,  # Hetzner
    16276,  # OVH
    14061,  # DigitalOcean
    63949,  # Akamai Connected Cloud (Linode)
    20473,  # Vultr (Choopa)
    51167,  # Contabo
    12876,  # Scaleway
    45102, 37963,  # Alibaba Cloud
    132203, 45090,  # Tencent Cloud
    60781, 16265, 28753, 30633,  # Leaseweb
    9009,  # M247
    60068, 212238,  # Datacamp (CDN77)
    13335,  # Cloudflare
    8560,  # IONOS
    197540,  # netcup
    47583,  # Hostinger
    199524,  # G-Core Labs
    49505,  # Selectel
    9123,  # Timeweb
    210644,  # Aeza
    62240,  # Clouvider
    36352,  # ColoCrossing
    53667,  # FranTech (BuyVM)
    8100,  # QuadraNet
    202425,  # IP Volume
    43350,  # NForce
    50673,  # Serverius
})  # fmt: skip
_HOSTING_WORDS = re.compile(r"hosting|data ?cent(er|re)|datacenter|\bcloud\b|\bvps\b|\bservers?\b|colocation", re.I)


def is_hosting(asn: int | None, org: str | None) -> bool:
    """True for a hosting/data-centre AS: one of HOSTING_ASNS or an organisation name that says so."""
    return asn in HOSTING_ASNS or bool(org and _HOSTING_WORDS.search(org))


def lookup_asn(path: Path, ip: str) -> dict[str, Any]:
    """AS number and organisation of `ip` from a GeoLite2-ASN (or GeoIP2-ISP, DB-IP ASN Lite) database."""
    try:
        rec = _reader(path).get(ip) or {}
    except ValueError as e:
        raise LdsError("geoip_bad_ip", f"{ip!r} is not an IP address") from e
    meta = _reader(path).metadata()
    asn, org = rec.get("autonomous_system_number"), rec.get("autonomous_system_organization")
    return {
        "asn": asn if isinstance(asn, int) else None,
        "as_org": org if isinstance(org, str) else None,
        "found": bool(rec),
        "database": f"{meta.database_type} ({dt.datetime.fromtimestamp(meta.build_epoch, dt.UTC).date()})",
    }


def describe_asn(path: Path) -> dict[str, Any]:
    """describe() of an AS database; refuses a City/Country one, which has no AS numbers."""
    info = describe(path)
    if not re.search(r"ASN|ISP", info["database_type"]):
        raise LdsError(
            "geoip_asn_invalid",
            f"{path.name} is a {info['database_type']} database, not an AS one",
            hint="use MaxMind GeoLite2-ASN (GeoLite2-ASN.mmdb) or DB-IP ASN Lite",
        )
    return info
