"""The standalone capture page (backend/lds/web/dist/capture.html, built by `npm run build`) in the LDS Chromium:
verify mode against a local server speaking the session protocol (GET /lab.html, POST /result?nonce=), file://
mode with an Export JSON download, and LAN mode (https /c/<token>/ under lan.py's CSP, "Send to LDS" → 201). Each
must give a valid DeviceSnapshotDoc with every catalog name, statistics, outliers and stability that recompute from
the samples, and correct control-set benchmarks. Full (file://) and quick (verify) control-set medians must agree.
Runs as a regular user (sandbox).

LDS_CAPTURE_OUT=<path> also writes the file:// capture there (source of tests/fixtures/devicelab/capture-host.json).
"""

import asyncio
import json
import math
import os
import platform
import re
import secrets
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.devicelab.lan import SW_CSP, csp_for
from lds.devicelab.noise import browser_noise
from lds.devicelab.resolve import COMPARED_VIEW
from lds.devicelab.schemas import CONTROL_SET, DeviceSnapshotDoc
from lds.devicelab.validator import validate_snapshot
from lds.diagnostics.testlab import self_signed, server_ssl
from tests.conftest import NATIVE_CHROME, chromium_or_skip, lds_build_json

PAGE = Path(__file__).resolve().parents[2] / "backend/lds/web/dist/capture.html"
SW = PAGE.with_name("capture-sw.js")  # the page's service worker, built beside it
CHROME = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(not CHROME.is_file(), reason="no LDS Chromium installed"),
    pytest.mark.skipif(not PAGE.is_file(), reason="capture page not built (cd frontend && npm run build)"),
]

# Design §3 parameter catalog v1.
CATALOG = {
    "platform": "os_family os_version architecture bitness model mobile form_factors navigator_platform user_agent "
    "ua_data",
    "cpu": "logical_processors device_memory_gb model timer_resolution_ms wasm wasm_simd wasm_threads shared_array_buffer "
    "math nan_sign libm_trig js_engine performance",
    "gpu": "webgl.available webgl.version webgl.glsl_version webgl.vendor webgl.renderer webgl.unmasked_vendor "
    "webgl.unmasked_renderer webgl.extensions webgl.limits webgl.precision webgl2.available webgl2.version "
    "webgl2.glsl_version webgl2.extensions webgl2.limits webgpu.available webgpu.adapter webgpu.features "
    "webgpu.limits backend webgl.context_attributes webgl.extension_parameters webgpu.wgsl_features webgpu.adapters "
    "webgl.power_preference",
    "display": "screen_width screen_height avail_width avail_height inner_width inner_height outer_width outer_height "
    "device_pixel_ratio color_depth pixel_depth orientation refresh_rate_hz color_gamut dynamic_range extended "
    "media_features",
    "audio": "sample_rate base_latency output_latency max_channel_count channel_count state offline_render_hash "
    "offline_rates output_devices compressor_sum noise offline_render_masked buffer_integrity",
    "fonts": "method complete families faces candidates coverage preferences",
    "browser": "family version engine languages language timezone locale cookie_enabled pdf_viewer max_touch_points "
    "touch pointer hover color_scheme reduced_motion storage_quota_mb navigator_extras headless_inputs worker_scopes "
    "iframe_parity timezone_engine tls_hello http2 http_headers tcp_syn quic_hello",
    "capabilities": "apis video_codecs audio_codecs answers global_keys webrtc_codecs intl_output storage_flags",
    "render": "canvas_geometry canvas_text canvas_encoders text_metrics canvas_noise canvas_cpu dom_rects emoji_metrics",
}
# Engine output on the capture's fixed recipes: the same in every load of the same browser.
ENGINE_OUTPUT = (
    ("render", "canvas_geometry"),
    ("render", "canvas_text"),
    ("render", "canvas_encoders"),
    ("render", "text_metrics"),
    ("render", "canvas_cpu"),
    ("fonts", "coverage"),
    ("cpu", "math"),
    ("cpu", "libm_trig"),
    ("cpu", "nan_sign"),
    ("audio", "offline_render_hash"),
    ("audio", "compressor_sum"),
    ("audio", "offline_render_masked"),
    # collector 1.11.0
    ("platform", "ua_data"),
    ("cpu", "js_engine"),
    ("gpu", "webgl.context_attributes"),
    ("gpu", "webgl.extension_parameters"),
    ("display", "media_features"),
    ("audio", "buffer_integrity"),
    ("fonts", "preferences"),
    ("browser", "navigator_extras"),
    ("browser", "headless_inputs"),
    ("browser", "iframe_parity"),
    ("browser", "timezone_engine"),
    ("capabilities", "global_keys"),
    ("capabilities", "webrtc_codecs"),
    ("capabilities", "intl_output"),
    ("capabilities", "storage_flags"),
    ("render", "dom_rects"),
    ("render", "emoji_metrics"),
)
SUITE = [
    *CONTROL_SET,
    "cpu.typed_array",
    "cpu.memory_seq",
    "cpu.memory_random",
    "runtime.event_loop",
    "runtime.timer_latency",
    "runtime.dom",
    "runtime.async",
    "gpu.webgl_fill",
    "gpu.webgl_geometry",
    "gpu.webgl_texture",
    "gpu.frame_time",
    "audio.offline_render",
]


