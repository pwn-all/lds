"""Native WebKit patches 0033-0039 and the runner's stock answers on the real
engine: the device's media types and FairPlay key system, its storage quota and Accept-Language, the profile's
languages, permission states and the exit's position, Safari's -apple-* CSS, system colors and system font sizes, its
form controls, canvas and text without this host's traits, its cameras and microphone, and Apple's ICU in the prefix.
Each patch's test skips until the LDS WebKitGTK prefix the backend runs on has that patch (webkit.features(): its
markers in the library, or lds-webkit.json's features for Apple's ICU): they are written before the build and prove the effect on the final one. The stock answers (languages, permissions, geolocation) need no
new patch and run on any LDS prefix."""

import json
import math
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
PAGE = '<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width"><title>lds</title><body>'


def needs(feature: str) -> None:
    """Skip until the prefix has `feature` (a patch's markers in its library, or a manifest feature)."""
    if feature not in webkit.features():
        patch = engines.PATCH_OF.get(feature, "build.sh's Apple ICU (manifest feature apple_icu)")
        pytest.skip(f"the LDS WebKitGTK prefix here has no {feature} ({patch}): built without it")


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/headers"):
            body = json.dumps({"accept_language": self.headers.get("Accept-Language")}).encode()
            ctype = "application/json"
        else:
            body, ctype = PAGE.encode(), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    """A page on 127.0.0.1: a secure context (EME, geolocation, mediaDevices and StorageManager need one)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def page(url, body, env=None, **kwargs):
    r = webkit.run(env or {}, url, action="call_async", script=body, timeout_ms=30000, **kwargs)
    return json.loads(r["result"])


MEDIA = """
  const MS = window.ManagedMediaSource || window.MediaSource, v = document.createElement('video');
  const dec = async (contentType) => (await navigator.mediaCapabilities.decodingInfo({type: 'file',
    video: {contentType, width: 640, height: 360, bitrate: 1000000, framerate: 30}})).supported;
  const codec = async (codec) => { try { return (await VideoDecoder.isConfigSupported({codec})).supported; }
    catch (e) { return e.name; } };
  return JSON.stringify({
    mse: ['video/webm; codecs="vp8"', 'video/webm; codecs="vp9"', 'audio/webm; codecs="opus"'].map((t) => MS.isTypeSupported(t)),
    canPlay: [v.canPlayType('video/ogg; codecs="theora"'), v.canPlayType('audio/mpeg'),
              v.canPlayType('video/webm; codecs="vp9"')],
    decoding: [await dec('video/webm; codecs="vp8"'), await dec('video/webm; codecs="vp9"')],
    webcodecs: [await codec('vp8'), await codec('vp09.00.10.08')],
    recorder: typeof MediaRecorder === 'function' ? [MediaRecorder.isTypeSupported('audio/webm;codecs=opus'),
      MediaRecorder.isTypeSupported('video/webm;codecs=vp9')] : null,
  });
"""


@needs_webkit
def test_media_types_are_the_devices(url):
    """0033: only the listed types are answered, a listed one still needs this host's elements (VP8, VP9 and Opus are
    GStreamer's here); stock, VP9 and Ogg Theora are what the host decodes."""
    needs("media_types")
    device = {"media_types": "video/webm:vp8 audio/webm:opus audio/mpeg", "media_encode_types": "audio/webm:opus"}
    out = page(url, MEDIA, device=device)
    assert out["mse"] == [True, False, True], out
    assert out["canPlay"][0] == "" and out["canPlay"][1] in ("maybe", "probably") and out["canPlay"][2] == "", out
    assert out["decoding"] == [True, False] and out["webcodecs"] == [True, False], out
    assert out["recorder"] in (None, [True, False]), out
    stock = page(url, MEDIA)
    assert stock["mse"][1] is True and stock["canPlay"][2] != "", stock  # the host's own VP9


EME = """
  const ask = async (ks, types) => { try { const a = await navigator.requestMediaKeySystemAccess(ks, [{
      initDataTypes: types, videoCapabilities: [{contentType: 'video/webm; codecs="vp8"'}]}]);
      return {system: a.keySystem, init: a.getConfiguration().initDataTypes, access: a}; }
    catch (e) { return {error: e.name}; } };
  const fps = await ask('com.apple.fps', ['sinf', 'cenc']);
  const out = {fps: {system: fps.system, init: fps.init, error: fps.error ?? null},
               widevine: (await ask('com.widevine.alpha', ['cenc'])).error};
  if (fps.access) {
    const keys = await fps.access.createMediaKeys();
    out.certificate = await keys.setServerCertificate(new Uint8Array(16));
    const session = keys.createSession();
    try { await session.generateRequest('cenc', new Uint8Array(32)); out.request = 'resolved'; }
    catch (e) { out.request = e.name; }
  }
  return JSON.stringify(out);
"""


@needs_webkit
def test_fairplay_is_safaris_only_key_system(url):
    """0034: com.apple.fps answers as Safari (its init data types, a type 0033 allows), MediaKeys work and a session's
    request fails; other key systems reject; without LDS_EME no key system at all, as stock WebKitGTK."""
    needs("eme_fairplay")
    needs("media_types")
    device = {"eme": "fairplay", "media_types": "video/webm:vp8"}
    out = page(url, EME, device=device)
    assert out["fps"] == {"system": "com.apple.fps", "init": ["sinf", "cenc"], "error": None}, out
    assert out["widevine"] == "NotSupportedError" and out["certificate"] is True, out
    assert out["request"] != "resolved", out
    stock = page(url, EME, build_features=("encrypted_media",))
    assert stock["fps"]["error"] == "NotSupportedError", stock


LANGUAGE = """
  const q = navigator.storage ? (await navigator.storage.estimate()).quota : null;
  const header = (await (await fetch('/headers', {cache: 'no-store'})).json()).accept_language;
  return JSON.stringify({quota: q, header, language: navigator.language, languages: [...navigator.languages],
                         intl: Intl.DateTimeFormat().resolvedOptions().locale});
"""


@needs_webkit
def test_languages_are_the_profiles_in_every_api(url):
    """Stock WebKitGTK: the preferred languages are navigator.language (navigator.languages the primary only, as
    Safari), Intl's default locale and the Accept-Language header (WebKitGTK's own form without 0035)."""
    out = page(url, LANGUAGE, {"languages": ["ru-RU", "en"]})
    assert (out["language"], out["languages"], out["intl"]) == ("ru-RU", ["ru-RU"], "ru-RU"), out
    assert out["header"].startswith("ru-RU"), out


