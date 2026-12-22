"""Map a Device Lab profile's OS + engine (+ browser/version) to a curl_cffi / curl-impersonate target, so the TLS
proxy re-originates with the TLS fingerprint of the right browser on the right platform. ``identity="host"`` means no
rewrite — use the real host stack.

A JA3/JA4 is set by the TLS library, so the main axis is the engine (WebKit -> Apple TLS, Blink -> BoringSSL); any
other engine gets no target (Firefox/Gecko is not supported). OS only refines it where
curl-impersonate ships an OS-specific profile (Safari on iOS, Chrome on Android/macOS). Targets are curated from
curl_cffi 0.17's catalogue, newest first with the browser major they model; the closest profile not newer than the
device is chosen.
"""

from __future__ import annotations

from typing import Any

_SAFARI_MACOS = [(27, "safari270"), (26, "safari2601"), (18, "safari184"), (17, "safari17_0"), (15, "safari15_5")]
_SAFARI_IOS = [(27, "safari270_ios"), (26, "safari260_ios"), (18, "safari184_ios"), (17, "safari17_2_ios")]
_CHROME = [
    (152, "chrome152"), (151, "chrome151"), (146, "chrome146"), (142, "chrome142"), (136, "chrome136"),
    (133, "chrome133a"), (131, "chrome131"), (120, "chrome120"), (110, "chrome110"),
]  # fmt: skip
_CHROME_MACOS = [(152, "chrome152_macos"), (151, "chrome151_macos")]
_CHROME_ANDROID = [(131, "chrome131_android"), (99, "chrome99_android")]
_EDGE = [(101, "edge101"), (99, "edge99")]


def _major(version: str | int | None) -> int | None:
    if version in (None, ""):
        return None
    head = str(version).split(".", 1)[0]
    return int(head) if head.isdigit() else None


def _pick(table: list[tuple[int, str]], v: int | None) -> str:
    if v is None:
        return table[0][1]  # newest
    for major, name in table:  # newest-first: the first profile not newer than the device
        if major <= v:
            return name
    return table[-1][1]  # device older than every profile we have -> the oldest


def impersonate_for(
    *,
    os_family: str | None,
    engine: str | None,
    browser: str | None = None,
    version: str | int | None = None,
    identity: str = "device",
) -> str | None:
    """The curl_cffi impersonate target for this device, or None for passthrough (``identity="host"``, or an engine
    other than WebKit/Blink)."""
    if identity == "host":
        return None
    v = _major(version)
    eng, os_f, br = (engine or "").lower(), (os_family or "").lower(), (browser or "").lower()
    if eng == "webkit":
        return _pick(_SAFARI_IOS if os_f == "ios" else _SAFARI_MACOS, v)
    if eng != "blink":
        return None
    # Chrome family, with Edge and the OS-specific Chrome builds split out
    if br == "edge":
        return _pick(_EDGE, v)
    if os_f == "android":
        return _pick(_CHROME_ANDROID, v)
    if os_f == "macos":
        return _pick(_CHROME_MACOS, v)
    return _pick(_CHROME, v)  # windows / linux / host-linux desktop Chrome


def impersonate_for_doc(doc: Any, identity: str = "device") -> str | None:
    """`impersonate_for` read straight from a DeviceSnapshotDoc — the bridge a Device Lab session uses to pick the
    proxy's fingerprint for a captured device."""
    return impersonate_for(
        os_family=doc.value("platform", "os_family"),
        engine=doc.value("browser", "engine"),
        browser=doc.value("browser", "family"),
        version=doc.value("browser", "version"),
        identity=identity,
    )


