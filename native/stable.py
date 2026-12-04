#!/usr/bin/env python3
"""The current stable release of each engine LDS builds (only stable branches, the newest).

    native/stable.py                      the table: pinned and current stable of each engine
    native/stable.py chromium PINNED      the VERSION lines of the current Linux Stable when it is newer than PINNED
    native/stable.py webkitgtk PINNED     the same for WebKitGTK (native/webkit/VERSION's keys)

The pin commands print nothing when PINNED is current, and exit 1 when a source cannot be read: build.sh then stops
rather than build an old release unknowingly (LDS_BUILD_PINNED=1 builds the pinned one). Chromium: Google's version
history and the pins of packaging/chromium_autobuild.py. WebKitGTK: the newest stable (even minor) release on
webkitgtk.org that Debian has packaged (build.sh builds Debian's source package: its patches and debian/rules), its
tarball's SHA-256 the same in webkitgtk.org's .sums and Debian's .dsc. Standard library only.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("chromium_autobuild", HERE.parent / "packaging/chromium_autobuild.py")
ab = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(ab)  # type: ignore[union-attr]

RELEASES = "https://webkitgtk.org/releases/"
DEBIAN_VERSIONS = "https://sources.debian.org/api/src/webkit2gtk/"
DEBIAN_POOL = "https://deb.debian.org/debian/pool/main/w/webkit2gtk/"
GTK = re.compile(r"\d+\.\d+\.\d+")
DEBIAN = re.compile(r"(\d+\.\d+\.\d+)-\d+")  # a Debian upload of a release (no epoch, no ~ or + suffix)


def key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.split(r"[.-]", v))


def pinned(path: Path, name: str) -> str:
    return re.search(rf"^{name}=(\S+)$", path.read_text(), re.M).group(1)  # type: ignore[union-attr]


def chromium(have: str) -> dict[str, str]:
    stable = ab.parse_stable(ab.fetch(ab.STABLE_URL))
    return ab.pins(stable) if ab.vkey(stable) > ab.vkey(have) else {}


def gtk_releases(listing: str) -> list[str]:
    """Stable WebKitGTK releases (an even minor: 2.54.x; 2.53.x are development snapshots), oldest first."""
    found = {m for m in re.findall(r"webkitgtk-(\d+\.\d+\.\d+)\.tar\.xz", listing) if int(m.split(".")[1]) % 2 == 0}
    return sorted(found, key=key)


def dsc_sha256(dsc: str, name: str) -> str:
    m = re.search(rf"^ ([0-9a-f]{{64}}) \d+ {re.escape(name)}$", dsc.split("Checksums-Sha256:", 1)[-1], re.M)
    if not m:
        raise ValueError(f"no SHA-256 of {name} in the .dsc")
    return m.group(1)


def webkitgtk(have: str) -> dict[str, str]:
    releases = gtk_releases(ab.fetch(RELEASES))
    uploads = [str(v.get("version")) for v in json.loads(ab.fetch(DEBIAN_VERSIONS)).get("versions", [])]
    packaged = {m.group(1) for v in uploads if (m := DEBIAN.fullmatch(v))}
    usable = [r for r in releases if r in packaged]
    if not usable:
        raise ValueError("no stable WebKitGTK release that Debian has packaged")
    newest = usable[-1]
    if releases[-1] != newest:
        print(f"stable.py: WebKitGTK {releases[-1]} is out, Debian has packaged up to {newest}", file=sys.stderr)
    if key(newest) <= key(have):
        return {}
    debian = max((v for v in uploads if (m := DEBIAN.fullmatch(v)) and m.group(1) == newest), key=key)
    orig, deb = f"webkit2gtk_{newest}.orig.tar.xz", f"webkit2gtk_{debian}.debian.tar.xz"
    dsc = ab.fetch(f"{DEBIAN_POOL}webkit2gtk_{debian}.dsc")
    sums = ab.fetch(f"{RELEASES}webkitgtk-{newest}.tar.xz.sums")
    upstream = re.search(r"sha256sum:\s*([0-9a-f]{64})", sums)
    if not upstream or upstream.group(1) != dsc_sha256(dsc, orig):
        raise ValueError(f"{orig}: Debian's SHA-256 is not webkitgtk.org's")
    return {"WEBKITGTK_VERSION": newest, "DEBIAN_VERSION": debian, "ORIG_SHA256": upstream.group(1),
            "DEBIAN_SHA256": dsc_sha256(dsc, deb)}  # fmt: skip


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] in ("chromium", "webkitgtk"):
        try:
            values = (chromium if argv[0] == "chromium" else webkitgtk)(argv[1])
        except Exception as e:  # noqa: BLE001 (any failure: the caller stops)
            print(f"stable.py: cannot read the current {argv[0]} stable: {e}", file=sys.stderr)
            return 1
        print("".join(f"{k}={v}\n" for k, v in values.items()), end="")
        return 0
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    cr = pinned(HERE / "chromium/VERSION", "CHROMIUM_VERSION")
    wk = pinned(HERE / "webkit/VERSION", "WEBKITGTK_VERSION")
    for name, have, newer in (("Chromium", cr, chromium(cr)), ("WebKitGTK", wk, webkitgtk(wk))):
        now = next(iter(newer.values()), None)
        print(f"{name}: pinned {have}, " + (f"stable {now}: rebase the series and build it" if now else "current"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