@needs_webkit
def test_quota_and_accept_language_are_the_devices(url):
    """0035: estimate()'s quota is the captured MiB, the header Safari's form for the languages."""
    needs("storage_languages")
    device = {"storage_quota": 1000 * 1048576, "accept_language": "en-US,en;q=0.9"}
    out = page(url, LANGUAGE, {"languages": ["en-US"]}, device={**device, "storage_api": True})
    assert (out["quota"], out["header"]) == (1000 * 1048576, "en-US,en;q=0.9"), out
    assert (out["language"], out["intl"]) == ("en-US", "en-US"), out


PERMISSIONS = """
  const state = async (name) => { try { return (await navigator.permissions.query({name})).state; }
    catch (e) { return e.name; } };
  const where = await Promise.race([new Promise((ok) => navigator.geolocation.getCurrentPosition(
      (p) => ok([p.coords.latitude, p.coords.longitude, p.coords.accuracy]), (e) => ok('error ' + e.code))),
    new Promise((ok) => setTimeout(() => ok('pending'), 3000))]);
  return JSON.stringify({geolocation: await state('geolocation'), camera: await state('camera'),
                         microphone: await state('microphone'), where});
"""


@needs_webkit
def test_permission_states_and_the_exits_position(url):
    """Stock WebKitGTK: the profile's states answer navigator.permissions (a denied camera reads "prompt" until
    the page asks: WebKit's own rule, Safari's too); a granted geolocation request gets the session's position (the
    exit's), an undecided one stays a prompt nobody answers, as on the device."""
    env = {"geolocation": {"latitude": 50.0755, "longitude": 14.4378, "accuracy": 50}}
    out = page(url, PERMISSIONS, env, permissions={"geolocation": "granted", "camera": "denied"})
    assert (out["geolocation"], out["camera"], out["microphone"]) == ("granted", "prompt", "prompt"), out
    assert out["where"] == [50.0755, 14.4378, 50], out
    undecided = page(url, PERMISSIONS, env)  # requested, not answered: WebCore reads it "denied" (Safari alike)
    assert (undecided["geolocation"], undecided["where"]) == ("denied", "pending"), undecided
    fresh = page(url, "return JSON.stringify((await navigator.permissions.query({name: 'geolocation'})).state);", env)
    assert fresh == "prompt"  # never requested: prompt


CSS = """
  const s = document.createElement('span'); document.body.appendChild(s);
  const color = (v) => { s.style.color = ''; s.style.color = v; return s.style.color ? getComputedStyle(s).color : null; };
  const font = (v) => { s.style.font = ''; s.style.font = v; return s.style.font ? getComputedStyle(s).fontSize : null; };
  return JSON.stringify({
    supports: [CSS.supports('color', '-apple-system-blue'), CSS.supports('color', '-apple-system-quaternary-fill'),
               CSS.supports('color', '-apple-system-control-accent'), CSS.supports('font', '-apple-system-body')],
    colors: [color('-apple-system-blue'), color('-apple-system-secondary-label'), color('Canvas')],
    fonts: [font('-apple-system-body'), font('-apple-system-title1'), font('caption')],
  });
"""


@needs_webkit
def test_apple_css_keywords_colors_and_system_fonts(url):
    """0036: with LDS_APPLE_CSS=ios Safari on iOS's keywords parse (the UA-only fill and the macOS-only
    accent do not), its system colors and text style sizes are UIKit's; stock WebKitGTK parses none of them (the
    Cocoa port, mac 0018: stock is Safari on macOS's own)."""
    needs("apple_css")
    out = page(url, CSS, device={"apple_css": "ios"})
    assert out["supports"] == [True, False, False, True], out
    assert out["colors"] == ["rgb(0, 136, 255)", "rgba(60, 60, 67, 0.6)", "rgb(255, 255, 255)"], out
    assert out["fonts"] == ["17px", "28px", "13px"], out
    mac = page(url, CSS, device={"apple_css": "mac"})
    assert mac["supports"] == [True, False, True, True] and mac["fonts"] == ["13px", "22px", "13px"], mac
    assert mac["colors"] == ["rgb(0, 136, 255)", "rgba(0, 0, 0, 0.498)", "rgb(255, 255, 255)"], mac  # 0036's macOS table
    stock = page(url, CSS)
    if webkit.MAC:  # Cocoa: without the parameter Safari on macOS's own keywords and fonts, this Mac's AppKit colors
        assert (stock["supports"], stock["fonts"]) == (mac["supports"], mac["fonts"]), (stock, mac)
        return
    assert stock["supports"] == [False, False, False, False] and stock["fonts"][:2] == [None, None], stock


FORM = """
  const i = document.createElement('input'), c = document.createElement('input'); c.type = 'checkbox';
  document.body.append(i, c); const st = getComputedStyle(i);
  return JSON.stringify([st.fontSize, st.borderTopWidth, st.paddingLeft, Math.round(c.getBoundingClientRect().width)]);
"""


@needs_webkit
def test_form_controls_have_safaris_style_sheet(url):
    """0037: an input as Safari on iOS lays it out (11px system-ui, 1px border, 0.5em inline padding) and a 16 px
    checkbox; stock: Adwaita's."""
    needs("render_theme")
    needs("apple_css")
    out = page(url, FORM, device={"apple_css": "ios", "render_theme": "ios"})
    padding = "5px" if "form_control_metrics" in webkit.features() else "5.5px"  # 0045: Safari's theme padding
    assert out == ["11px", "1px", padding, 16], out
    stock = page(url, FORM)
    assert stock != out and stock[3] != 16, stock


@needs_webkit
def test_month_and_week_fall_back_to_text_on_mac(url):
    script = """
      const fields = ['text', 'month', 'week'].map(type => {
        const e = document.createElement('input'); e.type = type; document.body.append(e);
        const {width, height} = e.getBoundingClientRect();
        return [e.type, width, height];
      });
      return JSON.stringify(fields);
    """
    text, month, week = page(url, script, device={"render_theme": "mac"})
    assert text[0] == "text" and month == week == text
    _, month, week = page(url, script, device={"render_theme": "ios"})
    assert (month[0], week[0]) == ("month", "week")


