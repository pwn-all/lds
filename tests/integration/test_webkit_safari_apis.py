"""Proof on the real engine on WebKitGTK: Safari's API set (stock preferences, build features and
patches 0029-0031), the device's audio rate and vDSP's FFT layout (0025, 0026), ARM's default NaN and CORE-MATH's
Math (0027, 0028). Each parameter goes through webkit.run as the Device Lab passes it (env.audio_output, `device` from
engines.webkit_device) and is checked in the page, in the JITs' tiers where it matters, and against the stock engine.

A test of a patch skips until the LDS WebKitGTK prefix's lds-webkit.json lists the patch's feature; the stock preferences and build features run on the
current prefix."""

import json
import math
import platform
import struct
import threading
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.devicelab import engines
from lds.diagnostics import tls_echo
from lds.runtime import webkit
from tests.conftest import webkit_or_fail
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, older, safari_doc

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
PAGE = (b'<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width, initial-scale=1.0">'
        b"<title>lds</title><body><video id=v x-webkit-wirelessvideoplaybackdisabled></video><video id=w></video>")  # fmt: skip
IPHONE = engines.webkit_device(docs_of(iphone_doc()))
MAC = engines.webkit_device(docs_of(older(safari_doc())))


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    """A page on 127.0.0.1: a secure context, as the device's https capture."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def needs(feature: str, patch: str) -> None:
    """Skip, with the reason, until the prefix is built with `patch` (its manifest lists `feature`)."""
    webkit_or_fail()
    if feature not in webkit.features():
        pytest.skip(f"the LDS WebKitGTK prefix ({webkit.prefix()}) does not list {feature!r} in its lds-webkit.json: "
                    f"native/webkit {patch} is written but not built yet (the next build)")  # fmt: skip


def page(url: str, script: str, env: dict | None = None, device: dict | None = None) -> dict:
    out = webkit.run(env or {}, url, action="call_async", script=script, timeout_ms=60000, device=device)
    return json.loads(out["result"])


APIS = """const w = window, n = navigator, v = document.getElementById('v');
  return JSON.stringify({notification: typeof w.Notification, push: typeof w.PushManager,
    mediaSource: typeof w.MediaSource, sourceBuffer: typeof w.SourceBuffer, managed: typeof w.ManagedMediaSource,
    gamepads: typeof n.getGamepads === 'function' ? n.getGamepads().length : null, speech: 'speechSynthesis' in w,
    recognition: typeof w.webkitSpeechRecognition, touchCallout: CSS.supports('-webkit-touch-callout', 'none'),
    textSizeAdjust: CSS.supports('-webkit-text-size-adjust', '100%'),
    browser: String(w.browser), airplay: typeof w.WebKitPlaybackTargetAvailabilityEvent,
    presentation: 'webkitSupportsPresentationMode' in v});"""


@needs_webkit
def test_safari_on_an_iphone_and_a_mac_get_their_stock_preferences_and_build_features(url):
    """Without new patches: a tab on iOS has no Notification or PushManager, Safari on macOS has both; Gamepad (no
    pad), speech synthesis, webkitSpeechRecognition on both; -webkit-touch-callout and -webkit-text-size-adjust only on
    iOS. Without a device: the stock package's surface."""
    phone, mac, stock = page(url, APIS, device=IPHONE), page(url, APIS, device=MAC), page(url, APIS)
    assert (phone["notification"], phone["push"]) == ("undefined", "undefined"), phone
    assert (mac["notification"], mac["push"]) == ("function", "function"), mac
    for out in (phone, mac):
        assert (out["gamepads"], out["speech"], out["recognition"], out["managed"]) == (0, True, "function",
                                                                                         "function"), out  # fmt: skip
    assert (phone["touchCallout"], phone["textSizeAdjust"]) == (True, True), phone
    assert (mac["touchCallout"], mac["textSizeAdjust"]) == (False, False), mac
    recognition = "function" if webkit.MAC else "undefined"  # the Cocoa port's own default (Safari's), GTK's off
    assert (stock["notification"], stock["push"], stock["gamepads"], stock["speech"], stock["recognition"]) == (
        "function", "undefined", None, False, recognition), stock  # fmt: skip


@needs_webkit
def test_an_iphone_has_managed_media_source_without_media_source(url):
    """0029 (LDS_MEDIA_SOURCE=managed): an iPhone's Safari has ManagedMediaSource, no MediaSource or SourceBuffer;
    a Mac keeps both, as stock."""
    needs("media_source_managed", "0029")
    phone, mac = page(url, APIS, device=IPHONE), page(url, APIS, device=MAC)
    assert (phone["mediaSource"], phone["sourceBuffer"], phone["managed"]) == ("undefined", "undefined", "function")
    assert (mac["mediaSource"], mac["managed"]) == ("function", "function"), mac


