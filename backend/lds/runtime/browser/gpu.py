"""This machine's GPU for WebGL: the baseline a build shows here in each launch context (a desktop session,
a window station without one, headless, Xvfb: the GPU one may use differs), WebGL "auto" (two modes:
the host GPU where the context has one and the profile presents this host's OS, else SwiftShader) and GPU identity
masked as a generalised bucket (strings, GPUAdapterInfo, limits and extensions of a representative GPU of this
machine's vendor and generation from gpu_buckets.json; on SwiftShader the software bucket, so pages never read the
SwiftShader string; a Mac, Android or iOS profile's its OS's bucket on any host, a Windows profile's a Direct3D 11
one)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import re
import shutil
import signal
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psutil

from lds.core.logging import get_logger
from lds.core.paths import ensure_private_dir
from lds.platform.process import still_running
from lds.schemas.environment import (
    PLS_REPORTED,
    REPORTED_LIMITS,
    WEBGPU_LIMITS,
    BrowserEnvironmentConfig,
    WebGLCaps,
    WebGLIdentity,
    WebGPUCaps,
    WebGPUIdentity,
    ext_param_limits,
)

log = get_logger(__name__)
MARK = "LDS-GPU-PROBE"
# What a page with a fresh profile sees: WebGL1's unmasked strings and what a shader samples from a 1x1 red texture
# (RGBA bytes), or {} without a context (a blocklisted GPU).
PROBE_PAGE = "data:text/html," + quote(
    "<script>const c = document.createElement('canvas').getContext('webgl');"
    "const e = c && c.getExtension('WEBGL_debug_renderer_info');"
    "const sampled = c && (() => { const s = (t, src) => { const o = c.createShader(t); c.shaderSource(o, src);"
    "c.compileShader(o); return o; }; const p = c.createProgram();"
    "c.attachShader(p, s(c.VERTEX_SHADER, 'attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }'));"
    "c.attachShader(p, s(c.FRAGMENT_SHADER, 'precision mediump float; uniform sampler2D t; "
    "void main() { gl_FragColor = texture2D(t, vec2(0.5)); }')); c.linkProgram(p); c.useProgram(p);"
    "c.bindBuffer(c.ARRAY_BUFFER, c.createBuffer());"
    "c.bufferData(c.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), c.STATIC_DRAW);"
    "c.enableVertexAttribArray(0); c.vertexAttribPointer(0, 2, c.FLOAT, false, 0, 0);"
    "c.bindTexture(c.TEXTURE_2D, c.createTexture()); c.texParameteri(c.TEXTURE_2D, c.TEXTURE_MIN_FILTER, c.NEAREST);"
    "c.texImage2D(c.TEXTURE_2D, 0, c.RGBA, 1, 1, 0, c.RGBA, c.UNSIGNED_BYTE, new Uint8Array([255, 0, 0, 255]));"
    "c.drawArrays(c.TRIANGLES, 0, 3); const px = new Uint8Array(4);"
    "c.readPixels(0, 0, 1, 1, c.RGBA, c.UNSIGNED_BYTE, px); return Array.from(px); })();"
    f"console.log('{MARK}' + JSON.stringify(c ? {{vendor: e && c.getParameter(e.UNMASKED_VENDOR_WEBGL), "
    "renderer: e && c.getParameter(e.UNMASKED_RENDERER_WEBGL), sampled} : {}));</script>"
)
RED = [255, 0, 0, 255]
NO_SAMPLING = (
    "WebGL on this machine's GPU ({renderer}) samples a red texture as {sampled}, not red (a build or driver that "
    "binds no texture: LDS Chromium build 26 on a Mac): profiles with WebGL auto render on SwiftShader"
)
_LINE = re.compile(MARK + r'(\{.*\})", source: ')
# The raster probe (frontend/raster.html, built next to the capture page): render.canvas_cpu under one raster class
RASTER_PAGE = Path(__file__).resolve().parents[2] / "web" / "dist" / "raster.html"
RASTER_KEYS = ("geometry", "blend", "readback")
_RASTER_LINE = re.compile(r'LDS-RASTER-PROBE(\{.*\})", source: ')
# The capture page's own WebGL and WebGPU probes of what Device Lab weighs a host GPU by (frontend/gpu-probe.html,
# built next to it): each launch context's probe records them, so no Device Lab session has to
CAPS_PAGE = RASTER_PAGE.with_name("gpu-probe.html")
CAPS_KEYS = ("webgl.extensions", "webgl2.extensions", "webgl.limits", "webgl2.limits", "webgl.precision",
             "webgl2.samples", "webgpu.available", "webgl.computed_precision", "webgl2.msaa_levels",
             "webgpu.features", "webgpu.limits")  # fmt: skip
_CAPS_LINE = re.compile(r'LDS-GPU-CAPS(\{.*\})", source: ')
SWIFTSHADER_RISK = (
    "Chromium warns that --enable-unsafe-swiftshader lowers security for untrusted content: the software renderer "
    "runs in the GPU process, which a malicious page's WebGL can attack more easily than a GPU driver"
)
NO_PROBE = "LDS_GPU_PROBE=false turns the check off"


@functools.cache
def table() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(__file__).with_name("gpu_buckets.json").read_text(encoding="utf-8"))
    return data


def merge_limits(*limits: Any) -> dict[str, Any]:
    """One value per limit over WebGL1/WebGL2 dicts: the lower one; [w, h] pairs (viewport) count as min(w, h)."""
    out: dict[str, Any] = {}
    for lim in limits:
        for name, value in (lim if isinstance(lim, dict) else {}).items():
            v = min(value) if isinstance(value, list) and value and all(isinstance(x, int) for x in value) else value
            out[name] = min(out[name], v) if isinstance(out.get(name), int) and isinstance(v, int) else v
    return out


def swiftshader_caps(features: Iterable[str] = ()) -> dict[str, Any]:
    """What SwiftShader shows a page in this Chromium (gpu_buckets.json "swiftshader", snapshot keys: limits,
    extensions, precision, sample counts), measured with the LDS build on a host without a GPU: what WebGL auto weighs
    a GPU host's own values against. A build with swiftshader_limits shows its raised limits (patch
    0023, "swiftshader_limits") when a profile asks for more than the stock ones (raises_limits), with 2, 8 and 16
    samples (patch 0025, "swiftshader_msaa") and viewports reported up to 65536 ("swiftshader_viewport"); the
    extensions of patch 0025's ext mode ("swiftshader_ext") and of the stock parallel-compile switch when its
    allow-lists name them (gained_extensions)."""
    t = table()
    ref = dict(t["swiftshader"])
    features = set(features)
    if "swiftshader_limits" in features:
        ref |= t["swiftshader_limits"]
        if "swiftshader_msaa" in features:
            ref["webgl2.limits"] = {**ref["webgl2.limits"], **t["swiftshader_msaa"]["webgl2.limits"]}
            ref |= {k: v for k, v in t["swiftshader_msaa"].items() if k != "webgl2.limits"}
        if "swiftshader_point_lod" in features:  # patch 0023: points to 1024, a LOD bias to 126
            key = "webgl.extension_parameters"
            ref[key] = {**ref[key], **t["swiftshader_point_lod"][key]}
        if "swiftshader_viewport" in features:  # patch 0023: viewports reported to 65536, drawn to 16384
            for ctx in ("webgl.limits", "webgl2.limits"):
                ref[ctx] = {**ref[ctx], **t["swiftshader_viewport"][ctx]}
    # the parallel-compile switch is stock ANGLE: every build has it
    for mode in ("swiftshader_parallel", *(["swiftshader_ext"] if "swiftshader_ext" in features else [])):
        for ctx in ("webgl.extensions", "webgl2.extensions"):
            ref[ctx] = sorted({*ref[ctx], *t[mode][ctx]})
    return ref


def raises_limits(caps: WebGLCaps | None) -> bool:
    """`caps` has a limit above stock SwiftShader's, or sample counts it lacks: the launch turns SwiftShader's raised
    limits on (patch 0023, with 2, 8 and 16 samples patch 0025, --lds-swiftshader=limits), and --lds-webgl-caps
    lowers every limit and sample list to the profile's."""
    ref = table()["swiftshader"]
    stock = merge_limits(ref["webgl.limits"], ref["webgl2.limits"])
    stock |= ext_param_limits(ref["webgl.extension_parameters"])  # its point size, LOD bias...
    counts = {c for v in ref["webgl2.samples"].values() for c in v}
    return any(
        isinstance(stock.get(k), int) and v > stock[k]
        for k, v in (caps.limits if caps else {}).items()
        if k not in REPORTED_LIMITS and k != "MIN_PROGRAM_TEXEL_OFFSET"
    ) or any(not set(v) <= counts for v in (caps.samples if caps else {}).values())


