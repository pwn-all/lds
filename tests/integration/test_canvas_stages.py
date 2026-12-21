"""Canvas stability by stage across builds and hosts (the stage rules of profile noise in numbers).

A profile-mode canvas export passes three stages: raster (Skia with its CPU paths, the fonts, the GPU or SwiftShader
draw the bitmap; getImageData shows it exactly), noise (patch 0007's rule on that bitmap, keyed by the profile only)
and encode (PNG). L9 says the export is static for (profile, machine, build, GPU driver, fonts). Here, per stage:

* two launches of one build give equal hashes (static), and the noise stage is the reference model of the raster
  stage on every build and CPU path: the rule moves with its input only;
* every verified LDS build of the same Chromium version on this host gives the native build's hashes (with another
  noise rule, profile_noise_v3 or not, its raster hashes);
* Skia's baseline CPU paths (`--disable-skia-runtime-opts`, as on a CPU without its optimised paths) and another font
  set move the raster stages by a counted number of pixels, and only the stages that draw text move with the fonts;
* the hashes equal tests/fixtures/canvas_stages.json for this host class (Chromium version, WebGL renderer, CPU
  instruction set, fonts); a class without an entry is skipped, saying how to record one
  (LDS_CANVAS_STAGES_RECORD=1 writes it); Intel and AMD GPUs likewise, skipped where the hardware is absent.

LDS_CANVAS_STAGES_OUT=<file> appends every measured comparison as a JSON line.
"""

import base64
import hashlib
import json
import os
import platform
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lds.platform import fontconfig
from lds.runtime.browser import emulation
from lds.runtime.browser.discovery import candidate_paths, lds_patch_info
from tests.conftest import NATIVE_CHROME, SESSION_GPU_FLAGS, chromium_or_skip
from tests.integration.test_native_profile_noise import LIB
from tests.support import lds_noise_model as M

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
REFERENCE = Path(__file__).resolve().parents[1] / "fixtures/canvas_stages.json"
SEED = "0123456789abcdef0123456789abcdef"
GPU_VENDORS = {"intel": ("0x8086", ("Intel",)), "amd": ("0x1002", ("AMD", "Radeon"))}


def _manifest(chrome: Path) -> dict:
    return lds_patch_info(chrome) or {}


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif("profile_noise" not in _manifest(NATIVE).get("features", []),
                       reason="no verified LDS Chromium build with profile_noise"),
]  # fmt: skip

PROBE = """async () => { LIB
  const out = {};
  for (const [name, cpu] of [['geom', false], ['text', false], ['full', false], ['geom', true], ['text', true]]) {
    const [w, h, draw] = IMAGES[name], c = canvas(w, h);  // willReadFrequently: Skia's CPU raster, never the GPU's
    draw(c.getContext('2d', {willReadFrequently: cpu}), w, h);
    out[name + (cpu ? '_cpu' : '')] = {w, h, raw: pixels(c), png: c.toDataURL()};
  }
  const c = canvas(64, 64), gl = c.getContext('webgl', {preserveDrawingBuffer: true}); drawGL(gl);
  const dbg = gl.getExtension('WEBGL_debug_renderer_info');
  out.webgl = {w: 64, h: 64, png: c.toDataURL()};
  out.renderer = dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  return out;
}""".replace("LIB", LIB)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def decoded(png: str) -> bytes:
    return M.decode_png(png)[2]


async def probe(chrome: Path, seed: str | None, *args: str, env: dict[str, str] | None = None) -> dict:
    from playwright.async_api import async_playwright

    flags = [*SESSION_GPU_FLAGS, *args, *([f"--lds-farbling-seed={seed}"] if seed else [])]
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(chrome), headless=True, args=flags,
                                           env={**os.environ, **env} if env else None)  # fmt: skip
        try:
            page = await browser.new_page()
            return await page.evaluate(PROBE)
        finally:
            await browser.close()


_runs: dict[tuple, dict] = {}