BROWSER = """const b = window.browser, out = {string: String(b), same: b === window.browser,
    tag: Object.prototype.toString.call(b.runtime),
    globals: [typeof window.WebPageNamespace, typeof window.WebPageRuntime],
    names: Object.getOwnPropertyNames(Object.getPrototypeOf(b.runtime)).sort()};
  try { b.runtime.connect('com.example.extension'); out.connect = 'ok'; } catch (e) { out.connect = e.name; }
  out.send = await b.runtime.sendMessage('com.example.extension', {}).then(() => 'ok', (e) => e.name);
  const f = document.createElement('iframe'); document.body.appendChild(f);
  out.frame = String(f.contentWindow.browser);
  window.browser = 1; out.replaced = window.browser;
  return JSON.stringify(out);"""


@needs_webkit
def test_the_opt_in_extension_namespace_on_a_local_page(url):
    """Patch 0030 exposes replaceable per-window objects with LegacyNoInterfaceObject bindings.
    Extension requests fail when no extension is installed."""
    needs("web_page_namespace", "0030")
    out = page(url, BROWSER, device=IPHONE)
    assert (out["string"], out["same"]) == ("[object WebPageNamespace]", True), out
    assert out["globals"] == ["undefined", "undefined"], out
    assert out["tag"] == "[object WebPageRuntime]" and out["names"] == ["connect", "sendMessage"], out
    assert (out["connect"], out["send"]) == ("TypeError", "TypeError"), out
    assert (out["frame"], out["replaced"]) == ("[object WebPageNamespace]", 1), out
    assert page(url, "return JSON.stringify(typeof window.browser);") == "undefined"


# v has AirPlay disabled (x-webkit-wirelessvideoplaybackdisabled), w not; w plays a canvas's stream for the modes of a
# video with media
MEDIA = """const v = document.getElementById('v'), w = document.getElementById('w'), win = window;
  const first = (el) => new Promise((done) => {
    el.addEventListener('webkitplaybacktargetavailabilitychanged', (e) => done([e.constructor.name, e.availability]));
    setTimeout(() => done(null), 3000); });
  const [event, disabledEvent] = await Promise.all([first(w), first(v)]);
  const modes = (el) => ['inline', 'fullscreen', 'picture-in-picture'].map((m) => el.webkitSupportsPresentationMode(m));
  const out = {event, disabledEvent, wireless: v.webkitCurrentPlaybackTargetIsWireless,
    disabled: v.webkitWirelessVideoPlaybackDisabled, handlers: ['onwebkitplaybacktargetavailabilitychanged' in v,
      'onwebkitcurrentplaybacktargetiswirelesschanged' in v, 'onwebkitpresentationmodechanged' in v],
    picker: typeof v.webkitShowPlaybackTargetPicker, created: new win.WebKitPlaybackTargetAvailabilityEvent('x',
      {availability: 'available'}).availability, modes: modes(v), mode: v.webkitPresentationMode};
  const c = document.createElement('canvas'), g = c.getContext('2d'); c.width = c.height = 16;
  w.muted = true; w.srcObject = c.captureStream(); w.play().catch(() => {});
  await new Promise((done) => { const poll = () => { g.fillRect(0, 0, 8, 8); w.readyState >= 1 ? done() : setTimeout(poll, 50); }; poll(); });
  out.loaded = modes(w); w.webkitSetPresentationMode('picture-in-picture');
  await new Promise((r) => setTimeout(r, 1000));
  out.after = w.webkitPresentationMode;
  return JSON.stringify(out);"""


@needs_webkit
def test_safari_has_airplay_without_a_receiver_and_the_presentation_mode_api(url):
    """0031 (LDS_AIRPLAY, LDS_VIDEO_PRESENTATION_MODE; mac 0033 on Cocoa, whose code is Safari's): an availability
    listener gets "not-available" (no receiver nearby), none on an element with AirPlay disabled, as Safari's; playback
    is never wireless, the page's x-webkit-wirelessvideoplaybackdisabled shows, the presentation modes are Safari's
    (picture-in-picture supported once the video has media, not before) and a video asked into picture-in-picture
    stays inline (no window); absent without the parameters."""
    needs("airplay", "0031")
    needs("video_presentation_mode", "0031")
    out = page(url, MEDIA, device=IPHONE)
    assert out["event"] == ["WebKitPlaybackTargetAvailabilityEvent", "not-available"], out
    assert out["disabledEvent"] is None, out
    assert (out["wireless"], out["disabled"], out["handlers"]) == (False, True, [True, True, True]), out
    assert (out["picker"], out["created"]) == ("function", "available"), out
    assert out["modes"][0] is True and out["modes"][2] is False and out["mode"] == "inline", out
    assert out["loaded"][2] is True and out["after"] == "inline", out
    stock = page(url, APIS)
    assert (stock["airplay"], stock["presentation"]) == ("undefined", False), stock