def _quantile(s: list[float], q: float) -> float:
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _recompute(samples: list[float]) -> tuple[dict[str, float], list[int]]:
    """Design §3: p95 nearest-rank, sample variance (n-1), cv = stdev/mean, Tukey fences on interpolated quartiles."""
    n, s = len(samples), sorted(samples)
    mean = sum(samples) / n
    var = sum((x - mean) ** 2 for x in samples) / (n - 1) if n > 1 else 0.0
    q1, q3 = _quantile(s, 0.25), _quantile(s, 0.75)
    lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    stats = {
        "n": n,
        "median": _quantile(s, 0.5),
        "min": s[0],
        "max": s[-1],
        "p95": s[math.ceil(0.95 * n) - 1],
        "mean": mean,
        "variance": var,
        "stdev": math.sqrt(var),
        "cv": math.sqrt(var) / mean if mean > 0 else 0.0,
    }
    return stats, [i for i, x in enumerate(samples) if x < lo or x > hi]


def _check(data: dict[str, Any], benchmarks: list[str]) -> DeviceSnapshotDoc:
    doc = DeviceSnapshotDoc.model_validate(data)
    seen = {(o.category, o.name) for o in doc.observations}
    missing = [f"{c}.{n}" for c, names in CATALOG.items() for n in names.split() if (c, n) not in seen]
    assert not missing, missing
    assert doc.obs("cpu", "model").status != "available"  # type: ignore[union-attr]
    assert doc.value("platform", "user_agent")
    assert isinstance(doc.value("cpu", "logical_processors"), int)
    assert doc.value("fonts", "families"), "no font family found"
    assert sorted(b.name for b in doc.benchmarks) == sorted(benchmarks)
    for b in doc.benchmarks:
        assert b.stats is not None, (b.name, b.error)
        stats, out = _recompute(b.samples)
        for k, v in stats.items():
            assert math.isclose(getattr(b.stats, k), v, rel_tol=1e-6, abs_tol=1e-12), (b.name, k)
        assert b.outliers == out, b.name
        unstable = stats["cv"] > 0.15 or (stats["cv"] > 0.05 and len(out) >= 0.25 * stats["n"])
        expected = "failed" if b.error or b.correct is False else "unstable" if unstable else "stable"
        assert b.stability == expected, (b.name, b.stability, expected)
        if b.name in CONTROL_SET:
            assert b.correct is True and b.stability in ("stable", "unstable"), (b.name, b.stability, b.error, b.check)
    return doc