def gained_extensions(caps: WebGLCaps | None, mode: str) -> list[str]:
    """The extensions of `caps`' allow-lists that SwiftShader shows only in `mode` ("swiftshader_ext": patch 0025's
    --lds-swiftshader=ext; "swiftshader_parallel": the stock --enable-angle-features=enableParallelCompileAndLink)."""
    gained = table()[mode]
    return sorted(
        {x for ctx, own in (("webgl", caps.ext1 if caps else None), ("webgl2", caps.ext2 if caps else None))
         for x in own or () if x in gained[f"{ctx}.extensions"]}
    )  # fmt: skip


# WebGPU features SwiftShader's ext mode adds in a build with their LDS feature: patch 0054's 16-bit
# float and integer arithmetic and buffer access (Vulkan shaderFloat16, shaderInt16, storageBuffer16BitAccess), patch
# 0055's PrimitiveId in fragment shaders without geometry shaders.
EXT_WEBGPU_BUILD = {
    "shader-f16": "swiftshader_shader_f16",
    "primitive-index": "swiftshader_primitive_index",
    "atomic-vec2u-min-max": "swiftshader_atomic_vec2u",
}


def ext_webgpu_features(features: Iterable[str] = ()) -> list[str]:
    """The WebGPU features SwiftShader's adapter shows only in its ext mode (--lds-swiftshader=ext) in a build with
    `features`: patch 0025's (gpu_buckets.json "swiftshader_webgpu_ext") and those of EXT_WEBGPU_BUILD it has."""
    features = set(features)
    own = table()["swiftshader_webgpu_ext"]["webgpu.features"]
    return sorted({*own, *(name for name, feature in EXT_WEBGPU_BUILD.items() if feature in features)})