RATE = """const a = new AudioContext(), out = {rate: a.sampleRate, latency: a.baseLatency,
    offline: new OfflineAudioContext(1, 1, 44100).sampleRate}; await a.close(); return JSON.stringify(out);"""


@needs_webkit
def test_audio_context_has_the_devices_rate_and_base_latency(url):
    """0025 (LDS_AUDIO_SAMPLE_RATE from env.audio_output.sample_rate): sampleRate 48000 and baseLatency 128/48000,
    as Safari on the captured iPhone and Mac; an OfflineAudioContext keeps its own rate; stock: 44100."""
    needs("audio_sample_rate", "0025")
    env = {"audio_output": {"sample_rate": 48000, "channels": 2}}
    out = page(url, RATE, env=env)
    assert (out["rate"], out["latency"], out["offline"]) == (48000, 128 / 48000, 44100), out
    stock = page(url, RATE)
    assert (stock["rate"], stock["latency"]) == (44100, 128 / 44100), stock


# A pure Nyquist signal through a convolver whose kernel (at 300 samples: past the direct-convolution head, in the FFT
# stages) is a two-tap average, whose Nyquist gain is 0: the FFT path must multiply the Nyquist bins to cancel it.
NYQUIST = """const ctx = new OfflineAudioContext(1, 8192, 44100), n = 8192;
  const src = ctx.createBufferSource(), sig = ctx.createBuffer(1, n, 44100), d = sig.getChannelData(0);
  for (let i = 0; i < n; i++) d[i] = i % 2 ? -0.5 : 0.5;
  src.buffer = sig;
  const conv = ctx.createConvolver(), ir = ctx.createBuffer(1, 512, 44100), k = ir.getChannelData(0);
  k[300] = 0.5; k[301] = 0.5;
  conv.normalize = false; conv.buffer = ir;
  src.connect(conv).connect(ctx.destination); src.start(0);
  const out = (await ctx.startRendering()).getChannelData(0);
  let sum = 0; for (let i = 2048; i < n; i++) sum += out[i] * out[i];
  return JSON.stringify({rms: Math.sqrt(sum / (n - 2048))});"""


@needs_webkit
def test_the_convolver_multiplies_the_nyquist_bins_in_vdsps_layout(url):
    """0026 (LDS_AUDIO_DSP=apple): in vDSP's packed layout FFTFrame::multiply multiplies the Nyquist bins, as on
    Safari, so a two-tap average cancels a Nyquist signal; WebKitGTK's own layout keeps the input's Nyquist bin."""
    needs("audio_dsp_apple", "0026")
    apple = page(url, NYQUIST, device={"audio_dsp": "apple"})
    stock = page(url, NYQUIST)
    if webkit.MAC:  # the Cocoa port's FFT is vDSP itself (Safari's): its layout without the parameter too
        assert apple["rms"] < 1e-3 and stock["rms"] < 1e-3, (apple, stock)
    else:
        assert apple["rms"] < 1e-3 < stock["rms"], (apple, stock)


# 0090: an exact input (k/64) through the compressor at three settings; FNV-1a of the output's bits and `reduction`, as
# Safari 27.2's own engine (macOS 27.2's WebKit.framework, Apple Silicon) gives them
COMPRESSOR = """const n = 4096, x = new Float32Array(n);
  for (let i = 0; i < n; i++) x[i] = (((i * 37) % 129) - 64) / 64;
  const out = {};
  for (const p of [[-50, 40, 12, 0, 0.25], [-24, 30, 12, 0.003, 0.25], [-60, 10, 20, 0.01, 0.1]]) {
    const ctx = new OfflineAudioContext(1, n, 44100), b = ctx.createBuffer(1, n, 44100); b.copyToChannel(x, 0);
    const s = ctx.createBufferSource(), c = ctx.createDynamicsCompressor(); s.buffer = b;
    [c.threshold.value, c.knee.value, c.ratio.value, c.attack.value, c.release.value] = p;
    s.connect(c); c.connect(ctx.destination); s.start(0);
    const r = new Uint32Array((await ctx.startRendering()).getChannelData(0).slice().buffer);
    let h = 0x811c9dc5; for (const v of r) { h = Math.imul(h ^ v, 0x01000193) >>> 0; }
    out[p.join(',')] = [h.toString(16), c.reduction];
  }
  return JSON.stringify(out);"""