# The probe's default controls (engines.PROBE's `form`), and a text field whose page sets its padding.
METRICS = """
  const field = document.createElement('input'), box = document.createElement('input');
  const range = document.createElement('input'), select = document.createElement('select');
  const button = document.createElement('button'), bar = document.createElement('progress');
  const own = document.createElement('input'); own.style.cssText = 'padding:3px;border-radius:7px';
  const fields = ['number', 'search', 'textarea'].map(type => {
    const e = document.createElement(type === 'textarea' ? type : 'input');
    if (type !== 'textarea') e.type = type;
    document.body.append(e);
    return e;
  });
  const dates = ['date', 'time', 'datetime-local', 'month', 'week'].map(type => {
    const e = document.createElement('input'); e.type = type; document.body.append(e);
    const st = getComputedStyle(e);
    const values = [st.color, st.borderTopLeftRadius, st.paddingTop, st.paddingLeft, st.height, st.width, st.minWidth];
    e.style.fontSize = '22px';
    return [...values, st.minWidth, st.minHeight];
  });
  button.textContent = 'Button'; select.add(new Option('Option'));
  const styled = document.createElement('button'); styled.style.color = 'purple'; document.body.append(styled);
  box.type = 'checkbox'; range.type = 'range'; document.body.append(field, box, range, select, button, bar, own);
  const fcs = getComputedStyle(field), tall = (e) => Math.round(e.getBoundingClientRect().height);
  const file = document.createElement('input'); file.type = 'file'; document.body.append(file);
  const ctx = document.createElement('canvas').getContext('2d');
  ctx.font = fcs.fontSize + ' ' + fcs.fontFamily;
  const zero = ctx.measureText('0').width;
  return JSON.stringify({input_font_size: fcs.fontSize, input_border_top: fcs.borderTopWidth,
    input_padding_left: fcs.paddingLeft, input_padding_top: fcs.paddingTop,
    checkbox_width: Math.round(box.getBoundingClientRect().width), range_height: tall(range),
    progress_height: tall(bar), select_padding_left: getComputedStyle(select).paddingLeft, select_height: tall(select),
    button_padding_left: getComputedStyle(button).paddingLeft, button_height: tall(button),
    zero, text_width: parseFloat(fcs.width), file_width: file.getBoundingClientRect().width,
    dates, widths: [field, fields[0], fields[1]].map(e => e.getBoundingClientRect().width),
    radii: [field, ...fields, own, button].map(e => getComputedStyle(e).borderTopLeftRadius),
    colors: [button, select, styled].map(e => getComputedStyle(e).color),
    select_border: getComputedStyle(select).borderTopColor, own_padding: getComputedStyle(own).paddingLeft});
"""


@needs_webkit
def test_form_controls_have_safaris_metrics(url):
    """0045: with LDS_RENDER_THEME the default controls have Safari 27.2's metrics on iOS and macOS
    (engines.APPLE_FORM: WebKit 626's theme code), a page's own padding stays; stock: Adwaita's 20 px range thumb and
    6 px progress bar height."""
    needs("form_control_metrics")
    needs("apple_css")
    for plat in ("ios", "mac"):
        out = page(url, METRICS, device={"apple_css": plat, "render_theme": plat})
        assert {k: out[k] for k in engines.APPLE_FORM[plat]} == engines.APPLE_FORM[plat], (plat, out)
        assert out["own_padding"] == "3px", out
        assert len(set(out["widths"])) == 1, out
        # The system font uses '0' for each character and adds room for the caret in a single-line input.
        assert out["text_width"] == pytest.approx(20 * out["zero"] + 2, abs=1 / 64), out
        assert out["file_width"] == math.ceil((38 if plat == "ios" else 34) * out["zero"]), out
        for color, radius, top, left, height, width, minimum, larger, taller in out["dates"]:
            assert (color, radius, left) == ("rgb(0, 0, 0)", "0px", "5px"), out
            assert top == ("0px" if plat == "ios" else "2px"), out
            if plat == "ios":
                assert (height, taller) == ("20px", "40px"), out
                assert width == minimum and int(larger.removesuffix("px")) > int(width.removesuffix("px")) > 0, out
        label = "rgb(0, 0, 0)" if plat == "ios" else "rgba(0, 0, 0, 0.847)"
        assert out["colors"] == [label, label, "rgb(128, 0, 128)"], out
        assert out["select_border"] == ("rgb(255, 255, 255)" if plat == "ios" else label), out
        radius = "10px" if plat == "ios" else "0px"
        assert out["radii"] == ["0px"] * 4 + ["7px", radius], out
    stock = page(url, METRICS)
    if webkit.MAC:  # the Cocoa port: Safari on macOS's own controls without the parameter
        assert {k: stock[k] for k in engines.APPLE_FORM["mac"]} == engines.APPLE_FORM["mac"], stock
        return
    assert (stock["range_height"], stock["progress_height"]) == (20, 6), stock


RASTER = """
  const c = document.createElement('canvas'); c.width = 300; c.height = 120; const x = c.getContext('2d');
  const g = x.createRadialGradient(80, 60, 5, 120, 60, 110);
  g.addColorStop(0, 'rgba(255,0,0,0.7)'); g.addColorStop(0.5, 'rgba(0,128,255,0.4)'); g.addColorStop(1, 'rgba(0,0,0,0.9)');
  x.fillStyle = g; x.fillRect(0, 0, 300, 120); x.filter = 'blur(2px)'; x.globalAlpha = 0.6;
  x.drawImage(c, 10, 10, 250, 90); x.filter = 'none'; x.globalAlpha = 1;
  x.font = '13px sans-serif'; x.fillStyle = '#123'; x.fillText('Hamburgefonstiv 0123', 10, 100);
  const d = await crypto.subtle.digest('SHA-256', x.getImageData(0, 0, 300, 120).data);
  return JSON.stringify({hash: [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, '0')).join(''),
                         width: x.measureText('mmmmmmmmmmlli1WwQ').width});
"""


@needs_webkit
def test_canvas_and_text_without_this_hosts_traits(url):
    """0038: LDS_SKIA_PORTABLE keeps Skia on its compiled-in SSE2 paths, so a raster-pipeline drawing (gradient,
    blur, scaled alpha draw) differs from this AVX2/AVX-512 host's stock pixels and repeats exactly; LDS_TEXT_RENDERING
    =apple lays text out unhinted with subpixel positions (a fractional advance). Not CoreGraphics' pixels: no test
    can claim those."""
    needs("portable_raster")
    device = {"raster": "apple"}
    out, again = page(url, RASTER, device=device), page(url, RASTER, device=device)
    stock = page(url, RASTER)
    assert out["hash"] == again["hash"], (out, again)
    # Skia's HSW/SKX paths run stock on an AVX2 Linux host; the Windows port never calls SkGraphics::Init, so its stock
    # Skia already stays on the compiled-in paths (WINDOWS_ABSENT)
    if not webkit.WINDOWS and re.search(r"\bavx2\b", Path("/proc/cpuinfo").read_text()):
        assert out["hash"] != stock["hash"], (out, stock)
    assert out["width"] != round(out["width"]), out  # subpixel positioning, no hinting


