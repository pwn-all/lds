"""Writes backend/lds/services/chrome_releases.json: the Chrome stable versions Google shipped of the build's major on
each platform (lds.services.chrome_ranges: the full version a Chrome identity sends), from Google's public
versionhistory API. Rerun when native/chromium/VERSION moves to a new major (or to refresh the rollout):
    python3 -I scripts/chrome_releases.py
"""

from __future__ import annotations

import json
import re
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "backend/lds/services/chrome_releases.json"
API = "https://versionhistory.googleapis.com/v1/chrome/platforms/{}/channels/stable/versions/all/releases"
PLATFORMS = ("win64", "win", "win_arm64", "mac_arm64", "mac", "linux", "chromeos", "android", "webview")


def releases(platform: str, major: int) -> list[dict]:
    url = API.format(platform) + f"?filter=version%3E%3D{major},version%3C{major + 1}&pageSize=1000"
    req = urllib.request.Request(url, headers={"User-Agent": "lds-chrome-releases"})  # noqa: S310 - a fixed https URL
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - a fixed https URL
        return list(json.load(r).get("releases") or [])


def summary(rows: list[dict]) -> dict:
    """Every version served to some users, and the most served one now: the highest fraction in the fraction group
    of the staged rollout (the one serving the most versions; groups' fractions are not comparable)."""
    shipped = {r["version"] for r in rows if r.get("fraction", 0) > 0}
    serving = [r for r in rows if r.get("fraction", 0) > 0 and not r["serving"].get("endTime")]
    groups: dict[str, list[dict]] = {}
    for r in serving:
        groups.setdefault(str(r.get("fractionGroup")), []).append(r)
    main = max(groups.values(), key=len, default=[])
    key = lambda r: (r["fraction"], tuple(int(x) for x in r["version"].split(".")))  # noqa: E731
    return {
        "released": sorted(shipped, key=lambda v: tuple(int(x) for x in v.split("."))),
        "most_served": max(main, key=key)["version"] if main else None,
    }


def main() -> None:
    pins = (REPO / "native/chromium/VERSION").read_text(encoding="utf-8")
    major = int(re.search(r"CHROMIUM_VERSION=(\d+)\.", pins)[1])  # type: ignore[index]
    out = {"source": "https://versionhistory.googleapis.com", "fetched": datetime.now(UTC).strftime("%Y-%m-%d"),
           "major": major, "platforms": {p: summary(releases(p, major)) for p in PLATFORMS}}  # fmt: skip
    for p, s in out["platforms"].items():
        print(p, len(s["released"]), "versions, most served", s["most_served"])
    OUT.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