SAFARI_COMPRESSOR = {"-50,40,12,0,0.25": ["2366b71d", -20.715259552001953],
                     "-24,30,12,0.003,0.25": ["8f72a4a8", -12.961749076843262],
                     "-60,10,20,0.01,0.1": ["429a70cd", -51.915863037109375]}  # fmt: skip


@needs_webkit
def test_the_compressor_computes_as_safari_on_apple_silicon(url):
    """0090 (LDS_AUDIO_DSP=apple): Apple's float libm and arm64's fused multiply-adds in the compressor, so
    its output and reduction are Safari's bit for bit (fingerprinting scripts key their audio tables by the reduction: x86-64's was
    -20.538288116455078, the Mac's -20.538284301757812); without it this host's (other bits at every setting)."""
    needs("audio_arith_apple", "0090")
    apple = page(url, COMPRESSOR, device={"audio_dsp": "apple"})
    assert apple == SAFARI_COMPRESSOR, apple
    if not webkit.MAC:  # Cocoa is Safari's own arithmetic with the parameter or without
        stock = page(url, COMPRESSOR)
        assert all(stock[k][0] != v[0] for k, v in SAFARI_COMPRESSOR.items()), stock


# Every NaN is made from finite values in the function that stores it (i * 0 + Infinity), so each store is the CPU's
# default NaN, not a loaded (purified) one; 200000 calls take a function through JSC's JIT tiers.
NAN = """const tiers = (f) => { let r; for (let i = 0; i < 200000; i++) r = f(i); return r; };
  const f32 = new Float32Array(1), u32 = new Uint8Array(f32.buffer);
  const f64 = new Float64Array(1), u64 = new Uint8Array(f64.buffer);
  const dv = new DataView(new ArrayBuffer(8));
  const once = () => { f32[0] = Infinity; f32[0] = f32[0] - f32[0]; return u32[3]; };
  const jit = (i) => { const x = i * 0 + Infinity; f32[0] = x - x; return u32[3]; };
  const wide = (i) => { const x = i * 0 + Infinity; f64[0] = x - x; return u64[7]; };
  const view = (i) => { const x = i * 0 + Infinity; dv.setFloat32(0, x - x); return dv.getUint8(0); };
  const fill = () => { const inf = Infinity; f32.fill(inf - inf); return u32[3]; };
  const worker = await new Promise((done) => {
    const code = 'const f = new Float32Array(1); f[0] = Infinity; f[0] = f[0] - f[0];'
      + 'postMessage(new Uint8Array(f.buffer)[3]);';
    const wk = new Worker(URL.createObjectURL(new Blob([code]))); wk.onmessage = (e) => done(e.data); });
  return JSON.stringify({once: once(), jit: tiers(jit), wide: tiers(wide), view: tiers(view), fill: fill(), worker});"""


@needs_webkit
def test_float_stores_keep_arms_default_nan(url):
    """0027 (JSC_ldsCanonicalNaNStores): Infinity - Infinity stored as float32 reads 127 in its high byte (ARM; x86's
    default NaN: 255), in the interpreter, after the JITs' tiers (DFG, FTL), as a float64, through a DataView, fill()
    and in a worker; stock: 255 everywhere."""
    needs("nan_canonical", "0027")
    out = page(url, NAN, device={"nan": "arm"})
    assert out == {"once": 127, "jit": 127, "wide": 127, "view": 127, "fill": 127, "worker": 127}, out
    stock = page(url, NAN)
    # the host CPU's default NaN: x86's 255; an ARM host (Apple Silicon: the Cocoa port's) stores ARM's itself
    assert set(stock.values()) == {127 if platform.machine() in ("arm64", "aarch64") else 255}, stock