@pytest.fixture
def lab() -> Iterator[dict[str, Any]]:
    """GET /lab.html → capture.html, GET /capture-sw.js → its service worker; POST /result?nonce=<nonce>
    (application/json) → the doc."""
    page, done = PAGE.read_bytes(), threading.Event()
    state: dict[str, Any] = {"nonce": secrets.token_urlsafe(12), "doc": None, "done": done}
    files = {"/lab.html": (page, "text/html; charset=utf-8"), "/capture-sw.js": (SW.read_bytes(), "text/javascript")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path.partition("?")[0] not in files:
                return self.send_error(404)
            body, ctype = files[self.path.partition("?")[0]]
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != f"/result?nonce={state['nonce']}":
                return self.send_error(404)
            if self.headers.get("Content-Type") != "application/json":
                return self.send_error(415)
            state["doc"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(204)
            self.end_headers()
            done.set()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["origin"] = f"http://127.0.0.1:{srv.server_address[1]}"
    yield state
    srv.shutdown()


async def test_verify_mode_posts_a_valid_snapshot(lab: dict[str, Any]) -> None:
    chromium_or_skip()
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True)
        ctx = await browser.new_context()
        await ctx.grant_permissions(["local-fonts"], origin=lab["origin"])  # what LDS grants in a session
        page = await ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(f"{lab['origin']}/lab.html?mode=verify&nonce={lab['nonce']}&bench={','.join(SUITE)}&fonts=1")
        await page.locator("#lds-done").wait_for(timeout=240_000)
        await browser.close()
    assert lab["done"].is_set() and not errors, errors
    doc = _check(lab["doc"], SUITE)
    assert doc.device.name == "LDS session" and doc.device.platform == "other"
    assert doc.conditions.throttling_rate is None and doc.conditions.secure_context is True
    assert doc.value("fonts", "method") == "local_font_access" and doc.value("fonts", "complete") is True
    assert doc.value("fonts", "faces")
    for b in doc.benchmarks:
        assert b.stability in ("stable", "unstable"), (b.name, b.stability, b.error, b.check)
        assert b.correct is True, b.name
    _workers_answer(doc)
    assert doc.obs("browser", "tls_hello").note == "no network echo on this capture server"  # type: ignore[union-attr]


def _workers_answer(doc: DeviceSnapshotDoc, service: bool = True) -> dict[str, Any]:
    """browser.worker_scopes: the dedicated and shared workers (blob:) answer in Chromium, as the window does, and
    the service worker (capture-sw.js beside the page) where the server serves it."""
    scopes = doc.value("browser", "worker_scopes")
    for scope in ("dedicated", "shared", "service") if service else ("dedicated", "shared"):
        s = scopes[scope]
        assert s["status"] == "ok" and s["ms"] < 4000, (scope, s)
        assert s["user_agent"] == doc.value("platform", "user_agent") and s["languages"] == doc.value("browser", "languages")
        window = doc.value("gpu", "webgl.unmasked_renderer")  # whatever GPU this host gives the window
        assert s["webgl"]["unmasked_renderer"] == window, s["webgl"]
    assert doc.value("browser", "headless_inputs")["worker_renderer_is_window"] is True
    return scopes


async def _verify_run(lab: dict[str, Any], *args: str, init: str = "") -> DeviceSnapshotDoc:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True, args=list(args))
        page = await browser.new_page()
        if init:
            await page.add_init_script(init)
        lab["done"].clear()
        await page.goto(f"{lab['origin']}/lab.html?mode=verify&nonce={lab['nonce']}&bench=")
        await page.locator("#lds-done").wait_for(timeout=120_000)
        await browser.close()
    return DeviceSnapshotDoc.model_validate(lab["doc"])