# What Safari's network layer (CFNetwork) does to each request of WebKit's, which the proxy does in its place for
# WebKitGTK's (libsoup's order and values are not Safari's). Safari 27.2 on macOS and iOS through the capture page's
# echo (a MacBook Air and an iPhone): accept-language, priority and accept-encoding come last, in this order, on every
# request, and the cookies after them; accept-encoding is "gzip, deflate, br, zstd" (WebKitGTK's has no zstd).
SAFARI_TAIL = ("accept-language", "priority", "accept-encoding")
SAFARI_ACCEPT_ENCODING = "gzip, deflate, br, zstd"
# Safari's priority (RFC 9218) by Sec-Fetch-Dest, as Safari 27.3 on a Mac sent it (its media stack asks for audio as
# for video). Not captured, so without one: track, manifest, object, shared and service workers.
SAFARI_PRIORITY = {
    **dict.fromkeys(("document", "iframe"), "u=0, i"),
    **dict.fromkeys(("style", "script"), "u=1, i"),
    **dict.fromkeys(("empty", "font", "worker", "video", "audio"), "u=3, i"),
    "image": "u=5, i",
}
SAFARI_BEACON_PRIORITY = "u=7, i"  # a POST with Sec-Fetch-Dest empty and Sec-Fetch-Mode no-cors
# Safari's order of the other names: CFNetwork keeps a request's headers in a CFDictionary, so the order on the wire is
# that of its buckets (_cf_order), whatever the request. Where two names want one bucket the one put in first has it:
# these are the orders of putting them in that give every request of the captures (Safari 27.3 on a Mac, 27.2 and
# Chrome 159 on an iPhone). A name not listed is the page's own and goes in before them.
SAFARI_INSERTED = {
    "macos": ["accept", "content-type", "origin", "referer", "sec-fetch-mode", "cache-control", "sec-fetch-dest",
              "user-agent", "sec-fetch-site", "pragma"],
    "ios": ["sec-fetch-site", "referer", "content-type", "origin", "accept", "pragma", "cache-control",
            "sec-fetch-mode", "sec-fetch-dest", "user-agent"],
    "ios_chrome": ["sec-fetch-site", "origin", "cache-control", "content-type", "referer", "accept", "sec-fetch-mode",
                   "sec-fetch-dest", "user-agent", "pragma"],
}  # fmt: skip
# Captured orders that these do not give: the media stack's own requests, a module script or a font with a Referer, and
SAFARI_MEDIA = ["accept", "accept-encoding", "x-playback-session-id", "sec-fetch-site", "range", "sec-fetch-mode",
                 "user-agent", "sec-fetch-dest"]  # fmt: skip
SAFARI_IOS_MEDIA = ["accept", "sec-fetch-site", "sec-fetch-dest", "x-playback-session-id", "range", "sec-fetch-mode",
                    "user-agent", "accept-encoding"]  # fmt: skip
SAFARI_REFERER_ORIGIN = ["sec-fetch-site", "accept", "origin", "sec-fetch-mode", "user-agent", "referer",
                         "sec-fetch-dest"]  # fmt: skip
SAFARI_ORDERS = {
    "macos": [
        SAFARI_MEDIA,
        SAFARI_REFERER_ORIGIN,
        ["accept", "sec-fetch-site", "origin", "pragma", "sec-fetch-mode", "user-agent", "sec-fetch-dest",
         "cache-control"],  # fetch() with cache: no-store in Safari 27.2
    ],
    "ios": [SAFARI_IOS_MEDIA],
    "ios_chrome": [SAFARI_IOS_MEDIA, SAFARI_REFERER_ORIGIN],
}  # fmt: skip
_CF_SIZES = ((3, 3), (6, 7), (11, 13), (19, 23), (32, 41), (52, 71), (85, 127))  # names it holds, buckets


def _cf_hash(name: str) -> int:
    """CoreFoundation's hash of a short ASCII string (CFString.c)."""
    data = name.encode("latin-1", "replace")
    result, whole = len(data), len(data) & ~3
    for i in range(0, whole, 4):
        a, b, c, d = data[i : i + 4]
        result = (result * 67503105 + a * 16974593 + b * 66049 + c * 257 + d) & 0xFFFFFFFFFFFFFFFF
    for byte in data[whole:]:
        result = (result * 257 + byte) & 0xFFFFFFFFFFFFFFFF
    return (result + (result << (len(data) & 31))) & 0xFFFFFFFFFFFFFFFF