# x ** y where this host's glibc misrounds (0.4996 and 0.4990 ULP from the midpoint): the correctly rounded value
# (CORE-MATH's) and glibc's differ in the last bit. FTL calls Math::stdPowDouble for 1.7, B3's powDoubleInt32 slow
# path for 1001 (above maxExponentForIntegerMathPow); the interpreter calls operationMathPow.
POW = {"x17": 2.013655986825527, "cr17": 3.2868128181431335, "x1001": 1.0003393814996242, "cr1001": 1.4044745494410058}
MATH = """const loop = (f) => { let r; for (let i = 0; i < 200000; i++) r = f(i); return r; };
  const cbrtJit = (i) => Math.cbrt(100 + i * 0), folded = () => Math.cbrt(100);
  const pow17Jit = (i) => Math.pow(__X17__ + i * 0, 1.7), pow1001Jit = (i) => (__X1001__ + i * 0) ** 1001;
  return JSON.stringify({cbrt: Math.cbrt(100), expm1: Math.expm1(1), jit: loop(cbrtJit), folded: loop(folded),
    pow: Math.pow(Math.PI, -100), atan2: Math.atan2(0.5, -0.3), tan: Math.tan(-1e300),
    pow17: Math.pow(__X17__, 1.7), pow17Jit: loop(pow17Jit), pow1001: Math.pow(__X1001__, 1001),
    pow1001Jit: loop(pow1001Jit)});""".replace("__X17__", repr(POW["x17"])).replace("__X1001__", repr(POW["x1001"]))


@needs_webkit
def test_math_is_core_maths_correctly_rounded_functions(url):
    """0028 (JSC_ldsMathLibrary=cr): Math.cbrt(100) and Math.expm1(1) are CORE-MATH's correctly rounded values (glibc
    here gives others), the same after the JITs' tiers and in DFG constant folding; so is x ** y, with a fractional
    exponent and an integer one above 1000, in the interpreter and in FTL (Math::stdPowDouble); stock: glibc's."""
    if webkit.MAC:  # Cocoa's Math is this Mac's libm, Apple's own (Safari's on the device): 0028's library is not built
        return apple_math_is_this_macs_libm(url)
    needs("math_library", "0028")
    out = page(url, MATH, device={"math_library": "cr"})
    assert (out["cbrt"], out["expm1"]) == (engines.MATH_CR["cbrt"], engines.MATH_CR["expm1"]), out
    assert out["jit"] == out["folded"] == out["cbrt"], out
    assert (out["pow"], out["atan2"], out["tan"]) == (1.9275814160560206e-50, 2.1112158270654806, -1.4214488238747245)
    assert out["pow17"] == out["pow17Jit"] == POW["cr17"], out  # a glibc FTL tier would give the host's last bit
    assert out["pow1001"] == out["pow1001Jit"] == POW["cr1001"], out
    stock = page(url, MATH)
    # this host's C library, as Python's math (glibc: engines.MATH_GLIBC; Windows' UCRT has CORE-MATH's cbrt(100))
    assert (stock["cbrt"], stock["expm1"]) == (math.cbrt(100), math.expm1(1)) != (out["cbrt"], out["expm1"]), stock
    host = (math.pow(POW["x17"], 1.7), math.pow(POW["x1001"], 1001))  # this host's libm, as the stock engine's
    assert (stock["pow17"], stock["pow1001"]) == (stock["pow17Jit"], stock["pow1001Jit"]) == host, stock
    # the control: this host's libm and CORE-MATH differ (glibc on both; Windows' UCRT has CORE-MATH's x17 ** 1.7)
    assert host[0] != POW["cr17"] or host[1] != POW["cr1001"]


# The capture page's inputs (cpu.math_bits) on which Apple silicon's last bits are not the correctly rounded ones: the
# low 32 bits of the result, the same on a Mac (Safari 27.3) and an iPhone (Safari 27.2)
APPLE_BITS = """const low = (x) => new Uint32Array(new Float64Array([x]).buffer)[0]
const rows = (n, f) => Array.from({length: n}, (_, i) => low(f(i)))
const loop = (f) => { let r; for (let i = 0; i < 100000; i++) r = f(i); return r }
const css = document.createElement('div'); document.body.append(css)
const length = (x, y) => { css.style.width = `calc(1px * hypot(${x}, ${y}))`; return css.style.width && getComputedStyle(css).width }
return JSON.stringify({ acosh: rows(64, (i) => Math.acosh(1.01 + i * 0.77)), asinh: rows(64, (i) => Math.asinh(i * 0.83 - 20)),
  atanh: rows(64, (i) => Math.atanh(i / 32 - 0.99)), hypot: rows(64, (i) => Math.hypot(i * 1.1, 4.2, 5.3)),
  jit: low(loop((i) => Math.hypot(1.1 + i * 0, 4.2, 5.3))), pair: rows(16, (i) => Math.hypot(1.7, i * 1.3)),
  edges: [Math.hypot(1e300, 1e300), Math.hypot(3e-320, 4e-320), Math.hypot(1e-200, 1e-200, 1e-200), Math.hypot(NaN, Infinity),
    Math.hypot(-3, 4), Math.hypot(), Math.acosh(0.5), Math.atanh(1), Math.asinh(-0)].map((x) => Object.is(x, -0) ? '-0' : String(x)),
  css: length(3, 4) })"""