LARGE = """
  const draw = (opts) => {  // 300x300: past WebKit's minimum area for an accelerated canvas
    const c = document.createElement('canvas'); c.width = c.height = 300; const x = c.getContext('2d', opts);
    const g = x.createRadialGradient(150, 150, 5, 150, 150, 140); g.addColorStop(0, '#FF6633'); g.addColorStop(1, '#3366E6');
    x.fillStyle = g; x.shadowBlur = 7; x.shadowColor = '#999966'; x.beginPath(); x.arc(150, 150, 120, 0, 7); x.fill();
    return x.getImageData(0, 0, 300, 300).data; };
  const hex = async (d) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', d))].join(',');
  return JSON.stringify({canvas: await hex(draw()), cpu: await hex(draw({willReadFrequently: true}))});
"""


@needs_webkit
def test_a_large_canvas_is_drawn_by_the_cpu_raster_too(url):
    """0038's portable raster is Skia's CPU raster: a canvas large enough for WebKit to accelerate is not drawn on
    this host's GL (without a GPU Mesa's llvmpipe, which compiled a fingerprinting page's first canvas for 2.6 s on the page's
    thread), so its pixels are those of a willReadFrequently (CPU) canvas."""
    needs("portable_raster")
    out = page(url, LARGE, device={"raster": "apple"})
    assert out["canvas"] == out["cpu"], out


DEVICES = """
  const list = async () => (await navigator.mediaDevices.enumerateDevices()).map((d) => [d.kind, d.label, d.deviceId !== '']);
  const before = await list();
  let after = null;
  if (window.grant) {
    const s = await navigator.mediaDevices.getUserMedia({video: true, audio: true});
    s.getTracks().forEach((t) => t.stop()); after = await list();
  }
  return JSON.stringify({before, after});
"""


@needs_webkit
def test_cameras_and_microphone_are_the_devices(url):
    """0039: one camera and one microphone without ids or labels until capture is granted (Safari's exposure, WebKit's
    own code), then the device's labels; stock under the virtual display: no capture device."""
    needs("capture_devices")
    device = {"capture_devices": engines.CAPTURE_DEVICES["ios"]}
    out = page(url, DEVICES, device=device)
    assert sorted(out["before"]) == [["audioinput", "", False], ["videoinput", "", False]], out
    granted = page(url, "window.grant = true;" + DEVICES, device=device,
                   permissions={"camera": "granted", "microphone": "granted"})  # fmt: skip
    labels = sorted(label for _kind, label, _id in granted["after"] if label)
    assert labels == ["Back Camera", "Front Camera", "iPhone Microphone"], granted



@needs_webkit
def test_the_devices_speakers_are_listed(url):
    """0059: the device's audio outputs under its own labels once capture is granted, as Safari lists them (a Czech
    iPhone: "Výchozí - Reproduktor", "Reproduktor", "Receiver"), none before (Safari's exposure: the
    captured pre-grant list has no audiooutput). WebKit makes the default entry itself, its word in English: WebKitGTK
    has no translation of it."""
    needs("capture_files")
    needs("capture_speakers")
    device = {"capture_devices": [("camera", "Přední fotoaparát", "user"), ("microphone", "Mikrofon iPhonu", ""),
                                  ("speaker", "Reproduktor", ""), ("speaker", "Receiver", "")]}  # fmt: skip
    out = page(url, DEVICES, device=device)
    assert sorted(out["before"]) == [["audioinput", "", False], ["videoinput", "", False]], out
    granted = page(url, "window.grant = true;" + DEVICES, device=device,
                   permissions={"camera": "granted", "microphone": "granted"})  # fmt: skip
    assert [[k, label] for k, label, _id in granted["after"]] == [
        ["audioinput", "Mikrofon iPhonu"], ["videoinput", "Přední fotoaparát"],
        ["audiooutput", "Default - Reproduktor"], ["audiooutput", "Reproduktor"], ["audiooutput", "Receiver"]], granted
    # 0060: an Apple device's names and WebKit's word in the session's language (lds.services.apple_names), as the
    # Czech iPhone itself lists them, and in another exit's
    needs("default_speaker_label")
    iphone = {**device, "apple_css": "ios"}
    for env, want in (({"languages": ["cs-CZ"]}, ["Výchozí - Reproduktor", "Reproduktor", "Receiver"]),
                      ({"languages": ["de-DE"]}, ["Standard - Lautsprecher", "Lautsprecher", "Empfänger"])):  # fmt: skip
        out = page(url, "window.grant = true;" + DEVICES, env, device=iphone,
                   permissions={"camera": "granted", "microphone": "granted"})  # fmt: skip
        assert [label for k, label, _id in out["after"] if k == "audiooutput"] == want, out


GROUPS = """
  (await navigator.mediaDevices.getUserMedia({audio: true})).getTracks().forEach((t) => t.stop());
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind.startsWith('audio'));
  return JSON.stringify(Object.fromEntries(devs.map((d) => [d.label, d.groupId])));
"""


@needs_webkit
def test_a_laptops_microphone_and_speakers_share_their_group(url):
    """0075 (media_devices-4): the capture's groupId classes: the microphone and the speakers of one class (a
    laptop's codec) share a groupId, a headset of another class has its own; without classes the speakers' groupId is
    WebKit's own, none the microphone's."""
    needs("capture_files")
    needs("capture_speakers")
    needs("capture_groups")
    devices = [("microphone", "MacBook Pro Microphone", ""), ("speaker", "MacBook Pro Speakers", ""),
               ("speaker", "External Headphones", "")]  # fmt: skip
    grant = {"camera": "granted", "microphone": "granted"}
    classes = {"MacBook Pro Microphone": "0", "MacBook Pro Speakers": "0", "External Headphones": "1"}
    out = page(url, GROUPS, device={"capture_devices": devices, "capture_groups": classes}, permissions=grant)
    assert out["MacBook Pro Microphone"] == out["MacBook Pro Speakers"] != out["External Headphones"], out
    stock = page(url, GROUPS, device={"capture_devices": devices}, permissions=grant)
    assert stock["MacBook Pro Microphone"] != stock["MacBook Pro Speakers"], stock