async def stages(chrome: Path, *args: str, again: bool = False, env: dict[str, str] | None = None) -> dict:
    """{"hashes": {stage: hash}, "bitmaps": {image: (w, h, raw, exported, rule)}, "renderer", "v3"} from a device and
    a profile launch of `chrome`; "v3": its noise has the translucent rule (profile_noise_v3)."""
    key = (str(chrome), args, tuple(sorted((env or {}).items())))
    if key in _runs and not again:
        return _runs[key]
    dev, prof = await probe(chrome, None, *args, env=env), await probe(chrome, SEED, *args, env=env)
    hashes, bitmaps = {}, {}
    for name in ("geom", "text", "full", "geom_cpu", "text_cpu", "webgl"):
        d, p = dev[name], prof[name]
        raw = base64.b64decode(d["raw"]) if "raw" in d else decoded(d["png"])  # WebGL: the drawing buffer exported
        if "raw" in d:
            assert base64.b64decode(p["raw"]) == raw, name  # getImageData stays exact in profile mode
        exported = decoded(p["png"])
        bitmaps[name] = (d["w"], d["h"], raw, exported, "webgl" if name == "webgl" else "2d")
        hashes |= {f"raster.{name}": digest(raw), f"noise.{name}": digest(exported),
                   f"encode.{name}": digest(p["png"].encode())}  # fmt: skip
    v3 = "profile_noise_v3" in _manifest(chrome).get("features", [])
    v4 = "profile_noise_v4" in _manifest(chrome).get("features", [])  # patch 0095: the keyed pairs
    _runs[key] = {"hashes": hashes, "bitmaps": bitmaps, "renderer": dev["renderer"], "v3": v3, "v4": v4}
    return _runs[key]


def assert_noise_is_the_model(run: dict) -> None:
    for name, (w, h, raw, exported, rule) in run["bitmaps"].items():
        assert exported == M.noise_pixels(raw, w, h, SEED, rule, translucent=run["v3"], v4=run["v4"]), name


def moved(a: dict, b: dict) -> dict[str, int]:
    """{stage: pixels that differ} between two runs, for every stage whose hash differs (encode: 1 = other bytes)."""
    out = {}
    for stage, h in a["hashes"].items():
        if b["hashes"][stage] != h:
            kind, name = stage.split(".")
            if kind == "encode":
                out[stage] = 1
                continue
            x, y = a["bitmaps"][name][2 if kind == "raster" else 3], b["bitmaps"][name][2 if kind == "raster" else 3]
            out[stage] = sum(x[i : i + 4] != y[i : i + 4] for i in range(0, len(x), 4))
    return out


def report(**row: object) -> None:
    line = json.dumps(row, sort_keys=True)
    print("L9", line)
    if out := os.environ.get("LDS_CANVAS_STAGES_OUT"):
        with open(out, "a") as f:
            f.write(line + "\n")


def cpu_isa() -> str:
    if platform.machine().lower() in ("arm64", "aarch64"):
        return "arm64"
    flags = emulation.host_cpu_flags()
    if {"avx512f", "avx512bw", "avx512dq", "avx512vl"} <= flags:
        return "avx512"
    return "avx2" if {"avx2", "fma"} <= flags else "sse"


def fonts() -> str:
    """Hash of the font files fontconfig offers this user: another set moves the text stages (L9)."""
    if not fontconfig.available("fc-list"):
        return "unknown"
    files = fc("fc-list", "--format", "%{file}\n")
    return digest("\n".join(sorted(set(files.splitlines()))).encode())[:12]


def fc(*argv: str) -> str:
    """A fontconfig tool's output: the tool, else (Windows, macOS) the library answering for it."""
    if shutil.which(argv[0]):
        return subprocess.run(list(argv), capture_output=True, text=True).stdout
    return fontconfig.emulate(list(argv), None, fontconfig.library_path())[1]


def host_class(chrome: Path, renderer: str) -> str:
    return f"{_manifest(chrome).get('chromium_version')} | {renderer} | {cpu_isa()} | fonts {fonts()}"


def against_reference(chrome: Path, run: dict) -> None:
    key = host_class(chrome, run["renderer"])
    refs = json.loads(REFERENCE.read_text()) if REFERENCE.exists() else {}
    if os.environ.get("LDS_CANVAS_STAGES_RECORD") == "1":
        refs[key] = {"hashes": run["hashes"], "chrome_sha256": _manifest(chrome).get("chrome_sha256"),
                     "recorded": datetime.now(UTC).strftime("%Y-%m-%d")}  # fmt: skip
        REFERENCE.write_text(json.dumps(refs, indent=1, sort_keys=True) + "\n")
    if key not in refs:
        pytest.skip(f"no reference for {key!r} in {REFERENCE.name}: record one with LDS_CANVAS_STAGES_RECORD=1")
    want = refs[key]["hashes"]
    report(compare="reference", host_class=key, differ=sorted(s for s in want if run["hashes"].get(s) != want[s]))
    assert run["hashes"] == want


async def test_stages_are_static_and_the_noise_stage_is_the_model():
    chromium_or_skip()
    first = await stages(NATIVE)
    second = await stages(NATIVE, again=True)
    assert second["hashes"] == first["hashes"]
    assert_noise_is_the_model(first)
    report(compare="relaunch", build=str(NATIVE), stages=len(first["hashes"]), moved=moved(first, second))