async def test_engine_output_probes_repeat_and_see_the_browsers_own_noise(lab: dict[str, Any]) -> None:
    """The canvas, text, encoder, Math, NaN and audio recipes give the same values in two fresh browsers, the
    known-answer probes read back exactly. With profile noise (patch 0007: canvas exports and offline audio)
    the exports and the audio recipes change, while both known-answer probes stay exact: getImageData is not noised
    and the noise leaves a float32 sample with zero low mantissa bits (0.5) alone, so the probes flag the
    multiplicative noise of Safari and Brave, not LDS's own. SB9: the noise changes only the low 8 bits of each sample,
    so audio.offline_render_masked stays the clean render's, what Device Lab compares under profile noise."""
    chromium_or_skip()
    a, b = await _verify_run(lab), await _verify_run(lab)
    for cat, name in ENGINE_OUTPUT:
        assert a.obs(cat, name).status == "available", (cat, name, a.obs(cat, name))  # type: ignore[union-attr]
        same = COMPARED_VIEW.get(f"{cat}.{name}", lambda v: v)  # what Device Lab compares of it
        assert same(a.value(cat, name)) == same(b.value(cat, name)), (cat, name)
    x86 = platform.machine().lower() in ("x86_64", "amd64")
    assert a.value("cpu", "nan_sign") == (255 if x86 else 127)  # x86: the default NaN has the sign bit (ARM: 127)
    assert a.value("render", "canvas_noise") == {"exact": True, "changed": 0, "repeat_same": True}
    assert a.value("audio", "noise") == {"exact": True, "max_deviation": 0, "repeat_same": True}
    assert a.value("capabilities", "apis")["brave"] is False
    assert set(a.value("render", "canvas_encoders")) == {"webp", "jpeg"}  # Chromium encodes WebP
    noised = await _verify_run(lab, "--lds-farbling-seed=" + "5e" * 16)
    changed = ("canvas_geometry", "canvas_text", "canvas_encoders")
    for cat, name in [*(("render", n) for n in changed), ("audio", "offline_render_hash"), ("audio", "compressor_sum")]:
        assert noised.value(cat, name) != a.value(cat, name), (cat, name)
    for cat, name in (("render", "text_metrics"), ("cpu", "math"), ("cpu", "nan_sign")):
        assert noised.value(cat, name) == a.value(cat, name), (cat, name)  # not readouts: no noise
    assert noised.value("render", "canvas_noise")["exact"] is True  # getImageData stays exact
    assert noised.value("audio", "noise")["exact"] is True  # 0.5 has no low mantissa bits to noise
    assert noised.value("audio", "offline_render_masked") == a.value("audio", "offline_render_masked")


async def test_cpu_raster_and_libm_probes_show_the_device_class(lab: dict[str, Any]) -> None:
    """render.canvas_cpu (canvases drawn on the CPU) follows --lds-raster-arch and cpu.libm_trig (DOMMatrix,
    the C library's sin and cos) follows --lds-libm, the same in every load; the other engine-output probes do not
    change with them (a GPU-drawn default canvas, V8's Math). LDS_CAPTURE_DEVICE_CLASS=<path> writes the arm64 +
    bionic values there (the synthetic Android device of tests/fixtures/devicelab/android_chrome.json)."""
    chromium_or_skip()
    features = set(json.loads(lds_build_json(CHROME).read_text(encoding="utf-8"))["features"])
    if not {"raster_arch", "libm_bionic"} <= features:
        pytest.skip("the build lacks raster_arch or libm_bionic")
    android = ("--lds-raster-arch=arm64", "--lds-libm=bionic")
    host, a, b = await _verify_run(lab), await _verify_run(lab, *android), await _verify_run(lab, *android)
    cpu, trig = a.value("render", "canvas_cpu"), a.value("cpu", "libm_trig")
    assert cpu == b.value("render", "canvas_cpu") and trig == b.value("cpu", "libm_trig")
    seen = host.value("render", "canvas_cpu")
    assert [k for k in ("geometry", "blend", "readback") if cpu[k] == seen[k]] == [], (cpu, seen)
    assert trig != host.value("cpu", "libm_trig")
    for cat, name in (("cpu", "math"), ("cpu", "nan_sign"), ("render", "text_metrics")):
        assert a.value(cat, name) == host.value(cat, name), (cat, name)
    if out := os.environ.get("LDS_CAPTURE_DEVICE_CLASS"):
        Path(out).write_text(json.dumps({"render.canvas_cpu": cpu, "cpu.libm_trig": trig,
                                         "host": {"render.canvas_cpu": seen, "cpu.libm_trig": host.value("cpu", "libm_trig")}}))  # fmt: skip