MODES = """
  const s = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 1280}, height: {ideal: 720}}});
  const [t] = s.getVideoTracks(), pick = (o) => [o.width, o.height, o.frameRate];
  const c = t.getCapabilities();
  const out = {first: pick(t.getSettings()), caps: [c.width.max, c.height.max, c.frameRate.max, c.zoom && c.zoom.max,
                                                      c.whiteBalanceMode]};
  await t.applyConstraints({width: {ideal: 640}, height: {ideal: 480}, frameRate: {ideal: 60}});
  out.vga = pick(t.getSettings());
  await t.applyConstraints({width: {ideal: 3840}, height: {ideal: 2160}, frameRate: {ideal: 60}});
  out.uhd = pick(t.getSettings());
  t.stop(); return JSON.stringify(out);
"""


@needs_webkit
def test_the_devices_camera_modes(url):
    """0062 (the extended camera test): an iPhone's front camera offers its modes as the capture measured
    them: portrait settings of its sensor's landscape modes (720x1280 by default, 480x640 at 60 fps), capabilities up
    to 4032 and 60 fps, zoom to 10, its white balance modes; WebKit's mock modes (2560x1440 at 10 fps) are gone."""
    needs("camera_modes")
    modes = {"rotated": True, "modes": [[1280, 720, 30], [640, 480, 60], [3840, 2160, 30], [4032, 4032, 30]],
             "zoom": 10.0, "white_balance": ["manual", "continuous"]}  # fmt: skip
    device = {"apple_css": "ios", "capture_devices": [("camera", "Front Camera", "user")], "camera_modes": [modes]}
    out = page(url, MODES, device=device, permissions={"camera": "granted"})
    assert out["first"] == [720, 1280, 30], out
    assert out["caps"] == [4032, 4032, 60, 10, ["manual", "continuous"]], out
    assert out["vga"] == [480, 640, 60] and out["uhd"] == [2160, 3840, 30], out


CONTROLS = """
  const out = {};
  for (const facing of ['user', 'environment', null]) {
    let s; try { s = await navigator.mediaDevices.getUserMedia({video: facing ? {facingMode: {exact: facing}} : true}); }
    catch (e) { out[facing] = e.name; continue; }
    const [t] = s.getVideoTracks(), applied = [];
    const one = {capabilities: t.getCapabilities(), settings: t.getSettings()};
    for (const c of [{zoom: 0.5}, {zoom: {exact: 0.4}}, {whiteBalanceMode: 'manual'}, {torch: true}]) {
      try { await t.applyConstraints(c); applied.push(['ok', t.getSettings()]); }
      catch (e) { applied.push([e.name, e.constraint || null]); }
    }
    one.applied = applied; out[facing] = one; t.stop();
  }
  return JSON.stringify(out);
"""


@needs_webkit
def test_the_devices_camera_controls(url):
    """0079 (round 12): an iPhone's cameras list Safari's controls as captured (the back camera's zoom from 0.5, its
    focus distance from 0.02, power efficiency [false, true]; the front's from 0.2 and [false]) and open with its
    white balance "continuous"; constraints take WebKit's rules; a Mac's camera lists no facing mode or power
    efficiency."""
    needs("camera_controls")
    from lds.devicelab.resolve import camera_controls, camera_photos, photo_state, webkit_photo
    from tests.unit.test_camera_controls import BACK_IOS, FRONT_IOS, IPHONE, MAC, MAC_SAFARI

    controls = camera_controls(IPHONE)
    device = {"apple_css": "ios", "capture_devices": [("camera", FRONT_IOS, "user"), ("camera", BACK_IOS, "environment")],
              "camera_controls": [controls[FRONT_IOS], controls[BACK_IOS]]}  # fmt: skip
    out = page(url, CONTROLS, device=device, permissions={"camera": "granted"})
    for facing, label in (("user", FRONT_IOS), ("environment", BACK_IOS)):
        assert photo_state(out[facing]) == webkit_photo(camera_photos(IPHONE)[label]), (facing, out[facing])
    zoom, below, balance, torch = out["environment"]["applied"]
    assert zoom[0] == "ok" and zoom[1]["zoom"] == 0.5 and below == ["OverconstrainedError", "zoom"], out
    assert balance[1]["whiteBalanceMode"] == "manual" and torch[1]["torch"] is True, out
    assert out["user"]["applied"][0] == ["OverconstrainedError", "zoom"] or out["user"]["applied"][0][1]["zoom"] == 1
    mac = {"apple_css": "mac", "capture_devices": [("camera", MAC_SAFARI, "user")],
           "camera_controls": [camera_controls(MAC)[MAC_SAFARI]]}  # fmt: skip
    seen = page(url, CONTROLS, device=mac, permissions={"camera": "granted"})["null"]
    assert "facingMode" not in seen["capabilities"] and "powerEfficient" not in seen["capabilities"], seen
    assert photo_state(seen) == webkit_photo(camera_photos(MAC)[MAC_SAFARI]), seen


RECORDER = """
  const s = await navigator.mediaDevices.getUserMedia({video: true, audio: true});
  const out = {};
  for (const type of ['', 'video/webm;codecs=vp8,opus']) {
    const mr = new MediaRecorder(s, type ? {mimeType: type} : {}); const chunks = [];
    mr.ondataavailable = (e) => chunks.push(e.data);
    mr.start(300); await new Promise((r) => setTimeout(r, 1500)); await new Promise((r) => { mr.onstop = r; mr.stop(); });
    out[type || 'default'] = [mr.mimeType, mr.videoBitsPerSecond, mr.audioBitsPerSecond, chunks.reduce((n, x) => n + x.size, 0)];
  }
  s.getTracks().forEach((t) => t.stop());
  return JSON.stringify(out);
"""


@needs_webkit
def test_a_safari_device_records_as_safari(url):
    """The extended camera test: every MediaRecorder threw NotSupportedError (no uritranscodebin, the
    transcode plugin now bundled); 0061: Safari's default MP4 and its names and bit rates, as an iPhone and
    Mac record ("video/mp4; codecs=avc1.42000a,mp4a.40.2", 10000000 and 192000), AAC by gst-libav's encoder."""
    needs("safari_recorder")
    device = {"apple_css": "ios", "capture_devices": [("camera", "Front Camera", "user"),
                                                      ("microphone", "iPhone Microphone", "")]}  # fmt: skip
    out = page(url, RECORDER, device=device, permissions={"camera": "granted", "microphone": "granted"})
    mime, video, audio, size = out["default"]
    assert (mime, video, audio) == ("video/mp4; codecs=avc1.42000a,mp4a.40.2", 10000000, 192000), out
    assert size > 10000, out
    assert out["video/webm;codecs=vp8,opus"][0].startswith("video/webm") and out["video/webm;codecs=vp8,opus"][3] > 10000