def subgroup_sizes(adapter: Any, *, defaults: bool = False) -> list[int] | None:
    """Only use architecture defaults for device profiles. A host probe must measure both sizes."""
    if not isinstance(adapter, dict):
        return None
    lo, hi = adapter.get("subgroup_min_size"), adapter.get("subgroup_max_size")
    if type(lo) is int and type(hi) is int:
        return [lo, hi]
    if defaults and lo is None and hi is None:
        vendor: dict[str, list[int]] = table()["subgroup_sizes"].get(str(adapter.get("vendor")).lower(), {})
        return vendor.get(str(adapter.get("architecture")).lower(), vendor.get("*"))
    return None


def swiftshader_webgpu(features: Iterable[str] = ()) -> dict[str, Any]:
    """What SwiftShader's Vulkan adapter shows a page at Chromium's safe level (gpu_buckets.json "swiftshader_webgpu",
    snapshot keys; patch 0028's --lds-webgpu-software): with swiftshader_webgpu_limits its limits in LDS's limits mode
    (patches 0023 and 0029), with swiftshader_ext the features of its ext mode (patches 0025, 0054, 0055:
    ext_webgpu_features), as the launch turns each on for a profile that needs it (raises_webgpu_limits,
    gained_webgpu_features)."""
    t, features = table(), set(features)
    ref = dict(t["swiftshader_webgpu"])
    if {"swiftshader_limits", "swiftshader_webgpu_limits"} <= features:
        ref["webgpu.limits"] = {**ref["webgpu.limits"], **t["swiftshader_webgpu_limits"]["webgpu.limits"]}
        if "swiftshader_buffers" in features:
            ref["webgpu.limits"].update(t["swiftshader_buffers"])
    if "swiftshader_ext" in features:
        ref["webgpu.features"] = sorted({*ref["webgpu.features"], *ext_webgpu_features(features)})
    return ref


def raises_webgpu_limits(caps: WebGPUCaps | None) -> bool:
    """`caps` has a WebGPU limit better than stock SwiftShader's: the launch turns SwiftShader's raised limits on
    (--lds-swiftshader=limits) and --lds-webgpu-caps lowers them to the profile's."""
    stock = table()["swiftshader_webgpu"]["webgpu.limits"]
    return any(
        isinstance(stock.get(k), int) and (v > stock[k] if WEBGPU_LIMITS[k][0] == "max" else v < stock[k])
        for k, v in (caps.limits if caps else {}).items()
    )


def gained_webgpu_features(caps: WebGPUCaps | None, features: Iterable[str] = ()) -> list[str]:
    """The features of `caps`' allow-list SwiftShader's adapter shows only in its ext mode, in a build with
    `features` (ext_webgpu_features)."""
    return sorted(set(caps.features or ()) & set(ext_webgpu_features(features))) if caps else []


# What getTranslatedShaderSource returns on the ANGLE backend a renderer string names (Chromium 157: DisplayD3D,
# DisplayMtl, DisplayGL, vk_renderer); the first token found wins ("OpenGL ES" before "OpenGL").
SHADER_LANGUAGES = (("Direct3D11", "hlsl"), ("D3D11", "hlsl"), ("Metal", "msl"), ("OpenGL ES", "essl"),
                    ("Vulkan", "spirv"), ("OpenGL", "glsl"))  # fmt: skip
# The vendor of "ANGLE (<vendor>, ...)" whose ANGLE workarounds change a translation (patch 0026's vendors)
SHADER_VENDORS = (("nvidia", "nvidia"), ("amd", "amd"), ("ati", "amd"), ("intel", "intel"), ("apple", "apple"),
                  ("arm", "arm"), ("qualcomm", "qualcomm"), ("imagination", "powervr"),
                  ("powervr", "powervr"))  # fmt: skip
TRANSLATED = ("hlsl", "msl", "essl")  # the languages patch 0026 translates to


def shader_language(renderer: str | None) -> str | None:
    """hlsl, msl, essl, spirv (ANGLE Vulkan's SPIR-V dump) or glsl for an ANGLE renderer string; None for another."""
    m = re.fullmatch(r"ANGLE \([^,]*,(.*)\)", renderer or "")
    return next((lang for token, lang in SHADER_LANGUAGES if token in m.group(1)), None) if m else None


def shader_output(renderer: str | None) -> str | None:
    """--lds-angle-shader-output for a device of `renderer` (patch 0026): "<hlsl|msl|essl>:<vendor>"; None for the
    other backends."""
    lang = shader_language(renderer)
    if lang not in TRANSLATED:
        return None
    vendor = str(renderer)[len("ANGLE (") :].split(",")[0].strip().lower()
    return f"{lang}:{next((v for prefix, v in SHADER_VENDORS if vendor.startswith(prefix)), 'other')}"


def translated_shader(renderer: str | None, backend: str, features: Iterable[str]) -> str | None:
    """How a reported renderer's WEBGL_debug_shaders is answered: "output" (patch 0026 translates for its backend),
    "own" (the session's backend is its: SwiftShader is ANGLE Vulkan), None (not at all: the extension is hidden, a
    translation would name the host's backend)."""
    lang = shader_language(renderer)
    if lang in TRANSLATED and "angle_shader_output" in set(features):
        return "output"
    return "own" if lang == "spirv" and backend == "swiftshader" else None


PVRTC = "WEBGL_compressed_texture_pvrtc"


def pvrtc_decoded(renderer: str | None, features: Iterable[str]) -> bool:
    """SwiftShader shows PVRTC for this reported renderer: patch 0081 (feature angle_pvrtc) decodes it on upload in
    ANGLE's Vulkan backend when the launch passes an Apple GPU's --lds-angle-shader-output (patch 0026)."""
    return {"angle_pvrtc", "angle_shader_output"} <= set(features) and (shader_output(renderer) or "").endswith(
        ":apple"
    )


