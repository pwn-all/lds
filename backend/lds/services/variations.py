"""Google's variations seed for Chrome identities: a profile that presents Google Chrome
joins the field trials Google Chrome of its platform runs, and sends their X-Client-Data to Google's domains (reCAPTCHA
among them), with its own entropy. The seed is the one Chrome fetches (clientservices.googleapis.com, the platform's
osname, the stable channel, the build's milestone), signed by Google; LDS fetches it through the profile's network
(a tunnel's: the copy another network fetched) at most every 30 minutes, as Chrome does, and hands it to the browser
with the stock --variations-test-seed-path, which applies it at the first start too. LDS profiles keep background
networking off, which stops the browser's own seed fetch (ResourceRequestAllowedNotifier)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import ssl
import time
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.core.tls import client_context
from lds.network.factory import build_dialer

log = get_logger("lds.variations")

SEED_URL = "https://clientservices.googleapis.com/chrome-variations/seed"
SEED_HOST = "clientservices.googleapis.com"
FRESH_S = 1800  # Chrome's fetch interval
MAX_SEED = 4 << 20  # a gzipped seed is ~50 KiB
# chrome_ranges.target_os -> the osname Chrome sends and --fake-variations-platform takes
OSNAME = {"windows": "win", "macos": "mac", "android": "android", "linux": "linux", "chromeos": "chromeos"}
_locks: dict[str, asyncio.Lock] = {}


def seed_path(cache_dir: Path, osname: str, major: int) -> Path:
    return cache_dir / f"seed-{osname}-{major}.json"


async def seed_file(networks: Any, cache_dir: Path, network_id: str | None, osname: str, major: int) -> Path | None:
    """The seed file of Chrome `major` on `osname` for --variations-test-seed-path: a fresh copy, else one fetched now
    through the profile's network, else the last copy (a failed fetch keeps it), else None (no seed yet: no field
    trials, as a fresh Chrome without its first fetch)."""
    path = seed_path(cache_dir, osname, major)
    async with _locks.setdefault(path.name, asyncio.Lock()):
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime < FRESH_S:
                return path
        try:
            spec = {"kind": "direct"} if network_id is None else await networks.resolved_spec(network_id)
            body, signature = await fetch_seed(spec, osname, major)
        except (LdsError, OSError, ssl.SSLError, TimeoutError, ValueError) as e:
            log.info("variations_seed_unavailable", osname=osname, major=major, error=str(e)[:200])
            return path if path.exists() else None
        cache_dir.mkdir(parents=True, exist_ok=True)
        doc = {"variations_compressed_seed": base64.b64encode(body).decode(), "variations_seed_signature": signature}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        tmp.replace(path)
        return path


async def fetch_seed(spec: dict[str, Any], osname: str, major: int) -> tuple[bytes, str]:
    """GET the seed as Chrome asks for it (A-IM: gzip) through the dialer `spec`: (gzipped seed, base64 signature)."""
    dialer = build_dialer(spec)
    r, w = await asyncio.wait_for(dialer.open_tcp(SEED_HOST, 443), 20)
    try:
        ctx = client_context()
        ctx.set_alpn_protocols(["http/1.1"])
        await asyncio.wait_for(w.start_tls(ctx, server_hostname=SEED_HOST), 20)
        w.write(
            f"GET /chrome-variations/seed?osname={osname}&channel=stable&milestone={int(major)} HTTP/1.1\r\n"
            f"Host: {SEED_HOST}\r\nA-IM: gzip\r\nConnection: close\r\n\r\n".encode()
        )
        await w.drain()
        raw = b""
        while len(raw) <= MAX_SEED and (chunk := await asyncio.wait_for(r.read(65536), 20)):
            raw += chunk
    finally:
        w.close()
    return parse_answer(raw)


def parse_answer(raw: bytes) -> tuple[bytes, str]:
    """The variations server's HTTP/1.1 answer: (gzipped seed, base64 signature); LdsError when it is not a signed
    gzip seed."""
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = lines[0].split(" ")[1:2]
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    if status != ["200"]:
        raise LdsError("seed_failed", f"the variations server answered {lines[0]!r}")
    if headers.get("im", "").lower() != "gzip" or not headers.get("x-seed-signature"):
        raise LdsError("seed_failed", "the answer is not a signed gzip seed")
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = dechunk(body)
    elif (size := headers.get("content-length")) is not None:
        body = body[: int(size)]
    if body[:2] != b"\x1f\x8b":
        raise LdsError("seed_failed", "the seed is not gzip data")
    return body, headers["x-seed-signature"]


def dechunk(data: bytes) -> bytes:
    out, i = b"", 0
    while True:
        j = data.index(b"\r\n", i)
        n = int(data[i:j].split(b";")[0], 16)
        if n == 0:
            return out
        out += data[j + 2 : j + 2 + n]
        i = j + 2 + n + 2