# a frame of the track (ImageCapture: this runner's <video> does not play a MediaStream, the mock's own pattern either)
CAMERA = """
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks();
  await new Promise((r) => setTimeout(r, 1000));
  const frame = await new ImageCapture(t).grabFrame();
  const c = document.createElement('canvas'); c.width = 64; c.height = 48;
  const g = c.getContext('2d'); g.drawImage(frame, 0, 0, 64, 48);
  const px = Array.from(g.getImageData(32, 24, 1, 1).data.slice(0, 3));
  const out = {label: t.label, facing: t.getSettings().facingMode || '', px}; t.stop();
  return JSON.stringify(out);
"""


@needs_webkit
def test_the_devices_camera_plays_its_file(url, tmp_path):
    """0056 (portable, no driver, no root): the device's camera, any label, plays the MJPEG file
    LDS rendered (here a red photo, one frame) instead of WebKit's test pattern."""
    needs("capture_files")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    red = tmp_path / "red.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:size=640x480", "-frames:v", "1",
                    "-f", "mjpeg", str(red)], check=True)  # fmt: skip
    device = {"capture_devices": [("camera", "Камера MacBook Air", "user", str(red)), ("microphone", "Микрофон", "")],
              "key_features": {"ImageCapture": True}}  # fmt: skip
    out = page(url, CAMERA, device=device, permissions={"camera": "granted", "microphone": "granted"})
    assert out["label"] == "Камера MacBook Air" and out["facing"] == "user", out
    assert out["px"][0] > 200 and max(out["px"][1:]) < 60, out  # the file's red, not the test pattern


LIVE_CAMERA = """
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const [t] = s.getVideoTracks(), cap = new ImageCapture(t), seen = [];
  const c = document.createElement('canvas'); c.width = 64; c.height = 48; const g = c.getContext('2d');
  await new Promise((r) => setTimeout(r, 500));
  for (let i = 0; i < 16; i++) {
    g.drawImage(await cap.grabFrame(), 0, 0, 64, 48);
    const [r, , b] = g.getImageData(32, 24, 1, 1).data;
    seen.push(r > 200 && b < 80 ? 'red' : b > 200 && r < 80 ? 'blue' : 'other');
    await new Promise((res) => setTimeout(res, 200));
  }
  const out = {label: t.label, seen}; t.stop();
  return JSON.stringify(out);
"""


@needs_webkit
def test_a_live_camera_plays_what_arrives(url, tmp_path):
    """0064 (one's own stream as the camera, on every OS): a camera whose file is LDS's ring plays
    the newest frame (red and blue by turns), not a clip and not the test pattern."""
    needs("camera_live")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    from tests.integration.test_native_cameras_codecs_wheel_fonts import changing_ring

    with changing_ring(tmp_path) as ring:
        device = {"capture_devices": [("camera", "FaceTime HD Camera", "user", str(ring)), ("microphone", "Mic", "")],
                  "key_features": {"ImageCapture": True}}  # fmt: skip
        out = page(url, LIVE_CAMERA, device=device, permissions={"camera": "granted", "microphone": "granted"})
    assert out["label"] == "FaceTime HD Camera", out
    assert "red" in out["seen"] and "blue" in out["seen"], out  # live, not one frame


PREVIEW = """
  const s = await navigator.mediaDevices.getUserMedia({video: true});
  const v = document.createElement('video'); v.muted = true; v.playsInline = true; v.autoplay = true;
  v.srcObject = s; document.body.append(v);
  const played = await Promise.race([v.play().then(() => 'played', (e) => String(e)),
                                     new Promise((r) => setTimeout(() => r('suspended'), 5000))]);
  await new Promise((r) => setTimeout(r, 500));
  const c = document.createElement('canvas'); c.width = 64; c.height = 48;
  c.getContext('2d').drawImage(v, 0, 0, 64, 48);
  const px = Array.from(c.getContext('2d').getImageData(32, 24, 1, 1).data.slice(0, 3));
  const out = JSON.stringify({played, w: v.videoWidth, px});  // before the stop: Safari's video has no size after it
  s.getTracks().forEach((t) => t.stop());
  return out;
"""


@needs_webkit
def test_a_muted_camera_preview_plays(url, tmp_path):
    """0057: a page's muted camera preview plays every time (createGSTPlayBin's suspend of an invisible muted video
    caught a media stream player before it knew it was one, about half the runs), showing the camera's file (0056)."""
    info = webkit.build_info() or {}
    if "0057-lds-mediastream-suspend.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0057")
    needs("capture_files")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    red = tmp_path / "red.mjpeg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:size=640x480", "-frames:v", "1",
                    "-f", "mjpeg", str(red)], check=True)  # fmt: skip
    device = {"capture_devices": [("camera", "FaceTime HD Camera", "user", str(red))]}
    for _ in range(4):
        out = page(url, PREVIEW, device=device, permissions={"camera": "granted"})
        assert out["played"] == "played" and out["w"] == 640, out
        assert out["px"][0] > 200 and max(out["px"][1:]) < 60, out


MICROPHONE = """
  const s = await navigator.mediaDevices.getUserMedia({audio: true});
  const ctx = new AudioContext(); await Promise.race([ctx.resume(), new Promise((r) => setTimeout(r, 2000))]);
  const an = ctx.createAnalyser(); an.fftSize = 8192; ctx.createMediaStreamSource(s).connect(an);
  await new Promise((r) => setTimeout(r, 2000));
  const buf = new Float32Array(an.fftSize); an.getFloatTimeDomainData(buf);
  const rms = Math.sqrt(buf.reduce((a, x) => a + x * x, 0) / buf.length);
  const f = new Float32Array(an.frequencyBinCount); an.getFloatFrequencyData(f);
  let k = 0; for (let i = 1; i < f.length; i++) if (f[i] > f[k]) k = i;
  const label = s.getAudioTracks()[0].label; s.getTracks().forEach((t) => t.stop());
  return JSON.stringify({rms, peak: k * ctx.sampleRate / an.fftSize, label});
"""


