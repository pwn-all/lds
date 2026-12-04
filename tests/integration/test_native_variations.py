"""Google's variations for a Google Chrome identity (lds.services.variations, patch 0073):
started by LDS, the profile sends X-Client-Data to Google's domains from its first start, each profile its own set of
IDs; another browser's identity sends none. Needs a route to clientservices.googleapis.com and www.google.com (it skips
without one) and an LDS build with patch 0073. Runs as a regular user (sandbox)."""

import base64
import json

import pytest

from lds.services import variations
from tests.conftest import NATIVE_CHROME, chromium_or_skip, lds_build_json

pytestmark = pytest.mark.chromium
REAL_FETCH = variations.fetch_seed  # before tests/conftest.py's stub replaces it
MANIFEST = lds_build_json(NATIVE_CHROME)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
      "Safari/537.36")  # fmt: skip


def windows(brand: str, major: str) -> dict:
    # webgl: SwiftShader's Direct3D 11 bucket on every host (a Windows identity's masked WebGL needs one)
    return {"user_agent": UA.format(major=major), "platform": "Win32", "webgl": "swiftshader",
            "client_hints": {"brand": brand, "platform": "Windows", "platform_version": "19.0.0", "architecture": "x86",
                             "bitness": "64", "mobile": False}}  # fmt: skip


def variation_ids(header: str) -> set[int]:
    """The IDs of a ClientVariations message (field 1 variation_id, 3 trigger_variation_id: packed or not)."""
    raw, i, out = base64.b64decode(header), 0, set()

    def varint(buf: bytes, j: int) -> tuple[int, int]:
        v = s = 0
        while True:
            b = buf[j]
            j += 1
            v |= (b & 0x7F) << s
            s += 7
            if not b & 0x80:
                return v, j

    while i < len(raw):
        key, i = varint(raw, i)
        if key & 7 == 0:
            v, i = varint(raw, i)
            out.add(v)
        elif key & 7 == 2:
            n, i = varint(raw, i)
            j, end = i, i + n
            while j < end:
                v, j = varint(raw, j)
                out.add(v)
            i = end
        else:
            break
    return out


async def client_data(api, container, live_server, playwright, env: dict) -> str | None:
    """The X-Client-Data a new profile with `env` sends to www.google.com at its first start."""
    body = {"name": "variations", "environment": env, "automation": {"cdp_enabled": True}}
    created = await api.post("/profiles", json=body)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    started = await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert started.json()["status"] == "RUNNING", started.text
    try:
        token = (container.settings.data_dir / "cli-token").read_text().strip()
        browser = await playwright.chromium.connect_over_cdp(f"ws://{live_server}/api/v1/profiles/{pid}/cdp?token={token}")
        page = await browser.contexts[0].new_page()
        async with page.expect_request(lambda r: r.url.startswith("https://www.google.com/")) as seen:
            await page.goto("https://www.google.com/robots.txt")
        headers = await (await seen.value).all_headers()
        await browser.close()
        return headers.get("x-client-data")
    finally:
        await api.post(f"/profiles/{pid}/stop", params={"wait": True})


async def test_a_chrome_identity_sends_its_own_x_client_data_from_its_first_start(api, container, live_server,
                                                                                   monkeypatch):  # fmt: skip
    from playwright.async_api import async_playwright

    chromium_or_skip()
    manifest = json.loads(MANIFEST.read_text())
    if "variations_client" not in manifest.get("features", []):
        pytest.skip("the build's lds-build.json has no variations_client (patch 0073)")
    major = manifest["chromium_version"].split(".")[0]
    try:
        await REAL_FETCH({"kind": "direct"}, "win", int(major))
    except Exception as e:  # any failure: no route from this machine
        pytest.skip(f"no answer from Google's variations server: {e}")
    monkeypatch.setattr(variations, "fetch_seed", REAL_FETCH)
    async with async_playwright() as playwright:
        one = await client_data(api, container, live_server, playwright, windows("Google Chrome", major))
        two = await client_data(api, container, live_server, playwright, windows("Google Chrome", major))
        edge = await client_data(api, container, live_server, playwright, windows("Microsoft Edge", major))
    assert one and two, (one, two)
    assert variation_ids(one) and variation_ids(one) != variation_ids(two)  # each profile its own entropy
    assert edge is None  # Edge does not run Google's seed
    seed = variations.seed_path(container.settings.data_dir / "variations", "win", int(major))
    assert json.loads(seed.read_text())["variations_seed_signature"]  # fetched once, kept for the next start
