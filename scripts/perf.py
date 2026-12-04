#!/usr/bin/env python3
"""Measure LDS's performance targets against a running `lds serve`:
API latency (P50/P95) with N profiles in the database and K Chromium profiles started in parallel.

    python scripts/perf.py --data-dir ~/.local/share/lds --profiles 100 --browsers 10 --out perf.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import platform
import statistics
import time
from pathlib import Path
from typing import Any

import httpx
import psutil


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return round(s[min(len(s) - 1, round(p / 100 * (len(s) - 1)))], 1)


async def timed(results: dict[str, list[float]], name: str, coro: Any) -> Any:
    t0 = time.perf_counter()
    r = await coro
    results.setdefault(name, []).append((time.perf_counter() - t0) * 1000)
    if r.status_code >= 400:
        raise RuntimeError(f"{name}: {r.status_code} {r.text[:200]}")
    return r


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--profiles", type=int, default=100)
    ap.add_argument("--browsers", type=int, default=10)
    ap.add_argument("--rounds", type=int, default=200)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    token = (args.data_dir / "cli-token").read_text().strip()
    c = httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}/api/v1", timeout=300,
                          headers={"Authorization": f"Bearer {token}"})
    lat: dict[str, list[float]] = {}
    ids = []
    for i in range(args.profiles):
        r = await timed(lat, "POST /profiles", c.post("/profiles", json={
            "name": f"perf-{i:03d}", "group_name": f"g{i % 5}", "template_id": "desktop-windows", "tags": ["perf"]}))
        ids.append(r.json()["id"])
    for i in range(args.rounds):
        pid = ids[i % len(ids)]
        await timed(lat, "GET /profiles (list)", c.get("/profiles", params={"limit": 500}))
        await timed(lat, "GET /profiles/{id}", c.get(f"/profiles/{pid}"))
        await timed(lat, "PATCH /profiles/{id}", c.patch(f"/profiles/{pid}", json={"notes": f"round {i}"}))
        await timed(lat, "GET /profiles?q=", c.get("/profiles", params={"q": f"perf-0{i % 10}"}))
    api = {k: {"n": len(v), "p50_ms": pct(v, 50), "p95_ms": pct(v, 95), "max_ms": round(max(v), 1)}
           for k, v in lat.items()}

    starts: dict[str, float] = {}
    vm_before = psutil.virtual_memory().used
    t0 = time.perf_counter()

    async def start(pid: str) -> None:
        s = time.perf_counter()
        r = await c.post(f"/profiles/{pid}/start", params={"wait": True})
        if r.json().get("status") != "RUNNING":
            raise RuntimeError(r.text[:300])
        starts[pid] = (time.perf_counter() - s) * 1000

    browsers = ids[: args.browsers]
    await asyncio.gather(*(start(p) for p in browsers))
    all_running_s = time.perf_counter() - t0
    await asyncio.sleep(3)
    rss, pss = [], []
    for pid in browsers:
        st = (await c.get(f"/profiles/{pid}/runtime")).json()
        rss.append(st["rss_bytes"])
        # RSS counts pages shared between Chromium processes once per process; PSS splits them fairly.
        total = 0
        with contextlib.suppress(psutil.Error):
            root = psutil.Process(st["browser_pid"])
            for proc in [root, *root.children(recursive=True)]:
                with contextlib.suppress(psutil.Error):
                    total += proc.memory_full_info().pss
        pss.append(total)
    vm_after = psutil.virtual_memory().used
    t1 = time.perf_counter()
    await asyncio.gather(*(c.post(f"/profiles/{p}/stop") for p in browsers))
    stop_all_s = time.perf_counter() - t1
    for pid in ids:
        await c.delete(f"/profiles/{pid}")
    result = {
        "host": {"cpu": psutil.cpu_count(), "ram_gib": round(psutil.virtual_memory().total / 2**30, 1),
                 "platform": platform.platform(), "python": platform.python_version()},
        "profiles_in_db": args.profiles,
        "api_latency": api,
        "browsers": {"count": len(browsers), "all_running_s": round(all_running_s, 1),
                     "start_p50_ms": pct(list(starts.values()), 50), "start_max_ms": round(max(starts.values())),
                     "rss_sum_per_profile_mib": round(statistics.mean(rss) / 2**20),
                     "pss_per_profile_mib": round(statistics.mean(pss) / 2**20),
                     "system_ram_delta_mib": round((vm_after - vm_before) / 2**20),
                     "stop_all_s": round(stop_all_s, 1)},
    }
    print(json.dumps(result, indent=2))
    if args.out:
        args.out.write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