async def test_audio_probes_show_the_device_class(lab: dict[str, Any]) -> None:
    """The capture page's audio.offline_render_hash and audio.compressor_sum follow --lds-audio-arch with
    --lds-libm=bionic: an Android device's values (the hash is a Pixel 9a's, as in
    tests/fixtures/devicelab/android_chrome.json), the same in every load; the host's without them."""
    chromium_or_skip()
    features = set(json.loads(lds_build_json(CHROME).read_text(encoding="utf-8"))["features"])
    if not {"audio_arch", "libm_bionic_math"} <= features:
        pytest.skip("the build lacks audio_arch or libm_bionic_math")
    android = ("--lds-audio-arch=arm64", "--lds-libm=bionic")
    host, a, b = await _verify_run(lab), await _verify_run(lab, *android), await _verify_run(lab, *android)
    fixture = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "android_chrome.json").read_text(encoding="utf-8")))
    for name in ("offline_render_hash", "compressor_sum"):
        assert a.value("audio", name) == b.value("audio", name) == fixture.value("audio", name), name
        assert host.value("audio", name) != a.value("audio", name), name


async def test_nan_sign_probe_shows_arms_with_the_switch(lab: dict[str, Any]) -> None:
    """cpu.nan_sign (a float32 NaN's high byte) reads 127, an ARM CPU's, with --lds-arm-default-nan (patch 0036)
    and 255, this x86 host's, without it."""
    chromium_or_skip()
    if "default_nan" not in set(json.loads(lds_build_json(CHROME).read_text(encoding="utf-8"))["features"]):
        pytest.skip("the build lacks default_nan")
    arm, own = await _verify_run(lab, "--lds-arm-default-nan"), await _verify_run(lab)
    x86 = platform.machine().lower() in ("x86_64", "amd64")  # an arm64 host's own is ARM's
    assert (arm.value("cpu", "nan_sign"), own.value("cpu", "nan_sign")) == (127, 255 if x86 else 127)


async def test_text_probes_show_the_font_platform(lab: dict[str, Any]) -> None:
    """render.canvas_text and render.text_metrics follow --lds-font-platform (Android's, macOS's and Windows'
    text parameters, gamma and metric rules), each the same in every load; fonts.coverage sees the scripts and the
    colour emoji of this host's fonts either way. LDS_CAPTURE_FONT_PLATFORM=<path> writes the values there."""
    chromium_or_skip()
    features = set(json.loads(lds_build_json(CHROME).read_text(encoding="utf-8"))["features"])
    if "font_platform" not in features:
        pytest.skip("the build lacks font_platform")
    host = await _verify_run(lab)
    runs = {p: await _verify_run(lab, f"--lds-font-platform={p}") for p in ("android", "mac", "win")}
    again = await _verify_run(lab, "--lds-font-platform=android")
    for name in ("canvas_text", "text_metrics"):
        assert again.value("render", name) == runs["android"].value("render", name), name
    texts = [host.value("render", "canvas_text"), *(r.value("render", "canvas_text") for r in runs.values())]
    assert len(set(texts)) == 4, texts  # four different rasters of the same fonts
    cov = runs["android"].value("fonts", "coverage")
    assert cov == host.value("fonts", "coverage") and cov["latin"] is True and cov["emoji"] in ("color", "mono", "none")
    if out := os.environ.get("LDS_CAPTURE_FONT_PLATFORM"):
        Path(out).write_text(json.dumps({p: {n: r.value("render", n) for n in ("canvas_text", "text_metrics")}
                                         for p, r in runs.items()} | {"coverage": cov}))  # fmt: skip


# Test harness only (a device's browser, not LDS): the readout noise of Safari's fingerprinting protection (a few
# pixels of a drawn image moved by one, offline audio scaled by a factor near 1) and Brave's navigator.brave.
FOREIGN_NOISE = """(() => {
  const get = CanvasRenderingContext2D.prototype.getImageData;
  CanvasRenderingContext2D.prototype.getImageData = function (...a) {
    const d = get.apply(this, a);
    for (let i = 0; i < d.data.length; i += 28) d.data[i] = Math.min(255, d.data[i] + 1);
    return d;
  };
  const chan = AudioBuffer.prototype.getChannelData;
  AudioBuffer.prototype.getChannelData = function (c) {
    const x = chan.call(this, c);
    for (let i = 0; i < x.length; i++) x[i] *= 1.0007;
    return x;
  };
  Object.defineProperty(Navigator.prototype, 'brave', { value: { isBrave: () => Promise.resolve(true) } });
})()"""


