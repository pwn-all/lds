"""The Chrome stable versions Google shipped of a major, per platform (chrome_releases.json, written by
scripts/chrome_releases.py from Google's public versionhistory API): which full version a Chrome identity sends
(patch 0060, feature ch_full_version) and which ones a real Chrome of that platform could send."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

# Client Hints platform -> versionhistory platform (the 64-bit x86 build unless the hints say otherwise)
CH_PLATFORM_KEYS = {"Windows": "win64", "macOS": "mac", "Linux": "linux", "Chrome OS": "chromeos",
                    "Chromium OS": "chromeos", "Android": "android"}  # fmt: skip


@functools.cache
def _data() -> dict[str, Any]:
    return dict(json.loads(Path(__file__).with_name("chrome_releases.json").read_text(encoding="utf-8")))


def platform_key(ch_platform: str, architecture: str = "", bitness: str = "", user_agent: str = "") -> str | None:
    """The versionhistory platform of a Chrome with these Client Hints (Android WebView by its UA's "; wv)")."""
    key = CH_PLATFORM_KEYS.get(ch_platform)
    if key == "win64":
        return "win_arm64" if architecture == "arm" else "win" if bitness == "32" else key
    if key == "mac":
        return "mac_arm64" if architecture == "arm" else key
    if key == "android" and "; wv)" in user_agent:
        return "webview"
    return key


def _platform(major: int, key: str | None) -> dict[str, Any] | None:
    d = _data()
    return d["platforms"].get(key) if key and d.get("major") == major else None


def released(major: int, key: str | None) -> list[str] | None:
    """Every version of `major` Google served on that platform's stable channel; None: no data for them."""
    p = _platform(major, key)
    return list(p["released"]) if p else None


def most_served(major: int, key: str | None) -> str | None:
    """The version of `major` most of that platform's stable Chrome runs now (the staged rollout's largest share)."""
    p = _platform(major, key)
    return p.get("most_served") if p else None