def is_software(renderer: str | None) -> bool:
    return bool(renderer and re.search(table()["software"]["match"], renderer, re.I))


def webgl_backend(webgl: str, baseline: dict[str, Any] | None, os_name: str | None = None) -> str:
    """The backend a launch uses (two modes): "auto" is this host's GPU when the build showed
    hardware WebGL in the launch's context (`baseline`: Baselines.get with it; not checked yet: the host GPU, stock)
    and the profile presents this host's OS (`os_name`, None: this host's), else SwiftShader (stock --use-angle=
    swiftshader --enable-unsafe-swiftshader), which draws as the device's class on every host. An explicit choice is
    kept (another OS's profile on "gpu": a warning, host_gpu_rendering)."""
    if webgl != "auto":
        return webgl
    if os_name not in (None, host_os()) or (baseline or {}).get("gpu.hardware") is False:
        return "swiftshader"
    return "gpu"


def backend_for(env: BrowserEnvironmentConfig, baseline: dict[str, Any] | None) -> str:
    """webgl_backend for a profile: its WebGL choice under its presented OS."""
    return webgl_backend(env.webgl, baseline, profile_os(env))


def rendering(backend: str, baseline: dict[str, Any] | None) -> str:
    """What draws a launch's WebGL, as the session's mode shows it: SwiftShader, the GPU's renderer string or off."""
    if backend == "disabled":
        return "WebGL off"
    if backend == "swiftshader":
        return "SwiftShader (software)"
    return (baseline or {}).get("gpu.unmasked_renderer") or "this host's GPU (not checked yet)"


def gpu_vendor(renderer: str | None) -> str | None:
    """The vendor (SHADER_VENDORS' names) a renderer string names: ANGLE's "(<vendor>, ...)", else the first vendor
    in it (Safari's "Apple GPU", Mesa's); None for none (SwiftShader's Google, Microsoft's WARP)."""
    m = re.fullmatch(r"ANGLE \(([^,]*),.*\)", renderer or "", re.S)
    text = (m.group(1) if m else renderer or "").lower()
    return next((v for name, v in SHADER_VENDORS if re.search(rf"\b{name}\b", text)), None)


def shader_arithmetic(identity: dict[str, Any]) -> str | None:
    """The captured device's arithmetic on the software GPU. Prefer the adapter to ANGLE's wrapper."""
    if identity.get("mode") != "device":
        return None
    adapter = identity.get("webgpu") or {}
    vendor = (adapter.get("vendor") or "").strip().lower()
    architecture = (adapter.get("architecture") or "").strip().lower()
    renderer = identity.get("unmasked_renderer") or ""
    if re.search(r"swiftshader|llvmpipe|software rasterizer|microsoft basic render driver", renderer, re.I):
        return None
    fallback = gpu_vendor(renderer) or gpu_vendor(identity.get("unmasked_vendor"))
    if vendor == "apple" or (not vendor and fallback == "apple"):
        return "apple"
    if vendor in ("arm", "mali") or (
        not vendor
        and (
            fallback == "arm"
            or architecture in ("valhall", "bifrost", "midgard")
            or re.search(r"\bMali\b", renderer, re.I)
        )
    ):
        return "mali"
    return "generic" if vendor or architecture or renderer or identity.get("unmasked_vendor") else None


def vendor_mismatch(identity: str | None, baseline: dict[str, Any] | None) -> tuple[str, str] | None:
    """(the identity's GPU vendor, this host GPU's) when they differ: a launch on this host's GPU then shows its
    pixels, precision and vendor extensions under another vendor's strings (host_gpu_vendor)."""
    ours, theirs = gpu_vendor((baseline or {}).get("gpu.unmasked_renderer")), gpu_vendor(identity)
    return (theirs, ours) if ours and theirs and ours != theirs else None


def host_os() -> str:
    """This machine's OS as target_os names it (read when called: tests set gpu.sys)."""
    p = sys.platform
    return "linux" if p.startswith("linux") else {"darwin": "macos", "win32": "windows"}.get(p, p)


NOT_CHECKED = "this machine's GPU has not been checked with this build yet"


def profile_os(env: BrowserEnvironmentConfig) -> str:
    """The OS the profile presents (none declared: this machine's own)."""
    from lds.services.chrome_ranges import target_os

    return target_os(env) or host_os()


def mac_profile(env: BrowserEnvironmentConfig) -> bool:
    return profile_os(env) == "macos"


def bucket_os(env: BrowserEnvironmentConfig) -> str:
    """profile_os, with "macos-x86" for an Intel Mac identity (an x86 raster class): the Apple bucket is Apple
    silicon's, and an Apple GPU never comes with an x86 CPU."""
    from lds.runtime.browser.emulation import raster_arch

    os_name = profile_os(env)
    return "macos-x86" if os_name == "macos" and raster_arch(env) != "arm64" else os_name