def _low(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0] & 0xFFFFFFFF


def _fma(a: float, b: float, c: float) -> float:
    return float(Fraction(a) * Fraction(b) + Fraction(c))


@needs_webkit
def test_apple_math_follows_apple_silicon(url):
    """0180 (JSC_ldsMathLibrary=apple): Math.hypot rounds as fused multiply-adds do, and acosh, asinh and atanh are
    log and log1p compositions; extremes scale without overflow, and the JIT gives the interpreter's value."""
    if webkit.MAC:
        pytest.skip("Cocoa's Math is this Mac's own")
    needs("math_library_apple", "0180")
    out = page(url, APPLE_BITS, device={"math_library": "apple"})
    correct = page(url, APPLE_BITS, device={"math_library": "cr"})
    three = [math.sqrt(_fma(5.3, 5.3, _fma(i * 1.1, i * 1.1, 4.2 * 4.2))) for i in range(64)]
    assert out["hypot"] == [_low(x) for x in three]
    pairs = [(max(1.7, i * 1.3), min(1.7, i * 1.3)) for i in range(16)]
    assert out["pair"] == [_low(math.sqrt(_fma(b, b, a * a))) for a, b in pairs]
    assert out["jit"] == out["hypot"][1]
    # as many inputs as the devices' own values leave the correctly rounded ones
    assert [sum(a != b for a, b in zip(out[k], correct[k], strict=True)) for k in ("acosh", "asinh", "atanh")] == [8, 4, 6]
    assert out["edges"][3:] == ["Infinity", "5", "0", "NaN", "Infinity", "-0"]
    assert [float(x) for x in out["edges"][:3]] == pytest.approx([1.4142135623730951e300, 5e-320, 1.7320508075688772e-200])
    assert out["css"] == "5px"


def apple_math_is_this_macs_libm(url: str) -> None:
    """The Cocoa port: JavaScriptCore's Math (the interpreter, the JITs' tiers, DFG's folding) is Apple's libm, this
    Mac's, as Python's math here; the iPhone and Mac captures' cpu.math rows are Apple's libm too."""
    stock = page(url, MATH)
    assert (stock["cbrt"], stock["expm1"]) == (math.cbrt(100), math.expm1(1)), stock
    assert stock["jit"] == stock["folded"] == stock["cbrt"], stock
    host = (math.pow(POW["x17"], 1.7), math.pow(POW["x1001"], 1001))
    assert (stock["pow17"], stock["pow1001"]) == (stock["pow17Jit"], stock["pow1001Jit"]) == host, stock


# Everything that needs the run's user gesture comes before the first await: the constructor (processingUserGesture)
# and PaymentRequest.show() (transient activation).
APPLE_PAY = """const S = window.ApplePaySession, out = {type: typeof S, request: typeof window.PaymentRequest};
  if (!S) return JSON.stringify(out);
  const call = (f) => { try { return f(); } catch (e) { return e.name + ': ' + e.message; } };
  const name = (p) => p.then((x) => x, (e) => e.name + ': ' + e.message);
  const request = {countryCode: 'US', currencyCode: 'USD', supportedNetworks: ['visa'],
    merchantCapabilities: ['supports3DS'], total: {label: 'LDS', amount: '1.00'}};
  const session = call(() => new S(3, request)), late = call(() => new S(16, request));
  const cancelled = typeof session !== 'object' ? Promise.resolve(session) : new Promise((done) => {
    session.oncancel = (e) => done(e.type); session.begin(); setTimeout(() => done('no cancel event'), 3000); });
  const method = [{supportedMethods: 'https://apple.com/apple-pay', data: {version: 3,
    merchantIdentifier: 'merchant.com.example', merchantCapabilities: ['supports3DS'], supportedNetworks: ['visa'],
    countryCode: 'US'}}], details = {total: {label: 'LDS', amount: {currency: 'USD', value: '1.00'}}};
  const pr = call(() => new PaymentRequest(method, details));
  const shown = typeof pr === 'object' ? name(pr.show()) : Promise.resolve(pr);
  Object.assign(out, {status: [S.STATUS_SUCCESS, S.STATUS_PIN_LOCKOUT], late,
    versions: [call(() => S.supportsVersion(15)), call(() => S.supportsVersion(16)), call(() => S.supportsVersion(0))],
    can: call(() => S.canMakePayments()), lengths: ['completePayment', 'completeShippingContactSelection',
      'completePaymentMethodSelection', 'completeMerchantValidation'].map((m) => S.prototype[m].length),
    handlers: ['onvalidatemerchant', 'oncancel', 'oncouponcodechanged'].map((h) => h in S.prototype)});
  out.active = await name(S.canMakePaymentsWithActiveCard('merchant.com.example'));
  out.capabilities = await name(S.applePayCapabilities('merchant.com.example').then((c) => c.paymentCredentialStatus));
  out.cancel = await cancelled;
  out.after = typeof session === 'object' ? call(() => session.completePayment(S.STATUS_SUCCESS)) : session;
  out.show = await shown;
  const other = call(() => new PaymentRequest([{supportedMethods: 'https://apple.com/apple-pay'}], details));
  out.canPay = typeof other === 'object' ? await name(other.canMakePayment()) : other;
  return JSON.stringify(out);"""


