"""Writes backend/lds/services/apple_device_names.json: the names iOS and macOS give a device's cameras, microphones and
speakers, and WebKit's "Default" word, in every language of the system (lds.services.apple_names). Read from
applelocalization.com, an index of the systems' own string tables (AVFCapture AVCaptureDeviceNames, VirtualAudio,
CMCapture Localizable-CMIOExtension, MacAudio.driver, WebCore Localizable), for the versions whose names a capture
can show. Rerun when Apple ships a new major version (add it to VERSIONS):
    python3 -I scripts/apple_device_names.py
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

VERSIONS = {"ios": ("27", "26", "18"), "macos": ("27", "26", "15")}  # newest first
TABLES = {  # bundle: (string table, the keys kept: None for all, query of a search limited to one key)
    "ios": {
        "AVFCapture.framework": ("AVCaptureDeviceNames.loctable", None, None),
        # Speaker, Receiver, Headphones, the microphones; "iPhone"/"Microphone": iOS 18 Safari's "iPhone Микрофон"
        "VirtualAudio.plugin": (
            "Localizable.loctable",
            {"pspk", "specific-prec", "phpw", "iPhone-pmbi", "iPad-pmbi", "prec", "pmbi", "gnrc", "specific-pmwi"},
            None,
        ),
        "WebCore.framework": (None, {"Default"}, "Default"),
    },
    "macos": {
        "CMCapture.framework": ("Localizable-CMIOExtension.loctable", None, None),
        "MacAudio.driver": ("Localizable.loctable", None, None),
        "WebCore.framework": (None, {"Default"}, "Default"),
    },
}
OUT = Path(__file__).resolve().parents[1] / "backend/lds/services/apple_device_names.json"


def fetch(path: str, bundle: str, query: str | None) -> tuple[dict, list[dict]]:
    rows, page = [], 1
    while True:
        params = ([("q", query)] if query else []) + [("b", bundle), ("page", page)]
        url = f"https://applelocalization.com/api/{path}/search?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - a fixed https URL
            d = json.load(r)
        rows += [x for x in d["data"] if x["bundle_name"] == bundle]
        if page >= d["last_page"]:
            return d["meta"], rows
        page += 1
        time.sleep(0.5)


def main() -> None:
    out: dict = {"source": "https://applelocalization.com", "datasets": {}, "strings": {}}
    for os_, versions in VERSIONS.items():
        for i, v in enumerate(versions):
            name = f"{os_}{v}"
            strings: dict[str, dict[str, str]] = {}
            for bundle, (table, keys, query) in TABLES[os_].items():
                meta, rows = fetch(os_ if i == 0 else f"{os_}/{v}", bundle, query)
                for r in rows:
                    if (table and r["file_name"] != table) or (keys and r["source"] not in keys):
                        continue
                    strings.setdefault(f"{bundle}:{r['source']}", {})[r["language"]] = r["target"]
            out["datasets"][name] = f"{meta.get('version')} ({meta.get('build')})"
            out["strings"][name] = {k: dict(sorted(v.items())) for k, v in sorted(strings.items())}
            print(name, meta.get("version"), len(strings), "strings")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0, sort_keys=False) + "\n")


if __name__ == "__main__":
    main()