async def test_a_browsers_own_readout_noise_is_recognised(lab: dict[str, Any]) -> None:
    """The known-answer probes see a browser's own readout noise and the capture records Brave's marker, so
    LDS marks those values as the browser's, not the device's (lds.devicelab.noise), in the snapshot's report."""
    chromium_or_skip()
    doc = await _verify_run(lab, init=FOREIGN_NOISE)
    canvas, audio = doc.value("render", "canvas_noise"), doc.value("audio", "noise")
    assert canvas["exact"] is False and canvas["changed"] > 0 and audio["exact"] is False, (canvas, audio)
    assert doc.value("capabilities", "apis")["brave"] is True
    found = browser_noise(doc)
    assert set(found) == {"canvas", "audio"} and found["canvas"].startswith("Brave's farbling"), found
    issues = [i for i in validate_snapshot(doc).issues if i.code == "browser_noise"]
    assert {i.parameter for i in issues} == {"render.canvas_noise", "audio.noise"}


async def test_file_mode_exports_a_valid_snapshot() -> None:
    chromium_or_skip()
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True)
        page = await browser.new_page(accept_downloads=True)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.goto(f"{PAGE.as_uri()}?mode=verify&nonce=x&bench=cpu.sort")  # verify only on the session origin
        await page.get_by_role("button", name="I agree, continue").click()
        await page.get_by_label("Device name").fill("LDS dev host (headless Chromium)")
        await page.get_by_label("Device type").select_option("desktop")
        await page.get_by_label("Platform").select_option("linux")
        await page.get_by_label("Description").fill(
            "A capture of headless LDS Chromium on a Linux host by tests/integration/test_capture_page.py "
            "(SwiftShader WebGL)."
        )
        await page.get_by_role("button", name="Scan Device").click()
        await page.get_by_text(re.compile(r"Ready: \d+ observations, 0 benchmarks")).wait_for(timeout=60_000)
        await page.get_by_role("button", name="Run Benchmarks").click()
        await page.get_by_text(re.compile(rf"Ready: \d+ observations, {len(SUITE)} benchmarks")).wait_for(
            timeout=240_000
        )
        await page.get_by_role("button", name="Validate").click()
        await page.get_by_role("region", name="Local validation").wait_for()
        async with page.expect_download() as dl:
            await page.get_by_role("button", name="Export JSON").click()
        download = await dl.value
        assert re.fullmatch(
            r"lds-device-lds-dev-host-headless-chromium-\d{4}-\d\d-\d\d\.json", download.suggested_filename
        )
        data = json.loads(Path(await download.path()).read_text(encoding="utf-8"))
        await browser.close()
    assert not errors, errors
    doc = _check(data, SUITE)
    assert doc.device.device_type == "desktop" and doc.consent.benchmarks is True
    assert doc.value("fonts", "method") == "probe" and doc.value("fonts", "complete") is False
    assert doc.obs("fonts", "faces").status == "unavailable"  # type: ignore[union-attr]
    service = doc.value("browser", "worker_scopes")["service"]  # file:// has no origin to register one for
    assert service["status"] == "error" and service["note"], service
    if out := os.environ.get("LDS_CAPTURE_OUT"):
        await asyncio.to_thread(Path(out).write_text, json.dumps(data, indent=1, ensure_ascii=False) + "\n")