def bucket_for(
    webgl: str, baseline: dict[str, Any] | None, os_name: str | None = None
) -> tuple[dict[str, Any] | None, str]:
    """(bucket with its "strings" [unmasked vendor, renderer], why there is none) for what renders WebGL with this
    effective backend under a profile of `os_name` (the bucket follows the profile's OS): a Mac, Android or
    iOS profile's is its OS's bucket whatever renders (Chrome there reports ANGLE Metal, its phone GPU, WebKit's Apple
    GPU); a Windows profile's is the Direct3D 11 bucket of SwiftShader or of this host's GPU class; a Linux one's (None
    too) the software bucket on SwiftShader and on "gpu" without a GPU (headless Chromium falls back to SwiftShader;
    headed, no WebGL at all), else this host's GPU class by the renderer it showed. Another OS has none."""
    if webgl == "disabled":
        return None, "WebGL is off"
    t = table()
    if os_name in ("macos", "android", "ios"):
        return t["apple" if os_name == "macos" else os_name], ""
    if os_name not in (None, "linux", "windows"):
        return None, f"gpu_buckets.json has no bucket for a {os_name} profile (none captured from such a device)"
    if webgl == "swiftshader" or (baseline or {}).get("gpu.hardware") is False:
        return (t["windows"][0] if os_name == "windows" else t["software"]), ""  # windows[0]: SwiftShader's
    if not baseline or "gpu.hardware" not in baseline:
        return None, NOT_CHECKED
    renderer = baseline.get("gpu.unmasked_renderer") or ""
    if os_name == "windows":
        found = next((b for b in t["windows"] if re.search(b["match"], renderer, re.I)), None)
        why = f"its renderer {renderer!r} is in no Windows bucket of gpu_buckets.json (from captured Windows devices)"
        return found, "" if found else why
    backend = "vulkan" if "Vulkan" in renderer else "opengl" if "OpenGL" in renderer else ""
    for b in table()["buckets"]:
        if backend in b and re.search(b["match"], renderer, re.I):
            return {**b, "strings": b[backend]}, ""
    return None, f"its renderer {renderer!r} is in no bucket of gpu_buckets.json"


def bucket_caps(bucket: dict[str, Any]) -> WebGLCaps:
    """A bucket's caps: its limits (a name in "limits", or a captured device's own) and allow-lists; an OS bucket's
    captured shader precision and sample counts too."""
    t = table()
    limits = bucket["limits"] if isinstance(bucket["limits"], dict) else t["limits"][bucket["limits"]]
    return WebGLCaps(
        limits=limits,
        precision=bucket.get("precision", {}),
        samples=bucket.get("samples", {}),
        **bucket.get("extensions", t["extensions"]),
    )


def lower(own: WebGLCaps | None, bucket: WebGLCaps) -> WebGLCaps:
    """The bucket's caps under a profile's own (a captured device's): its own allow-lists, precision and sample counts
    stay, limits take the lower value of the two; patch 0005 then lowers to the host's, so nothing is ever raised."""
    if own is None:
        return bucket
    limits = {**bucket.limits, **{k: min(v, bucket.limits.get(k, v)) for k, v in own.limits.items()}}
    return own.model_copy(
        update={
            "ext1": bucket.ext1 if own.ext1 is None else own.ext1,
            "ext2": bucket.ext2 if own.ext2 is None else own.ext2,
            "limits": limits,
            "precision": own.precision or bucket.precision,
            "samples": own.samples or bucket.samples,
        }
    )


def resolve(
    env: BrowserEnvironmentConfig, baseline: dict[str, Any] | None, features: Iterable[str] = ()
) -> BrowserEnvironmentConfig:
    """The environment a launch applies: WebGL auto as its backend; masked as the bucket's strings, GPUAdapterInfo and
    caps, or WEBGL_debug_renderer_info removed when no bucket fits (a GPU not in the table, or not checked yet; a
    profile of another OS than this host's is refused then: foreign_without_bucket)."""
    webgl = backend_for(env, baseline)
    ident, caps = env.webgl_identity, env.webgl_caps
    if ident and ident.mode == "masked":
        bucket, _ = bucket_for(webgl, baseline, bucket_os(env))
        if bucket is None:
            ident = WebGLIdentity(mode="masked")
        else:
            vendor, renderer = bucket["strings"]
            ident = WebGLIdentity(
                mode="masked",
                unmasked_vendor=vendor,
                unmasked_renderer=renderer,
                webgpu=WebGPUIdentity(**bucket["webgpu"]),
            )
            defaults = bucket_caps(bucket)
            software = webgl == "swiftshader" or (baseline or {}).get("gpu.hardware") is False
            if software:  # what this build's SwiftShader can show: a Windows bucket's 32767 viewport is above 16384
                shown = swiftshader_caps(features)
                available = merge_limits(shown["webgl.limits"], shown["webgl2.limits"])
                available |= ext_param_limits(shown["webgl.extension_parameters"])  # its point size, LOD bias...
                defaults.limits = {  # REPORTED_LIMITS: patch 0020 reports the device's, also above SwiftShader's
                    name: value if name in REPORTED_LIMITS else min(value, available.get(name, value))
                    for name, value in defaults.limits.items()
                }
            caps = lower(caps, defaults)
            # a translated shader names the backend that renders: the Apple bucket's Metal elsewhere is patch 0026's
            # MSL (emulation passes it), without it WEBGL_debug_shaders is not offered
            renders = "spirv" if software else shader_language((baseline or {}).get("gpu.unmasked_renderer"))
            if shader_language(renderer) != renders and translated_shader(renderer, webgl, features) is None:
                drop = {k: [x for x in getattr(caps, k) or () if x != "WEBGL_debug_shaders"] for k in ("ext1", "ext2")}
                caps = caps.model_copy(update=drop)
    return env.model_copy(update={"webgl": webgl, "webgl_identity": ident, "webgl_caps": caps})