@needs_webkit
def test_the_devices_microphone_is_silent_or_plays_its_file(url, tmp_path):
    """0058: the device's microphone gives silence (as the Chromium sessions' virtual microphone by default), or its
    WAV file's sound (here a 440 Hz tone, RMS 0.25, 44.1 kHz stereo: mixed and resampled), never the mock's tone (its
    hum peaks at 150 Hz)."""
    needs("capture_devices")  # the Cocoa port has no 0039 counterpart yet (its manifest's not_built)
    info = webkit.build_info() or {}
    if "0058-lds-capture-microphone.patch" not in info.get("patches", []):
        pytest.skip("this prefix was built before patch 0058")
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    wav = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                    "-t", "3", "-af", "volume=4", "-ac", "2", "-c:a", "pcm_s16le", str(wav)], check=True)  # fmt: skip
    grant = {"microphone": "granted"}
    silent = page(url, MICROPHONE, device={"capture_devices": [("microphone", "Микрофон MacBook Air", "")]},
                  permissions=grant)  # fmt: skip
    tone = page(url, MICROPHONE, device={"capture_devices": [("microphone", "Микрофон MacBook Air", "", str(wav))]},
                permissions=grant)  # fmt: skip
    assert silent["label"] == "Микрофон MacBook Air" and silent["rms"] == 0, silent
    assert 0.15 < tone["rms"] < 0.35 and abs(tone["peak"] - 440) < 10, tone  # the file's tone (lavfi sine: 1/8 x 4)


@needs_webkit
def test_a_live_microphone_plays_as_it_arrives_without_an_audio_server(url, tmp_path):
    """0063 (sound without PulseAudio): the session runs no audio server (its outputs a null sink at
    the clock's pace: an AudioContext's time runs), and a microphone with LDS's ring plays what arrives in it (a
    thread writing a 440 Hz tone in real time, as VirtualAudio's feeder writes a stream)."""
    import math
    import struct
    import time

    from lds.media.audio import AudioRing

    needs("audio_live")
    ring = AudioRing(tmp_path / "mic.ring", 48000, 1)
    stop = threading.Event()

    def feed() -> None:
        start, n = time.monotonic(), 0
        while not stop.is_set():
            due = int((time.monotonic() - start) * 48000) - n
            if due > 0:
                ring.write(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * (n + i) / 48000)))
                                    for i in range(due)))  # fmt: skip
                n += due
            time.sleep(0.01)

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        device = {"capture_devices": [("microphone", "Микрофон MacBook Air", "", str(tmp_path / "mic.ring"))]}
        out = page(url, MICROPHONE.replace("return JSON.stringify({rms,", "return JSON.stringify({t: ctx.currentTime, rms,"),
                   device=device, permissions={"microphone": "granted"})  # fmt: skip
    finally:
        stop.set()
        writer.join()
        ring.close()
    assert out["label"] == "Микрофон MacBook Air" and abs(out["peak"] - 440) < 10, out
    assert 0.1 < out["rms"] < 0.25 and out["t"] > 1.5, out  # 8000/32768 / sqrt(2) = 0.17


def _exported(lib: str) -> set[str]:
    """The strong symbols a library exports, without the C++ standard library's (typeinfo and the like of std::, which
    libraries share harmlessly)."""
    out = subprocess.run(["nm", "-D", "--defined-only", lib], capture_output=True, text=True, check=True).stdout
    names = (ln.split() for ln in out.splitlines())
    return {n[2] for n in names if len(n) == 3 and n[1] not in "uvVwW" and not re.match(r"_Z(T[ISV]|NK?)St", n[2])}