async def test_full_and_quick_modes_measure_the_same(lab: dict[str, Any]) -> None:
    """Relative throttling compares a device's full-mode capture with quick-mode session runs, so the control-set
    medians must agree between modes and between the two V8 setups involved: Playwright's default
    --disable-field-trial-config (how capture-host.json is made: Turbofan) and Chromium's field-trial config (how LDS
    starts a session browser: Turbolev). cpu.int_arith v1 measured 37 ms vs 11 ms across them."""
    chromium_or_skip()
    from playwright.async_api import async_playwright

    medians: dict[str, dict[str, float]] = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True)
        page = await browser.new_page(accept_downloads=True)
        await page.goto(PAGE.as_uri())
        await page.get_by_role("button", name="I agree, continue").click()
        await page.get_by_label("Device name").fill("modes")
        await page.get_by_role("button", name="Run Benchmarks").click()
        await page.get_by_text(re.compile(rf"Ready: \d+ observations, {len(SUITE)} benchmarks")).wait_for(
            timeout=240_000
        )
        async with page.expect_download() as dl:
            await page.get_by_role("button", name="Export JSON").click()
        data = json.loads(Path(await (await dl.value).path()).read_text(encoding="utf-8"))
        await browser.close()
        medians["full"] = {b["name"]: b["stats"]["median"] for b in data["benchmarks"] if b["correct"]}

        for _ in range(2):  # 7 samples catch a load burst now and then (js_objects ~1.3x): measure once more
            browser = await pw.chromium.launch(
                executable_path=str(CHROME), headless=True, ignore_default_args=["--disable-field-trial-config"]
            )
            page = await browser.new_page()
            await page.goto(f"{lab['origin']}/lab.html?mode=verify&nonce={lab['nonce']}&bench={','.join(CONTROL_SET)}")
            await page.locator("#lds-done").wait_for(timeout=120_000)
            await browser.close()
            medians["quick"] = {b["name"]: b["stats"]["median"] for b in lab["doc"]["benchmarks"] if b["correct"]}
            off = {
                n: max(medians["quick"][n], medians["full"][n]) / min(medians["quick"][n], medians["full"][n])
                for n in CONTROL_SET
            }
            if max(off.values()) <= 1.25:
                break
    assert max(off.values()) <= 1.25, (off, medians)


async def test_lan_mode_sends_to_lds_under_the_lan_csp() -> None:
    chromium_or_skip()
    from playwright.async_api import async_playwright

    page_html, token, got = PAGE.read_bytes(), secrets.token_urlsafe(24), dict[str, Any]()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:  # as lan.py: the page under its CSP, its service worker beside it
            files = {f"/c/{token}/": (page_html, "text/html; charset=utf-8", csp_for(page_html.decode())),
                     f"/c/{token}/capture-sw.js": (SW.read_bytes(), "text/javascript; charset=utf-8", SW_CSP)}  # fmt: skip
            if self.path not in files:
                return self.send_error(404)
            body, ctype, csp = files[self.path]
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Security-Policy", csp)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != f"/c/{token}/submit" or self.headers.get("Content-Type") != "application/json":
                return self.send_error(404)
            got["doc"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.socket = server_ssl(*self_signed("lds-capture")).wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True)
            page = await (await browser.new_context(ignore_https_errors=True)).new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)  # CSP violations
            sw_fetch = "An unknown error occurred when fetching the script."  # the untrusted certificate, below
            await page.goto(f"https://127.0.0.1:{srv.server_address[1]}/c/{token}/")
            await page.get_by_role("button", name="I agree, continue").click()
            await page.get_by_label("Device name").fill("LAN phone")
            await page.get_by_role("button", name="Scan Device").click()
            await page.get_by_text(re.compile(r"Ready: \d+ observations, 0 benchmarks")).wait_for(timeout=60_000)
            await page.get_by_role("button", name="Send to LDS").click()
            await page.get_by_text("Sent to LDS").wait_for(timeout=10_000)
            await browser.close()
    finally:
        srv.shutdown()
    assert [e for e in errors if e != sw_fetch] == [], errors
    doc = _check(got["doc"], [])
    assert doc.device.name == "LAN phone" and doc.conditions.secure_context is True
    # blob: workers under the LAN CSP; Chromium fetches no service worker script over a certificate it does not trust
    # (lan.py's is self-signed): the capture says so
    service = _workers_answer(doc, service=False)["service"]
    assert service["status"] == "error" and "Failed to register a ServiceWorker" in service["note"], service


async def test_the_webkit_verify_server_serves_the_service_worker() -> None:
    """The verify server of WebKit sessions (engines._CapturePage) serves capture-sw.js beside lab.html: the capture
    page's three worker scopes answer through it (in Chromium here; WebKitGTK loads the same page)."""
    chromium_or_skip()
    from playwright.async_api import async_playwright

    from lds.devicelab.engines import _CapturePage

    srv = _CapturePage()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=str(CHROME), headless=True)
            page = await browser.new_page()
            await page.goto(srv.url(()))
            await page.locator("#lds-done").wait_for(timeout=120_000)
            await browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
    _workers_answer(DeviceSnapshotDoc.model_validate(json.loads(srv.result or b"null")))