def apple_pay_page(script: str, device: dict | None) -> dict:
    """`script` on an https page (a TLS echo on localhost whose certificate this run alone trusts): Apple Pay needs
    one, as on Safari."""
    echo = tls_echo.TlsEcho("localhost")
    try:
        url, trust = f"https://localhost:{echo.port}/api/all", {"localhost": echo.cert_pem.decode()}
        out = webkit.run({}, url, action="call_async", script=script, timeout_ms=60000, device=device, trust=trust)
        return json.loads(out["result"])
    finally:
        echo.close()


@needs_webkit
def test_apple_pay_answers_the_device_and_every_payment_sheet_is_dismissed(url):
    """0043 (LDS_APPLE_PAY): on an https page ApplePaySession has Safari's shape and answers canMakePayments() as the
    device (can-pay / cannot-pay), canMakePaymentsWithActiveCard() alike, applePayCapabilities() unknown or
    unsupported; a session that begins is cancelled and refuses completions; PaymentRequest's Apple Pay method answers
    canMakePayment() as the device and show() rejects as when the sheet is dismissed. On http (a secure context, not
    https) Safari's insecure-document errors; without the parameter neither interface exists (stock)."""
    needs("apple_pay", "0043")
    out = apple_pay_page(APPLE_PAY, {"apple_pay": "can-pay"})
    assert (out["type"], out["request"], out["status"]) == ("function", "function", [0, 7]), out
    assert out["versions"][:2] == [True, False] and out["versions"][2].startswith("InvalidAccessError"), out
    assert out["late"] == 'InvalidAccessError: "16" is not a supported version.', out
    assert (out["can"], out["active"], out["capabilities"]) == (True, True, "paymentCredentialStatusUnknown"), out
    assert out["lengths"] == [1, 1, 1, 1] and out["handlers"] == [True, True, True], out
    assert out["cancel"] == "cancel" and out["after"].startswith("InvalidAccessError"), out
    assert out["show"].startswith("AbortError") and out["canPay"] is True, out
    cannot = apple_pay_page(APPLE_PAY, {"apple_pay": "cannot-pay"})
    assert (cannot["can"], cannot["active"], cannot["capabilities"], cannot["canPay"]) == (
        False, False, "applePayUnsupported", False), cannot  # fmt: skip
    insecure = page(url, APPLE_PAY, device={"apple_pay": "can-pay"})  # a fingerprinting script's applePay: -2
    assert insecure["can"] == "InvalidAccessError: Trying to start an Apple Pay session from an insecure document."
    assert insecure["show"].startswith("SecurityError: Trying to start an Apple Pay session"), insecure
    assert insecure["canPay"] == insecure["show"], insecure
    assert page(url, APPLE_PAY) == {"type": "undefined", "request": "undefined"}


# The request runs from a timer the run's user gesture forwards (under a second after it), once the stream's video has
# its metadata: past Safari's own checks, to the refusal this host gives.
PIP = """const v = document.getElementById('v'), c = document.createElement('canvas'), g = c.getContext('2d');
  c.width = c.height = 16; g.fillRect(0, 0, 16, 16);
  const name = (p) => p.then(() => 'resolved', (e) => e.name + ': ' + e.message);
  const out = {enabled: document.pictureInPictureEnabled, element: document.pictureInPictureElement,
    globals: [typeof window.PictureInPictureWindow, typeof window.PictureInPictureEvent],
    pseudo: CSS.supports('selector(:picture-in-picture)'), members: ['requestPictureInPicture',
      'autoPictureInPicture', 'disablePictureInPicture', 'onenterpictureinpicture', 'onleavepictureinpicture']
      .map((k) => k in v)};
  if (!out.members[0]) return JSON.stringify(out);
  const asked = new Promise((done) => {
    const poll = () => { g.fillRect(0, 0, 8, 8); v.readyState >= 1 ? done(name(v.requestPictureInPicture())) : setTimeout(poll, 50); };
    v.srcObject = c.captureStream(); v.muted = true; v.play().catch(() => {}); setTimeout(poll, 50); });
  out.empty = await name(document.createElement('video').requestPictureInPicture());
  out.exit = await name(document.exitPictureInPicture());
  out.request = await asked;
  out.after = document.pictureInPictureElement;
  return JSON.stringify(out);"""