@needs_webkit
def test_the_prefix_links_apples_icu(url):
    """build.sh: the prefix's libwebkit2gtk and libjavascriptcoregtk link Apple's ICU of the prefix, its own
    sonames (libicu*apple.so.78) and symbols (u_init_78_apple), never the host's libicuuc or libicui18n, which the rest
    of the process keeps (harfbuzz-icu): WebKit imports nothing the host's ICU defines, and a symbol both ICUs export
    (the global C++ UCaseMap, which ICU's renaming leaves) binds within Apple's ICU (DT_SYMBOLIC). Intl runs on Apple's data: Haitian Creole,
    Corsican and Nyanja are locales of Apple's ICU data that the distribution's ICU 78.2 does not have (checked
    with the host's ICU)."""
    needs("apple_icu")
    where = webkit.prefix()
    assert where is not None
    if webkit.WINDOWS:  # native/webkit/win/ports/icu: the build's only ICU, Apple's, beside WebKit2.dll
        icus = sorted(p.name for p in (where / "bin").glob("icu*.dll"))
        assert icus == ["icudt78.dll", "icuin78.dll", "icuuc78.dll"], icus
        bundled = json.loads((where / "lds-webkit.json").read_text(encoding="utf-8"))["bundled"]
        assert any(b.startswith("Apple ICU ICU-") for b in bundled), bundled
    if webkit.MAC:  # the Cocoa port links this Mac's ICU, Apple's own (libicucore), as Safari: none in the prefix
        for lib in ("WebCore.framework/Versions/A/WebCore", "JavaScriptCore.framework/Versions/A/JavaScriptCore"):
            linked = subprocess.run(["otool", "-L", str(where / "Frameworks" / lib)], capture_output=True, text=True,
                                    check=True).stdout  # fmt: skip
            assert "/usr/lib/libicucore.A.dylib" in linked and "libicuuc" not in linked, linked
    env = webkit.runner_env(where)
    for lib in () if webkit.WINDOWS or webkit.MAC else ("libwebkit2gtk-4.1.so.0", "libjavascriptcoregtk-4.1.so.0"):
        path = str(where / "lib" / lib)
        dynamic = subprocess.run(["readelf", "-d", path], capture_output=True, text=True, check=True).stdout
        needed = [n for n in re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", dynamic) if n.startswith("libicu")]
        assert needed and all(re.fullmatch(r"libicu\w+apple\.so\.\d+", n) for n in needed), needed
        ldd = subprocess.run(["ldd", path], capture_output=True, text=True, env=env).stdout
        found = dict(re.findall(r"^\s*(libicu\S+) => (\S+)", ldd, re.M))
        apple = {n: p for n, p in found.items() if "apple.so." in n}
        assert apple and all(p.startswith(str(where / "lib")) for p in apple.values()), ldd
        host = [p for n, p in found.items() if n not in apple]
        if host:
            hosts = set().union(*map(_exported, host))
            imported = set(subprocess.run(["nm", "-D", "--undefined-only", "--format=just-symbols", path],
                                          capture_output=True, text=True, check=True).stdout.split())  # fmt: skip
            assert not imported & hosts, sorted(imported & hosts)[:20]  # nothing of WebKit binds to the host's ICU
            # ICU renames its C functions and namespace (_78_apple), not the global C++ struct UCaseMap: both ICUs
            # export its constructor and destructor; DT_SYMBOLIC binds Apple ICU's own calls to its own
            for lib in apple.values():
                if _exported(lib) & hosts:
                    dyn = subprocess.run(["readelf", "-d", lib], capture_output=True, text=True, check=True).stdout
                    assert "(SYMBOLIC)" in dyn, (lib, sorted(_exported(lib) & hosts)[:20])
    out = page(url, "return JSON.stringify([Intl.supportedValuesOf('timeZone').length, "
                    "new Intl.DateTimeFormat('en-US', {timeZone: 'UTC'}).format(0), "
                    "Intl.DateTimeFormat.supportedLocalesOf(['ht', 'co', 'ny'])]);")  # fmt: skip
    assert out[0] > 300 and out[1] == "1/1/1970" and out[2] == ["ht", "co", "ny"], out


@needs_webkit
def test_the_prefixs_zone_rules_are_current_and_an_unknown_zone_stops_the_start(url):
    """build.sh replaces the Apple ICU sources' tz 2024b with ICU's own update of tz 2026e
    (Chromium 158's): Paraguay keeps -03:00 in July (tz 2024b had -04:00), America/Coyhaique (tz 2025b) is a zone, as
    in Safari on macOS 27.2 and in Chrome; a zone the prefix lacks stops the start (timezone_unknown) instead of UTC.
    The Cocoa port has macOS's zones (libicucore)."""
    from lds.core.errors import LdsError

    needs("apple_icu")
    where = webkit.prefix()
    if not webkit.MAC:
        assert webkit.icu_tz_version(where) == "2026e"
    probe = ("return JSON.stringify([new Date(2026, 6, 15).getTimezoneOffset(), "
             "Intl.DateTimeFormat().resolvedOptions().timeZone, Intl.supportedValuesOf('timeZone').length, "
             "Intl.supportedValuesOf('timeZone').includes('America/Coyhaique')]);")  # fmt: skip
    july, zone, zones, coyhaique = page(url, probe, env={"timezone": "America/Asuncion"})
    assert (july, zone, coyhaique) == (180, "America/Asuncion", True) and zones >= 445, (july, zone, zones)  # 444 with tz 2024b
    assert page(url, probe, env={"timezone": "America/Coyhaique"})[:2] == [180, "America/Coyhaique"]
    if not webkit.MAC:
        with pytest.raises(LdsError) as e:
            page(url, probe, env={"timezone": "Mars/Base"})
        assert e.value.code == "timezone_unknown"


@needs_webkit
def test_a_webkit_verify_applies_safaris_platform_surfaces():
    """The whole chain on the final build: an iPhone's plan rows of 0033-0039 are APPLIED on the engine (its media
    types where this host decodes them), with the mechanisms the plan names."""
    for feature in ("media_types", "eme_fairplay", "storage_languages", "apple_css", "render_theme",
                    "form_control_metrics", "capture_devices"):  # fmt: skip
        needs(feature)
    from lds.devicelab.resolve import HostInfo, resolve
    from lds.devicelab.schemas import LabProfileCreate
    from tests.unit.test_devicelab_engines import env_of, host, platform_iphone

    on = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=webkit.features())
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": platform_iphone()}, on)
    rep = engines.webkit_verify(env_of(r), docs_of(platform_iphone()), r.rows)
    rows = {x["parameter"]: x for x in rep["rows"]}
    for p in ("capabilities.eme", "browser.storage_quota_mb", "browser.accept_language", "browser.languages",
              "capabilities.media_device_kinds", "capabilities.permission_states", "css.apple_keywords",
              "css.system_colors", "fonts.system_font_sizes", "css.form_controls", "capabilities.video_codecs",
              "capabilities.audio_codecs"):  # fmt: skip
        assert rows[p]["result"] == "APPLIED", rows[p]


@needs_webkit
def test_storage_quota_boundaries(url):
    needs("storage_languages")
    # Make the first request before estimate() caches usage. A one-byte quota cannot fit a database.
    script = """
      const result = await new Promise(resolve => {
        const request = indexedDB.open('test');
        request.onerror = () => resolve(request.error.name);
        request.onsuccess = () => resolve('opened');
      });
      return JSON.stringify(result);
    """
    assert page(url, script, device={"storage_api": True, "storage_quota": 1}) == "QuotaExceededError"
    maximum = (1 << 64) - 1
    out = page(url, LANGUAGE, device={"storage_api": True, "storage_quota": maximum})
    assert float(out["quota"]) == float(maximum)


@needs_webkit
def test_invalid_capture_list_offers_no_stock_devices(url):
    needs("capture_files")
    needs("camera_modes")
    for width in (640.5, (1 << 32) + 640, -1):
        device = {"capture_devices": [("camera", "Front", "user")], "camera_modes": [{"modes": [[width, 480, 30]]}]}
        assert page(url, DEVICES, device=device)["before"] == []


@needs_webkit
def test_microphones_in_one_group_share_the_output_group_and_keep_distinct_ids(url):
    needs("capture_groups")
    devices = [("microphone", "Left", ""), ("microphone", "Right", ""), ("speaker", "Stereo", "")]
    device = {"capture_devices": devices, "capture_groups": {label: 0 for _, label, _ in devices}}
    script = """
      const open = id => navigator.mediaDevices.getUserMedia({audio: id ? {deviceId: {exact: id}} : true});
      (await open()).getTracks().forEach(t => t.stop());
      const devices = await navigator.mediaDevices.enumerateDevices();
      const byName = name => devices.find(d => d.label === name);
      const [left, right, speaker] = ['Left', 'Right', 'Stereo'].map(byName);
      const track = (await open(right.deviceId)).getAudioTracks()[0];
      const group = track.getSettings().groupId;
      track.stop();
      return JSON.stringify([left.deviceId !== right.deviceId, !!group,
                              [left, right, speaker].every(d => d.groupId === group)]);
    """
    assert page(url, script, device=device, permissions={"microphone": "granted"}) == [True, True, True]