async def test_every_build_of_this_version_gives_the_same_stages():
    chromium_or_skip()
    version = _manifest(NATIVE).get("chromium_version")
    others = [
        b.path for b in candidate_paths()
        if b.path != NATIVE.resolve() and _manifest(b.path).get("chromium_version") == version
        and "profile_noise" in _manifest(b.path).get("features", [])
    ]  # fmt: skip
    if not others:
        pytest.skip(f"no other verified LDS build of {version} with profile_noise on this host")
    base = await stages(NATIVE)
    for chrome in others:
        run = await stages(chrome)
        assert_noise_is_the_model(run)
        report(compare="build", build=str(chrome), base=str(NATIVE), moved=moved(base, run))
        # another noise rule (a build without profile_noise_v3 or v4) moves the noise and encode stages, never the raster
        same_rules = (run["v3"], run["v4"]) == (base["v3"], base["v4"])
        differ = [s for s in moved(base, run) if same_rules or s.startswith("raster.")]
        assert differ == [], (str(chrome), moved(base, run))


async def test_skia_baseline_cpu_paths_move_raster_stages_and_the_noise_follows_the_model():
    chromium_or_skip()
    base = await stages(NATIVE)
    run = await stages(NATIVE, "--disable-skia-runtime-opts")
    assert_noise_is_the_model(run)
    shift = moved(base, run)
    report(compare="skia_baseline_cpu_paths", build=str(NATIVE), isa=cpu_isa(), moved=shift)
    # a raster stage that did not move leaves its export alone: the noise reads nothing but the bitmap and the key
    for name in base["bitmaps"]:
        if f"raster.{name}" not in shift:
            assert f"noise.{name}" not in shift and f"encode.{name}" not in shift, name


async def test_another_font_set_moves_only_the_stages_that_draw_text(tmp_path):
    """L9's fonts: the same build with fontconfig offering one other font file (FONTCONFIG_FILE, as another host's
    font set would)."""
    chromium_or_skip()
    used = {fc("fc-match", "--format", "%{file}", family) for family in ("Times New Roman", "Arial")}
    listed = fc("fc-list", "--format", "%{file}\n").splitlines()
    other = next((f for f in sorted(listed) if f not in used and f.endswith((".ttf", ".otf"))), None)
    if other is None:
        pytest.skip("this host has a single font file: no other font set to compare with")
    (tmp_path / "fonts").mkdir()
    shutil.copy(other, tmp_path / "fonts")
    (tmp_path / "fonts.conf").write_text(f"<?xml version='1.0'?><fontconfig><dir>{tmp_path / 'fonts'}</dir>"
                                         f"<cachedir>{tmp_path / 'cache'}</cachedir></fontconfig>")  # fmt: skip
    base = await stages(NATIVE)
    run = await stages(NATIVE, env={"FONTCONFIG_FILE": str(tmp_path / "fonts.conf")})
    assert_noise_is_the_model(run)
    shift = moved(base, run)
    report(compare="font_set", build=str(NATIVE), font=Path(other).name, moved=shift)
    texts = ("text", "full", "text_cpu")  # the images with text, all three stages
    assert {s.split(".")[1] for s in shift} == set(texts)
    assert all(f"{kind}.{name}" in shift for kind in ("raster", "noise", "encode") for name in texts)


async def test_stages_match_the_reference_of_this_host_class():
    chromium_or_skip()
    against_reference(NATIVE, await stages(NATIVE))


def _gpu(vendor_id: str) -> bool:
    return any(f.read_text().strip() == vendor_id for f in Path("/sys/class/drm").glob("card*/device/vendor"))


@pytest.mark.parametrize("vendor", sorted(GPU_VENDORS))
async def test_a_hardware_gpu_matches_its_reference(vendor):
    """shortcut: written without the hardware (this host has none); the flags may need tuning on the first such host."""
    chromium_or_skip()
    vendor_id, names = GPU_VENDORS[vendor]
    if not _gpu(vendor_id):
        pytest.skip(f"no {vendor} GPU on this host (no /sys/class/drm/card*/device/vendor {vendor_id})")
    run = await stages(NATIVE, "--ignore-gpu-blocklist", "--enable-gpu-rasterization")
    if not any(n in run["renderer"] for n in names):
        pytest.skip(f"Chromium did not render on the {vendor} GPU (WebGL renderer {run['renderer']!r})")
    assert_noise_is_the_model(run)
    against_reference(NATIVE, run)