@needs_webkit
def test_picture_in_picture_is_available_and_this_host_refuses_each_request(url):
    """0044 (LDS_PICTURE_IN_PICTURE): Safari's standard Picture-in-Picture API with pictureInPictureEnabled true; a
    video without media fails Safari's own check, a ready one is refused (NotAllowedError, WebKit's own message: no
    picture-in-picture window here) and never enters picture-in-picture; exitPictureInPicture() has nothing to
    exit. Without the parameter (the build feature compiled in): the stock surface, no :picture-in-picture."""
    needs("picture_in_picture", "0044")
    if not webkit.MAC:  # the Cocoa port builds both by default (PlatformEnableCocoa.h), without CMake
        cmake = json.loads((webkit.prefix() / webkit.MANIFEST).read_text())["flags"]["cmake"]
        assert "-DENABLE_PICTURE_IN_PICTURE_API=ON" in cmake and "-DENABLE_PAYMENT_REQUEST=ON" in cmake, cmake
    out = page(url, PIP, device={"picture_in_picture": True})
    assert (out["enabled"], out["element"], out["pseudo"]) == (True, None, True), out
    assert out["globals"] == ["function", "function"] and out["members"] == [True] * 5, out
    assert out["empty"].startswith("InvalidStateError"), out  # Safari's check: no media yet
    assert out["exit"].startswith("InvalidStateError"), out
    assert out["request"].startswith("NotAllowedError") and "not allowed by the user agent" in out["request"], out
    assert out["after"] is None, out
    stock = page(url, PIP)  # pictureInPictureEnabled and pictureInPictureElement undefined: not in the JSON
    assert stock == {"globals": ["undefined", "undefined"], "pseudo": False, "members": [False] * 5}, stock



PATHS = """const svg = document.body.appendChild(document.createElementNS('http://www.w3.org/2000/svg', 'svg'))
const shape = (tag, attributes) => {
  const e = svg.appendChild(document.createElementNS('http://www.w3.org/2000/svg', tag))
  for (const [k, v] of Object.entries(attributes)) e.setAttribute(k, v)
  const length = e.getTotalLength(), p = e.getPointAtLength(length * 0.37)
  return [length, p.x, p.y]
}
const c = document.createElement('canvas').getContext('2d'), path = new Path2D('M10,80 C40,10 65,10 95,80 S150,150 180,80')
c.lineWidth = 3
let hits = 0
for (let y = 20; y < 140; y += 6) for (let x = 5; x < 185; x += 6) hits += c.isPointInStroke(path, x + 0.37, y + 0.11)
return JSON.stringify([shape('circle', {cx: 50, cy: 50, r: 33.3}), shape('ellipse', {cx: 50, cy: 50, rx: 40.5, ry: 17.25}), hits])"""


@needs_webkit
def test_ellipses_and_strokes_follow_coregraphics(url):
    """0182: a circle's and an ellipse's length and points are those of four cubic curves, as a Mac and an iPhone
    answer; 25 of the grid's points lie within 1.5 of the curve."""
    needs("safari_paths", "0182")
    assert page(url, PATHS, device={"safari_platform": "mac"}) == [
        [209.2607421875, 27.205007553100586, 74.2744140625],
        [188.8837890625, 27.588191986083984, 64.36990356445312],
        25,
    ]


@needs_webkit
@pytest.mark.parametrize("dark", [True, False])
def test_a_page_sees_the_devices_appearance_and_motion(url, dark):
    """The profile's, whatever this host's desktop has; a page that follows neither keeps a white canvas."""
    script = """const mq = q => matchMedia(q).matches, probe = document.body.appendChild(document.createElement('p'));
      const color = scheme => { probe.style.cssText = `color-scheme: ${scheme}; color: CanvasText; background: Canvas`;
        const s = getComputedStyle(probe); return [s.color, s.backgroundColor] };
      return JSON.stringify([mq('(prefers-color-scheme: dark)'), mq('(prefers-reduced-motion: reduce)'),
        color('light dark').join() === color('dark').join(), color('normal').join() === color('light').join()]);"""
    env = {"color_scheme": "dark" if dark else "light", "reduced_motion": "reduce" if dark else "no-preference"}
    for device in (IPHONE, MAC):
        assert page(url, script, env=env, device=device) == [dark, dark, dark, True]
