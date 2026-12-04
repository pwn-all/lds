#!/usr/bin/env python3
"""Aggregate benchmark medians of real capture runs into per-class ranges (src/app/speed-ranges.json).

    python3 scripts/speed_ranges.py RUN.json ... > src/app/speed-ranges.json

A run is a capture server's inbox file ({"snapshot": ...}) or an lds.device-snapshot. Per device class (android-phone,
ios-phone, macos, windows, linux) and benchmark: the fastest and slowest median seen, rounded outwards to two
significant digits, and how many runs and distinct devices they come from (runs of a hidden page are left out: the
browser throttled them). Only these aggregates are written; the runs themselves stay where they are."""

import json
import math
import sys
from collections import defaultdict


def klass(v: dict) -> str | None:
    os, mobile = v.get("platform.os_family"), v.get("platform.mobile")
    if os == "android":
        return "android-phone" if mobile is not False else None
    if os == "ios":
        return "ios-phone"
    return os if os in ("macos", "windows", "linux") else None


def outward(x: float, up: bool) -> float:
    if x <= 0:
        return 0.0
    step = 10 ** (math.floor(math.log10(x)) - 1)  # two significant digits
    return round((math.ceil(x / step) if up else math.floor(x / step)) * step, 6)


def main(paths: list[str]) -> dict:
    medians: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    devices: dict[str, set] = defaultdict(set)
    runs: dict[str, int] = defaultdict(int)
    for p in paths:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        snap = doc.get("snapshot", doc)
        v = {f"{o['category']}.{o['name']}": o.get("value") for o in snap.get("observations", [])}
        k = klass(v)
        good = [
            b
            for b in snap.get("benchmarks", [])
            if b.get("stats") and b.get("correct") is not False and b.get("stability") != "failed"
        ]
        if not k or not good or (snap.get("conditions") or {}).get("visibility") == "hidden":
            continue  # a hidden page is throttled: not the device's speed
        runs[k] += 1
        devices[k].add(
            json.dumps(
                [
                    v.get("gpu.webgl.unmasked_renderer"),
                    v.get("cpu.logical_processors"),
                    v.get("display.screen_width"),
                    v.get("display.screen_height"),
                ]
            )
        )
        for b in good:
            medians[k][f"{b['name']}@{b.get('version', 1)}"].append(
                b["stats"]["median"]
            )  # another version: another workload
    return {
        "format": "lds-capture.speed-ranges",
        "version": 1,
        "note": "benchmark medians in ms (src/core/bench, name@version) of real devices per class: "
        "fastest and slowest seen, rounded outwards",
        "classes": {
            k: {
                "runs": runs[k],
                "devices": len(devices[k]),
                "bench": {n: [outward(min(xs), False), outward(max(xs), True)] for n, xs in sorted(medians[k].items())},
            }
            for k in sorted(medians)
        },
    }


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:]), indent=1))