def above_swiftshader(bucket: dict[str, Any], features: Iterable[str] = ()) -> list[str]:
    """the bucket's values SwiftShader in this build cannot show ("NAME shown (bucket's)"), which resolve()
    lowers to its own: its subpixel bits, a build's viewport without swiftshader_viewport, a stock build's point size
    and LOD bias; without webgl_caps_pls_reported the pixel local storage planes it shares with the colour
    attachments when the bucket offers the extension (reported only with that feature: REPORTED_LIMITS)."""
    shown = swiftshader_caps(features)
    available = merge_limits(shown["webgl.limits"], shown["webgl2.limits"])
    available |= ext_param_limits(shown["webgl.extension_parameters"])
    limits = bucket_caps(bucket).limits
    out = [f"{k} {available[k]} ({v})" for k, v in sorted(limits.items()) if k not in REPORTED_LIMITS
           and k != "MIN_PROGRAM_TEXEL_OFFSET" and isinstance(available.get(k), int) and v > available[k]]  # fmt: skip
    planes = limits.get(PLS_REPORTED, 16)  # a bucket without the value: the captured GPUs' 16
    pls = "WEBGL_shader_pixel_local_storage" in (bucket_caps(bucket).ext2 or ()) and planes > 8
    if pls and "webgl_caps_pls_reported" not in set(features):
        out.append(f"{PLS_REPORTED} 8 ({planes})")
    return out


def foreign_without_bucket(env: BrowserEnvironmentConfig) -> bool:
    """`env` as resolve() left it is masked without a bucket under a profile of another OS than this host's: its
    strings would be this host's GPU's or none, which no device of that OS shows, so it does not start."""
    ident = env.webgl_identity
    masked = bool(ident and ident.mode == "masked" and not ident.unmasked_renderer and env.webgl != "disabled")
    return masked and bucket_os(env) != host_os()


RDS_POLICY = (
    "an RDP session's default adapter is Microsoft's Basic Render Driver (software): the policy \"Use hardware "
    'graphics adapters for all Remote Desktop Services sessions" (HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows NT'
    "\\Terminal Services, bEnumerateHWBeforeSW=1) gives RDP sessions the GPU, or move the session to the console "
    "(tscon)"
)


def doctor_check(
    seen: dict[str, Any] | None, probe_enabled: bool = True, context: str | None = None
) -> tuple[str, str, str | None]:
    """(status, message, hint) of this machine's GPU for `lds doctor`, in the launch `context` (manager.gpu_context)."""
    if not seen or "gpu.hardware" not in seen:
        if not probe_enabled:
            why = f"this machine's GPU is not checked ({NO_PROBE})"
            return "warning", why, "WebGL auto stays on the host GPU and masked removes WEBGL_debug_renderer_info"
        why = "this machine's GPU has not been checked with this build (or Chromium did not start for the check)"
        return "warning", why, "refresh the builds or restart LDS; see the sandbox check"
    renderer = seen.get("gpu.unmasked_renderer")
    if seen["gpu.hardware"]:
        bucket, why = bucket_for("gpu", seen, host_os())  # this OS's own profiles (a Mac's: the Apple bucket)
        masked = f"masked profiles report the {bucket['label']} bucket" if bucket else f"masked profiles: {why}"
        return "ok", f"WebGL renders on this machine's GPU ({renderer}); {masked}", None
    return (
        "warning",
        f"{seen['gpu.unusable']}. {SWIFTSHADER_RISK}"
        if seen.get("gpu.unusable")
        else f"no GPU renders WebGL here ({renderer or 'no WebGL context'}): profiles with WebGL auto render it in "
        f"software, on SwiftShader. {SWIFTSHADER_RISK}",
        RDS_POLICY
        if (context or "").endswith(":rdp")
        else "a machine with a GPU, or WebGL off for profiles that do not need it",
    )