def _cf_order(names: list[str]) -> list[str]:
    """The bucket order of a CFDictionary these lower-case names were put into one by one (CFBasicHash.c: linear
    probing; a table that is full is filled again, larger, in its own order)."""
    table: list[str | None] = []
    for count, name in enumerate(names[: _CF_SIZES[-1][0]], 1):
        size = next(buckets for holds, buckets in _CF_SIZES if count <= holds)
        put = [name] if size == len(table) else [n for n in table if n] + [name]
        if size != len(table):
            table = [None] * size
        for n in put:
            at = _cf_hash(n) % size
            while table[at]:
                at = (at + 1) % size
            table[at] = n
    return [n for n in table if n] + names[_CF_SIZES[-1][0] :]


def header_order_for(os_family: str | None, browser: str | None) -> str | None:
    """The SAFARI_ORDERS key of a WebKit device whose order is not its target's (Chrome on iOS), else None."""
    return "ios_chrome" if (os_family, browser) == ("ios", "chrome") else None


def request_headers(
    target: str | None, headers: list[tuple[str, str]], orders: str | None = None, method: str = "GET"
) -> list[tuple[str, str | None]]:
    """The headers the proxy sends for one browser request, in the order curl must keep (curl-impersonate otherwise
    moves them into its model's navigation order): the browser's own, shaped as the claimed browser's network layer
    sends them (Safari's: SAFARI_*). A None value is a header curl must not add on its own (Accept-Encoding,
    Content-Type). `orders`: the SAFARI_ORDERS key when it is not the target's (header_order_for)."""
    out: list[tuple[str, str | None]] = list(headers)
    names = {k.lower() for k, _ in out}
    out += [(k, None) for k in ("accept-encoding", "content-type") if k not in names]
    if not (target or "").startswith("safari"):
        return out
    dest = next((v for k, v in out if k.lower() == "sec-fetch-dest"), None)
    mode = next((v for k, v in out if k.lower() == "sec-fetch-mode"), None)
    beacon = (method, dest, mode) == ("POST", "empty", "no-cors")
    priority = SAFARI_BEACON_PRIORITY if beacon else SAFARI_PRIORITY.get(dest or "")
    if "priority" not in names and priority:
        out.append(("priority", priority))  # curl leaves it out of HTTP/1.1 itself, as Safari does
    out = [(k, SAFARI_ACCEPT_ENCODING if k.lower() == "accept-encoding" and v and "gzip" in v else v) for k, v in out]
    key = orders or ("ios" if str(target).endswith("_ios") else "macos")
    # the network layer adds the tail (but not the Accept-Encoding a request for a range has of its own) and,
    # last, the cookies
    whole = any((k.lower(), v) == ("accept-encoding", "identity") for k, v in out)
    last = [n for n in SAFARI_TAIL if n != "accept-encoding" or not whole]
    sent = [k for k in dict.fromkeys(k.lower() for k, v in out if v is not None) if k not in ("host", *last, "cookie")]
    put = sorted(sent, key=lambda n: SAFARI_INSERTED[key].index(n) if n in SAFARI_INSERTED[key] else -1)
    order = next((o for o in SAFARI_ORDERS[key] if set(o) == set(sent)), None) or _cf_order(put)
    rank = {n: i for i, n in enumerate([*order, *last, "cookie"])}
    return sorted(out, key=lambda kv: rank.get(kv[0].lower(), -1))


def header_order(headers: list[tuple[str, str | None]]) -> str:
    """curl-impersonate's HTTPHEADER_ORDER for them: the names sent, in order."""
    return ",".join(dict.fromkeys(k.lower() for k, v in headers if v is not None))
