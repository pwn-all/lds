"""DiagnosticsManager: dependency doctor, capability report, in-profile browser checks."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import ipaddress
import json
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from lds.core.errors import LdsError
from lds.media import ffmpeg_tool
from lds.models.orm import DiagnosticReport, Profile
from lds.network import tcpfp
from lds.network.manager import _is_ip, parse_geo, parse_ip
from lds.platform.linux import cgroup
from lds.runtime import control, tls_proxy, webkit
from lds.runtime.browser import discovery, emulation, gpu
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services import accuracy, chrome_ranges
from lds.services.consistency import NO_BUILD, NO_BUILD_HINT, host_os, host_timezone, is_utc


async def _run(*argv: str, timeout: float = 20, env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env
        )
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timeout"
    return proc.returncode or 0, out.decode(errors="replace")


async def sandbox_check(chrome: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="lds-sbx-") as d:
        code, out = await _run(
            chrome,
            "--headless=new",
            f"--user-data-dir={d}",
            "--no-first-run",
            "--disable-background-networking",
            "--disable-component-update",
            # about:blank only: resolve no name on this host, as a proxied profile does not
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            "--dump-dom",
            "about:blank",
            timeout=30,
            env={"PATH": os.environ.get("PATH", ""), "HOME": d},
        )
    if "No usable sandbox" in out:
        return {
            "status": "failed",
            "message": "Chromium sandbox unavailable (unprivileged user namespaces are restricted by AppArmor)",
            "hint": "run `lds helper apparmor-allow <chrome path>` as root (packaging/apparmor/lds-chromium.template)",
        }
    if code == 0 and "<html" in out:
        return {"status": "ok", "message": "Chromium starts with its sandbox"}
    return {"status": "failed", "message": f"Chromium did not start (exit {code})", "output": out[-500:]}


# Zones where ICU's canonical id (what Intl reports) is an IANA backward link that newer tzdata packages
# no longer ship by default.
ICU_LEGACY = {
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Asia/Rangoon": "Asia/Yangon",
    "Europe/Kiev": "Europe/Kyiv",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Indianapolis": "America/Indiana/Indianapolis",
    "America/Louisville": "America/Kentucky/Louisville",
    "Pacific/Truk": "Pacific/Chuuk",
    "Pacific/Ponape": "Pacific/Pohnpei",
    "Asia/Ulan_Bator": "Asia/Ulaanbaatar",
    "America/Godthab": "America/Nuuk",
}


def tls_check() -> tuple[str, str, str | None]:
    """(status, message, hint) of the Safari TLS/HTTP2 fingerprint of WebKit sessions: the 'tls' extra (curl_cffi)."""
    from lds.devicelab import tls

    ok = tls_proxy.available()
    if ok and not tls_proxy.supports(tls.NEWEST):  # an older curl_cffi: the newer Safari rows are UNSUPPORTED
        return "warning", f"WebKit Device Lab sessions: {tls.NO_TARGET.format(target=tls.NEWEST)}", tls.UPGRADE
    if ok:
        sends = "curl-impersonate's model of the snapshot's Safari TLS/HTTP2"
        return "ok", f"curl_cffi: WebKit Device Lab sessions send {sends}", None
    why = "without it their TLS fingerprint row is UNSUPPORTED"
    return "missing", f"WebKit Device Lab sessions {tls.NEEDS}: {why}", tls.HINT


# Where Chromium (non-branded: chromium) and Google Chrome read platform policies on Linux
POLICY_DIRS = tuple(Path(d) / k for d in ("/etc/chromium/policies", "/etc/opt/chrome/policies")
                    for k in ("managed", "recommended"))  # fmt: skip
POLICY_PREFIXES = ("Proxy", "DnsOverHttps", "WebRtc")


def policy_check(locked: bool, dirs: tuple[Path, ...] = POLICY_DIRS) -> tuple[str, str, str | None]:
    """(status, message, hint) of host Chromium policies that change a profile's proxy, DoH or WebRTC: a managed
    ProxyMode=direct sends every profile in process isolation straight from this host's IP. `locked`: the default
    build lists proxy_locked (--lds-proxy-locked keeps the profile's own settings)."""
    found = []
    for d in dirs:
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                keys = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                found.append(f"{f} (unreadable: {e})")
                continue
            hit = sorted(k for k in keys if k.startswith(POLICY_PREFIXES)) if isinstance(keys, dict) else []
            found += [f"{f}: {', '.join(hit)}"] if hit else []
    if not found:
        return "ok", "no host Chromium policy sets Proxy*, DnsOverHttps* or WebRtc*", None
    if locked:  # --lds-proxy-locked goes to gateway profiles only
        return (
            "warning",
            "host Chromium policies set " + "; ".join(found) + ": proxy and SSH profiles keep their own settings "
            "(proxy_locked); profiles without a network and builds without proxy_locked follow these policies",
            "remove these policies so profiles without a network keep their own WebRTC and DNS-over-HTTPS settings",
        )
    return (
        "warning",
        "host Chromium policies override profiles' proxy, DNS-over-HTTPS or WebRTC settings: " + "; ".join(found),
        "remove these policies, or use an LDS build with the proxy_locked feature (--lds-proxy-locked)",
    )


def font_manifest_check(profiles_dir: Path, library: Path) -> tuple[str, str, str | None]:
    """(status, message, hint) of the font faces profiles pin: each <profile>/fonts-manifest.json (written at
    launch) against the font library's files now, by SHA-256."""
    from lds.devicelab.fonts import digests
    from lds.runtime.browser.emulation import FONT_MANIFEST

    manifests = sorted(profiles_dir.glob(f"*/{FONT_MANIFEST}"))
    if not manifests:
        return "ok", "no profile pins the device's font faces", None
    have = digests(library)  # the files now (FontLibrary.hashes() caches)
    pinned, changed = 0, []
    for manifest in manifests:
        try:
            faces = json.loads(manifest.read_text(encoding="utf-8"))["faces"]
            gone = sorted(str(f["postscript_name"]) for f in faces if f["sha256"] not in have)
        except (OSError, ValueError, KeyError, TypeError) as e:
            changed.append(f"{manifest.parent.name} (unreadable manifest: {e})")
            continue
        pinned += 1
        if gone:
            more = f" and {len(gone) - 5} more" if len(gone) > 5 else ""
            changed.append(f"{manifest.parent.name}: {', '.join(gone[:5])}{more}")
    if changed:
        return (
            "warning",
            "font faces changed since the check (no longer in the font library byte for byte): " + "; ".join(changed),
            "upload the device's font files to the font library again, or check the profile again in Device Lab; "
            "until then its next start leaves these faces out",
        )
    return "ok", f"the font faces {pinned} profile(s) pin are in the font library byte for byte", None


def same_timezone(a: str | None, b: str | None) -> bool:
    """ICU reports canonical legacy ids (Asia/Kolkata -> Asia/Calcutta): compare offsets over a year."""
    if a == b:
        return True
    if not a or not b:
        return False
    from datetime import datetime
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    a, b = ICU_LEGACY.get(a, a), ICU_LEGACY.get(b, b)
    if a == b:
        return True
    try:
        za, zb = ZoneInfo(a), ZoneInfo(b)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    probes = [datetime(2026, m, 15, 12) for m in range(1, 13)]
    return all(p.replace(tzinfo=za).utcoffset() == p.replace(tzinfo=zb).utcoffset() for p in probes)


def same_zone_name(a: str | None, b: str | None) -> bool:
    """The same zone by name (ICU's legacy ids folded): what sites compare between the browser and the IP location.
    Europe/Prague and Europe/Berlin keep the same offsets all year and are still two zones (same_timezone says equal
    for applied vs requested, where ICU may report another id of the same zone)."""
    if not a or not b:
        return False
    return ICU_LEGACY.get(a, a) == ICU_LEGACY.get(b, b)


NATIVE_OUTPUT = "NATIVE"  # noise mode device: the browser's own output


def _check(observed: Any, expected: Any, status_if_set: str, same: Any = None) -> dict[str, Any]:
    if expected is None:
        return {"expected": None, "observed": observed, "result": "not_configured"}
    ok = same(observed, expected) if same else observed == expected
    return {
        "expected": expected,
        "observed": observed,
        "result": "unverified" if ok is None else "match" if ok else "mismatch",  # None: nothing to compare
        "mechanism": status_if_set,
    }


def analyze(
    env: BrowserEnvironmentConfig,
    params: dict[str, str],
    r: dict[str, Any],
    baseline: dict[str, Any] | None = None,
    automation: bool = False,
    stealth: bool = False,
) -> dict[str, Any]:
    """`baseline`: noise_baseline() of this profile's last report, for the noise row; `automation`: the run has the
    CDP relay (the runtime's cdp_relay); `stealth`: in stealth mode (its automation_stealth, patch 0063)."""
    nav, scr, intl, inp = (r.get(k) or {} for k in ("navigator", "screen", "intl", "input"))
    checks: dict[str, Any] = {
        "user_agent": _check(nav.get("userAgent"), env.user_agent, params.get("user_agent", "")),
        "languages": _check(nav.get("languages"), env.languages, params.get("languages", "")),
        "timezone": _check(intl.get("timeZone"), env.timezone, params.get("timezone", ""), same_timezone),
        "locale": _check(intl.get("locale"), env.locale, params.get("locale", "")),
        "hardware_concurrency": _check(
            nav.get("hardwareConcurrency"), env.hardware_concurrency, params.get("hardware_concurrency", "")
        ),
        "device_memory": _check(nav.get("deviceMemory"), env.device_memory, params.get("device_memory", "")),
        "platform": _check(nav.get("platform"), env.platform, params.get("platform", "")),
        "device_scale_factor": _check(
            scr.get("devicePixelRatio"), env.device_scale_factor, params.get("device_scale_factor", "")
        ),
        "touch": _check(
            inp.get("touchEvents"),
            env.touch if env.touch is not None else (True if env.mobile else None),
            params.get("touch", ""),
        ),
    }
    if env.screen:
        checks["screen"] = _check(
            [scr.get("width"), scr.get("height")], [env.screen.width, env.screen.height], params.get("screen", "")
        )
    if env.viewport:
        checks["viewport"] = _check(
            [scr.get("innerWidth"), scr.get("innerHeight")],
            [env.viewport.width, env.viewport.height],
            params.get("viewport", ""),
        )
    if env.color_depth:
        checks["color_depth"] = _check(scr.get("colorDepth"), env.color_depth, params.get("color_depth", ""))
    checks.update(_device_checks(env, params, r))
    checks.update(_identity_checks(env, params, r))
    checks.update(_privacy_checks(env, params, r))
    checks["noise"] = _noise_check(env, params, r, baseline or {})
    _accuracy(env, checks)
    # LDS's own control pipe is not automation; an automation channel (cdp_enabled) is announced as the WebDriver
    # specification requires
    checks["webdriver"] = _check(
        nav.get("webdriver"),
        automation and not stealth,
        "NATIVE (automation stealth: stock --disable-blink-features=AutomationControlled with the channel)"
        if stealth
        else "NATIVE (automation on: navigator.webdriver as the WebDriver specification requires)"
        if automation
        else "NATIVE (stock --disable-blink-features=AutomationControlled: no automation channel)",
    )
    # the project's opt-in, said in every report: the runtime passed --lds-automation-stealth (patch 0063)
    checks["automation_stealth"] = _check(
        stealth,
        True if stealth else None,
        "PATCHED (patch 0063, --lds-automation-stealth: the V8 inspector runs no page code for the automation client)",
    )
    if chrome_ranges.target_os(env) == "android":  # as Chrome on Android
        checks["pdf_viewer"] = _check(
            nav.get("pdfViewerEnabled"), False, "NATIVE (Chromium pref plugins.always_open_pdf_externally)"
        )
    headers = r.get("http_headers") or {}
    primary = (headers.get("accept-language") or "").split(",")[0].split(";")[0].strip()
    consistency = {
        "ua_header_matches_navigator": bool(headers.get("user-agent"))
        and headers.get("user-agent") == nav.get("userAgent"),
        "accept_language_primary": bool(primary) and primary.casefold() == (nav.get("languages") or [""])[0].casefold(),
    }
    uad = nav.get("userAgentData") or {}
    ua = nav.get("userAgent") or ""
    if uad:
        consistency["uach_mobile_matches_ua"] = bool(uad.get("mobile")) == ("Mobile" in ua)
    candidates = (r.get("webrtc") or {}).get("candidates") or []
    storage = r.get("storage") or {}
    return {
        "checks": checks,
        "consistency": consistency,
        "realism": realism(env, r),
        "webrtc": {
            "candidates": len(candidates),
            "exposed_addresses": webrtc_addresses(r.get("webrtc") or {}),
            "udp_candidates": sum(1 for c in candidates if c.get("protocol") == "udp"),
        },
        "storage_persisted": storage.get("localStoragePrevious") is not None,
        "mismatches": [k for k, v in checks.items() if v.get("result") == "mismatch"],
    }


# Rows named after what they check rather than their environment key.
CHECK_KEYS = {
    "webgl2": "webgl_caps",
    "webgl_extensions": "webgl_caps",
    "webgl2_extensions": "webgl_caps",
    "webgl_limits": "webgl_caps",
    "webgpu_identity": "webgl_identity",
}


def _accuracy(env: BrowserEnvironmentConfig, checks: dict[str, Any]) -> None:
    """Each device-surface row with a working mechanism states its accuracy (lds.services.accuracy)."""
    mode = env.webgl_identity.mode if env.webgl_identity else None
    for name, c in checks.items():
        a = accuracy.of(CHECK_KEYS.get(name, name), c.get("mechanism") or "", identity=mode, noise=env.noise)
        if a and c.get("result") != "not_configured":
            c["accuracy"] = a


def _raddr(raw: str) -> str | None:
    """The related address of a candidate line (`raddr <ip>`), for browsers that do not expose relatedAddress."""
    parts = raw.split()
    return parts[parts.index("raddr") + 1] if "raddr" in parts[:-1] else None


def webrtc_addresses(webrtc: dict[str, Any]) -> builtins.list[dict[str, Any]]:
    """Every IP address the page learned from WebRTC: candidate addresses, their related addresses (raddr: the
    local base of a srflx/relay candidate) and the addresses of ICE errors (the local hostCandidate that tried and
    the server's address). mDNS names and the 0.0.0.0/:: placeholders hide nothing and are left out."""
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def add(addr: Any, source: str, kind: Any) -> None:
        addr = str(addr or "").strip()
        if addr.startswith("["):  # "[ipv6]:port" (hostCandidate)
            addr = addr[1:].split("]", 1)[0]
        elif addr.count(":") == 1:  # "ipv4:port"
            addr = addr.split(":", 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return  # empty, or an mDNS .local name
        if ip.is_unspecified:
            return
        found.setdefault((str(ip), source), {"type": kind, "address": str(ip), "private": ip.is_private,
                                             "source": source})  # fmt: skip

    for c in webrtc.get("candidates") or []:
        add(c.get("address"), "candidate", c.get("type"))
        add(c.get("relatedAddress") or _raddr(str(c.get("raw") or "")), "raddr", c.get("type"))
    for e in webrtc.get("errors") or []:
        add(e.get("hostCandidate"), "ice_error_local", "error")
        add(e.get("address"), "ice_error", "error")
    return list(found.values())


def _family(addr: str) -> int | None:
    try:
        return ipaddress.ip_address(addr).version
    except ValueError:
        return None


def srflx_check(webrtc: dict[str, Any], exits: set[str], relay: str | None) -> dict[str, Any]:
    """The addresses a STUN server saw (srflx) against the exits sites see over HTTP (IPv4 and, with the IPv6 check,
    IPv6): checkers compare them, and another address means UDP leaves another way. A srflx of a family no HTTP check
    covered stays unverified. `relay`: the runtime's UDP relay mode, for the note."""
    seen = sorted({str(c.get("address")) for c in webrtc.get("candidates") or [] if c.get("type") == "srflx"})
    row: dict[str, Any] = {"expected": sorted(exits) or None, "observed": seen or None, "mechanism": "NATIVE"}
    if not seen:
        why = "no srflx candidate: no STUN server answered (none set, or no UDP leaves the profile)"
        if relay == "resolve_only":
            why = "no srflx candidate: the proxy carries no UDP, so the relay sends none (resolve only)"
        elif relay == "web_ports":
            why = "no srflx candidate: the proxy relays UDP only to ports 80/443, and STUN servers use others"
        return {**row, "result": "info", "note": why}
    if not exits:
        return {**row, "result": "unverified", "note": "no exit IP to compare with: set an IP check URL"}
    addresses = {ipaddress.ip_address(e) for e in exits if _family(e)}
    other = [a for a in seen if not _family(a) or ipaddress.ip_address(a) not in addresses]
    if not other:
        return {**row, "result": "match", "note": "STUN sees the same addresses as sites over HTTP"}
    families = {_family(e) for e in exits}
    if not any(_family(a) in families for a in other):
        note = "STUN sees an address of a family no IP check covered: set an IPv6 check URL to compare"
        return {**row, "result": "unverified", "note": note}
    note = "STUN sees another address than sites over HTTP: checkers flag a proxy or a leak"
    if relay == "relay":
        note += " (the proxy's UDP exit differs from its TCP exit)"
    return {**row, "result": "mismatch", "note": note}


def _webgl_limits(caps: dict[str, Any]) -> dict[str, Any]:
    """Show disagreement across contexts or viewport axes instead of hiding the smaller limit."""
    values: dict[str, set[int]] = {}
    for ctx in (caps.get("webgl"), caps.get("webgl2")):
        for name, v in ((ctx or {}).get("limits") or {}).items():
            for x in v if isinstance(v, list) else [v]:
                if type(x) is int:
                    values.setdefault(name, set()).add(x)
    return {k: min(v) if len(v) == 1 else sorted(v) for k, v in values.items()}


def _limits_match(observed: dict[str, Any], expected: dict[str, int]) -> bool | None:
    """Exact, as a clamp gives min(host, target): a lower value means the host is below the target."""
    if any(v is not None and v != expected[k] for k, v in observed.items()):
        return False
    return None if None in observed.values() else True


def _font_key(name: str) -> str:
    return "".join(name.split()).casefold()  # fontconfig compares family names ignoring case and blanks


def _fonts_match(env: BrowserEnvironmentConfig, r: dict[str, Any]) -> Any:
    """What pages should see of the font set: Local Font Access lists the first fontconfig family name of each
    allowed font (a requested name may be a second one, e.g. "X Light" of "X,X Light"); a width probe finds any name
    among its candidates. Without the profile's fontconfig list (r["fontconfig"]) the requested names are used."""
    assert env.fonts is not None
    f, fc = r.get("fonts") or {}, r.get("fontconfig")
    key = str.casefold if emulation.font_platform(env) in ("mac", "win") else _font_key
    aliased = {key(a): key(t) for a, t in env.fonts.aliases.items()}
    wanted = {key(x) for x in env.fonts.families}
    fonts = [[key(n) for n in names] for names in fc] if fc else [[w] for w in wanted]
    # an alias renders as its target, so a page sees it wherever the target font is found
    fonts = [[*names, *(a for a, t in aliased.items() if t in names)] for names in fonts]
    if emulation.font_platform(env) == "win":  # the launch takes their files' other names too where a file has them
        from lds.services.font_presets import windows_names  # not at the top: it imports the runtime

        others = {key(x) for x in windows_names(env.fonts.families)}
        wanted |= others & {n for names in fonts for n in names}
    allowed = [names for names in fonts if wanted & set(names)]
    names = {n for font in allowed for n in font}
    optional: set[str] = set()
    if f.get("method") == "local_font_access":
        # local_alias_rules prepends a visible alias onto a hidden substitute's regular face for local()
        # while keeping its PostScript name deleted, so queryLocalFonts() still skips the face.
        local = {key(a) for a in env.fonts.local_aliases}
        visible = {
            t
            if font[0] in local and (t := aliased.get(font[0])) is not None and t not in wanted and t in font[1:]
            else font[0]
            for font in allowed
        }
        # a substitute the set does not name (an alias's target): unlisted with patch 0037's hidden_substitutes_listed
        optional = visible - wanted
        visible -= {key(x) for x in emulation.unlisted_families(env)}  # patch 0197: usable by name, not in the list
    else:
        visible = names & {key(c) for c in f.get("candidates") or []}
    # CoreText's hidden faces (".SF Hebrew": a Mac identity's set where the build draws them) are no family a page
    # finds: the build refuses a name beginning with a dot (Chromium 0122, WebKit 0085), as Chrome and Safari
    visible = {n for n in visible if not n.startswith(".")}

    def same(o: list[str] | None, _e: Any) -> bool | None:
        if o is None or not visible:
            return None  # no observation, or a probe whose candidates include none of the families
        seen = {key(x) for x in o}
        if env.fonts is not None and env.fonts.android:  # local() also finds full names fonts.xml does not give
            return wanted <= names and seen >= visible - optional
        return wanted <= names and visible - optional <= seen <= visible

    return same


def _device_checks(env: BrowserEnvironmentConfig, params: dict[str, str], r: dict[str, Any]) -> dict[str, Any]:
    """Rows for the device parameters (WebGL caps, fonts, audio output, CPU throttling), only when configured.
    A row without an observation (step failed, nothing to probe) is "unverified", never "match"."""
    checks: dict[str, Any] = {}
    if env.webgl_caps:
        caps, wc, mech = env.webgl_caps, r.get("webgl_caps"), params.get("webgl_caps", "")
        webgl2 = None
        if isinstance(wc, dict) and "webgl2" in wc:
            webgl2 = bool(wc["webgl2"]) or bool((wc.get("offscreen") or {}).get("webgl2"))
        checks["webgl2"] = _check(webgl2, caps.webgl2, mech, lambda o, e: None if o is None else o == e)
        for name, allowed, ctx in (
            ("webgl_extensions", caps.ext1, "webgl"),
            ("webgl2_extensions", caps.ext2, "webgl2"),
        ):
            if allowed is not None and (ctx == "webgl" or caps.webgl2):  # an allow-list only removes extensions
                found = ((wc or {}).get(ctx) or {}).get("extensions")
                checks[name] = _check(
                    sorted(found) if found is not None else None,
                    sorted(allowed),
                    mech,
                    lambda o, e: None if o is None else set(o) <= set(e),
                )
        if caps.limits:
            limits = _webgl_limits(wc or {})
            checks["webgl_limits"] = _check({k: limits.get(k) for k in caps.limits}, caps.limits, mech, _limits_match)
    if env.fonts:
        checks["fonts"] = _check(
            (r.get("fonts") or {}).get("families"),
            sorted(env.fonts.families),
            params.get("fonts", ""),
            _fonts_match(env, r),
        )
    if env.audio_output:
        a = r.get("audio") or {}
        checks["audio_output"] = _check(
            [a.get("sampleRate"), a.get("maxChannelCount")],
            [env.audio_output.sample_rate, env.audio_output.channels],
            params.get("audio_output", ""),
        )
    if env.cpu_throttling_rate:
        em = r.get("emulation") or {}
        applied = "cpu_throttling" in (em.get("native") or [])
        # the runtime's evidence (patch 0070's switch with the profile's rate); Device Lab measures the slowdown itself
        checks["cpu_throttling_rate"] = _check(
            em.get("cpu_throttling_rate") if applied else None,
            env.cpu_throttling_rate,
            params.get("cpu_throttling_rate", ""),
        )
    return checks


def _identity_checks(env: BrowserEnvironmentConfig, params: dict[str, str], r: dict[str, Any]) -> dict[str, Any]:
    """GPU identity (patch 0006): the strings pages are told, or WEBGL_debug_renderer_info gone when masked."""
    ident, mech = env.webgl_identity, params.get("webgl_identity", "")
    if ident is None or ident.mode == "host":
        return {}
    w = r.get("webgl") or {}
    if ident.mode == "masked" and not ident.unmasked_renderer:  # no bucket here; a bucket's strings are compared below
        hidden = w.get("debugRendererInfo") is False and w.get("unmaskedRenderer") is None
        seen = None if not w.get("available") else "masked" if hidden else w.get("unmaskedRenderer")
        return {"webgl_identity": _check(seen, "masked", mech, _equal)}
    out: dict[str, Any] = {}
    want = {"vendor": ident.vendor, "renderer": ident.renderer}
    want |= {"unmaskedVendor": ident.unmasked_vendor, "unmaskedRenderer": ident.unmasked_renderer}
    sources = (
        ("webgl_identity", w, want),
        (
            "webgpu_identity",
            r.get("webgpu") or {},
            ident.webgpu.model_dump() if ident.webgpu and env.webgpu != "disabled" else {},
        ),
    )
    for name, seen_in, wanted in sources:
        wanted = {k: v for k, v in wanted.items() if v is not None}
        if wanted:  # an observation is needed: no WebGL / WebGPU adapter here leaves the row unverified
            seen = {k: seen_in.get(k) for k in wanted} if seen_in.get("available") else None
            out[name] = _check(seen, wanted, mech, _equal)
    return out


def _privacy_checks(env: BrowserEnvironmentConfig, params: dict[str, str], r: dict[str, Any]) -> dict[str, Any]:
    """Tracking protection as the page sees it, only for what the profile turns on. No observation: unverified."""
    seen, gpu, headers = r.get("privacy"), r.get("webgpu"), r.get("http_headers")
    p = seen or {}
    out: dict[str, Any] = {}
    if env.webrtc_policy == "off":  # the interface is gone (patch 0009); diag's WebRTC step then fails
        out["webrtc_off"] = _check(p.get("rtcPeerConnection"), "undefined", params.get("webrtc_policy", ""), _equal)
    if env.battery == "fixed":  # plugged in and charged (patch 0009)
        want, b = {"charging": True, "level": 1, "chargingTime": 0}, p.get("battery")
        out["battery"] = _check({k: b.get(k) for k in want} if b else None, want, params.get("battery", ""), _equal)
    if env.webgpu == "disabled":  # requestAdapter() resolves null
        out["webgpu"] = _check(gpu.get("available") if gpu else None, False, params.get("webgpu", ""), _equal)
    if env.netinfo == "4g":
        out["netinfo"] = _check(p.get("effectiveType"), "4g", params.get("netinfo", ""), _equal)
    for key, name, header, on, value in (
        ("global_privacy_control", "globalPrivacyControl", "sec-gpc", emulation.sends_gpc(env) or None, True),
        ("do_not_track", "doNotTrack", "dnt", env.do_not_track, "1"),
    ):
        if on is None:  # GPC off and DNT not managed change nothing
            continue
        expected = {"navigator": value if on else None, "header": "1" if on else None}
        got = None if seen is None or headers is None else {"navigator": p.get(name), "header": headers.get(header)}
        out[key] = _check(got, expected, params.get(key, ""), _equal)
    return out


def _equal(observed: Any, expected: Any) -> bool | None:
    return None if observed is None else bool(observed == expected)


def noise_key(build: Any, env: BrowserEnvironmentConfig) -> list[Any]:
    """What canvas and audio output depend on (spec L9): the build's binary, the noise mode and seed, the fonts."""
    # the binary's own hash (cached), not the manifest's: equal for a verified build, new for a swapped binary
    sha = discovery.binary_sha256(Path(build.path)) if build and discovery.lds_patch_info(Path(build.path)) else None
    fonts = env.fonts.model_dump(mode="json") if env.fonts else None
    if fonts:
        del fonts["auto_substitute"]  # the resolved aliases determine which fonts render
        del fonts["unlisted"]  # only what queryLocalFonts() lists
        # Keep existing baselines for profiles without these settings. An empty Android probe differs
        # from no probe, since it excludes the measured weight aliases.
        if fonts["android_probe"] is None:
            del fonts["android_probe"]
        for empty in (
            "faces",
            "fallback",
            "library_only",
            "local_aliases",
            "windows_suffix_exclusions",
            "android_emoji_3d",
        ):
            if not fonts[empty]:
                del fonts[empty]
    ident = [build.version, sha or build.path] if build else None
    return [ident, env.noise, env.noise_seed if env.noise == "profile" else None, fonts]


def noise_baseline(key: list[Any], last: dict[str, Any] | None) -> dict[str, Any]:
    """The values the noise row compares with: the last report's, when it had the same noise_key(). Device output
    changes with the build or GPU driver (spec L9), so another build is not compared."""
    if not last or last.get("values") is None:
        return {"values": None, "note": "first report with this build and noise setting: nothing to compare yet"}
    if last.get("key") == key:
        return {"values": last["values"], "note": "compared with the last report of this profile"}
    if (last.get("key") or [None])[0] != key[0]:
        return {"values": None, "note": "the browser build changed: canvas and audio output change with it"}
    return {"values": None, "note": "the noise mode, seed or font set changed since the last report"}


def _noise_check(
    env: BrowserEnvironmentConfig, params: dict[str, str], r: dict[str, Any], baseline: dict[str, Any]
) -> dict[str, Any]:
    """Noise is static: the canvas hash and offline-audio sum repeat within the page and equal the
    baseline ('stable', not 'match': a page cannot tell noise from the device's own output, so equal values show
    only that the output is static). Without a baseline it stays unverified."""
    cv = r.get("canvas") or {}
    seen = {"canvas": cv.get("hash"), "audio": cv.get("audioSum")} if cv.get("hash") else None
    stable = cv.get("stableWithinPage") is not False and cv.get("audioStableWithinPage") is not False
    before = baseline.get("values")

    def same(o: Any, _e: Any) -> bool | None:
        if o is None:
            return None
        return False if not stable else None if before is None else bool(o == before)

    mech = params.get("noise", "") if env.noise == "profile" else NATIVE_OUTPUT
    note = baseline.get("note", "") if stable else "the values changed within the page"
    out = _check(seen, env.noise, mech, same)
    out["result"] = "stable" if out["result"] == "match" else out["result"]
    return {**out, "note": note, "stable_within_page": stable}


# WebGL renderer strings Chrome reports per OS (ANGLE backends): what a real device of that OS shows.
WEBGL_OS_MARKERS = {
    "windows": ("Direct3D", "D3D11", "D3D9"),
    "macos": ("Metal", "Apple", "OpenGL Engine"),
    "linux": ("OpenGL", "Vulkan", "Mesa"),
    "chromeos": ("OpenGL", "Vulkan", "Mesa"),
    "android": ("OpenGL ES", "Adreno", "Mali", "PowerVR", "Vulkan"),
}


def realism(env: BrowserEnvironmentConfig, r: dict[str, Any]) -> dict[str, Any]:
    """What a fingerprinting test would see that a real device of the profile's OS would not show.

    LDS does not replace these values (GPU and driver strings, codecs and audio processing are those of this
    machine and build; it can only restrict WebGL capabilities and set the audio output format); the notes say
    what to change instead: a machine with a GPU, the LDS Chromium build, an audio device."""
    from lds.services.chrome_ranges import target_os

    os_name = target_os(env)
    notes: builtins.list[dict[str, str]] = []
    webgl = r.get("webgl") or {}
    renderer = str(webgl.get("unmaskedRenderer") or webgl.get("renderer") or "")
    identity = env.webgl_identity.mode if env.webgl_identity else "host"
    if webgl.get("available") is False:
        notes.append({"code": "webgl_unavailable", "message": "no WebGL: almost every real device has it"})
    elif identity == "masked" and not webgl.get("unmaskedRenderer"):
        notes.append(
            {
                "code": "webgl_masked",
                "message": "WEBGL_debug_renderer_info is unavailable (GPU identity masked without a bucket for this "
                "machine): Firefox with resistFingerprinting and Tor Browser users look like this; few Chrome users do",
            }
        )
    elif renderer:
        if identity == "device" or identity == "masked":  # a bucket's strings are reported the same way
            soft = env.webgl == "swiftshader"  # the resolved backend: software rendering behind the reported GPU
            notes.append(
                {
                    "code": "webgl_identity_reported",
                    "message": f"the GPU strings ({renderer}) are reported by the LDS patch"
                    + (
                        "; the limits and extensions are the bucket's, lowered from this machine's"
                        if identity == "masked"
                        else ""
                    )
                    + (
                        "; WebGL renders in software (SwiftShader), which a page that renders can compare; on a build "
                        "with webgl_identity_caveat failIfMajorPerformanceCaveat succeeds there too"
                        if soft
                        else "; rendering and precision are this machine's GPU, which a page that renders can compare"
                    ),
                }
            )
        elif "SwiftShader" in renderer or "llvmpipe" in renderer:
            notes.append(
                {
                    "code": "webgl_software",
                    "message": f"WebGL renders in software ({renderer}); real devices report their GPU — run the "
                    "profile on a machine with a GPU",
                }
            )
        markers = WEBGL_OS_MARKERS.get(os_name or "")
        if markers and not any(m in renderer for m in markers):
            notes.append(
                {
                    "code": "webgl_os_mismatch",
                    "message": f"the WebGL renderer ({renderer}) is not one a {os_name} device reports "
                    f"(expected {', '.join(markers)}): the GPU is this machine's",
                }
            )
    codecs = r.get("codecs") or {}
    if codecs and not (codecs.get("h264", {}).get("mse") and codecs.get("aac", {}).get("mse")):
        notes.append(
            {
                "code": "codecs_not_chrome",
                "message": "H.264/AAC are not supported: Google Chrome plays them; use the LDS Chromium build "
                "(proprietary codecs) or Google Chrome",
            }
        )
    audio = r.get("audio") or {}
    if audio.get("available") and audio.get("sampleRate") not in (44100, 48000):
        notes.append(
            {
                "code": "audio_sample_rate",
                "message": f"AudioContext runs at {audio.get('sampleRate')} Hz; real devices use 44100 or 48000",
            }
        )
    if audio.get("available") and audio.get("maxChannelCount") == 1 and os_name not in {"android", "ios"}:
        notes.append(
            {
                "code": "audio_channels",
                "message": "the audio output is mono (maxChannelCount 1); real computers have stereo or more",
            }
        )
    ua = str((r.get("navigator") or {}).get("userAgent") or "")
    if "HeadlessChrome" in ua:  # headless on a build without patch 0080 (feature headless_ua)
        notes.append(
            {"code": "headless_ua", "message": "the User-Agent contains HeadlessChrome: pages see a headless browser"}
        )
    media = r.get("media") or {}
    kinds = [d.get("kind") for d in media.get("devicesBeforePermission") or []]
    if media and "audiooutput" not in kinds and os_name not in {"android", "ios"}:
        notes.append({"code": "no_audio_output", "message": "no audio output device: real computers have at least one"})
    return {"os": os_name, "notes": notes}


def _answer(probe: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """(body, None) when the page read the endpoint's answer, else (None, why)."""
    if not probe:
        return None, None
    if "body" in probe:
        return (probe["body"], None) if probe.get("status") == 200 else (None, f"answered HTTP {probe.get('status')}")
    if probe.get("reachable"):
        return None, "answered without Access-Control-Allow-Origin, so the page cannot read it"
    return None, f"the page got no answer ({probe.get('error')})"


def _ip_in(body: str, field: str | None) -> str | None:
    for f in dict.fromkeys((field or None, None, "ip")):  # the IP check's field, a bare IP, or JSON "ip"
        with contextlib.suppress(LdsError):
            return str(parse_ip(body, f)["ip"])
    return None


def _resolvers(body: str) -> builtins.list[str] | None:
    """A beacon's answer: a JSON list (or {"resolvers": [...]}) of IPs or of objects with an "ip"."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    items = data.get("resolvers") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None
    ips = [str(x.get("ip") if isinstance(x, dict) else x) for x in items]
    return [ip for ip in dict.fromkeys(ips) if _is_ip(ip)]


def network_checks(
    probes: dict[str, Any],
    *,
    ip_field: str | None,
    last: dict[str, Any] | None,
    geoip: Any,
    page_tz: str | None,
    tz_mechanism: str,
    dns_name: str | None = None,
    net_kind: str | None = None,
    expected_ipv4: str | None = None,
    expected_ipv6: str | None = None,
) -> dict[str, Any]:
    """What sites see of the profile's network, from the page's own requests through it (diag.js `network`).

    `probes`: the page's answers by endpoint (ip, ip6, geo, dns); `last`: summary of the network's last check;
    `geoip`: ip -> location from the local GeoIP database, or None; `net_kind`: the profile network's kind, None
    without a network. The routing is real, so the mechanism of the
    address rows is NATIVE; the timezone row carries the timezone's own mechanism."""
    last_ip = (last or {}).get("ip")
    body, why = _answer(probes.get("ip"))
    geo_body, geo_why = _answer(probes.get("geo"))
    service_geo = None
    if geo_body is not None:
        with contextlib.suppress(ValueError, AttributeError, TypeError):
            service_geo = parse_geo(json.loads(geo_body))
    seen = _ip_in(body, ip_field) if body is not None else None
    if body is not None and seen is None:
        why = f"the answer is not an IP: {body[:80]!r}"
    if seen is None and geo_body is not None:
        if service_geo and _is_ip(str(service_geo.get("ip"))):
            seen = str(service_geo["ip"])
        else:
            geo_why = f"the geolocation service's answer has no IP: {geo_body[:80]!r}"

    configured_exit = expected_ipv6 if seen and ":" in seen else expected_ipv4
    exit_ip = configured_exit or last_ip

    def where(ip: str | None) -> tuple[dict[str, Any] | None, str | None]:
        if not ip:
            return None, None
        if geoip is not None and (g := geoip(ip)) and g.get("found"):
            return g, "GeoIP database"
        if service_geo and service_geo.get("ip") == ip:
            return service_geo, "geolocation service, through the profile's network"
        if last and ip == last_ip and last.get("country_code"):
            return last, "the network's last check (same exit IP)"
        return None, None

    rows: dict[str, Any] = {}
    nat = {"mechanism": "NATIVE"}  # real routing, nothing emulated
    if "ip" not in probes and "geo" not in probes:
        rows["egress_ip"] = {"expected": exit_ip, "observed": None, "result": "not_configured", **nat}
    else:
        if seen is None:
            result, note = "unverified", why or geo_why
        elif exit_ip is None:
            if net_kind is None:
                note = "the profile has no network: this is the host's own address"
            elif net_kind in {"wireguard", "openvpn"}:
                note = "the network check skips tunnels, so there is no exit IP: compare with the tunnel's server"
            else:
                note = "no exit IP to compare with: run the network's check with an IP check URL"
            result = "unverified"
        elif configured_exit:
            result = "match" if ipaddress.ip_address(seen) == ipaddress.ip_address(configured_exit) else "mismatch"
            note = "compared with the network's configured exit address"
        elif seen == exit_ip:
            result, note = "match", "the address sites see is the network's exit"
        else:
            result, note = "mismatch", "not the exit of the network's last check: the exit changed or traffic "
            note += "takes another route"
        rows["egress_ip"] = {"expected": exit_ip, "observed": seen, "result": result, "note": note, **nat}

    exit_geo, _ = where(seen or exit_ip)
    exit_country = (exit_geo or {}).get("country_code")

    def place(ip: str) -> bool | None:
        """Same exit, or the exit's country: True; another country: False; unknown: None."""
        if ip in {seen, exit_ip}:
            return True
        country = (where(ip)[0] or {}).get("country_code")
        return None if not country or not exit_country else country == exit_country

    if "ip6" not in probes:
        rows["egress_ipv6"] = {"expected": expected_ipv6, "observed": None, "result": "not_configured", **nat}
    else:
        body6, why6 = _answer(probes["ip6"])
        seen6 = _ip_in(body6, ip_field) if body6 is not None else None
        # no route only when the request got no answer at all: any HTTP status proves an IPv6 path exists
        if probes["ip6"].get("reachable") is False and seen is not None:
            if expected_ipv6:
                result, note = "mismatch", "the IPv6 endpoint is unreachable with an IPv6 exit configured"
            else:
                result, note = "match", "no IPv6 route from the page (the IP check answered): sites see only the exit"
        elif seen6 is None:
            result, note = "unverified", why6 or f"the answer is not an IP: {(body6 or '')[:80]!r}"
        elif ":" not in seen6:
            result, note = "unverified", "the endpoint answered over IPv4: use an IPv6-only endpoint"
        elif expected_ipv6:
            result = "match" if ipaddress.ip_address(seen6) == ipaddress.ip_address(expected_ipv6) else "mismatch"
            note = "compared with the network's configured IPv6 exit address"
        else:
            same = place(seen6)
            result = {True: "match", False: "mismatch", None: "unverified"}[same]
            note = {
                True: "the exit's IPv6 address, or one in the exit's country",
                False: "an IPv6 exit in another country than the exit: IPv6 takes another route",
                None: "an IPv6 address other than the exit; set a GeoIP database to compare their locations",
            }[same]
        rows["egress_ipv6"] = {
            "expected": expected_ipv6 or seen or exit_ip,
            "observed": seen6,
            "result": result,
            "note": note,
            **nat,
        }

    if "dns" not in probes:
        rows["dns"] = {"expected": None, "observed": None, "result": "not_configured", **nat}
    else:
        body_d, why_d = _answer(probes["dns"])
        found = _resolvers(body_d) if body_d is not None else None
        observed = None
        if found is None:
            result, note = "unverified", why_d or f"not a JSON list of resolvers: {(body_d or '')[:80]!r}"
        elif not found:
            result, note = "unverified", "the beacon saw no resolver ask for the name"
        else:
            verdicts = [place(ip) for ip in found]
            observed = [{"ip": ip, "country_code": (where(ip)[0] or {}).get("country_code")} for ip in found]
            if False in verdicts:
                result, note = "mismatch", "resolvers outside the exit's country: sites comparing DNS with the IP see "
                note += "another location (DNS leak)"
            elif None in verdicts:
                result, note = "unverified", "set a GeoIP database to compare the resolvers' location with the exit's"
            else:
                result, note = "match", "the resolvers are at the exit or in its country"
        rows["dns"] = {"expected": exit_country, "observed": observed, "result": result, "note": note, **nat}
        rows["dns"]["name"] = dns_name

    if seen:
        g, source = where(seen)
    else:  # the page's own exit is not observed: the last check is the best known
        g, source = (last, "the network's last check (the page's exit is not checked)") if last else (None, None)
    tz = (g or {}).get("timezone")
    rows["timezone_vs_egress"] = _check(
        page_tz, tz, tz_mechanism, lambda o, e: None if o is None else same_zone_name(o, e)
    )
    rows["timezone_vs_egress"]["note"] = (
        f"exit location from {source}"
        if tz
        else "the exit's timezone is unknown: set an IP check URL with a GeoIP database or a geolocation service"
    )
    return rows


def tcp_syn_row(
    effective: dict[str, Any] | None, mechanism: str, host: str = "linux", net_kind: str | None = None
) -> dict[str, Any]:
    """The TCP SYN LDS sets for the running profile (lds-helper's report when it prepared the namespace). A page cannot
    read its own SYN, so the row states it rather than observing it: a p0f or JA4T echo seen through the profile
    shows what leaves. `host`: this host's OS (consistency.host_os), `net_kind` the profile's network kind."""
    applied = ((effective or {}).get("namespace") or {}).get("tcp_fingerprint")
    if not applied:
        own = f"this host's {tcpfp.HOST_LABEL.get(host, host)}"
        who = "the proxy server's" if net_kind in tcpfp.PROXY_KINDS else own
        return {
            "expected": None,
            "observed": None,
            "result": "not_configured",
            "mechanism": mechanism or "NONE",
            "note": f"LDS sets no SYN for this profile: sites see {who} SYN",
        }
    note = f"{applied['label']}'s SYN on {applied['interface']} (JA4T {applied['ja4t']} at MSS 1460); not observable "
    note += "from the page: compare with a p0f or JA4T echo"
    return {"expected": applied["p0f"], "observed": None, "result": "unverified", "mechanism": tcpfp.MECHANISM,
            "note": note}  # fmt: skip


class DiagnosticsManager:
    def __init__(self, c: Any) -> None:
        self.c = c

    async def doctor(self) -> dict[str, Any]:
        c = self.c
        builds = [b for b in await c.browsers.list_builds() if b.available]
        checks: builtins.list[dict[str, Any]] = []

        def add(name: str, status: str, message: str, hint: str | None = None, **extra: Any) -> None:
            checks.append({"name": name, "status": status, "message": message, "hint": hint, **extra})

        add("python", "ok", sys.version.split()[0])
        from lds.platform import user

        if user.privileged():
            add("user", "warning", "running as root" if os.name == "posix" else "running as an administrator",
                "run LDS as a regular user; privileged work goes to lds-helper")  # fmt: skip
        else:
            add("user", "ok", user.label())
        if sys.platform == "win32":  # the DACL is the mode
            from lds.platform import windows

            others = windows.others_may_open(str(c.settings.data_dir))
            add("data_dir", "warning" if others else "ok", f"{c.settings.data_dir}: {others or 'private to this user'}",
                "start LDS once more: it makes its data directory private" if others else None)  # fmt: skip
        else:
            mode = c.settings.data_dir.stat().st_mode & 0o777
            add(
                "data_dir",
                "ok" if mode & 0o077 == 0 else "warning",
                f"{c.settings.data_dir} mode {oct(mode)}",
                None if mode & 0o077 == 0 else "chmod 700 the data directory",
            )
        free = shutil.disk_usage(c.settings.data_dir).free // (1 << 20)
        add("disk", "ok" if free > c.settings.min_free_disk_mb else "warning", f"{free} MiB free")
        zone = host_timezone()
        if zone and is_utc(zone):
            add(
                "host_timezone",
                "warning",
                f"this machine's timezone is {zone}: a profile with neither a timezone nor a located exit reports it, "
                "and consumer devices do not report UTC",
                "new profiles take the exit's zone (timezone source network): check their network, or this machine's "
                "exit in Network Center",
            )
        else:
            add("host_timezone", "ok", zone or "unknown (no /etc/localtime link or /etc/timezone)")
        b = await c.browsers.resolve_build(Profile())  # what a profile without a build gets (manifest read now)
        why = discovery.refusal(b.lds_patch) if b else NO_BUILD
        add(
            "chromium",
            "failed" if why else "ok",
            NO_BUILD if b is None else f"default {b.name} {b.version}" + (f": {why}" if why else f" of {len(builds)}"),
            NO_BUILD_HINT if why else None,
            builds=[
                {
                    "name": x.name,
                    "version": x.version,
                    "path": x.path,
                    "patched": not discovery.refusal(x.lds_patch),  # a verified LDS build: the only kind LDS runs
                }
                for x in builds
            ],
        )
        if b and not why:  # as the CLI doctor: LDS never runs an unverified or stock binary, not even to check it
            sb = await sandbox_check(b.path)
            add("chromium_sandbox", sb["status"], sb["message"], sb.get("hint"))
            ctx, desk = c.browsers.launch_context()  # where a session would start now
            add("webgl_host", *gpu.doctor_check(await c.browsers.host_gpu(b, ctx, desk), c.settings.gpu_probe, ctx))
        if builds:
            for x in builds:  # the manifest and binary on disk now, not the row of the last refresh
                info = await asyncio.to_thread(discovery.lds_patch_info, Path(x.path))
                for name, message, hint in discovery.build_warnings(info, c.settings.engine_max_age_days):
                    add(name, "warning", f"{x.name} {x.version}: {message}", hint, path=x.path)
        if report := await asyncio.to_thread(
            discovery.latest_candidate, c.settings.autobuild_state_dir, [x.lds_patch for x in builds]
        ):
            add("chromium_candidate", *discovery.candidate_check(report), report=report)
        for tool, purpose in (
            ("ffmpeg", "virtual cameras"),
            ("wg", "WireGuard"),
            ("openvpn", "OpenVPN"),
            ("nft", "kill switch"),
            ("ip", "network namespaces"),
            ("pulseaudio", "the virtual microphone and audio output format of Chromium builds without patch 0068 only"),
            ("fc-list", "per-profile font sets"),
            ("Xvfb", "headed profiles without a display; without it headless (HeadlessChrome before 0080)"),
        ):
            path = (
                ffmpeg_tool()
                if tool == "ffmpeg"
                else shutil.which(tool)
                or (shutil.which(tool, path="/usr/sbin:/sbin") if tool in {"nft", "ip"} else None)
            )
            add(tool, "ok" if path else "missing", path or f"not installed (needed for {purpose})")
        if sys.platform == "linux" and shutil.which("fc-list"):  # what profiles with this host's identity show
            from lds.devicelab.fonts import installed_families
            from lds.services.font_presets import desktop_fonts_check

            add("fonts", *desktop_fonts_check(await installed_families(c.settings.data_dir / "fonts")))
        add(
            "font_faces",
            *await asyncio.to_thread(font_manifest_check, c.settings.profiles_dir, c.settings.data_dir / "fonts"),
        )
        add(
            "kvm",
            "ok" if Path("/dev/kvm").exists() else "missing",
            "/dev/kvm present" if Path("/dev/kvm").exists() else "no /dev/kvm: Android VM acceleration unavailable",
            None if Path("/dev/kvm").exists() else "enable hardware/nested virtualization",
        )
        add(
            "v4l2loopback",
            "ok" if Path("/dev/v4l2loopback").exists() else "missing",
            "control device present" if Path("/dev/v4l2loopback").exists() else "module not loaded",
            None if Path("/dev/v4l2loopback").exists() else "install v4l2loopback-dkms; lds-helper loads it",
        )
        state, detail = await asyncio.to_thread(webkit.status)  # Safari/iOS verify: the LDS-patched WebKitGTK only
        add(
            "webkit",
            "ok" if state == "ok" else "missing",
            f"LDS-patched WebKitGTK: {detail}" if state == "ok" else detail,
            None if state == "ok" else "build the LDS WebKitGTK prefix: native/webkit/build.sh (its README)",
        )
        add("tls", *tls_check())
        features = (b.lds_patch or {}).get("features", []) if b and not why else []
        add("chromium_policies", *await asyncio.to_thread(policy_check, "proxy_locked" in features))
        if sys.platform == "linux":  # WebKit CPU throttling: an OS quota in a cgroup systemd delegates to LDS
            quota, where = cgroup.status()
            add(
                "cgroup_cpu",
                "ok" if quota else "missing",
                f"WebKit CPU throttling: cgroup v2 cpu.max quotas under {where}" if quota else where,
                None
                if quota
                else "add Delegate=yes to [Service] of lds.service, systemctl daemon-reload, restart it "
                "(docs/TROUBLESHOOTING.md)",
            )
        sec = await asyncio.to_thread(c.secrets.describe)
        add("secrets", sec["status"], sec["protection"], sec.get("hint"), backend=sec["backend"])
        subs = [sub for sub in c.extras.values() if sub is not self and hasattr(sub, "doctor")]
        for found in await asyncio.gather(*(sub.doctor() for sub in subs)):
            checks.extend(found)
        status = "failed" if any(x["status"] == "failed" for x in checks) else "ok"
        return {"status": status, "checks": checks}

    async def browser_report(self, profile_id: str, *, stun: str | None = None, camera: bool = False) -> dict[str, Any]:
        p = await self.c.profiles.get(profile_id)
        if p.status != "RUNNING":
            raise LdsError("not_running", "start the profile to run browser diagnostics", status=409)
        from lds.services import diag_settings

        d = await diag_settings.load(self.c)  # Settings → Diagnostics, config.toml/env as defaults
        stun = stun or d.stun_server or None
        # requests the page makes through the profile's network; a unique beacon name per run
        name = f"lds-{secrets.token_hex(8)}"
        probes = {
            k: v
            for k, v in (
                ("ip", d.ip_echo_url),
                ("ip6", d.ip6_echo_url),
                ("geo", "" if d.geoip_db else d.geo_url),  # like the network check: the local database first
                ("dns", d.dns_beacon_url.replace("{token}", name)),
            )
            if v
        }
        build = await self.c.browsers.resolve_build(p)
        from lds.schemas.environment import resolve_for_build

        env = resolve_for_build(BrowserEnvironmentConfig.model_validate(p.environment), build.version if build else "0")
        features = (build.lds_patch or {}).get("features", []) if build else []
        # the baseline the launch took (manager.host_gpu): its launch context's
        ctx = self.c.browsers.launch_context(env)[0]
        env = gpu.resolve(env, self.c.browsers.gpu.get(build.id, ctx) if build else None, features)
        last = await self.list("browser", profile_id, limit=1)
        sock = self.c.browsers.socket_path(profile_id)
        # the runtime scales the page timeout by its live rate (emulation.update may have changed it)
        status = await control.call(sock, "status")
        substitutions = status.get("font_substitutions") or {}
        if env.fonts and substitutions:
            fonts = env.fonts.model_copy(update={"aliases": {**env.fonts.aliases, **substitutions}})
            env = env.model_copy(update={"fonts": fonts})
        key = noise_key(build, env)
        baseline = noise_baseline(key, last[0].data.get("noise") if last else None)
        rate = status["emulation"].get("cpu_throttling_rate") or 1
        raw = await control.call(
            sock,
            "diagnostics.run",
            {"stun": stun, "camera": camera, "net": probes, "timeout": 30},
            timeout=30 * max(1, rate) + 15,
        )
        params = (p.compatibility or {}).get("params", {})
        analysis = analyze(
            env,
            params,
            raw,
            baseline,
            automation=bool(status.get("cdp_relay")),
            stealth=bool(status.get("automation_stealth")),
        )
        if substitutions:
            analysis["font_substitutions"] = substitutions
        last_check = None
        net_kind = None
        network_config: dict[str, Any] = {}
        if p.network_id:
            with contextlib.suppress(LdsError):
                net = await self.c.networks.get(p.network_id)
                net_kind, last_check = net.kind, (net.last_test or {}).get("summary")
                network_config = net.config
        geoip = None
        if d.geoip_db:
            from lds.network.geoip import lookup

            def geoip(ip: str) -> dict[str, Any] | None:
                with contextlib.suppress(LdsError):
                    return lookup(Path(d.geoip_db), ip)
                return None

        answers, why = raw.get("network") or {}, (raw.get("errors") or {}).get("network", "not reported")
        analysis["network"] = await asyncio.to_thread(
            network_checks,
            {k: answers.get(k) or {"error": why} for k in probes},
            ip_field=d.ip_echo_field or None,
            last=last_check,
            geoip=geoip,
            page_tz=(raw.get("intl") or {}).get("timeZone"),
            tz_mechanism=params.get("timezone", ""),
            dns_name=urlsplit(probes["dns"]).hostname if "dns" in probes else None,
            net_kind=net_kind,
            expected_ipv4=network_config.get("expected_exit_ipv4"),
            expected_ipv6=network_config.get("expected_exit_ipv6"),
        )
        relay = (status.get("udp_relay") or {}).get("mode")
        net = analysis["network"]
        exit_ip = net.get("egress_ip", {}).get("observed") or (last_check or {}).get("ip")
        exits = {ip for ip in (exit_ip, net.get("egress_ipv6", {}).get("observed")) if ip}
        if not analysis["checks"].get("webrtc_off"):
            net["webrtc_srflx"] = srflx_check(raw.get("webrtc") or {}, exits, relay)
        net["tcp_syn"] = tcp_syn_row(p.isolation_effective, params.get("tcp_fingerprint", ""), host_os(), net_kind)
        exit_ips = {ipaddress.ip_address(e) for e in exits if _family(e)}
        for x in analysis["webrtc"]["exposed_addresses"]:
            x["exit"] = bool(_family(x["address"]) and ipaddress.ip_address(x["address"]) in exit_ips)
        analysis["network_mismatches"] = [k for k, v in analysis["network"].items() if v["result"] == "mismatch"]
        noise = analysis["checks"]["noise"]
        values = noise["observed"] if noise["stable_within_page"] else None  # a changing value is no baseline
        result = {"raw": raw, "analysis": analysis, "noise": {"key": key, "values": values}}
        warn = analysis["mismatches"] or analysis["network_mismatches"]
        await self.save("browser", "profile", profile_id, "warning" if warn else "ok", result)
        return result

    async def save(
        self, kind: str, target_type: str | None, target_id: str | None, status: str, data: dict[str, Any]
    ) -> DiagnosticReport:
        rep = DiagnosticReport(kind=kind, target_type=target_type, target_id=target_id, status=status, data=data)
        async with self.c.db.session() as s:
            s.add(rep)
            await s.commit()
        return rep

    async def list(
        self, kind: str | None = None, target_id: str | None = None, limit: int = 50
    ) -> builtins.list[DiagnosticReport]:
        q = select(DiagnosticReport).order_by(DiagnosticReport.created_at.desc()).limit(limit)
        if kind:
            q = q.where(DiagnosticReport.kind == kind)
        if target_id:
            q = q.where(DiagnosticReport.target_id == target_id)
        async with self.c.db.session() as s:
            return list((await s.scalars(q)).all())