async def probe(
    chrome: Path, display: bool, timeout: float = 45, how: str | None = None, env: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """Run the build once as a profile runs (headed: on the display, else on an LDS-managed Xvfb; headless only
    without both, where Chromium 158 fell back to SwiftShader by itself and 159 offers no WebGL: either is no hardware;
    `how` names one of these for a launch context, `env` a Linux desktop session's display variables) and read what
    WebGL a page gets, with the capture page's WebGL and WebGPU values Device Lab weighs a host GPU by where that page
    is built (CAPS_PAGE). None: no page reported."""
    how = how or ("display" if display else "xvfb")
    if how == "xvfb" and not shutil.which("Xvfb"):
        how = "headless"
    got = await _run_page(chrome, PROBE_PAGE, [], how, _LINE, timeout, env)
    if got is None:
        return None
    renderer = got.get("renderer") if isinstance(got.get("renderer"), str) else None
    vendor = got.get("vendor") if isinstance(got.get("vendor"), str) else None
    seen = {
        "gpu.hardware": bool(renderer) and not is_software(renderer),
        "gpu.unmasked_vendor": vendor,
        "gpu.unmasked_renderer": renderer,
        "gpu.probe": how,
        "gpu.checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if seen["gpu.hardware"] and got.get("sampled") != RED:  # a GPU that draws wrong never renders a profile's WebGL
        why = NO_SAMPLING.format(renderer=renderer, sampled=got.get("sampled"))
        seen |= {"gpu.hardware": False, "gpu.unusable": why}
    if CAPS_PAGE.is_file() and (caps := await _run_page(chrome, CAPS_PAGE.as_uri(), [], how, _CAPS_LINE, timeout, env)):
        seen |= {k: caps[k] for k in CAPS_KEYS if k in caps}
        if sizes := subgroup_sizes(caps.get("webgpu.adapter")):
            seen["webgpu.subgroup_sizes"] = sizes
    return seen


def main(argv: list[str] | None = None) -> int:
    """`python -m lds.runtime.browser.gpu CHROME HOW`: the probe in the launch context this process is in (a desktop
    session's relay starts it there; HOW "private": on a window station of its own first, as a runtime host's), its
    result as one JSON line on stdout."""
    chrome, how = (argv if argv is not None else sys.argv[1:])[:2]
    if how == "private":
        from lds.platform import windows

        windows.use_private_desktop(f"gpu-{os.getpid()}")
        how = "display"  # headed there
    seen = asyncio.run(probe(Path(chrome), how == "display", how=how))
    sys.stdout.write(json.dumps(seen) + "\n")
    sys.stdout.flush()
    return 0 if seen else 1


async def raster_probe(chrome: Path, arches: Iterable[str], timeout: float = 45) -> dict[str, dict[str, str]]:
    """What the build's CPU canvas draws (render.canvas_cpu, the capture page's recipe) under each raster class
    (--lds-raster-arch, patch 0031; "class+vendor" with a vendor's estimates, patch 0071): {arch: {"geometry",
    "blend", "readback"}}, the classes that reported; empty without the built page (npm run build). The CPU raster is
    the same headless."""
    out: dict[str, dict[str, str]] = {}
    if not RASTER_PAGE.is_file():
        return out
    for arch in arches:
        cls, _, vendor = arch.partition("+")  # "x64-ml3+intel": a vendor's reciprocal estimates (patch 0071)
        flags = [f"--lds-raster-arch={cls}", *([f"--lds-raster-vendor={vendor}"] if vendor else [])]
        got = await _run_page(chrome, RASTER_PAGE.as_uri(), flags, "headless", _RASTER_LINE, timeout)
        if got and all(isinstance(got.get(k), str) for k in RASTER_KEYS):
            out[arch] = {k: got[k] for k in RASTER_KEYS}
    return out


async def _run_page(
    chrome: Path,
    url: str,
    extra: list[str],
    how: str,
    line: re.Pattern[str],
    timeout: float,
    shown: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """The JSON object a page logs after `line`'s mark, with a fresh profile: on the display, Xvfb or headless."""
    # a GPU process may still write its cache while the directory goes: that must not fail the probe
    with tempfile.TemporaryDirectory(prefix="lds-gpu-", ignore_cleanup_errors=True) as d:
        argv = [
            str(chrome),
            f"--user-data-dir={d}/u",
            "--no-first-run",
            "--no-default-browser-check",
            "--password-store=basic",
            "--use-mock-keychain",  # macOS: no keychain prompt (as basic on Linux; other OSes ignore it)
            "--disable-background-networking",
            "--disable-component-update",
            # a local page: resolve no name on this host (the stock switch profiles use in proxy mode)
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            "--enable-logging=stderr",
            *extra,
            url,
        ]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d, "TMPDIR": d}
        if sys.platform == "win32":  # the system's own, as a profile's (Winsock needs SystemRoot)
            from lds.runtime.browser.manager import _WIN_PASS_ENV

            env |= {k: os.environ[k] for k in _WIN_PASS_ENV if k in os.environ} | {"TEMP": d, "TMP": d}
        vdisp = None
        proc = None
        try:
            if how == "display":
                passed = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR")
                env |= {k: v for k in passed if (v := (shown or os.environ).get(k))}
            elif how == "xvfb":
                xvfb = shutil.which("Xvfb")
                if not xvfb:
                    return None
                from lds.core.errors import LdsError
                from lds.runtime.display import VirtualDisplay

                # -displayfd picks a free display atomically: concurrent probes (multiple builds on startup)
                # cannot collide on :99 as `xvfb-run -a` does.
                vdisp = VirtualDisplay(xvfb, 1920, 1080, Path(d))
                try:
                    env |= await vdisp.start()
                except LdsError:
                    return None
            else:
                argv = [argv[0], "--headless=new", *argv[1:]]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    start_new_session=True,
                    limit=1 << 20,  # Chromium's stderr lines can be long
                )
            except OSError:  # not executable (any more): nothing to record
                return None
            try:
                return await asyncio.wait_for(_report(proc, line), timeout)
            except (TimeoutError, ValueError):  # ValueError: a line over the limit
                return None
        finally:
            try:
                if proc is not None:
                    await _stop(proc, str(chrome))
            finally:
                try:
                    if vdisp is not None:
                        await vdisp.stop()
                finally:
                    _sweep(d)


async def _report(proc: asyncio.subprocess.Process, line: re.Pattern[str]) -> dict[str, Any] | None:
    assert proc.stderr is not None
    async for raw in proc.stderr:
        if m := line.search(raw.decode(errors="replace")):
            with contextlib.suppress(ValueError):
                got = json.loads(m.group(1))
                return got if isinstance(got, dict) else None
    return None  # Chromium exited without the page's line


async def _stop(proc: asyncio.subprocess.Process, chrome: str) -> None:
    """SIGTERM to Chromium (`chrome`, its executable), then to the whole group (xvfb-run, Xvfb: Xvfb removes its lock
    file), then SIGKILL to whatever of the group is left, even once the leader has exited. Windows has no process
    groups: the process and its descendants are killed."""
    if sys.platform == "win32":
        if proc.returncode is None:
            with contextlib.suppress(psutil.Error):
                leader = psutil.Process(proc.pid)
                for p in (*leader.children(recursive=True), leader):
                    with contextlib.suppress(psutil.Error):
                        p.kill()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), 5)
        return
    # Chromium alone first, so it ends its zygote and children itself: one SIGTERM to the whole group also ended the
    # zygote while Chromium was launching a child, which it takes as fatal ("Did not receive ping from zygote child":
    # SIGABRT and a crash dump, 1 of ~20 probes with three probe sets at once)
    browsers = _chromium(proc.pid, chrome)
    for p in browsers:
        with contextlib.suppress(psutil.Error):
            p.terminate()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_ended(proc, browsers), 5)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(TimeoutError):  # the whole group: Xvfb's own shutdown outlasts xvfb-run's
        await asyncio.wait_for(_drained(proc), 5)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), 5)


def _chromium(leader: int, chrome: str) -> list[psutil.Process]:
    """The Chromium browser process of the probe's group: `chrome` without --type (its children have one), the leader
    (headless, display) or xvfb-run's child."""
    out = []
    with contextlib.suppress(psutil.Error):
        top = psutil.Process(leader)
        for p in (top, *top.children(recursive=True)):
            with contextlib.suppress(psutil.Error):
                args = p.cmdline()
                # args[1]: a #! script's (the tests' stand-in); xvfb-run's has it later
                if chrome in args[:2] and not any(a.startswith("--type=") for a in args):
                    out.append(p)
    return out


async def _ended(proc: asyncio.subprocess.Process, browsers: list[psutil.Process]) -> None:
    """Each of `browsers` gone (the leader reaped by asyncio, never by psutil, which would take its status)."""
    for p in browsers:
        if p.pid == proc.pid:
            await proc.wait()
            continue
        with contextlib.suppress(psutil.Error):
            while p.status() != psutil.STATUS_ZOMBIE:
                await asyncio.sleep(0.05)


async def _drained(proc: asyncio.subprocess.Process) -> None:
    """The leader reaped and no member of its group left (SIGKILL before that leaves Xvfb's socket and lock)."""
    await proc.wait()
    with contextlib.suppress(ProcessLookupError):
        while True:
            os.killpg(proc.pid, 0)
            await asyncio.sleep(0.1)


def _sweep(d: str) -> None:
    """Whatever still runs with the probe's directory on its command line (xvfb-run's Xvfb has its auth file there,
    Chromium its profile), outside the group or after a cancelled stop: SIGTERM, so Xvfb removes its socket and lock,
    then SIGKILL. Synchronous, so no cancellation skips it."""
    left = [p for p in psutil.process_iter(["cmdline"]) if any(d in a for a in p.info["cmdline"] or ())]
    for p in left:
        with contextlib.suppress(psutil.Error):
            p.terminate()
    for p in still_running(left, 3):
        with contextlib.suppress(psutil.Error):
            p.kill()


CONTEXTS = "gpu.contexts"


class Baselines:
    """What WebGL each build showed on this machine, per build id, kept on disk (data/device-lab/webgl-host.json):
    per launch context ("gpu.contexts": {context: ...}, manager.gpu_context) its probe ("gpu.*", with CAPS_PAGE's
    values) and Device Lab's verification without WebGL restrictions ("webgl.extensions", "webgl2.limits", ...); the
    build's own keys (the CPU raster probe's "gpu.raster", and what was recorded without a context). Each writer
    merges its own keys."""

    def __init__(self, data_dir: Path) -> None:
        self.path = ensure_private_dir(data_dir / "device-lab") / "webgl-host.json"
        self.data: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data = {k: v for k, v in loaded.items() if isinstance(v, dict)}

    def get(self, build_id: str, context: str | None = None) -> dict[str, Any] | None:
        """The build's baseline, in `context` with that context's own keys over it; once a probe ran there, none of
        the build's GPU values but the CPU raster's (another context's GPU is not this one's)."""
        row = self.data.get(build_id)
        if row is None:
            return None
        top = {k: v for k, v in row.items() if k != CONTEXTS}
        here = self.context(build_id, context) or {}
        if "gpu.hardware" in here:
            top = {k: top[k] for k in ("gpu.raster",) if k in top}
        return {**top, **here}

    def context(self, build_id: str, context: str | None) -> dict[str, Any] | None:
        """`context`'s own keys of the build, None before anything was recorded there."""
        contexts = (self.data.get(build_id) or {}).get(CONTEXTS) or {}
        return contexts.get(context) if context else None

    def update(self, build_id: str, seen: dict[str, Any], context: str | None = None) -> None:
        row = self.data.get(build_id, {})
        if context:
            contexts = row.get(CONTEXTS) or {}
            row = {**row, CONTEXTS: {**contexts, context: {**contexts.get(context, {}), **seen}}}
        else:
            row = {**row, **seen}
        self.data[build_id] = row
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data), encoding="utf-8")
        tmp.replace(self.path)


if __name__ == "__main__":
    sys.exit(main())
