"""Engine routing for Device Lab verify: a WebKit-engine device (Safari/iOS, incl. iOS Chrome) is verified on the
WebKit backend, a Blink device on the Chromium one.

The WebKit verify runs one surface probe inside WebKitGTK (lds.runtime.webkit: the Linux port of WebKit, not Apple
WebKit) with what its runner applies of the profile, on a loopback page with the capture page's viewport (a secure
context, as the device's https capture), and compares it to the device's snapshot: user agent, navigator.platform,
vendor, productSub, cores, timezone, locale, touch, screen, its available area, the window and viewport, a phone's
layout viewport, safe area, color gamut, dynamic range, orientation, device scale factor, color depth, the WebGL GPU
strings, WebGPU on a prefix with Dawn (its GPUAdapterInfo, features, limits and canvas format), the font set, Safari's
event surface (Touch Events, GestureEvent, window.orientation, DeviceOrientationEvent with iOS's permission request and
compass), Safari's platform surfaces (media types, key systems, quota, Accept-Language, languages, permission states,
capture devices, -apple-* CSS, system colors and fonts, form controls, speech voices, WebAuthn answers) and the
engine-distinguishing navigator surface (userAgentData, deviceMemory, Battery, NetworkInformation, standalone,
audioSession, Web SQL, WebGPU). Values LDS sets go to the engine as parameters of the patched WebKitGTK (native/webkit),
never by script injection; profile noise too (LDS_NOISE_KEY, an INFO row: a page cannot tell noise from the device's own
output). The resolver's plan for a WebKit session (resolve._Builder.webkit) and this report share the rules below: a row
is requested when the resolver planned it, every row carries its mechanism, and what the resolver planned that the
WebKit runner does not apply (WebGL restrictions, the audio sample rate, an optional patch the library lacks, ...) is an
UNSUPPORTED row with the reason; nothing requested is left out silently. CPU throttling is an OS mechanism where systemd
delegates a cgroup to LDS (Delegate=yes): the session runs the capture page's control set on WebKit under a cgroup v2
cpu.max quota (lds.platform.linux.cgroup), calibrated like Chromium's rate (lds.devicelab.calibrate); without delegation
it is UNSUPPORTED. Every run of a session goes through the session's LDS TLS proxy when it has one (lds.devicelab.tls:
the Safari TLS/HTTP2 fingerprint on the profile's network); its row is built there and placed here.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import sys
import threading
import zlib
from collections import Counter
from collections.abc import Collection
from contextlib import AbstractContextManager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit

from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.devicelab import noise, tls
from lds.devicelab.calibrate import control_medians
from lds.devicelab.report import TEXT_CONTROLS, THROTTLE, compared_row, settle, throttle_row
from lds.devicelab.report import observed as report_observed
from lds.devicelab.resolve import (
    APPLE_SYSTEM_ALIASES,
    APPLE_SYSTEM_FONT,
    BROWSER_NOISE,
    COMPARED,
    COMPARED_REASON,
    GRID_PROFILES,
    MAC_CASCADE_FAMILIES,
    MASKED,
    NOISE_REASON,
    ON_DEVICE,
    OWN,
    READBACK_REASON,
    REPORTED_ONLY,
    SAFARI_PROTECTION,
    WEBKIT_ADAPTER_LACKS,
    WEBKIT_WEBGPU,
    camera_controls,
    camera_modes,
    media_grid,
    merge_limits,
    typed_snapshot,
)
from lds.devicelab.schemas import CATEGORIES, CONTROL_SET, Adapter, DeviceSnapshotDoc, ExpectedRow, ReportRow
from lds.diagnostics.browser import MAX_BODY, SERVICE_WORKER, capture_page
from lds.diagnostics.service import _fonts_match
from lds.platform import cpu_quota
from lds.platform.linux import cgroup
from lds.runtime import webkit
from lds.runtime.browser import gpu
from lds.schemas.environment import (
    WEBGL_CLAMPABLE_LIMITS,
    WEBGPU_LIMITS,
    WEBKIT_CLAMPABLE_LIMITS,
    BrowserEnvironmentConfig,
)
from lds.services import accuracy, apple_names, exit_locale
from lds.services.consistency import PATCH_REPORTED, PATCHED

if TYPE_CHECKING:
    from lds.devicelab.tls import Route

# The same probe can run in any secure page, including Chromium in the acceptance tests.
WEBGPU_PROBE = """
  const webgpu = {readback: 'api_absent', canvas: null, available: false};
  async function webgpuProbe() {
    if (!navigator.gpu) return;
    webgpu.readback = 'adapter_unavailable';
    let device, source, read, context;
    try {
      const adapter = await navigator.gpu.requestAdapter();
      if (!adapter) return;
      // what the capture page records of the adapter (capture/src/core/collect/gpu.ts)
      const i = adapter.info || {}, s = (k) => (typeof i[k] === 'string' ? i[k] : '');
      webgpu.available = true;
      webgpu.adapter = {vendor: s('vendor'), architecture: s('architecture'), device: s('device'),
        description: s('description'), is_fallback: typeof i.isFallbackAdapter === 'boolean' ? i.isFallbackAdapter
          : (adapter.isFallbackAdapter ?? null)};
      if (typeof i.subgroupMinSize === 'number' && typeof i.subgroupMaxSize === 'number')
        webgpu.subgroups = [i.subgroupMinSize, i.subgroupMaxSize];
      webgpu.features = [...adapter.features].sort();
      webgpu.limits = {};
      for (const k in adapter.limits) if (typeof adapter.limits[k] === 'number') webgpu.limits[k] = adapter.limits[k];
      webgpu.format = navigator.gpu.getPreferredCanvasFormat ? navigator.gpu.getPreferredCanvasFormat() : null;
      webgpu.readback = 'device_unavailable';
      device = await adapter.requestDevice();
      webgpu.readback = 'readback_failed';
      source = device.createBuffer({size:4, usage:GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST});
      read = device.createBuffer({size:4, usage:GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ});
      device.queue.writeBuffer(source, 0, new Uint32Array([42]));
      const commands = device.createCommandEncoder();
      commands.copyBufferToBuffer(source, 0, read, 0, 4);
      device.queue.submit([commands.finish()]);
      await read.mapAsync(GPUMapMode.READ);
      if (new Uint32Array(read.getMappedRange())[0] !== 42) return;
      webgpu.readback = 'ready';

      webgpu.canvas = 'canvas_failed';
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 4;
      context = canvas.getContext('webgpu');
      if (!context) return;
      context.configure({device, format:navigator.gpu.getPreferredCanvasFormat(), alphaMode:'opaque'});
      const encoder = device.createCommandEncoder();
      encoder.beginRenderPass({colorAttachments:[{
        view:context.getCurrentTexture().createView(), loadOp:'clear', storeOp:'store',
        clearValue:{r:0, g:1, b:0, a:1},
      }]}).end();
      device.queue.submit([encoder.finish()]);
      const reader = document.createElement('canvas').getContext('2d');
      reader.drawImage(canvas, 0, 0);
      const [r, g, b, a] = reader.getImageData(1, 1, 1, 1).data;
      if (r === 0 && g === 255 && b === 0 && a === 255) webgpu.canvas = 'ready';
    } catch {
      // Leave the current stage available for the report.
    } finally {
      context?.unconfigure();
      read?.destroy();
      source?.destroy();
      device?.destroy();
    }
  }
  let webgpuTimer;
  const webgpuTimeout = await Promise.race([
    webgpuProbe(), new Promise((done) => { webgpuTimer = setTimeout(() => done(true), 3000); }),
  ]).finally(() => clearTimeout(webgpuTimer));
  const webgpuState = webgpuTimeout && webgpu.readback !== 'ready' ? 'timed_out' : webgpu.readback;
  const webgpuCanvasState = webgpuTimeout && webgpu.readback === 'ready' ? 'timed_out' : webgpu.canvas;
"""
WEBGPU_STATUS = "gpu.webgpu.readback"
WEBGPU_CANVAS = "gpu.webgpu.canvas"
WEBGPU_FAILURES = {
    "api_absent": "the page has no navigator.gpu",
    "adapter_unavailable": "navigator.gpu is present but requestAdapter() did not return an adapter",
    "device_unavailable": "the adapter did not create a GPUDevice",
    "readback_failed": "the GPU device did not return the expected buffer contents",
    "canvas_failed": "the WebGPU canvas did not return the expected pixel",
    "timed_out": "the WebGPU device probe did not finish within three seconds",
}

# An async function body (the runner's call_async) on PROBE_PAGE. Keys are the report's parameters.
# __FONTS__: the font families to look for, by the capture page's probe (frontend fontCandidates.ts probeFonts): its
# text of several scripts, width and ink extents against the generic families, and FontFace local(). A Latin-only width
# missed what an iPhone's capture lists through Arabic letters or local() (Damascus, Kailasa, Zapf Dingbats).
# A family every generic falls back to in the session's closed font set (Noto Sans Adlam in a set without a Latin
# font: all three generics resolve to it) has the generics' own widths; it is looked for again against each family
# already found, which an absent family can never change. The viewport meta is changed and restored first, as the
# capture page's safe_area probe does: the safe area under viewport-fit auto and cover, and whether a page asking for a
# 980 px layout gets it (a phone's viewport, platform.mobile).
PROBE = (
    WEBGPU_PROBE
    + """const meta = document.querySelector('meta[name=viewport]'), own = meta.content;
  const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const inset = () => { const d = document.createElement('div');
    d.style.cssText = 'position:fixed;padding:env(safe-area-inset-top) env(safe-area-inset-right) '
      + 'env(safe-area-inset-bottom) env(safe-area-inset-left)';
    document.body.appendChild(d); const st = getComputedStyle(d);
    const v = ['Top', 'Right', 'Bottom', 'Left'].map((k) => Math.round(parseFloat(st['padding' + k]) || 0));
    d.remove(); return v; };
  await frame(); const safeAuto = inset();
  let last = await new Promise(requestAnimationFrame); const gaps = {};
  for (let i = 0; i < 30; i++) {
    const t = await new Promise(requestAnimationFrame), ms = Math.round(t - last); last = t;
    gaps[ms] = (gaps[ms] || 0) + 1; }
  // WebKit quantizes timestamps to milliseconds. Average the intervals near the mode so 16 and 17 ms both
  // contribute to a 60 Hz measurement, while delayed frames and catch-up frames stay outside the band.
  const ordered = Object.entries(gaps).sort((a, b) => b[1] - a[1] || a[0] - b[0]);
  const mode = Number(ordered[0][0]);
  const paced = ordered.filter(([ms]) => Math.abs(Number(ms) - mode) <= 2);
  const count = paced.reduce((sum, [, n]) => sum + n, 0);
  const duration = paced.reduce((sum, [ms, n]) => sum + Number(ms) * n, 0);
  const hz = Math.round(10000 * count / Math.max(count, duration)) / 10;
  meta.content = own + ', viewport-fit=cover'; await frame(); const safeCover = inset();
  meta.content = 'width=980'; await frame(); const wide = innerWidth;
  meta.content = own; await frame();
  // WebGL for an OffscreenCanvas in a dedicated worker (null: no answer, e.g. no OffscreenCanvas there)
  const workerGL = await new Promise((done) => { try {
    const wk = new Worker(URL.createObjectURL(new Blob(["let ok = false; try { ok = !!new OffscreenCanvas(1, 1)"
      + ".getContext('webgl'); } catch (e) {} postMessage(ok);"], {type: 'text/javascript'})));
    wk.onmessage = (e) => { done(e.data === true); wk.terminate(); }; setTimeout(() => done(null), 3000);
  } catch (e) { done(null); } });
  const rtc = {};
  for (const [side, api] of [['sender', window.RTCRtpSender], ['receiver', window.RTCRtpReceiver]]) {
    for (const kind of ['audio', 'video']) {
      const caps = api?.getCapabilities?.(kind);
      if (caps) rtc[side + '.' + kind] = {
        codecs: caps.codecs.map(c => ({mime_type:c.mimeType, clock_rate:c.clockRate, sdp_fmtp_line:c.sdpFmtpLine})),
        header_extensions: (caps.headerExtensions || []).map(e => e.uri)
      };
    }
  }
  const MS = window.ManagedMediaSource || window.MediaSource;
  const types = (list) => MS ? Object.fromEntries(list.map((t) => [t, MS.isTypeSupported(t)])) : null;
  const eme = {};
  for (const ks of __KEY_SYSTEMS__) {
    if (!navigator.requestMediaKeySystemAccess) { eme[ks] = null; continue; }
    try { await navigator.requestMediaKeySystemAccess(ks, [{initDataTypes: ['cenc', 'sinf', 'skd'],
      videoCapabilities: [{contentType: 'video/mp4; codecs="avc1.42E01E"'}]}]); eme[ks] = true; }
    catch (e) { eme[ks] = false; } }
  let quota = null;
  try { quota = Math.round((await navigator.storage.estimate()).quota / 1048576); } catch (e) { quota = null; }
  let acceptLanguage = null;
  try { acceptLanguage = (await (await fetch('/headers', {cache: 'no-store'})).json()).accept_language; }
  catch (e) { acceptLanguage = null; }
  const permissions = {};
  for (const name of ['geolocation', 'camera', 'microphone', 'notifications', 'push']) {
    try { permissions[name] = (await navigator.permissions.query({name})).state; }
    catch (e) { permissions[name] = e.name; } }
  let kinds = null;
  try { kinds = (await navigator.mediaDevices.enumerateDevices()).map((d) => d.kind).sort(); }
  catch (e) { kinds = null; }
  // the device's voices and WebAuthn answers (patches 0041, 0042), as the capture page reads them
  const voices = 'speechSynthesis' in window ? speechSynthesis.getVoices().map((v) => ({name: v.name, lang: v.lang,
    local: v.localService, default: v.default, uri: v.voiceURI === v.name ? null : v.voiceURI})) : null;
  let webauthn = null;
  try { const P = window.PublicKeyCredential;
    if (P) { const caps = typeof P.getClientCapabilities === 'function' ? await P.getClientCapabilities() : null;
      webauthn = {uvpaa: await P.isUserVerifyingPlatformAuthenticatorAvailable(),
        conditional: typeof P.isConditionalMediationAvailable === 'function'
          ? await P.isConditionalMediationAvailable() : null,
        capabilities: caps ? Object.fromEntries(Object.entries(caps).filter(([k]) => !k.startsWith('extension:')))
          : null}; } }
  catch (e) { webauthn = null; }
  const probe = document.createElement('span'); document.body.appendChild(probe);
  const computed = (prop, values) => Object.fromEntries(values.map((v) => {
    probe.style.cssText = ''; probe.style.setProperty(prop, v);
    const read = prop === 'font' ? 'fontSize' : prop;
    return [v, probe.style.getPropertyValue(prop) ? getComputedStyle(probe)[read] : null]; }));
  const colors = computed('color', __COLORS__), fontSizes = computed('font', __FONT_KEYWORDS__);
  probe.remove();
  const field = document.createElement('input'), box = document.createElement('input');
  const range = document.createElement('input'), select = document.createElement('select');
  const button = document.createElement('button'), bar = document.createElement('progress');
  box.type = 'checkbox'; range.type = 'range'; document.body.append(field, box, range, select, button, bar);
  const fcs = getComputedStyle(field), tall = (e) => Math.round(e.getBoundingClientRect().height);
  const form = {input_font_size: fcs.fontSize, input_border_top: fcs.borderTopWidth,
    input_padding_left: fcs.paddingLeft, input_padding_top: fcs.paddingTop,
    checkbox_width: Math.round(box.getBoundingClientRect().width), range_height: tall(range),
    progress_height: tall(bar), select_padding_left: getComputedStyle(select).paddingLeft, select_height: tall(select),
    button_padding_left: getComputedStyle(button).paddingLeft, button_height: tall(button)};
  for (const e of [field, box, range, select, button, bar]) e.remove();
  // FontFace local() of each family (the capture page's second test), awaited here: the rest is synchronous
  const loads = await Promise.all(__FONTS__.map((f, i) => new FontFace('lds-probe-' + i, 'local(' + JSON.stringify(f)
    + ')').load().then(() => true, () => false)));
  return (() => {
  const n = navigator, s = screen, w = window;
  const gl = document.createElement('canvas').getContext('webgl2')
          || document.createElement('canvas').getContext('webgl');
  const dbg = gl && gl.getExtension('WEBGL_debug_renderer_info');
  const apis = {user_agent_data:'userAgentData' in n, device_memory:'deviceMemory' in n, battery:'getBattery' in n,
    network_info:'connection' in n, web_sql:(typeof window.openDatabase === 'function'),
    standalone:'standalone' in n, audio_session:'audioSession' in n, gpu_webgpu:'gpu' in n,
    webrtc:typeof window.RTCPeerConnection !== 'undefined'};
  const DOE = w.DeviceOrientationEvent;
  const events = {touch_event:typeof w.TouchEvent !== 'undefined', gesture_event:typeof w.GestureEvent !== 'undefined',
    gesture_handlers:'ongesturestart' in w, orientation_event:'orientation' in w,
    device_orientation:typeof DOE !== 'undefined', device_motion:typeof w.DeviceMotionEvent !== 'undefined',
    orientation_permission:typeof DOE === 'function' && typeof DOE.requestPermission === 'function',
    compass_heading:typeof DOE === 'function' && 'webkitCompassHeading' in DOE.prototype};
  const gl1 = document.createElement('canvas').getContext('webgl');
  const gl2 = document.createElement('canvas').getContext('webgl2');
  const limits = {};  // one value per limit over WebGL1/WebGL2, the lower (resolve.merge_limits); [w, h]: min(w, h)
  for (const g of [gl1, gl2]) for (const k of g ? __LIMITS__ : []) {
    if (g[k] === undefined) continue;
    const r = g.getParameter(g[k]), x = (r && r.length !== undefined) ? Math.min(...r) : r;
    if (typeof x === 'number') limits[k] = k in limits ? Math.min(limits[k], x) : x; }
  const precision = {};
  for (const s of gl1 ? ['VERTEX_SHADER', 'FRAGMENT_SHADER'] : [])
    for (const t of ['LOW_FLOAT', 'MEDIUM_FLOAT', 'HIGH_FLOAT', 'LOW_INT', 'MEDIUM_INT', 'HIGH_INT']) {
      const f = gl1.getShaderPrecisionFormat(gl1[s], gl1[t]);
      precision[s + '.' + t] = [f.rangeMin, f.rangeMax, f.precision]; }
  const shaders = gl1 && gl1.getExtension('WEBGL_debug_shaders');
  let translated = null;
  if (shaders) { const sh = gl1.createShader(gl1.FRAGMENT_SHADER);
    gl1.shaderSource(sh, 'precision mediump float; uniform vec4 c; void main() { gl_FragColor = c; }');
    gl1.compileShader(sh); const src = shaders.getTranslatedShaderSource(sh) || '';
    translated = src.includes('metal_stdlib') ? 'msl' : src ? 'glsl' : null; }
  // Safari's API set (SAFARI_APIS; the capture page's capabilities.apis, collector 1.4.0)
  const M = w.HTMLMediaElement && HTMLMediaElement.prototype, V = w.HTMLVideoElement && HTMLVideoElement.prototype;
  Object.assign(events, {notifications:typeof w.Notification !== 'undefined',
    push:typeof w.PushManager !== 'undefined', media_source:typeof w.MediaSource !== 'undefined',
    managed_media_source:typeof w.ManagedMediaSource !== 'undefined',
    web_page_namespace:String(w.browser) === '[object WebPageNamespace]', gamepad:typeof n.getGamepads === 'function',
    speech_synthesis:'speechSynthesis' in w, speech_recognition:typeof w.webkitSpeechRecognition !== 'undefined',
    airplay:typeof w.WebKitPlaybackTargetAvailabilityEvent !== 'undefined' && !!M
      && 'webkitShowPlaybackTargetPicker' in M,
    video_presentation_mode:!!V && 'webkitSupportsPresentationMode' in V,
    ios_css:CSS.supports('-webkit-touch-callout', 'none'), apple_pay:typeof w.ApplePaySession !== 'undefined',
    payment_request:typeof w.PaymentRequest !== 'undefined', picture_in_picture:'pictureInPictureEnabled' in document});
  const intl = Intl.DateTimeFormat().resolvedOptions();
  const c2d = document.createElement('canvas').getContext('2d'), generic = ['monospace', 'serif', 'sans-serif'];
  const width = (f) => { c2d.font = '72px ' + f; const m = c2d.measureText('mmmmmmmmmmlli1WQgy@#&ÅÆЖשَم中あ한');
    return m.width + '|' + m.actualBoundingBoxAscent + '|' + m.actualBoundingBoxDescent; };
  const base = generic.map(width), q = JSON.stringify;
  const found = __FONTS__.filter((f, i) => loads[i] || generic.some((g, j) => width(q(f) + ',' + g) !== base[j]));
  const rest = __FONTS__.filter((f) => !found.includes(f));
  const fonts = [...found, ...rest.filter((f) => found.some((r) => width(q(f) + ',' + q(r)) !== width(q(r))))];
  const mq = (q) => matchMedia(q).matches, o = s.orientation;
  let audio = {};
  try { const a = new AudioContext();
    audio = {rate:a.sampleRate, channels:a.destination.maxChannelCount, latency:a.baseLatency}; a.close(); }
  catch (e) { audio = {}; }
  return JSON.stringify({'platform.user_agent':n.userAgent, 'platform.navigator_platform':n.platform,
    'platform.vendor':n.vendor, 'browser.product_sub':n.productSub, 'cpu.logical_processors':n.hardwareConcurrency,
    'browser.timezone':intl.timeZone, 'browser.locale':intl.locale, 'browser.touch':'ontouchstart' in window,
    'browser.max_touch_points':n.maxTouchPoints,
    'browser.color_scheme':mq('(prefers-color-scheme: dark)') ? 'dark' : 'light',
    'browser.reduced_motion':mq('(prefers-reduced-motion: reduce)'),
    'browser.pointer':['fine', 'coarse', 'none'].find((p) => mq('(pointer: ' + p + ')')) ?? null,
    'browser.hover':mq('(hover: hover)'),
    'audio.sample_rate':audio.rate ?? null, 'audio.max_channel_count':audio.channels ?? null,
    'audio.base_latency':audio.latency ?? null,
    'display.screen':{width:s.width, height:s.height}, 'display.device_pixel_ratio':devicePixelRatio,
    'display.color_depth':s.colorDepth,
    'display.avail':{left:s.availLeft, top:s.availTop, width:s.availWidth, height:s.availHeight},
    'display.viewport':{width:innerWidth, height:innerHeight}, 'display.outer':{width:outerWidth, height:outerHeight},
    'display.color_gamut':['rec2020', 'p3', 'srgb'].find((g) => mq('(color-gamut: ' + g + ')')) ?? null,
    'display.dynamic_range':mq('(dynamic-range: high)') ? 'high' : 'standard',
    'display.orientation':o ? {type:o.type, angle:o.angle} : null,
    'display.safe_area':{auto:safeAuto, cover:safeCover}, 'platform.mobile':wide === 980, 'display.refresh_rate_hz':hz,
    ...Object.fromEntries(Object.entries(events).map(([k, v]) => ['capabilities.apis.' + k, v])),
    'gpu.webgl.vendor': gl ? String(gl.getParameter(gl.VENDOR)) : null,
    'gpu.webgl.renderer': gl ? String(gl.getParameter(gl.RENDERER)) : null,
    'gpu.webgl.unmasked_vendor': dbg ? String(gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL)) : null,
    'gpu.webgl.unmasked_renderer': dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)) : null,
    'gpu.webgpu.readback': webgpuState, 'gpu.webgpu.canvas': webgpuCanvasState, 'gpu.webgpu': webgpu.available,
    'gpu.webgpu.adapter': webgpu.adapter ?? null, 'gpu.webgpu.features': webgpu.features ?? null,
    'gpu.webgpu.subgroup_sizes': webgpu.subgroups ?? null,
    'gpu.webgpu.canvas_format': webgpu.format ?? null,
    ...Object.fromEntries(Object.entries(webgpu.limits || {}).map(([k, v]) => ['gpu.webgpu.limits.' + k, v])),
    'gpu.webgl.masked': !!gl && !dbg, 'fonts.families': fonts, apis,
    'gpu.webgl.extensions': gl1 ? gl1.getSupportedExtensions() : null,
    'gpu.webgl2.extensions': gl2 ? gl2.getSupportedExtensions() : null, 'gpu.webgl2.available': !!gl2,
    ...Object.fromEntries(Object.entries(limits).map(([k, v]) => ['gpu.webgl.limits.' + k, v])),
    'gpu.webgl.precision': gl1 ? precision : null, 'gpu.webgl.translated_source': translated,
    'gpu.webgl.workers': workerGL,
    'capabilities.webrtc_codecs': rtc,
    'browser.languages': [...n.languages], 'capabilities.video_codecs': types(__VIDEO_TYPES__),
    'capabilities.audio_codecs': types(__AUDIO_TYPES__), 'capabilities.eme': eme, 'browser.storage_quota_mb': quota,
    'browser.accept_language': acceptLanguage, 'capabilities.permission_states': permissions,
    'capabilities.media_device_kinds': kinds, 'capabilities.speech_voices': voices, 'capabilities.webauthn': webauthn,
    'css.apple_keywords': Object.fromEntries(__CSS_KEYWORDS__.map(([p, v]) => [p + ':' + v, CSS.supports(p, v)])),
    'css.system_colors': colors, 'fonts.system_font_sizes': fontSizes, 'css.form_controls': form,
    'browser.intl_data': {time_zones: Intl.supportedValuesOf ? Intl.supportedValuesOf('timeZone').length : null,
      date: new Intl.DateTimeFormat('en-US', {dateStyle: 'full', timeStyle: 'long', timeZone: 'UTC'}).format(0)}});
  })();"""
)
# The probe's page: the capture page's viewport meta (frontend/capture.html), so the viewport is the one the device's
# capture measured.
PROBE_PAGE = (
    b'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" '
    b'content="width=device-width, initial-scale=1.0"><title>LDS</title></head><body></body></html>'
)
# Common Linux families a profile's font set must hide; the probe looks for them besides the requested ones.
HOST_FONTS = ("DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono", "Liberation Sans", "Liberation Serif",
              "Liberation Mono", "Noto Sans", "Noto Serif")  # fmt: skip

_APIS = (
    "user_agent_data",
    "device_memory",
    "battery",
    "network_info",
    "web_sql",
    "standalone",
    "audio_session",
    "gpu_webgpu",
    "webrtc",
)
WEBRTC = "NATIVE (LDS WebKitGTK build feature: GStreamer WebRTC, ICE through the session's UDP relay)"
LANGUAGES = "NATIVE (stock WebKitGTK preferred languages)"
if sys.platform == "darwin":  # Cocoa: the stock override languages, kept as the profile gives them (mac 0019)
    LANGUAGES = "NATIVE (stock WebKit override languages, as given: native/webkit/mac 0019)"
PERMISSIONS = "NATIVE (stock WebKitGTK permission answers)"
OPTIONAL_KEYS = (
    "media_types",
    "webrtc_codecs",
    "eme",
    "storage_quota",
    "accept_language",
    "capture_devices",
    "apple_css",
    "apple_css_colors",
    "apple_css_fonts",
    "render_theme",
    "raster",
    "speech_voices",
    "webauthn",
)  # patches 0033-0039, 0041, 0042 (FEATURE_KEYS)
ICU = "NATIVE (LDS WebKitGTK prefix: Apple's ICU)"
RASTER = "render.raster_parameters"  # Skia without the host's ISA and Apple's text parameters (patch 0038): INFO
INTL = "browser.intl_data"  # the prefix's ICU (build.sh, manifest feature apple_icu): INFO
RASTER_REASON = (
    "LDS_SKIA_PORTABLE and LDS_TEXT_RENDERING of the LDS WebKitGTK (native/webkit 0038): Skia keeps its compiled-in "
    "SSE2 paths on every host and text has Apple's parameters (no hinting, grayscale antialiasing, subpixel "
    "positioning); a page cannot read them, the canvas rows compare their effect. Not CoreGraphics' or CoreText's "
    "pixels: Apple's rasterisers do not run off Apple's systems, so canvas and text output stays plausible, never "
    "bit-exact"
)
ICU_REASON = (
    "the LDS WebKitGTK prefix links Apple's ICU (apple-oss-distributions, native/webkit/build.sh): Intl's locales, "
    "time zones and formats from Apple's data; its tag is Apple's release, not necessarily the device's OS build, and "
    "its time zone rules ICU's own update of a tz release (build.sh ICU_TZ_VERSION, Chromium 158's; Apple's "
    "TimeZoneData is not published; an older prefix has the source's tz 2024b), its tz here: {tz}; a start whose zone "
    "it lacks stops (timezone_unknown)"
)
# the Cocoa port (macOS): Apple's own rasterisers and ICU, not patches
COCOA_RASTER = (
    "CoreGraphics and CoreText of this Mac, Safari's own rasterisers: canvas and text pixels as Safari draws them on "
    "this macOS release (the canvas rows compare them), not necessarily the device's"
)
COCOA_ICU = (
    "macOS's ICU (libicucore), Apple's: Intl's locales, time zones and formats as Safari's on this Mac's macOS "
    "release, not necessarily the device's OS build"
)
NO_ICU = (
    "the LDS WebKit prefix here links this host's ICU, not Apple's (Linux: the distribution's; Windows: the port's "
    "own), whose time zones, formats and collation differ from Apple's: it was built without build.sh's Apple ICU "
    "stage (manifest not_built.apple_icu)"
)
# Why the WebKit prefix lacks a device's WebGL extension or limit (native/webkit README). With 0071 (feature
# webgl_swiftshader) its WebGL is ANGLE's Vulkan backend on the prefix's SwiftShader, the same on every host
# (SWIFTSHADER_GL_*, measured on Linux and Windows). Before 0071 (HOST_GL_*, 0046): WebKitGTK's ANGLE
# rendered on the host's OpenGL ES (EGL_PLATFORM_ANGLE_TYPE_OPENGLES_ANGLE: ANGLE's EGL display makes no desktop GL
# context, and WebGL shares textures with WebKit's OpenGL ES compositor), here Mesa 26.0.8 llvmpipe.
SWIFTSHADER_GL = "WebKit's WebGL (ANGLE's Vulkan backend on the prefix's SwiftShader, the same on every host)"
_PVRTC_VK = "PVRTC is PowerVR's and Apple's GPU format: SwiftShader has no VK_IMG_format_pvrtc"
SWIFTSHADER_GL_GAPS = {
    "WEBGL_provoking_vertex": "ANGLE's Vulkan backend has no GL_ANGLE_provoking_vertex (only its GL backend offers it, "
    "on desktop GL)",
    "WEBGL_compressed_texture_pvrtc": _PVRTC_VK,
    "WEBKIT_WEBGL_compressed_texture_pvrtc": _PVRTC_VK,
}
SWIFTSHADER_GL_LIMITS = {
    "MAX_ELEMENT_INDEX": "ANGLE's Vulkan backend reports 2^30-1, its own bound below Vulkan's 2^32-1 against overflows "
    "in its index arithmetic",
}
_GLES = "Mesa's OpenGL ES lacks it (ANGLE's EGL backend runs on OpenGL ES only)"
HOST_GL_GAPS = {
    "EXT_shader_texture_lod": f"ANGLE needs desktop GL 3.0 or GL_EXT_shader_texture_lod; {_GLES}",
    "WEBGL_polygon_mode": f"ANGLE needs desktop GL or GL_NV_polygon_mode; {_GLES}",
    "WEBGL_provoking_vertex": "ANGLE's GL backend offers it on desktop GL only (GL_ARB_provoking_vertex); OpenGL ES "
    "has no provoking-vertex control",
    "WEBGL_render_shared_exponent": "rendering to RGB9_E5 needs GL_QCOM_render_shared_exponent (ANGLE's GL backend "
    "never renders it on desktop GL); Mesa has none",
    "WEBGL_compressed_texture_pvrtc": "PVRTC is PowerVR's and Apple's GPU format: Mesa has no "
    "GL_IMG_texture_compression_pvrtc",
    "WEBKIT_WEBGL_compressed_texture_pvrtc": "PVRTC is PowerVR's and Apple's GPU format: Mesa has no "
    "GL_IMG_texture_compression_pvrtc",
    "WEBGL_depth_texture": "LDS WebKit 0046 backs it with ANGLE's GL_ANGLE_depth_texture (ANGLE offers "
    "GL_OES_depth_texture only with GL_OES_depth32, which Mesa's OpenGL ES lacks)",
}
_LLVMPIPE = "llvmpipe's own limit: Mesa's OpenGL ES 3.2 and desktop GL 4.5 report the same"
HOST_GL_LIMITS = dict.fromkeys(("MAX_VERTEX_UNIFORM_BLOCKS", "MAX_FRAGMENT_UNIFORM_BLOCKS",
                                "MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS"), _LLVMPIPE)  # fmt: skip
NONE = "NONE (engine's own value)"  # not requested: the page sees the WebKit engine's own value
CGROUP = f"NATIVE (OS {cpu_quota.MECHANISM})"
AUDIO = "NATIVE (stock WebKitGTK parameter)"
TOUCH_KEYS = frozenset({"touch", "max_touch_points"})  # LDS_MAX_TOUCH_POINTS (0007), where webkit.features() has it
WINDOW = "NATIVE (the runner's window)"  # a real toplevel of the device's outer size, the view at its inner size
FPS_TOLERANCE = 2  # Hz: requestAnimationFrame intervals within 2 ms of the mode (PROBE)
QUOTA_NOTE = (
    "a whole-process quota: the WebKit runner and its web and network processes, every thread, share 1/rate of one "
    f"CPU ({cpu_quota.MECHANISM}), calibrated on the control set; not Chromium's patch 0070, which slows the page's "
    "main thread and workers by the CPU time each uses"
)
# A device's screen, window and Safari event surface on WebKit, from its snapshot (webkit_device, not the environment):
# parameter -> (adapter, its key here: MECHANISM, NOTE, lds.services.accuracy). Patches 0011-0015, the runner's window,
# the build features device_orientation and orientation_events and the stock preferences ScreenOrientationAPI and
# DeviceOrientationPermissionAPI (lds.runtime.webkit.device_switches).
DEVICE_APIS = ("touch_event", "gesture_event", "gesture_handlers", "orientation_event", "device_orientation",
               "device_motion", "orientation_permission", "compass_heading")  # fmt: skip
# The build feature a device API the device has needs (lds.runtime.webkit._launch drops it where the prefix lacks it)
DEVICE_API_FEATURES = {"orientation_event": "orientation_events", "device_orientation": "device_orientation",
                       "device_motion": "device_orientation", "orientation_permission": "device_orientation",
                       "compass_heading": "device_orientation"}  # fmt: skip
# Safari's API set, as the capture page's capabilities.apis names it: what shows it on WebKit (the
# prefix's features it needs: () for a stock WebKit preference, BUILD_SWITCHES build features, PATCH_FEATURES patches)
# and the stock WebKitGTK value (build features and LDS parameters off).
SAFARI_APIS: dict[str, tuple[tuple[str, ...], bool]] = {
    "notifications": ((), True),  # Notification: stock preference Notifications
    "push": ((), False),  # PushManager: stock preference PushAPI
    "media_source": (("media_source_managed",), True),  # MediaSource: none on an iPhone (0029)
    "managed_media_source": ((), True),  # ManagedMediaSource: stock preference ManagedMediaSource
    "web_page_namespace": (("web_page_namespace",), False),  # String(window.browser) (0030)
    "gamepad": (("gamepad",), False),  # navigator.getGamepads (build feature)
    "speech_synthesis": (("speech_synthesis",), False),  # speechSynthesis (build feature; voices: 0041)
    "speech_recognition": ((), False),  # webkitSpeechRecognition: stock preference SpeechRecognition
    "airplay": (("airplay",), False),  # WebKitPlaybackTargetAvailabilityEvent, webkitShowPlaybackTargetPicker (0031)
    "video_presentation_mode": (("video_presentation_mode",), False),  # webkitSupportsPresentationMode (0031)
    "ios_css": (webkit.IOS_CSS, False),  # -webkit-touch-callout and iOS's other CSS (build features)
    "apple_pay": (("apple_pay",), False),  # ApplePaySession, answer-only (0043)
    "payment_request": (("apple_pay",), False),  # PaymentRequest with Apple Pay's method, Apple Pay's switch (0043)
    "picture_in_picture": (("picture_in_picture",), False),  # document.pictureInPictureEnabled, no window (0044)
}
# The collector that first captured a Safari API key (capabilities.apis; payment_request since 1.0.0)
SAFARI_API_SINCE = {"apple_pay": "1.10.0", "picture_in_picture": "1.10.0", "payment_request": "1.0.0"}
DEVICE_ROWS: dict[str, tuple[Adapter, str]] = {
    # Safari's platform surfaces (patches 0033-0039, stock WebKitGTK answers; lds.runtime.webkit.device_env)
    "capabilities.webrtc_codecs": ("browser", "webrtc_codecs"),
    "capabilities.video_codecs": ("browser", "media_types"),
    "capabilities.audio_codecs": ("browser", "media_types"),
    "capabilities.eme": ("browser", "eme"),
    "browser.storage_quota_mb": ("browser", "storage_quota"),
    "browser.accept_language": ("browser", "accept_language"),
    "capabilities.media_device_kinds": ("browser", "capture_devices"),
    "capabilities.permission_states": ("browser", "permission_states"),
    "css.apple_keywords": ("browser", "apple_css"),
    "css.system_colors": ("display", "apple_css_colors"),
    "fonts.system_font_sizes": ("fonts", "apple_css_fonts"),
    "css.form_controls": ("browser", "render_theme"),
    "capabilities.speech_voices": ("browser", "speech_voices"),
    "capabilities.webauthn": ("browser", "webauthn"),
    "display.avail": ("display", "screen_avail"),
    "display.outer": ("display", "window"),
    "display.color_gamut": ("display", "color_gamut"),
    "display.dynamic_range": ("display", "dynamic_range"),
    "display.orientation": ("display", "screen_orientation"),
    "display.safe_area": ("display", "safe_area"),
    **{f"capabilities.apis.{k}": ("browser", "device_api") for k in DEVICE_APIS},
    **{f"capabilities.apis.{k}": ("browser", "safari_api") for k in SAFARI_APIS},
}
DEVICE_KEYS = frozenset(key for _adapter, key in DEVICE_ROWS.values())
LIMIT_NAMES = tuple(sorted({*WEBGL_CLAMPABLE_LIMITS, *WEBKIT_CLAMPABLE_LIMITS}))  # the probe's (__LIMITS__)
# The device's WebGL from its snapshot (webgl_plan), by key: the optional patch (webkit.features()) it needs and its
# webkit.run(webgl=...) key; env.webgl_caps needs 0018 too.
WEBGL_KEYS = {"webgl_workers": ("webgl_workers", "workers"), "webgl_precision": ("webgl_caps", "precision"),
              "webgl_msl": ("webgl_msl", "translated_source")}  # fmt: skip
FEATURE_OF = {"output_latency": "audio_output_latency",
              "webgl_caps": "webgl_caps", **{key: feature for key, (feature, _arg) in WEBGL_KEYS.items()},
              "webgpu": "webgpu", "webgpu_caps": "webgpu_caps", "camera_photo": "camera_controls",
              "camera_modes": "camera_modes"}  # fmt: skip
MIN_OFFSET = "gpu.webgl.limits.MIN_PROGRAM_TEXEL_OFFSET"  # narrower is closer to 0
# Probe rows: parameter -> (adapter, the resolver's environment key; "" = the engine's own surface, never planned).
OBSERVED: dict[str, tuple[Adapter, str]] = {
    "platform.user_agent": ("browser", "user_agent"),
    "platform.navigator_platform": ("browser", "platform"),
    "platform.vendor": ("browser", "vendor"),
    "browser.product_sub": ("browser", ""),
    "cpu.logical_processors": ("browser", "hardware_concurrency"),
    "browser.timezone": ("browser", "timezone"),
    "browser.locale": ("browser", "locale"),
    "browser.languages": ("browser", "languages"),
    "browser.touch": ("browser", "touch"),
    "browser.max_touch_points": ("browser", "max_touch_points"),
    "browser.color_scheme": ("browser", "color_scheme"),
    "browser.reduced_motion": ("browser", "reduced_motion"),
    "browser.pointer": ("browser", ""),  # never planned: from the snapshot through patch 0007 (webkit_surface)
    "browser.hover": ("browser", ""),
    "audio.sample_rate": ("audio", "audio_output"),
    "audio.max_channel_count": ("audio", "audio_output"),
    "audio.base_latency": ("audio", ""),  # 128 frames / the rate: the device's with 0025's rate (webkit_verify)
    "display.screen": ("display", "screen"),
    "display.device_pixel_ratio": ("display", "device_scale_factor"),
    "display.color_depth": ("display", "color_depth"),
    "display.viewport": ("display", "viewport"),
    "display.refresh_rate_hz": ("display", "max_fps"),
    "platform.mobile": ("browser", "mobile"),
    **{p: (adapter, key) for p, (adapter, key) in DEVICE_ROWS.items()},
    "gpu.webgl.vendor": ("webgl", ""),  # "WebKit" / "WebKit WebGL" on every WebKit, as on the device
    "gpu.webgl.renderer": ("webgl", ""),
    "gpu.webgl.unmasked_vendor": ("webgl", "webgl_identity"),
    "gpu.webgl.unmasked_renderer": ("webgl", "webgl_identity"),
    "fonts.families": ("fonts", "fonts"),
    # the device's WebGL: env.webgl_caps (patch 0018) and the snapshot's (webgl_plan: 0017-0019)
    "gpu.webgl.extensions": ("webgl", "webgl_caps"),
    "gpu.webgl2.extensions": ("webgl", "webgl_caps"),
    "gpu.webgl2.available": ("webgl", "webgl_caps"),
    **{f"gpu.webgl.limits.{n}": ("webgl", "webgl_caps") for n in LIMIT_NAMES},
    "gpu.webgl.precision": ("webgl", "webgl_precision"),
    "gpu.webgl.translated_source": ("webgl", "webgl_msl"),
    "gpu.webgl.workers": ("webgl", "webgl_workers"),
    # WebGPU on Dawn's Vulkan CPU adapter (the build feature webgpu, patch 0068's env.webgpu_caps and
    # adapter name), rows only where the resolver planned them
    "gpu.webgpu": ("webgl", "webgpu"),
    "gpu.webgpu.adapter": ("webgl", "webgl_identity"),
    "gpu.webgpu.features": ("webgl", "webgpu_caps"),
    "gpu.webgpu.subgroup_sizes": ("webgl", "webgpu_caps"),
    **{f"gpu.webgpu.limits.{n}": ("webgl", "webgpu_caps") for n in WEBGPU_LIMITS},
    "gpu.webgpu.canvas_format": ("webgl", "webgpu_caps"),
}
# How the runner applies an environment key (lds.runtime.webkit.run, runner.py); PATCHED: a parameter of the patched
# WebKitGTK (lds.runtime.webkit.engine_env, native/webkit), in every realm.
MECHANISM = {
    "output_latency": PATCHED,
    "user_agent": "NATIVE",  # WebKitSettings: navigator.userAgent and the HTTP header
    "platform": PATCH_REPORTED,  # LDS_NAVIGATOR_PLATFORM (0001): a reported value, the OS stays this host's
    "hardware_concurrency": PATCH_REPORTED,  # LDS_HARDWARE_CONCURRENCY (0002): reported, the cores stay the host's
    "standalone": PATCHED,  # LDS_NAVIGATOR_STANDALONE (0003)
    "audio_session": PATCHED,  # LDS_NAVIGATOR_AUDIO_SESSION (0004)
    "webgl_identity": PATCH_REPORTED,  # LDS_WEBGL_* (0005): reported strings, rendering stays the host GPU's
    "noise": PATCHED,  # LDS_NOISE_KEY (0006): canvas/WebGL exports and offline audio, as Chromium patch 0007
    "noise_readback": PATCHED,  # LDS_NOISE_READBACK (0048): getImageData too, as Chromium patch 0059
    "camera_photo": PATCHED,  # LDS_CAPTURE_LIST "controls" (0079): the device camera's controls
    "camera_modes": PATCHED,  # LDS_CAPTURE_LIST "formats" (0062): the device cameras' modes, WebKit's own selection
    "pointer": PATCHED,  # LDS_POINTER (0007), passed only with a library that has it (webkit_surface)
    "hover": PATCHED,  # LDS_HOVER (0007)
    "audio_output": AUDIO,  # the session's PulseAudio server and WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS
    "fonts": "NATIVE",  # the session's closed fontconfig (FONTCONFIG_FILE)
    "timezone": "NATIVE",  # TZ of the runner
    "locale": "NATIVE",  # LC_ALL/LANG of the runner
    "screen": "NATIVE",  # the virtual display's size
    "viewport": WINDOW,  # the web view's size: innerWidth/innerHeight
    "window": WINDOW,  # the window's size: outerWidth/outerHeight (the browser's bars above the page)
    "mobile": PATCHED,  # LDS_MOBILE_VIEWPORT (0015): the viewport meta, a 980 px layout without one, the view scaled
    "screen_avail": PATCHED,  # LDS_SCREEN_AVAIL (0012)
    "color_gamut": PATCHED,  # LDS_COLOR_GAMUT (0012)
    "dynamic_range": PATCHED,  # LDS_DYNAMIC_RANGE (0012)
    "screen_orientation": PATCHED,  # LDS_SCREEN_ORIENTATION (0012) and the stock ScreenOrientationAPI preference
    "safe_area": PATCHED,  # LDS_SAFE_AREA_INSETS (0015)
    "max_fps": PATCHED,  # LDS_DISPLAY_REFRESH_HZ (0016): the display timer that paces requestAnimationFrame
    "device_api": PATCHED,  # LDS_TOUCH_EVENTS, LDS_GESTURE_EVENTS, LDS_DEVICE_ORIENTATION (0011, 0013, 0014), switches
    "device_scale_factor": "NATIVE",  # GDK_SCALE (integer scales only)
    "cpu_throttling_rate": CGROUP,  # where systemd delegates a cgroup to LDS; resolve._Builder.webkit checks the host
    "webrtc": WEBRTC,  # the prefix's PeerConnection switch, on only with the route's relay (webrtc_run)
    # where the library has the optional patch (FEATURE_OF)
    "webgl_caps": PATCHED,  # LDS_WEBGL_EXTENSIONS, LDS_WEBGL2_*, LDS_WEBGL_LIMITS (0018): removed and lowered, enforced
    "webgl_precision": PATCH_REPORTED,  # LDS_WEBGL_PRECISION (0018): reported formats
    "webgl_msl": PATCHED,  # LDS_WEBGL_TRANSLATED_SOURCE (0019): ANGLE's own MSL translation
    "webgl_workers": PATCHED,  # LDS_WEBGL_IN_WORKERS (0017) and the stock AllowWebGLInWorkers preference
    "webgpu": PATCHED,  # the build feature webgpu (0067-0069): navigator.gpu on Dawn's Vulkan CPU adapter, or none
    "webgpu_caps": PATCHED,  # LDS_WEBGPU_FEATURES, LDS_WEBGPU_LIMITS (0068): removed and lowered, enforced
    "base_latency": PATCHED,  # LDS_AUDIO_SAMPLE_RATE (0025): 128 frames at the device's rate
    "languages": LANGUAGES,  # webkit_web_context_set_preferred_languages: navigator.language(s), Intl
    **(dict.fromkeys(("color_scheme", "reduced_motion"), "NATIVE") if sys.platform == "linux" else {}),  # GTK settings
    "permission_states": PERMISSIONS,  # the runner's query-permission-state and permission-request answers
    **dict.fromkeys(OPTIONAL_KEYS, PATCHED),  # 0033-0039
}
PREFERENCE = "NATIVE (stock WebKit preference)"  # a WebKit feature switch of every WebKitGTK, set per device
BUILT = "NATIVE (LDS WebKitGTK build feature)"  # compiled into the LDS prefix, switched on per device (0008)
# Keys an optional LDS WebKit patch applies (webkit.FEATURE_MARKERS): without it in the library, UNSUPPORTED.
FEATURE_KEYS = {
    "webrtc_codecs": "safari_rtc_codecs",
    "media_types": "media_types", "eme": "eme_fairplay", "storage_quota": "storage_languages",
    "accept_language": "storage_languages", "capture_devices": "capture_devices", "apple_css": "apple_css",
    "apple_css_colors": "apple_css", "apple_css_fonts": "apple_css", "render_theme": "form_control_metrics",
    "raster": "portable_raster", "speech_voices": "speech_voices", "webauthn": "webauthn",
    "noise_readback": "noise_readback",
}  # fmt: skip
PATCH_OF = {"safari_rtc_codecs": "0130 (LDS_WEBRTC_CODECS)",
            "media_types": "0033 (LDS_MEDIA_TYPES)", "eme_fairplay": "0034 (LDS_EME)",
            "storage_languages": "0035 (LDS_STORAGE_QUOTA_BYTES, LDS_ACCEPT_LANGUAGE)",
            "capture_devices": "0039 (LDS_CAPTURE_DEVICES)", "capture_files": "0056 (LDS_CAPTURE_LIST)",
            "capture_speakers": "0059 (LDS_CAPTURE_LIST speakers)",
    "default_speaker_label": "0060 (LDS_DEFAULT_SPEAKER_LABEL)",
    "safari_recorder": "0061 (LDS_MEDIA_RECORDER)",
    "camera_modes": "0062 (LDS_CAPTURE_LIST formats)",
    "audio_live": "0063 (LDS_AUDIO_SINK, LDS_CAPTURE_LIST live)",
    "camera_live": "0064 (LDS_CAPTURE_LIST camera .ring)",
    "camera_controls": "0079 (LDS_CAPTURE_LIST controls)",
            "apple_css": "0036 (LDS_APPLE_CSS)",
            "render_theme": "0037 (LDS_RENDER_THEME)",
            "form_control_metrics": "0045 (LDS_RENDER_THEME, with 0037)",
            "portable_raster": "0038 (LDS_SKIA_PORTABLE, LDS_TEXT_RENDERING)",
            "speech_voices": "0041 (LDS_SPEECH_VOICES)", "webauthn": "0042 (LDS_WEBAUTHN)",
            "noise_readback": "0048 (LDS_NOISE_READBACK)"}  # fmt: skip
# The WebKit engine's own values on the runner (probed on WebKitGTK 2.52.6 under xvfb): a plan asking for exactly
# this holds without a mechanism (OWN); any other value is not applied.
OWN_VALUES: dict[str, Any] = {
    "platform.vendor": "Apple Computer, Inc.",
    "browser.touch": False,
    "display.color_depth": 24,
    "audio.sample_rate": 44100,  # AudioDestinationGStreamer's fixed hardware rate
    "platform.mobile": False,  # a desktop browser's viewport
    "display.color_gamut": "srgb",
    "display.dynamic_range": "standard",
    "display.safe_area": {"auto": [0, 0, 0, 0], "cover": [0, 0, 0, 0]},
    # Safari's event surface of the stock package (build features and LDS parameters off): Touch Events only
    **{f"capabilities.apis.{k}": k == "touch_event" for k in DEVICE_APIS},
    **{f"capabilities.apis.{k}": stock for k, (_need, stock) in SAFARI_APIS.items()},
    # with the build feature webgpu: WebKit's own GPUAdapterInfo and getPreferredCanvasFormat(), Safari's
    "gpu.webgpu.adapter": webkit.SAFARI_WEBGPU,
    "gpu.webgpu.canvas_format": "bgra8unorm",
}
# Where the engine's own value is the device's, LDS changes nothing for these: OWN, not the key's mechanism.
OWN_FIRST = frozenset({*DEVICE_ROWS, "platform.mobile", "gpu.webgpu.adapter", "gpu.webgpu.canvas_format"}) - {
    "display.avail", "display.outer", "display.orientation"}  # fmt: skip
# Keys whose patch shows the device's platform, not its own value: a phone's viewport is WebKitGTK's fixed layout
# (the viewport meta's width, 980 px without one, the view scaled), not iOS's viewport algorithm.
CLASS_KEYS = frozenset({"mobile"})
NEEDS_PATCH = "needs the LDS-patched WebKitGTK (native/webkit)"
# When the runner's mechanism holds; also why a requested value may not show.
NOTE = {
    "camera_photo": 'LDS_CAPTURE_LIST "controls" of the LDS WebKitGTK (native/webkit 0079): each camera lists the '
    "device camera's zoom, focus distance, white balance, torch, background blur and power efficiency and opens with "
    "its settings; constraints take WebKit's own rules; the photo capabilities stay WebKit's (the track's sizes)",
    "camera_modes": "LDS_CAPTURE_LIST formats of the LDS WebKitGTK (native/webkit 0062): each camera has the device "
    "camera's modes; WebKit's own selection answers each request (native or scaled) as Safari's",
    "platform": NEEDS_PATCH,
    "hardware_concurrency": NEEDS_PATCH,
    "standalone": NEEDS_PATCH,
    "audio_session": NEEDS_PATCH,
    "webgl_identity": NEEDS_PATCH,
    "noise": f"{NOISE_REASON}; LDS_NOISE_KEY of the LDS-patched WebKitGTK (native/webkit 0006); without patch 0017 "
    "WebKitGTK offers no WebGL to an OffscreenCanvas (workers, transferControlToOffscreen): those exports are 2D only",
    "noise_readback": f"{READBACK_REASON}; LDS_NOISE_READBACK of the LDS WebKitGTK (native/webkit 0048): the 2D pixel "
    "rule, as WebKitGTK's exports have no translucent rule",
    "webgl_caps": "LDS_WEBGL_EXTENSIONS, LDS_WEBGL2_EXTENSIONS, LDS_WEBGL2_DISABLED and LDS_WEBGL_LIMITS of the LDS "
    "WebKitGTK (native/webkit 0018): extensions off the device's allow-list are unavailable and ANGLE's caps are "
    "lowered to its limits (reported, enforced, the shader built-ins); none is added or raised",
    "webgl_precision": "LDS_WEBGL_PRECISION of the LDS WebKitGTK (native/webkit 0018): the formats "
    "getShaderPrecisionFormat reports (SwiftShader, as llvmpipe before 0071, computes every precision in fp32, as "
    "Apple GPUs report)",
    "webgl_msl": "LDS_WEBGL_TRANSLATED_SOURCE of the LDS WebKitGTK (native/webkit 0019): WEBGL_debug_shaders gives "
    "ANGLE's Metal translation with Safari's options (not its bytes: ANGLE's version and Apple's driver flags differ); "
    "rendering stays the backend's (0071: ANGLE's Vulkan on SwiftShader)",
    "webgl_workers": "LDS_WEBGL_IN_WORKERS of the LDS WebKitGTK (native/webkit 0017) with the stock "
    "AllowWebGLInWorkers preference: an OffscreenCanvas has WebGL on the page and in workers, as in Safari 17+",
    "webgpu": WEBKIT_WEBGPU,
    "webgpu_caps": "LDS_WEBGPU_FEATURES and LDS_WEBGPU_LIMITS of the LDS WebKitGTK (native/webkit 0068, Chromium patch "
    "0028's rules): GPUAdapter.features lists only the device's (requestDevice refuses the rest), a limit is lowered "
    "to the device's (an alignment raised), reported and enforced; none is added or raised, so what the software "
    "adapter (the prefix's SwiftShader, its raised limits and features) lacks stays absent: the missing_on_host "
    "and limit rows name it",
    "fonts": "a closed fontconfig of the session: no other font of this host, no distribution alias; a width probe "
    "finds a family every generic falls back to only against another family of the set (not in a one-family set)",
    "output_latency": "WebKit reports the device's AudioContext.outputLatency in seconds (LDS_AUDIO_OUTPUT_LATENCY)",
    "audio_output": "AudioContext's rate and channel count through LDS_AUDIO_SAMPLE_RATE and LDS_AUDIO_CHANNELS of the "
    "LDS WebKit for macOS (native/webkit 0025's counterpart, mac 0014): the output unit renders at the device's rate, "
    "never this Mac's"
    if sys.platform == "darwin"
    else "the session's own PulseAudio server at the planned rate and channels; AudioContext's channel "
    "count through WebKitGTK's WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS, its rate through LDS_AUDIO_SAMPLE_RATE "
    "of the LDS WebKitGTK (native/webkit 0025)",
    "base_latency": "LDS_AUDIO_SAMPLE_RATE of the LDS WebKitGTK (native/webkit 0025): AudioContext.baseLatency is "
    "WebKit's 128 frames per buffer at the device's rate, as on Safari",
    "safari_api": "Safari's API set on the LDS WebKitGTK: Notification, PushManager, "
    "ManagedMediaSource and webkitSpeechRecognition are stock WebKit preferences; Gamepad (no pad), speech synthesis "
    "(the device's voices with native/webkit 0041, else "
    + ("none, mac 0015" if sys.platform == "darwin" else "Flite's")
    + ") and iOS's CSS build features of the prefix; an "
    "iPhone's missing MediaSource (native/webkit 0029), window.browser (0030: no extension installed), AirPlay with "
    "no receiver and the presentation mode API without a picture-in-picture window (0031), ApplePaySession and "
    "PaymentRequest's Apple Pay method answering the device's canMakePayments() with a payment sheet that is always "
    "dismissed (0043) and the standard Picture-in-Picture API whose requests are refused (0044) LDS patches",
    "touch": "LDS_MAX_TOUCH_POINTS of the LDS-patched WebKitGTK (native/webkit 0007): maxTouchPoints and ontouch*; "
    "the Touch Events API itself is capabilities.apis.touch_event",
    "max_touch_points": "LDS_MAX_TOUCH_POINTS of the LDS-patched WebKitGTK (native/webkit 0007)",
    "pointer": "LDS_POINTER of the LDS-patched WebKitGTK (native/webkit 0007): pointer and any-pointer media queries",
    "hover": "LDS_HOVER of the LDS-patched WebKitGTK (native/webkit 0007): hover and any-hover media queries",
    "color_scheme": "the session's GTK settings (dark or light theme): prefers-color-scheme, light-dark()",
    "reduced_motion": "the session's GTK settings (animations on or off): prefers-reduced-motion",
    "locale": "Intl's default locale is the first preferred language (stock WebKitGTK API); LC_ALL only for a locale "
    "installed on this host (locale -a), for glibc",
    "languages": "the preferred languages of the session's web context (stock WebKitGTK): navigator.language, Intl's "
    "default locale; navigator.languages is the primary language only, in WebKit and Safari alike",
    "webrtc_codecs": "WebRTC sender and receiver codecs and header extensions restricted to the device's lists",
    "media_types": "LDS_MEDIA_TYPES of the LDS WebKit for macOS (native/webkit 0033's counterpart, mac 0016): "
    "canPlayType, MediaSource / ManagedMediaSource.isTypeSupported and MediaCapabilities answer the device's types "
    "(MediaSource from its own list, LDS_MEDIA_SOURCE_TYPES, where the capture's differ: mac 0040), WebCodecs this "
    "Mac's VideoToolbox; a type this Mac's AVFoundation cannot play stays unsupported"
    if sys.platform == "darwin"
    else "LDS_MEDIA_TYPES of the LDS WebKitGTK (native/webkit 0033): canPlayType, MediaSource / "
    "ManagedMediaSource.isTypeSupported, MediaCapabilities and WebCodecs answer the device's types; a type this host's "
    "GStreamer cannot play (the prefix bundles gst-libav, its parsers and libaom's AV1) stays unsupported",
    "eme": "LDS_EME of the LDS WebKitGTK (native/webkit 0034): requestMediaKeySystemAccess answers Safari's FairPlay "
    "Streaming (com.apple.fps) as WebKit's CDMPrivateFairPlayStreaming does, and WebKit's own Clear Key; FairPlay "
    "sessions fail (no FairPlay decryption here)",
    "storage_quota": "LDS_STORAGE_QUOTA_BYTES of the LDS WebKitGTK (native/webkit 0035): the quota "
    "navigator.storage.estimate() reports, the captured MiB",
    "accept_language": "LDS_ACCEPT_LANGUAGE of the LDS WebKitGTK (native/webkit 0035): Safari's Accept-Language for "
    "the preferred languages (each followed by its base language, q-values 0.9, 0.8, ...)",
    "capture_devices": "LDS_CAPTURE_DEVICES of the LDS WebKitGTK (native/webkit 0039) with WebKit's mock capture "
    "devices: one camera and one microphone with empty ids and labels until capture is granted, as Safari exposes "
    "them; a granted capture gets the mock test pattern and tone (this host has no camera)",
    "permission_states": "the session's answers (stock WebKitGTK query-permission-state and permission-request): the "
    "profile's permission states, prompt otherwise (a request nobody answers, as an undecided Safari prompt); a "
    "granted geolocation request gets the session's exit position (stock geolocation manager), never this host's",
    "apple_css": "LDS_APPLE_CSS of the LDS WebKitGTK (native/webkit 0036): Safari's -apple-* keywords parse as on the "
    "device's platform (WebKit's own Cocoa conditions)",
    "apple_css_colors": "LDS_APPLE_CSS of the LDS WebKitGTK (native/webkit 0036): Safari's system colors (UIKit's or "
    "AppKit's published defaults as RenderThemeIOS / RenderThemeMac map them), not captured",
    "apple_css_fonts": "LDS_APPLE_CSS of the LDS WebKitGTK (native/webkit 0036): Safari's system font keywords' "
    "families and Apple's default sizes (iOS text styles at the default content size), not captured",
    "render_theme": "LDS_RENDER_THEME of the LDS WebKitGTK (native/webkit 0037, 0045): Safari's html.css of the "
    "device's platform and Safari 27.2's control metrics (WebKit 626's theme: text, select and button padding, button "
    "and select heights, range thumb, progress, checkbox); painting stays Adwaita's",
    "speech_voices": "LDS_SPEECH_VOICES of the LDS WebKitGTK (native/webkit 0041): speechSynthesis.getVoices() is the "
    "device's list (name, language, localService, default, voiceURI) in its order; speak() is silent, its start, word "
    "boundary and end events at a speaking pace, as LDS Chromium's",
    "webauthn": "LDS_WEBAUTHN of the LDS WebKitGTK (native/webkit 0042): navigator.credentials and an LDS "
    "PublicKeyCredential with Safari's members answer the device's platform authenticator, conditional mediation and "
    "client capabilities; no authenticator here, so create() and get() reject as when the person cancels Safari's "
    "sheet (NotAllowedError); WebKit's own WebAuthn is Cocoa-only (manifest not_built.web_authn)",
    "device_scale_factor": "GDK_SCALE takes integer scales only",
    "viewport": "the web view's size in a real, focused window of the runner (innerWidth/innerHeight)",
    "window": "the runner's window: the device's outer size, the browser's bars above the page "
    "(outerWidth/outerHeight)",
    "mobile": "LDS_MOBILE_VIEWPORT of the LDS WebKitGTK (native/webkit 0015): WebKitGTK's fixed-layout viewport, the "
    "viewport meta's width, 980 px without one, the view scaled to the device width; initial-scale and zoom limits are "
    "WebKitGTK's",
    "screen_avail": "LDS_SCREEN_AVAIL of the LDS WebKitGTK (native/webkit 0012): screen.availLeft/Top/Width/Height",
    "color_gamut": "LDS_COLOR_GAMUT of the LDS WebKitGTK (native/webkit 0012): the color-gamut media feature",
    "dynamic_range": "LDS_DYNAMIC_RANGE of the LDS WebKitGTK (native/webkit 0012): the dynamic-range media feature",
    "screen_orientation": "LDS_SCREEN_ORIENTATION of the LDS WebKitGTK (native/webkit 0012) with the stock "
    "ScreenOrientationAPI preference: screen.orientation's type and angle",
    "max_fps": "LDS_DISPLAY_REFRESH_HZ of the LDS WebKitGTK (native/webkit 0016): the display timer that paces "
    "requestAnimationFrame at the device's measured rate (WebKitGTK's own: 62.5 Hz under the virtual display), within "
    f"{FPS_TOLERANCE} Hz",
    "safe_area": "LDS_SAFE_AREA_INSETS of the LDS WebKitGTK (native/webkit 0015): env(safe-area-inset-*) under "
    "viewport-fit auto and cover",
    "device_api": "the LDS WebKitGTK's Safari event surface (native/webkit 0011 LDS_TOUCH_EVENTS, 0013 "
    "LDS_GESTURE_EVENTS, 0014 LDS_DEVICE_ORIENTATION, build features device_orientation and orientation_events, the "
    "stock DeviceOrientationPermissionAPI preference); requestPermission() needs a user gesture and is answered "
    "'denied' (a person who declines: no sensor events), no gesture event is dispatched",
    "cpu_throttling_rate": QUOTA_NOTE,
    "webrtc": "RTCPeerConnection of the LDS WebKitGTK prefix (webrtcbin, librice); its ICE through the session's UDP "
    "relay (native/webkit 0009), the network.webrtc_ice row",
}
if sys.platform == "darwin":  # Cocoa: 0035's Accept-Language is mac 0019's (the network process), its quota 0035's
    NOTE["accept_language"] = NOTE["accept_language"].replace(
        "LDS WebKitGTK (native/webkit 0035)", "LDS WebKit (native/webkit 0035, mac 0019)"
    )
    # mac 0017 (0009's counterpart), mac 0018 (0036, 0037, 0045: an iPhone's; a Mac's colors 0036's macOS table)
    MECHANISM["webrtc"] = "NATIVE (LDS WebKit build feature: libwebrtc, ICE through the session's UDP relay)"
    NOTE["webrtc"] = (
        "RTCPeerConnection of the LDS WebKit (Cocoa: libwebrtc, Safari's); its ICE through the session's UDP relay "
        "(native/webkit/mac 0017), the network.webrtc_ice row"
    )
    for name in ("apple_css", "apple_css_colors", "apple_css_fonts", "render_theme"):
        NOTE[name] = NOTE[name].replace("LDS WebKitGTK (native/webkit ", "LDS WebKit (native/webkit/mac 0018, ")
    NOTE["render_theme"] = NOTE["render_theme"].replace("painting stays Adwaita's", "painting stays macOS's")
    MECHANISM["audio_output"] = PATCHED  # LDS_AUDIO_CHANNELS of mac 0014, not a stock switch of the port
OWN_REASON = "the WebKit engine's own value equals the device's; LDS changes nothing"
SAFARI_GPU_REASON = (
    "WebKit's own 'Apple Inc.'/'Apple GPU', Safari's generalised GPU strings on every Apple device; LDS changes "
    "nothing, so WEBGL_debug_renderer_info and WEBGL_debug_shaders stay offered as in Safari"
)
FALLBACK_FONTS = (
    "the WebKit session shows macOS's preset families (a closed fontconfig, no distribution alias): one this host "
    "lacks is drawn by its nearest installed family under its own name, and no family of this host by its name"
)
WEBGPU_REASON = (
    "WebKitGTK has no WebGPU backend: HAVE(WEBGPU_IMPLEMENTATION) is Cocoa only (Source/WebGPU runs on Metal, "
    "WebCore's WebGPU Implementation calls its C API with Objective-C blocks), so navigator.gpu is absent without "
    "the LDS build's Dawn backend, and LDS never fakes an adapter"
)  # a prefix without the build feature webgpu; with it (Dawn, 0067-0069) WEBGPU_OFF, WEBKIT_WEBGPU
if sys.platform == "darwin":  # the Cocoa port has a WebGPU of its own, on this Mac's GPU: never switched on
    WEBGPU_REASON = (
        "this LDS WebKit for macOS prefix has no Dawn (build feature webgpu, native/webkit/mac 0021): the Cocoa "
        "port's own WebGPU (WebGPU.framework) runs on this Mac's GPU, so it stays switched off and navigator.gpu is "
        "absent; LDS never fakes an adapter"
    )
WEBGPU_OFF = (
    "the LDS WebKitGTK's WebGPU (build feature webgpu) is switched on only for a device whose capture had an adapter "
    "(gpu.webgpu.available), which this one's did not: navigator.gpu stays absent, LDS never fakes an adapter"
)
# WebGPU rows whose reason is their parameter's, not their key's (plan_reason), by mechanism
WEBGPU_ROWS = {
    "gpu.webgpu.subgroup_sizes": {
        PATCHED: "LDS_SWIFTSHADER_SUBGROUPS selects the prefix's WebGPU execution widths (0182)"
    },
    "gpu.webgpu.adapter": {
        OWN: "WebKit's own GPUAdapterInfo: 'apple' in every field (the first word of 'Apple GPU', as Safari reports on "
        "every Apple device) and isFallbackAdapter false; LDS passes nothing",
        PATCH_REPORTED: "LDS_WEBGPU_ADAPTER of the LDS WebKitGTK (native/webkit 0068): every GPUAdapterInfo field is "
        "the name's first word, lowercased, as WebKit forms them, isFallbackAdapter false; reported only, the adapter "
        "stays Dawn's Vulkan CPU adapter (the prefix's SwiftShader)",
    },
    "gpu.webgpu.canvas_format": {
        OWN: "WebKit's own getPreferredCanvasFormat(), bgra8unorm as Safari's on every device; LDS passes nothing"
    },
}
# A prefix without the build feature webrtc (the Cocoa port's not_built): no RTCPeerConnection rather than ICE from here
NO_WEBRTC = (
    "this LDS WebKit prefix lacks the build feature webrtc (its manifest's not_built says why), so RTCPeerConnection "
    "stays switched off rather than send from this host's interfaces"
)
# Why the engine's own value differs from the device's and stays (UNSUPPORTED, not MISMATCH).
ENGINE_REASON = {
    # WebCore compiles WebGPU's bindings on GTK, but its backend only on Cocoa: navigator.gpu needs the Dawn port
    "capabilities.apis.gpu_webgpu": WEBGPU_REASON,
    "browser.pointer": f"{webkit.NO_TOUCH}: the pointer media queries follow this host's mouse",
    "browser.hover": f"{webkit.NO_TOUCH}: the hover media queries follow this host's mouse",
    "capabilities.apis.webrtc": "WebRTC is on only with the session's UDP relay, which comes with its TLS route "
    "(lds.devicelab.tls); this session has none, so RTCPeerConnection stays switched off",
    "audio.base_latency": "WebKitGTK's 128 frames per buffer at its fixed 44100 Hz; LDS_AUDIO_SAMPLE_RATE of the LDS "
    "WebKitGTK (native/webkit 0025) sets the device's rate, which this prefix lacks or the plan did not request",
}


def no_quota(why: str = "") -> str:
    """Why a WebKit session runs unthrottled; `why`: this host's cause (HostInfo.cpu_quota_reason, cgroup.status)."""
    return (
        f"{why or cgroup.NEEDS}: WebKitGTK has no CPU throttling, and its OS quota (cgroup v2 cpu.max) needs a cgroup "
        "systemd delegates to LDS with the cpu controller; the session runs at this host's speed"
    )


# Why the runner does not apply an environment key the resolver planned (UNSUPPORTED in the plan and the report).
NOT_APPLIED = {
    "webgl_caps": "WebGL allow-lists, WebGL 2 and limits need LDS WebKit patch 0018 (LDS_WEBGL_EXTENSIONS, "
    "LDS_WEBGL_LIMITS), which the WebKitGTK this host loads lacks: its own extensions and limits stay",
    "webgl_precision": "shader precision needs LDS WebKit patch 0018 (LDS_WEBGL_PRECISION), which the WebKitGTK this "
    "host loads lacks: getShaderPrecisionFormat reports this host's (mediump as fp16)",
    "webgl_msl": "the Metal translated source needs LDS WebKit patch 0019 (LDS_WEBGL_TRANSLATED_SOURCE), which the "
    "WebKitGTK this host loads lacks: WEBGL_debug_shaders gives ANGLE's GLSL for this host's GL",
    "webgl_workers": "WebGL in workers needs LDS WebKit patch 0017 (LDS_WEBGL_IN_WORKERS), which the WebKitGTK this "
    "host loads lacks: a worker's OffscreenCanvas has no WebGL (null) while the page has it",
    "webgl": "the runner turns WebGL off on no WebKitGTK, and picks its backend only with LDS WebKit patch 0071 "
    "(LDS_WEBGL_SWIFTSHADER; without it WebKitGTK uses its own)",
    "cpu_throttling_rate": no_quota(),
    "camera_photo": "the device camera's controls need LDS WebKit patch 0079 (LDS_CAPTURE_LIST controls), which the "
    "WebKitGTK this host loads lacks: the mock camera's own (focus distance on a back camera only, white balance "
    '"none", zoom from 1, power efficiency [false])',
    "camera_modes": f"needs LDS WebKit patch {PATCH_OF['camera_modes']}, which the WebKitGTK this host loads lacks: "
    "the mock camera's own modes",
    **{
        key: f"needs LDS WebKit patch {PATCH_OF[feature]}, which the WebKitGTK this host loads lacks"
        for key, feature in FEATURE_KEYS.items()
    },
    "touch": f"{webkit.NO_TOUCH}: the page has no touch",
    "max_touch_points": f"{webkit.NO_TOUCH}: navigator.maxTouchPoints is 0",
    "device_memory": "WebKit has no navigator.deviceMemory",
    **dict.fromkeys(("color_scheme", "reduced_motion"), "this host's WebKit takes the appearance of its system"),
    "device_scale_factor": "GDK_SCALE takes integer scales >= 1 only",
    "color_depth": "the virtual display is 24-bit",
    "vendor": "WebKit always reports 'Apple Computer, Inc.'",
}
# Planned UNSUPPORTED rows whose reason is Chromium's (patch 0070 throttling): what holds on WebKit instead.
_CPU_ONLY = (
    f"the WebKit CPU quota ({cpu_quota.MECHANISM}) is calibrated on the CPU control set only, not on {{}} benchmarks"
)
WEBKIT_REASON = {"throttling.gpu": _CPU_ONLY.format("GPU"), "throttling.audio": _CPU_ONLY.format("audio")}
NOISE_UNVERIFIED = "a page cannot tell noise from the device's own output, so it is not verified here"
# Planned parameters the runner does not apply although their environment key has a mechanism.
NOT_APPLIED_PARAMETER = {
    "gpu.webgpu.adapter": f"no WebGPU adapter info to report: {WEBGPU_REASON}",
    "audio.sample_rate": "WebKitGTK's GStreamer audio reports a fixed 44100 Hz hardware rate "
    "(AudioDestinationGStreamer) without LDS_AUDIO_SAMPLE_RATE (native/webkit 0025, feature audio_sample_rate), which "
    "this WebKitGTK prefix lacks: the session's audio server runs at the planned rate, AudioContext does not",
}


AUDIO_FRAMES = 128  # WebKit's frames per buffer (AudioUtilities::renderQuantumSize): baseLatency = 128 / sampleRate


def _rate(requested: Any) -> bool:
    """A sample rate AudioContext supports (BaseAudioContext::isSupportedSampleRate), as patch 0025 takes it."""
    return isinstance(requested, int) and not isinstance(requested, bool) and 3000 <= requested <= 384000


def applies(
    parameter: str,
    key: str,
    requested: Any,
    features: frozenset[str] = frozenset(),
    platform: str = sys.platform,
) -> str | None:
    """The mechanism by which a WebKit session shows `requested` for the resolver row (`parameter`, env `key`), or
    None when the runner cannot apply it. `features`: the optional patches of the library (webkit.features())."""
    if key == "device_scale_factor":
        if not isinstance(requested, int | float) or isinstance(requested, bool) or requested <= 0:
            return None
        if platform not in ("darwin", "win32") and (requested < 1 or requested != int(requested)):
            return None  # GDK_SCALE falls back to 1 for fractional scales
    if (need := FEATURE_OF.get(key)) and need not in features:
        return None
    if parameter.startswith("gpu.webgpu") and "webgpu" not in features:
        return None  # no WebGPU in this prefix: no adapter to show anything of
    if key in TOUCH_KEYS and requested and "touch" in features:
        return PATCHED
    if parameter in OWN_FIRST and requested == OWN_VALUES.get(parameter, ...):
        return OWN
    if key == "webgl_identity" and requested == webkit.SAFARI_GPU.get(parameter.removeprefix("gpu.webgl.")):
        return OWN  # WebKit's own Apple strings: engine_env passes nothing
    if parameter == "audio.sample_rate" and "audio_sample_rate" in features and _rate(requested) and requested != 44100:
        return PATCHED  # LDS_AUDIO_SAMPLE_RATE (0025)
    if key == "safari_api":
        needs = SAFARI_APIS[parameter.removeprefix("capabilities.apis.")][0]
        if not set(needs) <= features:
            return None
        return PREFERENCE if not needs else BUILT if set(needs) <= webkit.BUILD_SWITCHES.keys() else PATCHED
    need = DEVICE_API_FEATURES.get(parameter.removeprefix("capabilities.apis.")) if key == "device_api" else None
    if requested and need and need not in features:
        return None
    if key in FEATURE_KEYS and FEATURE_KEYS[key] not in features:
        return None  # its optional patch is not in the library: nothing is passed (webkit._launch)
    if key == "webgl":  # gpu.backend: 0071's SwiftShader (LDS_WEBGL_SWIFTSHADER) or the port's stock backend
        return PATCHED if requested in ("gpu", "swiftshader") and "webgl_swiftshader" in features else None
    if parameter == "gpu.webgpu.subgroup_sizes" and "swiftshader_subgroups" not in features:
        return None
    if parameter == "gpu.webgpu.adapter":  # another name than WebKit's own: LDS_WEBGPU_ADAPTER (0068)
        return MECHANISM[key] if "webgpu_caps" in features else None
    if key in MECHANISM and parameter not in NOT_APPLIED_PARAMETER:
        return MECHANISM[key]
    return OWN if parameter in OWN_VALUES and requested == OWN_VALUES[parameter] else None


def plan_reason(key: str, mechanism: str, source: str = "", parameter: str = "") -> str:
    """The row's reason when the WebKit session applies it by `mechanism`; `source`: where the value comes from;
    `parameter`: the row's, for those with a reason of their own (WEBGPU_ROWS)."""
    if reason := WEBGPU_ROWS.get(parameter, {}).get(mechanism):
        return reason
    if key == "webgl_identity" and mechanism == OWN:
        return SAFARI_GPU_REASON
    gpu_strings = key == "webgl_identity" and mechanism == PATCH_REPORTED
    lead = REPORTED_ONLY if gpu_strings else OWN_REASON if mechanism == OWN else ""
    note = "" if key in TOUCH_KEYS and mechanism != PATCHED else NOTE.get(key, "")  # 0007's parameter is not passed
    note = "" if mechanism == OWN and key in DEVICE_KEYS else note  # nothing of the patch is used
    return "; ".join(x for x in (lead, source, note) if x)


def not_applied(key: str, parameter: str = "") -> str:
    if key == "safari_api":  # what the prefix lacks for it (SAFARI_APIS)
        need = SAFARI_APIS[parameter.removeprefix("capabilities.apis.")][0]
        return f"the LDS WebKitGTK prefix here lacks {', '.join(need)} (native/webkit README: build features, patches)"
    if key == "device_api" and (feature := DEVICE_API_FEATURES.get(parameter.removeprefix("capabilities.apis."))):
        return f"the LDS WebKit prefix here lacks the build feature {feature} (its manifest's not_built says why)"
    return NOT_APPLIED_PARAMETER.get(parameter) or NOT_APPLIED.get(key, "the WebKit runner does not apply it")


def selected_docs(snapshots: dict[str, DeviceSnapshotDoc], sources: dict[str, str]) -> dict[str, DeviceSnapshotDoc]:
    """Use the plan's category sources, excluding any separate calibration target."""
    selected = {sid: typed_snapshot(snapshots[sid]) for sid in set(sources.values())}
    return {category: selected[sid] for category, sid in sources.items()}


def _source(docs: dict[str, DeviceSnapshotDoc]) -> DeviceSnapshotDoc | None:
    """The device's snapshot doc, whether `docs` is keyed by category (resolver) or by snapshot id (registry)."""
    base = docs.get("platform") or docs.get("browser") or next(iter(docs.values()), None)
    if base is None or all(d is base for d in docs.values()):
        return base
    observations = [o for cat in CATEGORIES for o in docs.get(cat, base).observations if o.category == cat]
    return base.model_copy(update={"observations": observations})


def snapshot_engine(docs: dict[str, DeviceSnapshotDoc]) -> str | None:
    """The browser engine the snapshot recorded ("blink"/"webkit"/"gecko"), or None."""
    doc = _source(docs)
    engine = doc.value("browser", "engine") if doc else None
    return engine if isinstance(engine, str) else None


def webkit_surface(docs: dict[str, DeviceSnapshotDoc], features: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Apple-only navigator surface the device had and WebKitGTK lacks, as `webkit.run` parameters (patches 0003/0004).
    The capture records presence only; standalone is false outside a home-screen web app, so false. With patch 0007
    in `features` (webkit.features()), also the device's pointer ("coarse"/"fine") and hover media values; and its
    WebGL (webgl_plan) as `webgl`, each part where the library has its patch (WEBGL_KEYS: 0017-0019)."""
    doc = _source(docs)
    apis = (doc.value("capabilities", "apis") if doc else None) or {}
    surface: dict[str, Any] = {}
    if apis.get("standalone"):
        surface["standalone"] = False
    if apis.get("audio_session"):
        surface["audio_session"] = True
    webgl = {WEBGL_KEYS[key][1]: want for _a, _p, _s, want, key, _acc, _why in webgl_plan(docs)
             if WEBGL_KEYS[key][0] in features}  # fmt: skip
    if webgl:
        surface["webgl"] = webgl
    if "touch" in features and doc is not None:
        pointer, hover = doc.value("browser", "pointer"), doc.value("browser", "hover")
        if pointer in ("coarse", "fine"):
            surface["pointer"] = pointer
        if isinstance(hover, bool):
            surface["hover"] = hover
    return surface


def webgl_plan(docs: dict[str, DeviceSnapshotDoc]) -> list[tuple[Adapter, str, Any, Any, str, accuracy.Accuracy, str]]:
    """The WebKit session's rows for the device's WebGL beyond env.webgl_caps, as device_plan's: its
    captured shader precision (0018); WebGL in workers where it had OffscreenCanvas and WebGL (0017: Safari 17+, not
    captured: class); and an Apple device's WEBGL_debug_shaders source in Metal where it offered the extension (0019:
    Safari renders on ANGLE's Metal backend; not captured: class)."""
    doc = _source(docs)

    def v(cat: str, name: str) -> Any:
        d = docs.get(cat) or doc
        return d.value(cat, name) if d else None

    rows: list[tuple[Adapter, str, Any, Any, str, accuracy.Accuracy, str]] = []
    precision = v("gpu", "webgl.precision")
    if (
        isinstance(precision, dict)
        and set(precision) == set(webkit.PRECISIONS)
        and all(isinstance(x, list) and len(x) == 3 and all(_int(i) is not None for i in x) for x in precision.values())
    ):
        rows.append(("webgl", "gpu.webgl.precision", precision, precision, "webgl_precision", "bit_exact",
                     "as captured on the device"))  # fmt: skip
    apis = v("capabilities", "apis") or {}
    if apis.get("offscreen_canvas") and apis.get("webgl"):
        rows.append(("webgl", "gpu.webgl.workers", None, True, "webgl_workers", "class",
                     "Safari 17+ has WebGL for an OffscreenCanvas in workers (the capture records OffscreenCanvas and "
                     "WebGL, not a worker's WebGL)"))  # fmt: skip
    shaders = "WEBGL_debug_shaders" in (v("gpu", "webgl.extensions") or [])
    if shaders and v("platform", "os_family") in ("ios", "ipados", "macos"):
        why = "Safari renders WebGL on ANGLE's Metal backend: its translated source is MSL (not captured)"
        rows.append(("webgl", "gpu.webgl.translated_source", None, "msl", "webgl_msl", "class", why))
    return rows


ORIENTATIONS = ("portrait-primary", "portrait-secondary", "landscape-primary", "landscape-secondary")
# The capture page's media types (capture/src/core/collect/capabilities.ts), which the probe asks too.
VIDEO_TYPES = ('video/mp4; codecs="avc1.42E01E"', 'video/mp4; codecs="avc1.4D401F"', 'video/mp4; codecs="avc1.640028"',
               'video/mp4; codecs="hvc1.1.6.L93.B0"', 'video/webm; codecs="vp8"', 'video/webm; codecs="vp9"',
               'video/mp4; codecs="vp09.00.10.08"', 'video/mp4; codecs="av01.0.05M.08"',
               'video/webm; codecs="av01.0.05M.08"')  # fmt: skip
AUDIO_TYPES = ('audio/mp4; codecs="mp4a.40.2"', 'audio/mp4; codecs="mp4a.40.5"', "audio/mpeg",
               'audio/webm; codecs="opus"', 'audio/mp4; codecs="opus"', 'audio/webm; codecs="vorbis"',
               'audio/mp4; codecs="flac"', 'audio/mp4; codecs="ac-3"', 'audio/mp4; codecs="ec-3"')  # fmt: skip
# Containers Safari plays that the capture does not ask about (AVFoundation's), with the codecs of a captured
# container they share: patch 0033 allows only what LDS_MEDIA_TYPES lists.
SAFARI_CONTAINERS = {"audio/wav": None, "audio/x-wav": None, "audio/wave": None, "audio/aac": None, "audio/mp3": None,
                     "audio/flac": None, "audio/x-m4a": "audio/mp4", "video/quicktime": "video/mp4",
                     "video/x-m4v": "video/mp4", "audio/x-aiff": None, "audio/aiff": None,
                     "application/vnd.apple.mpegurl": "video/mp4", "application/x-mpegurl": "video/mp4"}  # fmt: skip
# The containers macOS Safari 27.2 also answers "maybe" for (a MacBook Air's capture): 3GPP, MPEG-TS and
# -PS, AVI, Ogg, WAVE; an iPhone's come from its capture's media type answers (collector 1.13.0, media_types). HLS: both
# (Apple's own).
SAFARI_MAC_CONTAINERS = {"audio/3gpp": "audio/mp4", "audio/3gpp2": "audio/mp4", "video/3gpp": "video/mp4",
                         "video/3gpp2": "video/mp4", "video/mp2t": "video/mp4", "video/mpeg": None,
                         "video/x-msvideo": None, "audio/ogg": None, "audio/vnd.wave": None,
                         "audio/x-mpegurl": "audio/mp4", "audio/basic": None}  # fmt: skip
# The codecs it answers "probably" for in them (Safari 27.2 on a Mac): Ogg's three, WAVE's PCM
# ("1") and FLAC in MP4 (though the capture's audio/mp4; codecs="flac" is false).
SAFARI_MAC_CODECS = {"audio/ogg": {"opus", "vorbis", "flac"}, "audio/wav": {"1"}, "video/mp4": {"flac"}}
# MediaRecorder's types in Safari (MediaRecorderPrivateWriterAVFObjC, WebM since Safari 18.4): class.
SAFARI_RECORDER = (
    "video/mp4:avc1 video/mp4:hvc1 video/mp4:mp4a audio/mp4:mp4a video/webm:vp8 video/webm:vp9 "
    "video/webm:opus audio/webm:opus"
)
KEY_SYSTEMS = ("com.apple.fps", "org.w3.clearkey", "com.widevine.alpha", "com.microsoft.playready")
SAFARI_EME = {"com.apple.fps": True, "org.w3.clearkey": True, "com.widevine.alpha": False,
              "com.microsoft.playready": False}  # fmt: skip
# Cameras and microphones Safari has on the platform (labels shown only once capture is granted).
CAPTURE_DEVICES = {
    "ios": [("camera", "Front Camera", "user"), ("camera", "Back Camera", "environment"),
            ("microphone", "iPhone Microphone", "")],
    "mac": [("camera", "FaceTime HD Camera", "user"), ("microphone", "Built-in Microphone", "")],
}  # fmt: skip


def captured_devices(doc: DeviceSnapshotDoc | None, kind: str) -> list[dict[str, Any]]:
    """The device's own `kind` devices (audioinput, audiooutput, videoinput) as its browser listed them once capture was
    granted, [] before a grant (no names). Without the default entries a browser makes itself: "Default - <name>"
    (Chrome on macOS and Windows, Safari's speakers) and Chrome's plain "Default" (in its UI language), first on
    Android and Linux."""
    devices = doc.value("capabilities", "media_devices") if doc is not None else None
    listed = [d for d in devices or [] if isinstance(d, dict) and d.get("kind") == kind]
    if not listed or not all(isinstance(d.get("label"), str) and d["label"] for d in listed):
        return []
    if any(" - " in d["label"] for d in listed):  # a default entry alone names its device after " - "
        own = [d for d in listed if " - " not in d["label"]]
        return own or [{**d, "label": d["label"].split(" - ", 1)[1]} for d in listed]
    blink = doc is not None and doc.value("browser", "engine") == "blink"
    return listed[1:] if blink and kind != "videoinput" else listed


UNDECIDED = {"geolocation": "prompt", "camera": "prompt", "microphone": "prompt"}  # a site the user has not decided on


def permission_states(docs: dict[str, DeviceSnapshotDoc]) -> dict[str, str]:
    """navigator.permissions' answers for a site the user has not decided on: UNDECIDED, notifications and push "denied"
    in a tab on iOS 27 (only a home-screen web app can ask there; no capture shows an older release's answer, the engine
    answers "prompt" for those) and a geolocation the device denies to every site. A state the user chose for the
    capture page is no device's state: "prompt"."""
    doc = _source(docs)
    seen = doc.value("capabilities", "permissions") if doc else None
    seen = seen if isinstance(seen, dict) else {}
    ios = doc is not None and doc.value("platform", "os_family") in ("ios", "ipados")
    tab = "denied" if ios and doc is not None and _safari_version(doc) >= (27, 0) else "prompt"  # WebKit 0251
    asked = {"notifications": tab, "push": tab}
    return {**UNDECIDED, **asked, **({"geolocation": "denied"} if seen.get("geolocation") == "denied" else {})}


def session_permissions(docs: dict[str, DeviceSnapshotDoc], chosen: dict[str, str] | None = None) -> dict[str, str]:
    """The states the runner answers: the device's own denials (notifications in a tab on iOS) under what the profile
    grants or denies (`chosen`)."""
    denied = {k: state for k, state in permission_states(docs).items() if state == "denied"}
    return {**denied, **{k: state for k, state in (chosen or {}).items() if state != "prompt" or k not in denied}}


# Without a capture (collector before 1.4.0): the system voices Safari lists on an English Mac or iPhone, every one
# default as WebKit's Cocoa list makes them (patch 0041; safari_voices.json). One default voice alone in English beside
# an exit's other language is a mismatch a page can read (the default voice's language is not the locale's). WebKit's
# client capabilities when AuthenticationServices gives none (WebAuthenticatorCoordinatorProxy, patch 0042).
_SAFARI_LIST = json.loads(Path(__file__).with_name("safari_voices.json").read_text(encoding="utf-8"))["voices"]
SAFARI_VOICES = [{"name": v["name"], "lang": v["lang"], "local": True, "default": True, "uri": v["uri"]}
                 for v in _SAFARI_LIST]  # fmt: skip
SAFARI_CAPABILITIES = {"relatedOrigins": True}
# CSS.supports answers of Safari's -apple-* keywords (CSSValueKeywords.in: Cocoa, iOS-only and macOS-only ones; the
# fills Safari keeps to its user-agent sheets are false for pages) and system-ui.
APPLE_KEYWORDS = (("color", "-apple-system-blue"), ("color", "-apple-system-secondary-label"),
                  ("color", "-apple-system-indigo"), ("color", "-apple-system-control-accent"),
                  ("color", "-apple-system-quaternary-fill"), ("color", "-apple-system-opaque-fill"),
                  ("color", "-webkit-control-background"), ("font", "-apple-system-body"),
                  ("font", "-apple-system-title1"), ("font-family", "system-ui"))  # fmt: skip


def apple_keywords(ios: bool) -> dict[str, bool]:
    cocoa = {"-apple-system-blue", "-apple-system-secondary-label", "-webkit-control-background", "-apple-system-body",
             "-apple-system-title1", "system-ui"}  # fmt: skip
    # Cocoa exposes opaque-fill to author styles on iOS. The macOS parser only accepts it in UA sheets.
    only = {"-apple-system-indigo", "-apple-system-opaque-fill"} if ios else {"-apple-system-control-accent"}
    return {f"{prop}:{value}": value in cocoa | only for prop, value in APPLE_KEYWORDS}


# Computed colors of a light page (patch 0036's tables: UIKit / AppKit defaults; the rest WebCore's RenderTheme).
APPLE_COLORS = {
    "ios": {"Canvas": "rgb(255, 255, 255)", "CanvasText": "rgb(0, 0, 0)", "-apple-system-blue": "rgb(0, 136, 255)",
            "-apple-system-secondary-label": "rgba(60, 60, 67, 0.6)",
            "-apple-system-grouped-background": "rgb(242, 242, 247)", "Highlight": "rgb(181, 213, 255)"},
    "mac": {"Canvas": "rgb(255, 255, 255)", "CanvasText": "rgb(0, 0, 0)", "-apple-system-blue": "rgb(0, 136, 255)",
            "-apple-system-secondary-label": "rgba(0, 0, 0, 0.498)", "-apple-system-grouped-background":
            "rgb(255, 255, 255)", "Highlight": "rgba(128, 188, 254, 0.6)"},
}  # fmt: skip
# Computed font-size of the system font keywords (patch 0036's table: SystemFontDatabaseCoreText's sources at the
# default content size).
APPLE_FONT_SIZES = {
    "ios": {"caption": "13px", "small-caption": "12px", "-webkit-small-control": "11px", "-apple-system-body": "17px",
            "-apple-system-headline": "17px", "-apple-system-footnote": "13px", "-apple-system-title1": "28px"},
    "mac": {"caption": "13px", "small-caption": "11px", "-webkit-small-control": "11px", "-apple-system-body": "13px",
            "-apple-system-headline": "13px", "-apple-system-footnote": "10px", "-apple-system-title1": "22px"},
}  # fmt: skip
# Default controls as Safari 27.2 lays them out: its html.css (patch 0037: iOS 11px system-ui and a 1px border, macOS
# -webkit-small-control and a 2px inset border) and its theme's metrics (patch 0045, WebKit 626's RenderThemeCocoa,
# RenderThemeIOS and RenderThemeMac): text padding 0.25em/0.5em in whole pixels, a 16 px tall range (24x16 thumb) and
# progress (1em), a 16 px (iOS) or 12 px (macOS) checkbox, an iOS select and button at least 20 px tall with 0.5em and
# 1em inline padding, a macOS button's 6 px. Only values no font metric changes (macOS heights follow the font).
APPLE_FORM = {
    "ios": {"input_font_size": "11px", "input_border_top": "1px", "input_padding_left": "5px",
            "input_padding_top": "2px", "checkbox_width": 16, "range_height": 16, "progress_height": 16,
            "select_padding_left": "5px", "select_height": 20, "button_padding_left": "11px", "button_height": 20},
    "mac": {"input_font_size": "11px", "input_border_top": "2px", "input_padding_left": "5px",
            "input_padding_top": "2px", "checkbox_width": 12, "range_height": 16, "progress_height": 16,
            "select_padding_left": "0px", "button_padding_left": "6px"},
}  # fmt: skip
PARTIAL = frozenset({"capabilities.video_codecs", "capabilities.audio_codecs", "capabilities.eme",
                     "css.apple_keywords", "css.system_colors", "fonts.system_font_sizes", "css.form_controls",
                     "capabilities.permission_states", "gpu.webgpu.adapter"})  # fmt: skip


def safari_accept_language(languages: list[str]) -> str:
    """Safari's Accept-Language for its preferred languages: each followed by its base language when it has a region,
    without repeats; the first without a q-value, then 0.9, 0.8, ... (CFNetwork's form)."""
    tags: list[str] = []
    for tag in languages:
        for t in (tag, tag.split("-")[0]):
            if t and t not in tags:
                tags.append(t)
    return ",".join(t if i == 0 else f"{t};q={max(1, 10 - i) / 10:g}" for i, t in enumerate(tags))


def _type_items(t: str) -> tuple[str, list[str]]:
    """A MIME type's container and its codecs' families (0033's items: avc1, hvc1, vp09, mp4a.40, ...)."""
    container, _, rest = t.partition(";")
    codecs = rest.split("=", 1)[1].strip().strip('"').split(",") if "codecs=" in rest else []
    codecs = [c.strip().strip('"').lower() for c in codecs if c.strip().strip('"')]
    return container.strip().lower(), ["mp4a.40" if c.startswith("mp4a.40") else c.split(".")[0] for c in codecs]


def media_type_answers(value: Any) -> dict[str, dict[str, Any]]:
    """capabilities.media_type_answers' answers per type (collector 1.13.0), {} when not captured."""
    answers = value.get("answers") if isinstance(value, dict) else None
    return {t: a for t, a in answers.items() if isinstance(a, dict)} if isinstance(answers, dict) else {}


def media_types(video: dict[str, Any], audio: dict[str, Any], plat: str = "ios",
                answered: dict[str, dict[str, Any]] | None = None) -> str:  # fmt: skip
    """LDS_MEDIA_TYPES for the device's captured answers (patch 0033): each captured container with the codecs it
    answered true for (by family: avc1, hvc1/hev1, vp09, mp4a.40, ...), Safari's other containers
    (SAFARI_CONTAINERS, and on a Mac SAFARI_MAC_CONTAINERS), and every type of the capture's list (`answered`,
    media_type_answers) its canPlayType answered; a codec it answered "" for in a container is not allowed there (hev1:
    Safari plays HEVC only as hvc1)."""
    allowed: dict[str, set[str]] = {}
    answered = answered or {}
    played = [t for t, a in answered.items() if a.get("audioSupport") or a.get("videoSupport")]
    for t, ok in [*video.items(), *audio.items(), *((t, True) for t in played)]:
        if not ok:
            continue
        container, families = _type_items(t)
        items = allowed.setdefault(container, set())
        for family in families:
            items |= {family, "hev1"} if family == "hvc1" and not answered else {family}
    for vid, aud in (("video/webm", "audio/webm"), ("video/mp4", "audio/mp4")):  # its audio track's codecs too:
        if vid in allowed:  # video/webm; codecs="vp9, opus" as Safari answers
            allowed[vid] |= allowed.get(aud, set())
    for container, like in {**SAFARI_CONTAINERS, **(SAFARI_MAC_CONTAINERS if plat == "mac" else {})}.items():
        allowed.setdefault(container, set(allowed.get(like, set())) if like else set())
    for container, codecs in (SAFARI_MAC_CODECS if plat == "mac" else {}).items():
        allowed.setdefault(container, set()).update(codecs)
    for t, a in answered.items():  # a codec the device does not play in that container
        container, families = _type_items(t)
        if len(families) == 1 and not (a.get("audioSupport") or a.get("videoSupport")) and container in allowed:
            allowed[container].discard(families[0])
    return " ".join(f"{c}:{k}" if k else c for c in sorted(allowed) for k in (sorted(allowed[c]) or [""]))


def recorder_types(answered: dict[str, dict[str, Any]] | None) -> str:
    """LDS_MEDIA_ENCODE_TYPES: the types the device's MediaRecorder.isTypeSupported answered true for among
    the capture's, else Safari's recorder (SAFARI_RECORDER). Safari's recorder takes the start of a name (0061: any
    "hvc1.", not "hvc1", which is what the capture asks) and leaves AV1 in MP4 to this list."""
    recorded = [t for t, a in (answered or {}).items() if a.get("mediaRecorderSupport") is True]
    if not recorded:
        return SAFARI_RECORDER
    items = {f"{c}:{f}" if f else c for c, fs in map(_type_items, recorded) for f in (fs or [""])}
    return " ".join(sorted(items))


def media_source_types(video: dict[str, Any], audio: dict[str, Any],
                       answered: dict[str, dict[str, Any]] | None) -> str | None:  # fmt: skip
    """LDS_MEDIA_SOURCE_TYPES (patch 0104) where the device's MediaSource answers the capture's types (a Mac's Safari;
    an iPhone has no MediaSource): the capture's codec maps (MediaSource.isTypeSupported) and those types, so
    MediaSource answers as the device's (hev1 yes, audio/flac no) where canPlayType differs; None otherwise."""
    sourced = [t for t, a in (answered or {}).items() if a.get("mediaSourceSupport") is True]
    if not sourced:
        return None
    pairs = [_type_items(t) for t, ok in [*video.items(), *audio.items()] if ok] + [_type_items(t) for t in sourced]
    return " ".join(sorted({f"{c}:{f}" if f else c for c, fs in pairs for f in (fs or [""])}))


# MediaSource containers of the GStreamer ports (WebKit's AppendPipeline: MP4, WebM, MPEG, AAC, FLAC and Opus audio),
# measured on the LDS WebKitGTK 2.54.3; a Mac's Safari (AVFoundation's parser) also takes QuickTime, 3GPP, MPEG-TS, Ogg
# and AAC+, which WebKit 0106 (media_source_containers) answers and demuxes for an identity listing them
GST_MSE_CONTAINERS = frozenset({"audio/mpeg", "audio/mp3", "audio/mp4", "audio/aac", "audio/opus", "audio/webm",
                                "audio/flac", "audio/x-flac", "audio/x-m4a", "video/mp4", "video/webm"})  # fmt: skip
MSE_CONTAINERS_0106 = frozenset({"audio/aacp", "audio/ogg", "audio/3gpp", "audio/3gpp2", "video/quicktime",
                                 "video/3gpp", "video/3gpp2", "video/mp2t"})  # fmt: skip
MEDIA_TYPES_0104 = ("audio/aacp", "video/mp2t")  # the names patch 0104 gives WebKitGTK's elements
WEBKIT_MEDIA_TYPES_REASON = (
    "58 MIME types (their hash, judged from the session's capture page): canPlayType, "
    "MediaSource and MediaRecorder answers from the capture's own (LDS_MEDIA_TYPES, LDS_MEDIA_ENCODE_TYPES, 0104's "
    "LDS_MEDIA_SOURCE_TYPES; 0106 demuxes a Mac's QuickTime, 3GPP, MPEG-TS, Ogg and AAC+ there), each still needing "
    "this host's GStreamer elements"
)


def media_type_gaps(answers: dict[str, dict[str, Any]], features: frozenset[str], platform: str = sys.platform) -> str:
    """Why a WebKit session cannot give the device's media type answers ("" when it can): a library without patch 0104
    (audio/aacp and video/mp2t unnamed, MediaSource's own list), on the GStreamer ports a MediaSource container
    AppendPipeline does not demux, or one only 0106 does (a Mac's Safari takes Ogg, QuickTime, 3GPP, MPEG-TS and AAC+)
    on a library without it, on Cocoa (without mac 0040) a type the device's MediaSource takes and its canPlayType does
    not (a Mac's hev1)."""
    sourced = [t for t, a in answers.items() if a.get("mediaSourceSupport") is True]
    if platform == "darwin":  # AVFoundation answers, Safari's own; mac 0040 gives MediaSource 0104's own list
        unplayed = [t for t in sourced if not any(answers[t].get(k) for k in ("audioSupport", "videoSupport"))]
        if unplayed and "media_source_types" not in features:
            return (
                f"the device's MediaSource takes {', '.join(unplayed)}, which its canPlayType does not: this "
                "library predates mac 0040 (LDS_MEDIA_SOURCE_TYPES on Cocoa) and limits MediaSource by "
                "LDS_MEDIA_TYPES; rebuild it (native/webkit/mac)"
            )
        return ""
    played = [t for t in MEDIA_TYPES_0104 if any(answers.get(t, {}).get(k) for k in ("audioSupport", "videoSupport"))]
    if (sourced or played) and "media_source_types" not in features:
        return (f"needs WebKit patch 0104 ({', '.join(played) or 'MediaSource answers of their own'}): this library "
                "predates it; rebuild it (native/webkit/build.sh)")  # fmt: skip
    if beyond := [t for t in sourced if _type_items(t)[0] not in GST_MSE_CONTAINERS | MSE_CONTAINERS_0106]:
        return (f"the device's MediaSource also takes {', '.join(beyond)}; WebKit's GStreamer MediaSource "
                "(AppendPipeline) parses MP4, WebM and MPEG, AAC, FLAC and Opus audio, and with 0106 QuickTime, "
                "3GPP, MPEG-TS, Ogg and AAC+ only, and LDS never claims a type the engine cannot play")  # fmt: skip
    if "media_source_containers" not in features and (
        older := [t for t in sourced if _type_items(t)[0] in MSE_CONTAINERS_0106]
    ):
        return (f"needs WebKit patch 0106 ({', '.join(older)}): this library predates it; rebuild it "
                "(native/webkit/build.sh)")  # fmt: skip
    return ""


MENU_BAR = 33  # px: the menu bar of the captured MacBook Air M4 (screen 956, available 923 with the Dock hidden)


def safari_voices(v: Any) -> list[dict[str, Any]] | None:
    """The capture's speechSynthesis.getVoices() as the probe reads it and patch 0041 takes it (uri: voiceURI, None
    when it is the name); None when not captured."""
    if not isinstance(v, list):
        return None
    keys = ("name", "lang", "local", "default", "uri")
    return [{k: x.get(k) for k in keys} for x in v if isinstance(x, dict) and x.get("name")][:512]


def _int(x: Any) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) else None


def _insets(x: Any) -> list[int] | None:
    ok = isinstance(x, list) and len(x) == 4 and all(_int(i) is not None and i >= 0 for i in x)
    return x if ok else None


def _collector_tuple(doc: DeviceSnapshotDoc | None) -> tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", doc.collector_version)][:3] if doc else []
    nums += [0] * (3 - len(nums))
    return nums[0], nums[1], nums[2]


# Collector 1.17.2 reads safe_area.auto with viewport-fit=auto. Earlier public-page captures read auto under
# viewport-fit=cover, so auto held cover's insets.
SAFE_AREA_AUTO_SINCE = (1, 17, 2)
SAFE_AREA_AUTO_UNMEASURED = [0, 0, 0, 0]
SAFE_AREA_AUTO_OLD = (
    "safe_area.auto of a capture before collector 1.17.2 is not used: it was read under the capturing page's "
    "viewport meta (the public capture page used viewport-fit=cover); pages without viewport-fit=cover get no "
    "insets; cover as captured; recapture"
)


def webrtc_lists(seen: Any, offer: Any = None) -> dict[str, list[str]]:
    """Keys for Safari's codec table. Capture order is lexical, payload order comes from the engine. AV1 is listed once
    WebKit's GPU process has told of its hardware decoder, which a page's first question comes before (one iPhone's two
    captures differ): the page's later `offer` (rtc_offer) that names it is the device's answer."""
    out: dict[str, list[str]] = {}
    for side in ("sender", "receiver"):
        for kind in ("audio", "video"):
            key = f"{side}.{kind}"
            caps = seen.get(key) if isinstance(seen, dict) else None
            if not isinstance(caps, dict):
                continue
            codecs = caps.get("codecs")
            if isinstance(codecs, list) and len(codecs) <= 64:
                names = set()
                for codec in codecs:
                    if not isinstance(codec, dict):
                        break
                    mime, rate = codec.get("mime_type"), codec.get("clock_rate")
                    if not isinstance(mime, str) or not mime.lower().startswith(kind + "/"):
                        break
                    if not isinstance(rate, int) or rate <= 0:
                        break
                    name = mime.split("/", 1)[1].lower()
                    token = f"{name}/{rate}"
                    fmtp = str(codec.get("sdp_fmtp_line") or "").lower()
                    fields = {k.strip(): v.strip() for part in fmtp.split(";") for k, _, v in [part.partition("=")]}
                    if name == "h264":
                        profile = fields.get("profile-level-id", "42e01f")[:4]
                        token += f"/{fields.get('packetization-mode', '0')}/{profile}"
                    if name == "vp9":
                        token += f"/{fields.get('profile-id', '0')}"
                    if not re.fullmatch(r"[a-z0-9./-]{1,64}", token):
                        break
                    names.add(token)
                else:
                    out[key] = sorted(names)
            extensions = caps.get("header_extensions")
            if (
                isinstance(extensions, list)
                and len(extensions) <= 32
                and all(isinstance(uri, str) and re.fullmatch(r"[a-zA-Z0-9._~:/#-]{1,256}", uri) for uri in extensions)
            ):
                out[key + ".ext"] = sorted(set(extensions))
    lines = offer.get("sdp") if isinstance(offer, dict) else None
    if isinstance(lines, list) and any(re.fullmatch(r"a=rtpmap:\d+ AV1/90000", str(line)) for line in lines):
        for key in ("sender.video", "receiver.video"):
            if out.get(key):
                out[key] = sorted({*out[key], "av1/90000"})
    return out


def device_plan(
    docs: dict[str, DeviceSnapshotDoc], env: dict[str, Any] | None = None
) -> list[tuple[Adapter, str, Any, Any, str, accuracy.Accuracy, str]]:
    """The WebKit session's device rows (DEVICE_ROWS): (adapter, parameter, the snapshot's value or None, what the page
    is to show, key, accuracy, reason). A value the snapshot lacks (captured before collector 1.3.0) is its platform
    Safari's, from WebKit's own build conditions for iOS and macOS (accuracy class; recapture to compare): Touch Events
    only with touch points, GestureEvent on both and its handlers on iOS, window.orientation on iOS,
    DeviceOrientationEvent and DeviceMotionEvent on both, requestPermission and the compass on iOS."""
    doc = _source(docs)

    def v(cat: str, name: str) -> Any:  # the category's snapshot (resolver docs), else the device's one
        d = docs.get(cat) or doc
        return d.value(cat, name) if d else None

    os_family = v("platform", "os_family")
    ios, mac = os_family in ("ios", "ipados"), os_family == "macos"
    if not (ios or mac):
        return []
    rows: list[tuple[Adapter, str, Any, Any, str, accuracy.Accuracy, str]] = []

    def add(p: str, source: Any, want: Any, acc: accuracy.Accuracy, why: str) -> None:
        adapter, key = DEVICE_ROWS[p]
        rows.append((adapter, p, source, want, key, acc, why))

    captured = "as captured on the device"
    sw, sh = _int(v("display", "screen_width")), _int(v("display", "screen_height"))
    screen, view = (env or {}).get("screen") or {}, (env or {}).get("viewport") or {}
    iw, ih = _int(v("display", "inner_width")), _int(v("display", "inner_height"))
    resized = screen and (screen["width"], screen["height"]) != (sw, sh)
    new_view = view and (view["width"], view["height"]) != (iw, ih)
    custom = "sized for the profile's screen and viewport"
    aw, ah = _int(v("display", "avail_width")), _int(v("display", "avail_height"))
    if aw and ah and sw and sh:
        left, top = _int(v("display", "avail_left")), _int(v("display", "avail_top"))
        source = {"left": left, "top": top, "width": aw, "height": ah}
        derived = top is None or left is None
        guess = min(MENU_BAR, sh - ah) if mac else 0  # macOS: the menu bar is at the top; iOS: 0
        want: dict[str, Any] = {"left": 0 if left is None else left, "top": guess if top is None else top,
                                "width": aw, "height": ah}  # fmt: skip
        why = (
            "availLeft/availTop not captured (collector 1.3.0): 0 and "
            + (f"{guess} (a MacBook's menu bar)" if mac else "0 (iOS)")
            + "; recapture"
            if derived
            else captured
        )
        if resized:
            transposed = ios and (aw, ah) == (sh, sw)
            inset_w = 0 if transposed else max(0, sw - aw)
            inset_h = 0 if transposed else max(0, sh - ah)
            want["width"] = max(1, screen["width"] - inset_w)
            want["height"] = max(1, screen["height"] - inset_h)
            want["left"] = min(max(0, want["left"]), max(0, screen["width"] - want["width"]))
            want["top"] = min(max(0, want["top"]), max(0, screen["height"] - want["height"]))
            why, derived = custom, True
        add("display.avail", source, want, "plausible" if derived else "bit_exact", why)
    ow, oh = _int(v("display", "outer_width")), _int(v("display", "outer_height"))
    if ow and oh:
        outer = {"width": ow, "height": oh}
        if resized or new_view:
            # Keep the captured frame around the new viewport, bounded by the new screen.
            fitted = {}
            for axis, old in (("width", iw), ("height", ih)):
                inside = view.get(axis) or old or outer[axis]
                outside = inside + max(0, outer[axis] - (old or outer[axis]))
                fitted[axis] = max(inside, min(outside, screen.get(axis, outside)))
            add("display.outer", outer, fitted, "plausible", custom)
        else:
            add("display.outer", outer, outer, "bit_exact", captured)
    for name, values in (("color_gamut", ("srgb", "p3")), ("dynamic_range", ("standard", "high"))):
        if (got := v("display", name)) in values:
            add(f"display.{name}", got, got, "bit_exact", captured)
    if (kind := v("display", "orientation")) in ORIENTATIONS:
        angle = _int(v("display", "orientation_angle"))
        natural = 0 if angle is None else angle  # the type's own angle on its device: 0 for its primary orientation
        why = captured if angle is not None else "angle not captured (collector 1.3.0): 0, the type's primary angle"
        direction = kind
        if resized:
            tall = screen["height"] > screen["width"]
            if tall != kind.startswith("portrait"):
                direction = "portrait-primary" if tall else "landscape-primary"
                natural, why = (90 if ios and not tall else 0), custom
        add("display.orientation", {"type": kind, "angle": angle}, {"type": direction, "angle": natural},
            "bit_exact" if direction == kind else "plausible", why)  # fmt: skip
    safe = v("display", "safe_area")
    cover = _insets(safe.get("cover")) if isinstance(safe, dict) else None
    if cover:
        display_doc = docs.get("display") or doc
        auto = _insets(safe.get("auto")) if isinstance(safe, dict) else None
        if _collector_tuple(display_doc) >= SAFE_AREA_AUTO_SINCE:
            if auto:
                add("display.safe_area", safe, {"auto": auto, "cover": cover}, "bit_exact", captured)
        else:  # auto not measured: no captured auto requested
            add(
                "display.safe_area",
                safe,
                {"auto": list(SAFE_AREA_AUTO_UNMEASURED), "cover": cover},
                "plausible",
                SAFE_AREA_AUTO_OLD,
            )
    apis = v("capabilities", "apis") or {}
    points = v("browser", "max_touch_points")
    platform_rule = {
        "touch_event": isinstance(points, int) and points > 0,  # WebKit's ENABLE_TOUCH_EVENTS: iOS, never the Mac
        "gesture_event": True,  # IOS_GESTURE_EVENTS and MAC_GESTURE_EVENTS
        "gesture_handlers": ios,  # ongesture* are declared for IOS_GESTURE_EVENTS only
        "orientation_event": ios,  # ORIENTATION_EVENTS: iOS only
        "device_orientation": True,  # ENABLE_DEVICE_ORIENTATION: every Cocoa port
        "device_motion": True,
        "orientation_permission": ios,  # DeviceOrientationPermissionAPIEnabled: iOS
        "compass_heading": ios,  # DeviceOrientationEvent.idl: the IOS_FAMILY shape
    }
    for k in DEVICE_APIS:
        got = apis.get(k)
        known = isinstance(got, bool)
        why = captured if known else f"not captured (collector 1.3.0): {'iOS' if ios else 'macOS'} Safari's"
        add(f"capabilities.apis.{k}", got if known else None, got if known else platform_rule[k],
            "bit_exact" if known else "class", why)  # fmt: skip
    # Safari's API set, Safari 18+ as WebKit's own conditions and preferences give it: an iPhone has no
    # MediaSource, a tab on iOS no Notification or PushManager, only iOS parses -webkit-touch-callout, window.browser
    # is Safari's (a WKWebView browser such as Chrome on iOS has none)
    phone = ios and os_family != "ipados" and v("platform", "navigator_platform") in ("iPhone", "iPod", None)
    safari_rule = {
        "notifications": mac, "push": mac, "media_source": not phone, "managed_media_source": True,
        "web_page_namespace": v("browser", "family") == "safari", "gamepad": True, "speech_synthesis": True,
        "speech_recognition": True, "airplay": True, "video_presentation_mode": True, "ios_css": ios,
        "apple_pay": True, "payment_request": True, "picture_in_picture": True,
    }  # fmt: skip
    for k in SAFARI_APIS:
        got = apis.get(k)
        known = isinstance(got, bool)
        since = SAFARI_API_SINCE.get(k, "1.4.0")
        why = captured if known else f"not captured (collector {since}): {'iOS' if ios else 'macOS'} Safari's"
        add(f"capabilities.apis.{k}", got if known else None, got if known else safari_rule[k],
            "bit_exact" if known else "class", why)  # fmt: skip
    # Safari's platform surfaces: the capture where it has them, else the platform's
    plat, safari = ("ios", "iOS Safari's") if ios else ("mac", "macOS Safari's")
    if rtc := webrtc_lists(v("capabilities", "webrtc_codecs"), v("capabilities", "rtc_offer")):
        add("capabilities.webrtc_codecs", rtc, rtc, "bit_exact", captured)
    for name in ("video_codecs", "audio_codecs"):
        if isinstance(got := v("capabilities", name), dict) and got:
            add(f"capabilities.{name}", got, got, "bit_exact", f"{captured} (MediaSource.isTypeSupported)")
    add(
        "capabilities.eme",
        None,
        SAFARI_EME,
        "class",
        f"not captured: {safari} key systems (FairPlay Streaming, Clear Key)",
    )
    if (quota := _int(v("browser", "storage_quota_mb"))) and quota > 0:
        add("browser.storage_quota_mb", quota, quota, "bit_exact", f"{captured} (MiB)")
    languages = v("browser", "languages")
    if isinstance(languages, list) and languages and all(isinstance(x, str) for x in languages):
        add("browser.accept_language", None, safari_accept_language(languages), "plausible",
            f"not captured: {safari} header for the captured languages")  # fmt: skip
    add(
        "capabilities.media_device_kinds",
        None,
        ["audioinput", "videoinput"],
        "class",
        f"not captured: {safari} cameras and microphone, one of each kind until capture is granted",
    )
    add(
        "capabilities.permission_states",
        v("capabilities", "permissions"),
        permission_states(docs),
        "class",
        "Safari's state for a site the user has not decided on (the profile's permissions where it sets them)",
    )
    add("css.apple_keywords", None, apple_keywords(ios), "class", f"{safari} keywords (WebKit's Cocoa conditions)")
    add(
        "css.system_colors",
        None,
        APPLE_COLORS[plat],
        "plausible",
        f"not captured: {safari} defaults (Apple's published values)",
    )
    add(
        "fonts.system_font_sizes",
        None,
        APPLE_FONT_SIZES[plat],
        "plausible",
        f"not captured: {safari} defaults (Apple's text styles at the default content size)",
    )
    add("css.form_controls", None, APPLE_FORM[plat], "plausible", f"not captured: {safari} html.css and theme metrics")
    # the device's voices where Safari has speechSynthesis (0041) and its WebAuthn answers (0042)
    speech = apis.get("speech_synthesis")
    if speech if isinstance(speech, bool) else safari_rule["speech_synthesis"]:
        voices = v("capabilities", "speech_voices")
        if (got := safari_voices(voices)) is not None:
            add("capabilities.speech_voices", voices, got, "bit_exact", captured)
        else:
            add("capabilities.speech_voices", None, SAFARI_VOICES, "plausible",
                f"not captured (collector 1.4.0): the system voices {safari} lists in English, every one default "
                "(macOS 27.2 = iOS 18.7); recapture")  # fmt: skip
    w = v("capabilities", "webauthn")
    if isinstance(w, dict) and isinstance(w.get("uvpaa"), bool):
        caps = w.get("capabilities") if isinstance(w.get("capabilities"), dict) and w["capabilities"] else None
        want = {"uvpaa": w["uvpaa"], "conditional": w.get("conditional") is not False,
                "capabilities": caps or SAFARI_CAPABILITIES}  # fmt: skip
        why = captured if caps else f"{captured}; no client capabilities captured: WebKit's own without them"
        add("capabilities.webauthn", w, want, "bit_exact" if caps else "class", why)
    else:
        want = {"uvpaa": True, "conditional": True, "capabilities": SAFARI_CAPABILITIES}
        why = f"not captured (collector 1.4.0): {safari} (Face ID, Touch ID or a passcode; passkey autofill)"
        add("capabilities.webauthn", None, want, "class", why)
    return rows


def session_device(docs: dict[str, DeviceSnapshotDoc], env: dict[str, Any]) -> dict[str, Any]:
    """webkit_device with Safari's Accept-Language for the languages the session applies (its exit's, or the
    capture's), so the header and navigator.languages agree, and its voices' first (default) the session's."""
    out = webkit_device(docs, env)
    langs = env.get("languages")
    if out.get("accept_language") and isinstance(langs, list) and langs and all(isinstance(x, str) for x in langs):
        out["accept_language"] = safari_accept_language(langs)
    voices = env.get("speech_voices")
    first = voices[0] if isinstance(voices, list) and voices and isinstance(voices[0], dict) else {}
    if out.get("speech_voices") and isinstance(name := first.get("name"), str):  # the exit's
        out["speech_voices"] = exit_locale.voice_first(out["speech_voices"], name)
    if env.get("webgpu") == "disabled":  # the plan's WebGPU off: no adapter
        out.pop("webgpu", None)
    host = set(env.get("host_classes") or [])  # Device Lab: classes left to this host's engine (no parameter)
    for part, key in HOST_CLASS_KEYS.items():
        if part in host:
            out.pop(key, None)
    if "raster" in host:  # 0038's portable Skia off, 0086's coverage too: canvas on this host's own code paths
        out["host_raster"] = True
        out.pop("path_coverage", None)
    if env.get("font_render") == "system":  # this host's own text stack: not 0084's CoreText rules
        out.pop("coretext", None)
    if env.get("audio_input") == "none" and out.get("capture_devices"):  # no LDS microphone
        out["capture_devices"] = [d for d in out["capture_devices"] if d[0] != "microphone"]
    return out


# A WebKit session's device keys (engine_output) per Device Lab host class (environment.host_classes)
HOST_CLASS_KEYS = {"audio": "audio_dsp", "nan": "nan", "libm": "math_library"}


def _webkit_lists(doc: DeviceSnapshotDoc, keys: dict[str, Any]) -> dict[str, set[str]]:
    """Prefer the collector's direct lists. Interfaces also supplies prototype members and global constructors."""
    lists = {
        k: {n for n in names if isinstance(n, str)} for k, names in keys.items() if isinstance(names, list) and names
    }
    packed = doc.value("browser", "interfaces")
    if not isinstance(packed, dict):
        return lists
    limit = 4 << 20
    try:
        if isinstance(data := packed.get("gzip"), str) and len(data) <= limit:
            decoder = zlib.decompressobj(31)
            raw = decoder.decompress(base64.b64decode(data, validate=True), limit)
            if not decoder.eof:
                return lists
            interfaces = json.loads(raw)
        elif isinstance(data := packed.get("text"), str) and len(data) <= limit:
            interfaces = json.loads(data)
        else:
            interfaces = packed
    except (ValueError, zlib.error, RecursionError):
        return lists
    if not isinstance(interfaces, dict):
        return lists
    targets = {"globalThis": "window", "Navigator": "navigator", "Document": "document", "HTMLElement": "html_element"}
    constructors = set()
    for name, row in interfaces.items():
        if not isinstance(name, str) or not isinstance(row, list) or len(row) != 3:
            continue
        if not all(isinstance(v, str) for v in row):
            continue
        constructors.add(name)
        target = targets.get(name, name)
        members = row[1] if name in ("globalThis", "ApplePaySession", "Iterator", "Symbol") else row[2]
        lists.setdefault(target, {k.rstrip("():=") for k in members.split()})
        if name == "globalThis":
            descriptors = set(members.split())
            if descriptors & {"browser", "browser:", "browser="}:
                lists["window.readonly"] = {"browser"} if "browser=" not in descriptors else set()
                lists["window.getters"] = {"browser"} if "browser:" in descriptors else set()
        if name == "MediaSource":
            lists["MediaSource.static"] = {k.rstrip("():=") for k in row[1].split()}
        if name == "Iterator":
            lists["Iterator.prototype"] = {k.rstrip("():=") for k in row[2].split()}
    if "window" not in lists and constructors:
        # A table without the window's own row only gives positive evidence for the constructors it contains.
        lists["constructors"] = constructors
    return lists


def _safari_version(doc: DeviceSnapshotDoc) -> tuple[int, int]:
    """Use Safari's release, or the OS release for an iOS browser with an unrelated major version; (0, 0): not told."""
    ua = str(doc.value("platform", "user_agent") or "")
    if doc.value("browser", "family") == "safari":
        version = doc.value("browser", "version")
        prefix = r"\bVersion/"
    elif doc.value("platform", "os_family") in ("ios", "ipados"):
        version = doc.value("platform", "os_version")
        prefix = r"\bOS "
        if "Macintosh" in ua and str(version or "10").startswith("10"):
            # The desktop-class user agent has a frozen system (10.15.7), in the capture's os_version too: iPadOS as
            # far as its window tells, 27.3 (DisposableStack), the releases before it down to 26.2 (Navigation), or
            # one of which nothing is known
            keys = doc.value("capabilities", "global_keys")
            names = keys.get("window") if isinstance(keys, dict) else None
            if not isinstance(names, list) or "Navigation" not in names:
                return (0, 0)
            return (27, 3) if "DisposableStack" in names else (27, 2)
    else:
        return (0, 0)
    number = r"(\d{1,3})(?:[._](\d+))?(?=[._\s]|$)"
    match = re.match(number, str(version)) or re.search(prefix + number, ua)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)


def webkit_device(docs: dict[str, DeviceSnapshotDoc], env: dict[str, Any] | None = None) -> dict[str, Any]:
    """webkit.run's `device` for the device's snapshot (lds.runtime.webkit.device_env, device_switches): its window
    (inner and outer size), available screen, color gamut, dynamic range, orientation, safe area, a phone's viewport and
    Safari's event surface (device_plan's values)."""
    doc = _source(docs)
    want = {p: requested for _a, p, _s, requested, _k, _acc, _why in device_plan(docs, env)}
    out: dict[str, Any] = {}
    if doc and doc.value("platform", "os_family") in ("macos", "ios", "ipados"):
        out["apple_ice"] = True
        gpu_doc = docs.get("gpu") or doc
        adapter = gpu_doc.value("gpu", "webgpu.adapter")
        renderer = gpu_doc.value("gpu", "webgl.unmasked_renderer")
        vendor = gpu_doc.value("gpu", "webgl.unmasked_vendor")
        if isinstance(adapter, dict) or isinstance(renderer, str) or isinstance(vendor, str):
            out["gpu_identity"] = {
                "mode": "device",
                "webgpu": {
                    k: adapter[k]
                    for k in ("vendor", "architecture")
                    if isinstance(adapter, dict) and isinstance(adapter.get(k), str)
                },
                "unmasked_renderer": renderer if isinstance(renderer, str) else "",
                "unmasked_vendor": vendor if isinstance(vendor, str) else "",
            }
        out["safari_rtc"] = True
        if rtc := want.get("capabilities.webrtc_codecs"):
            out["webrtc_codecs"] = rtc
    iw, ih = (_int(doc.value("display", f"inner_{d}")) if doc else None for d in ("width", "height"))
    if view := (env or {}).get("viewport"):
        iw, ih = view["width"], view["height"]
    if iw and ih:
        outer = want.get("display.outer") or {"width": iw, "height": ih}
        out["window"] = {"inner": {"width": iw, "height": ih}, "outer": outer}
    for p, key in (("display.avail", "avail"), ("display.color_gamut", "color_gamut"),
                   ("display.dynamic_range", "dynamic_range"), ("display.orientation", "orientation"),
                   ("display.safe_area", "safe_area")):  # fmt: skip
        if p in want:
            out[key] = want[p]
    if doc is not None and doc.value("platform", "mobile") is True:
        out["mobile"] = True
    api = {k: want.get(f"capabilities.apis.{k}") for k in DEVICE_APIS}
    if api["touch_event"] is not None:
        out["touch_events"] = api["touch_event"]
    if api["gesture_event"]:
        out["gesture_events"] = "ios" if api["gesture_handlers"] else "mac"
    if api["orientation_event"]:
        out["orientation_events"] = True
    if api["device_orientation"]:
        out["device_orientation"] = "ios" if api["orientation_permission"] else "w3c"
    safari = {k: want.get(f"capabilities.apis.{k}") for k in SAFARI_APIS}
    for k in ("notifications", "push", "speech_recognition", "managed_media_source"):  # stock preferences
        if isinstance(safari[k], bool):
            out[k] = safari[k]
    if safari["media_source"] is False:
        out["media_source"] = "managed"  # 0029
    for k in ("web_page_namespace", "airplay", "video_presentation_mode", "gamepad", "speech_synthesis", "ios_css",
              "picture_in_picture"):  # fmt: skip
        if safari[k]:
            out[k] = True
    # WebGPU (the build feature webgpu, device_switches) where the device had an adapter; not captured: navigator.gpu
    adapter = (docs.get("gpu") or doc).value("gpu", "webgpu.available") if doc else None
    navigator_gpu = ((doc.value("capabilities", "apis") if doc else None) or {}).get("gpu_webgpu") is True
    if adapter if isinstance(adapter, bool) else navigator_gpu:
        out["webgpu"] = True
    keys = (docs.get("capabilities") or doc).value("capabilities", "global_keys") if doc else None
    names = keys.get("window") if isinstance(keys, dict) else None
    lists = _webkit_lists(docs.get("browser") or doc, keys if isinstance(keys, dict) else {}) if doc else {}
    present: dict[str, bool] = {}
    # A preference may control several related names. Consult the first measured
    # surface for it, preferring direct key lists over a prototype fallback.
    sources: dict[str, str] = {}
    for obj, name, switch in webkit.KEY_FEATURES:
        if obj in lists and sources.setdefault(switch, obj) == obj:
            present[switch] = present.get(switch, False) or name in lists[obj]
        elif obj == "window" and name in lists.get("constructors", ()):
            present[switch] = True
    if present:
        out["key_features"] = present
    if "MediaSource" in present:
        if present["MediaSource"]:
            out.pop("media_source", None)
        else:
            out["media_source"] = "managed"
    if isinstance(names, list) and "__gCrWeb" in names:  # Chrome for iOS's page-world scripts (0051), as captured
        ids = [n.removeprefix("_injected_") for n in names if isinstance(n, str) and n.startswith("_injected_")]
        out["crios_scripts"] = sorted(ids, key=lambda i: (i != "gcrweb", i != "setup_frame", i))  # gcrweb first
    if "EnvironmentNamespace" in present:
        out["web_page_namespace"] = present["EnvironmentNamespace"]
    if "EnvironmentTouch" in present:
        out["touch_events"] = present["EnvironmentTouch"]
    if "EnvironmentGestureHandlers" in present:
        out["gesture_events"] = "ios" if present["EnvironmentGestureHandlers"] else "mac"
    if present.get("EnvironmentApplePay", safari["apple_pay"]):  # 0043: canMakePayments() as captured, else true
        answers = (docs.get("capabilities") or doc).value("capabilities", "answers") if doc else None
        can_pay = (answers or {}).get("apple_pay.can_make_payments")
        out["apple_pay"] = "cannot-pay" if can_pay is False else "can-pay"
    os_family = doc.value("platform", "os_family") if doc else None
    plat = "ios" if os_family in ("ios", "ipados") else "mac" if os_family == "macos" else None
    if plat is None:
        return out
    if doc is not None and doc.value("browser", "engine") == "webkit":
        version = _safari_version(doc)
        # Limit the release proxy to the captured global. A partial prototype
        # table can select a switch without also changing unrelated behavior.
        modern = version >= (27, 3)
        if "window" in lists:
            modern = "DisposableStack" in lists["window"]
        elif "DisposableStack" in lists.get("constructors", ()):
            modern = True
        if version >= (26, 2) or (modern and version == (0, 0)):
            out["partitioned_cookies"] = True
            out["external_texture"] = True
        if modern:
            out["safari27"] = plat
        if wasm := wasm_preferences((docs.get("cpu") or doc).value("cpu", "wasm_features")):
            out["wasm_features"] = wasm
        offer = (docs.get("capabilities") or doc).value("capabilities", "rtc_offer")
        lines = offer.get("sdp") if isinstance(offer, dict) else None
        out["rtc_reference_time"] = (
            any(str(line).endswith(" rrtr") for line in lines)
            if isinstance(lines, list) and lines
            else version >= (27, 0) and not modern
        )
        if version >= (27, 0) or modern:
            surface_doc = docs.get("capabilities") or doc
            wheel = surface_doc.value("capabilities", "wheel")
            if isinstance(wheel, dict) and isinstance(wheel.get("direction_inverted_from_device"), bool):
                out["natural_scroll"] = wheel["direction_inverted_from_device"]
            colors = surface_doc.value("capabilities", "apple_system_colors")
            if isinstance(colors, dict):
                out["focus_colors"] = {
                    scheme: palette["-webkit-focus-ring-color"]
                    for scheme, palette in colors.items()
                    if isinstance(palette, dict) and "-webkit-focus-ring-color" in palette
                }
            # A fallback set of constructor names cannot rule out a lowercase Window attribute.
            window = lists.get("window", set())
            if (isinstance(names, list) and names) or "document" in window:
                out["declarative_push"] = "pushManager" in window
            navigator = doc.value("platform", "navigator_platform")
            ua = str(doc.value("platform", "user_agent") or "")
            tablet = os_family == "ipados" or navigator in ("iPad", "MacIntel") or "iPad" in ua
            out["safari_platform"] = "mac" if plat == "mac" else "ipad" if tablet else "iphone"
        if version >= (27, 2) or modern:
            out["safari272"] = plat
            gpu_doc = docs.get("gpu") or doc
            extra = gpu_doc.value("gpu", "extra_parameters")
            if isinstance(extra, dict) and extra.get("UNIFORM_BUFFER_OFFSET_ALIGNMENT") in (16, 32, 64, 128, 256):
                out["gpu_uniform_alignment"] = int(extra["UNIFORM_BUFFER_OFFSET_ALIGNMENT"])
            params = gpu_doc.value("gpu", "webgl.extension_parameters")
            if isinstance(params, dict):
                points = params.get(
                    "webgl2.core.ALIASED_POINT_SIZE_RANGE", params.get("webgl.core.ALIASED_POINT_SIZE_RANGE")
                )
                bias = params.get("webgl2.core.MAX_TEXTURE_LOD_BIAS")
                if (
                    isinstance(points, list)
                    and len(points) == 2
                    and isinstance(points[1], int)
                    and 1 <= points[1] <= 1024
                ):
                    out["gpu_point_size"] = points[1]
                if isinstance(bias, int) and 2 <= bias <= 126:
                    out["gpu_lod_bias"] = bias
            wgsl = gpu_doc.value("gpu", "webgpu.wgsl_features")
            if isinstance(wgsl, list):
                out["wgsl_subgroups"] = "subgroup_id" in wgsl and "subgroup_uniformity" in wgsl
    video = want.get("capabilities.video_codecs") or {}
    audio = want.get("capabilities.audio_codecs") or {}
    mixed = (docs.get("capabilities") or doc).value("capabilities", "media_type_answers") if doc else None
    answered = media_type_answers(mixed)
    if video or audio or answered:  # 0033
        out["media_types"] = media_types(video, audio, plat, answered)
    out["media_encode_types"] = recorder_types(answered)
    if sourced := media_source_types(video, audio, answered):  # 0104
        out["media_source_types"] = sourced
    out["eme"] = "fairplay"  # 0034
    out["storage_api"] = True  # navigator.storage: the stock StorageAPI preferences, on in Safari
    out["audio_gesture"] = True  # an AudioContext waits for a user gesture, as on the captured Apple devices
    out["hls"] = True  # Safari plays HLS itself: WebKitGTK's own switch (WEBKIT_GST_ENABLE_HLS_SUPPORT), hlsdemux2
    if quota := want.get("browser.storage_quota_mb"):  # 0035
        out["storage_quota"] = int(quota) * 1048576
    if header := want.get("browser.accept_language"):
        out["accept_language"] = header
    out["apple_css"] = out["render_theme"] = plat  # 0036, 0037
    out["raster"] = "apple"  # 0038
    # 0039: the device's own cameras and microphones where the capture named them, else Safari's usual ones
    system = "ios" if plat == "ios" else "macos"  # a camera the capture measured no facing of: its Apple name's
    own = [("camera", d["label"], d.get("facing") or apple_names.facing(d["label"], system) or "")
           for d in captured_devices(doc, "videoinput")]  # fmt: skip
    own += [("microphone", d["label"], "") for d in captured_devices(doc, "audioinput")]
    if own:  # 0059: its speakers; WebKit makes the "Default - <first>" entry itself (MediaDevices.cpp), as Safari
        own += [("speaker", d["label"], "") for d in captured_devices(doc, "audiooutput")]
    out["capture_devices"] = own[:16] or CAPTURE_DEVICES[plat]
    # 0075: the microphones' and speakers' groupId classes (collector 1.11.5), by label
    groups = {d["label"]: d["group"] for k in ("audioinput", "audiooutput") for d in captured_devices(doc, k)
              if isinstance(d.get("group"), int) and not isinstance(d["group"], bool)}  # fmt: skip
    if own and groups:
        out["capture_groups"] = groups
    # 0062: each captured camera's modes, white balance, torch and mounting (capture page 6), in the cameras' order
    cams, first = (doc.value("capabilities", n) for n in ("camera_modes", "camera_default")) if doc else (None, None)
    modes = camera_modes(cams, doc.value("platform", "os_family"), first) if doc else {}
    if modes and not own:  # a snapshot without the device list (collector 1.0, imported before portability took the
        # run's media part for it): its cameras by the names its modes keep, Safari's usual microphone
        out["capture_devices"] = [*(("camera", n, apple_names.facing(n, system) or "") for n in modes),
                                  *(d for d in CAPTURE_DEVICES[plat] if d[0] != "camera")]  # fmt: skip
    if modes:
        out["camera_modes"] = [modes.get(d[1]) for d in out["capture_devices"] if d[0] == "camera"]
    # 0079: each captured camera's controls (zoom, focus distance, white balance, torch, blur, power efficiency)
    controls = camera_controls(cams, first) if doc else {}
    if controls:
        out["camera_controls"] = [controls.get(d[1]) for d in out["capture_devices"] if d[0] == "camera"]
    if (voices := want.get("capabilities.speech_voices")) is not None:  # 0041
        out["speech_voices"] = voices
    if w := want.get("capabilities.webauthn"):  # 0042: LDS Chromium 0048's document; hybrid: an Apple device's radio
        hybrid = w["capabilities"].get("hybridTransport")
        # The main WebAuthn observation excludes extensions. The separate quirks observation lists supported ones.
        quirks = (docs.get("capabilities") or doc).value("capabilities", "quirks") if doc else None
        extensions = quirks.get("webauthn_extensions") if isinstance(quirks, dict) else None
        if not isinstance(extensions, list):
            extensions = ["extension:largeBlob", "extension:prf"] if out.get("safari27") else []
        caps = dict(w["capabilities"])
        for name in extensions:
            if len(caps) < 32 and isinstance(name, str) and re.fullmatch(r"extension:[a-zA-Z0-9_.-]{1,54}", name):
                caps[name] = True
        out["webauthn"] = {
            "uvpaa": w["uvpaa"],
            "conditional": w["conditional"],
            "hybrid": hybrid if isinstance(hybrid, bool) else True,
            "capabilities": caps,
        }
    return {**out, **engine_output(docs)}


# The capture page's cpu.math inputs where glibc (WebKitGTK's Math here) and CORE-MATH (correctly rounded: the LDS
# math library "cr", native/webkit 0028) differ; on its other inputs both give the same doubles (computed with
# CORE-MATH a3fe413 and Ubuntu 26.04's glibc).
MATH_GLIBC = {"cbrt": 4.641588833612778, "expm1": 1.718281828459045}
MATH_CR = {"cbrt": 4.641588833612779, "expm1": 1.7182818284590453}
# CORE-MATH's results on every cpu.math input of the capture page but Math.hypot (the C library's), as an LDS WebKitGTK
# 2.54.3 session showed them: the class only where the device's captured Math is all of them
MATH_CR_ALL = {
    "acos": 1.4473588658278522, "acosh": 709.889355822726, "asin": 0.12343746096704435, "asinh": 0.881373587019543,
    "atan": 0.4636476090008061, "atan2": 2.1112158270654806, "atanh": 0.5493061443340549, **MATH_CR,
    "cos": -0.8390715290095377, "cosh": 1.5430806348152437, "exp": 2.718281828459045, "log": 1.9459101490553132,
    "log10": 0.8450980400142568, "log1p": 2.3978952727983707, "log2": 2.807354922057604, "pow": 1.9275814160560206e-50,
    "sin": 0.8178819121159085, "sinh": 1.1752011936438014, "tan": -1.4214488238747245, "tanh": 0.7615941559557649,
}  # fmt: skip
# Apple's libm is not correctly rounded everywhere: its two other values, the same on every iPhone and Mac (Safari 27.2
# and 27.3, Chrome on iOS), which lds-math/libapple.so computes its way (native/webkit/math/apple.c)
MATH_APPLE_ALL = {**MATH_CR_ALL, "atan": 0.46364760900080615, "tan": -1.4214488238747243}
ARM_NAN = 127  # cpu.nan_sign of ARM's default NaN (x86: 255)


def _math_library(math: Any, arm: bool) -> str | None:
    """The LDS math library for a device's captured cpu.math: Apple's own on Apple silicon (`arm`), else "cr", unless
    glibc's own values match it better; None for glibc (stock)."""
    if isinstance(math, dict):
        cr = sum(math.get(k) == v for k, v in MATH_CR.items())
        if sum(math.get(k) == v for k, v in MATH_GLIBC.items()) > cr:
            return None
    return webkit.APPLE_MATH if arm else webkit.MATH_LIBRARY  # not captured: the class of its processor


def wasm_preferences(captured: Any) -> dict[str, bool]:
    """WebKit's WebAssembly preferences (webkit.WASM_PREFERENCES) as the device's cpu.wasm_features answers them."""
    if not isinstance(captured, dict):
        return {}
    features, names = captured.get("features") or {}, captured.get("names") or {}
    out = {
        preference: features[name]
        for name, preference in (
            ("memory64", "WasmMemory64"),
            ("multi_memory", "WasmMultiMemory"),
            ("relaxed_simd", "WasmRelaxedSIMD"),
        )
        if isinstance(features.get(name), bool)
    }
    if isinstance(memory := names.get("WebAssembly.Memory.prototype"), list) and memory:
        out["WasmJSTypes"] = "type" in memory
    return out


# the prefix feature each Safari's fingerprinting protection needs: a Mac's (0087, the screen as the viewport) and an
# iPhone's (0103, iOS's own fixed screen sizes, WebPageIOS.mm)
PROTECTION_FEATURE = {"mac": "fingerprinting_protections", "ios": "fingerprinting_protections_ios"}


def safari_protection(docs: dict[str, DeviceSnapshotDoc]) -> str:
    """Which Safari ("mac", "ios") had its advanced fingerprinting protection on when captured, "" for none: the
    capture's known-answer canvas or audio probe read back changed values (noise.browser_noise). Safari 26+ has it on
    for all browsing by default, on a Mac and on an iPhone; with it
    a Mac's screen is the viewport, an iPhone's one of iOS's fixed sizes (0103)."""
    doc = _source(docs)
    canvas, audio = docs.get("render") or doc, docs.get("audio") or doc
    kind = {"macos": "mac", "ios": "ios"}.get(str(doc.value("platform", "os_family"))) if doc else None
    if not kind or doc is None or doc.value("browser", "engine") != "webkit":
        return ""
    noised = any(surface in noise.browser_noise(d) for surface, d in (("canvas", canvas), ("audio", audio)) if d)
    return kind if noised else ""


# Safari 27.3's media_grid on a Mac, for a capture that has none of its own. iPhones and iPads give the same answers
# to the older questions but one: their HEVC is never smooth (every capture of 27.2, of Safari and of Chrome).
SAFARI_GRID = {
    **dict.fromkeys((f"decode/{p}" for p in ("h264", "h264_10", "hevc", "hevc_10", "hevc_422", "dovi")), "E" * 8),
    "decode/vp8": "SssSssSS",
    **dict.fromkeys(("decode/av1", "decode/av1_10"), "E--E----"),
    "decode/av1_high": "-" * 8,
    **dict.fromkeys(("encode_webrtc/h264", "encode_webrtc/hevc"), "E" * 8),
    **dict.fromkeys((f"encode_webrtc/{p}" for p in ("vp8", "vp9", "av1")), "s" * 8),
}
# capabilities.media_decoding's five files: their row in the grid
DECODED_FILES = {"avc1": "h264", "vp8": "vp8", "vp09": "vp9", "av01": "av1", "hvc1": "hevc"}


def safari_media_grid(docs: dict[str, DeviceSnapshotDoc]) -> dict[str, str]:
    """LDS_MEDIA_GRID (0123): the device's MediaCapabilities answers, captured or Safari's by the kind of device."""
    doc = docs.get("capabilities") or _source(docs)
    system = docs.get("platform") or _source(docs)
    if doc is None or system is None:
        return {}
    captured = media_grid(doc.value("capabilities", "media_grid"), (*GRID_PROFILES, "dovi"))
    grid = {k: v for k, v in captured.items() if k.startswith(("decode/", "encode_webrtc/"))}
    if not grid and _safari_version(system) >= (17, 0):
        grid = dict(SAFARI_GRID)
        if system.value("platform", "os_family") != "macos":
            grid |= {k: v.replace("E", "e") for k, v in grid.items() if k.startswith("decode/hevc")}
    files = doc.value("capabilities", "media_decoding")
    for name, answer in files.items() if isinstance(files, dict) else ():
        codec = re.search(r'codecs="(\w+)', str(name))
        if codec and codec[1] in DECODED_FILES and isinstance(answer, dict):
            smooth, efficient = answer.get("smooth"), answer.get("power_efficient")
            cell = "E" if smooth and efficient else "S" if smooth else "e" if efficient else "s"
            # one size was asked: 1920x1080 at 30 stands for every size
            grid[f"file/{DECODED_FILES[codec[1]]}"] = (cell if answer.get("supported") else "-") * 8
    return grid


def engine_output(docs: dict[str, DeviceSnapshotDoc]) -> dict[str, Any]:
    """webkit.run `device` keys for an Apple device's engine output: ARM's default NaN where the
    device has it (captured cpu.nan_sign 127, or an Apple device not captured: Apple Silicon), Math from the LDS math
    library that matches its captured values, and vDSP's FFT layout."""
    doc = _source(docs)

    def v(cat: str, name: str) -> Any:
        d = docs.get(cat) or doc
        return d.value(cat, name) if d else None

    if v("platform", "os_family") not in ("ios", "ipados", "macos"):
        return {}
    ver = _safari_version(doc) if doc else (0, 0)
    if ver == (0, 0):  # not told: a current one
        ver = (27, 3)
    out: dict[str, Any] = {
        "audio_dsp": "apple",
        "path_coverage": "apple",  # 0086: CoreGraphics' path coverage
        "image_encoder": "safari",  # 0117: Safari PNG/JPEG containers
        "image_decoders": "heif,tiff" if ver >= (17, 0) else "tiff",  # 0119
        "media_requests": "safari",  # 0120: media element HTTP headers & initial 0-1 range probe
        "hyphenation": "safari",  # 0122: Safari's hyphenation dictionary set
    }
    if ver >= (15, 2):  # 0118: Safari 15.2+ Display P3 canvas colorSpace
        out["canvas_color_space"] = True
    out["webrtc_h265"] = ver >= (15, 0)
    out["webrtc_vp9_profile2"] = ver >= (17, 0)
    if ver >= (17, 0):  # 0123: Safari 17+ MediaCapabilities, WebCodecs, VP9 Profile 2
        out["media_capabilities"] = "safari"
    if grid := safari_media_grid(docs):  # 0123: the device's MediaCapabilities answers
        out["media_grid"] = grid
    if (family := v("platform", "os_family")) in ("macos", "ios", "ipados"):  # 0084, 0183: CoreText's text rules
        out["coretext"] = "mac" if family == "macos" else "ios"
    if afp := safari_protection(docs):  # 0087, 0103: Safari's own fingerprinting protection, which the capture shows
        out["fingerprinting_protections"] = True if afp == "mac" else afp
    nan = v("cpu", "nan_sign")
    instruction_set = v("cpu", "instruction_set")
    if isinstance(instruction_set, dict) and isinstance(instruction_set.get("nan"), list):
        bits = instruction_set["nan"]
        if bits and bits[0] in ("7fc00000", "ffc00000"):
            nan = int(bits[0][:2], 16)
    if nan == ARM_NAN or nan is None:
        out["nan"] = "arm"
    if lib := _math_library(v("cpu", "math"), out.get("nan") == "arm"):
        out["math_library"] = lib
    if isinstance(units := v("display", "viewport_units"), dict):  # 0242: a phone browser's bars, shown
        small, large = units.get("svh") or 0, units.get("lvh") or 0
        width, height = _int(v("display", "inner_width")), _int(v("display", "inner_height"))
        if (
            width and height and large > small > 0
        ):  # the bars' CSS px at the layout width (innerWidth is less, zoomed in)
            out["large_viewport"] = [round(width * small / height), large - small]
    depth = (v("cpu", "js_engine") or {}).get("recursion_depth") if isinstance(v("cpu", "js_engine"), dict) else None
    if isinstance(depth, int) and depth > 0:  # an iPhone's JS stack is a fifth of a Mac's (9271 frames, not 53232)
        out["js_stack_bytes"] = (depth + JSC_RESERVED_FRAMES) * JSC_FRAME_BYTES
    return out


# JSC's stack (its option maxPerThreadStackUsage) for the capture page's recursion probe: measured on the LDS
# WebKitGTK 2.54.3 (x86-64), depth = bytes / 96 - 1386 (the reserved zone); the default 5 MB gives 53227 there and
# 53232 on a Mac (ARM64): the same frames, so a device's depth gives its stack. The LDS WebKit for Windows
# (clang-cl) reserves 4 frames fewer: 53231 at 5 MB, 9275 where Linux gives 9271.
JSC_FRAME_BYTES = 96
JSC_RESERVED_FRAMES = 1382 if sys.platform == "win32" else 1386


NAN_NOTE = (
    "JSC_ldsCanonicalNaNStores of the LDS WebKitGTK (native/webkit 0027): ARM's default NaN in every float typed array "
    "and DataView store; a NaN the script negates is stored positive (ARM keeps its sign); WebAssembly's own float "
    "arithmetic keeps x86's NaN"
)
MATH_NOTE = (
    "JSC_ldsMathLibrary=cr of the LDS WebKitGTK (native/webkit 0028): Math from CORE-MATH's correctly rounded "
    "functions ({}); Math.hypot stays the C library's"
)
APPLE_MATH_NOTE = (
    "JSC_ldsMathLibrary=apple of the LDS WebKitGTK (native/webkit 0028, 0180): Math.hypot, tan, acos, atan, acosh, "
    "asinh and atanh as Apple silicon computes them, the others from CORE-MATH's correctly rounded functions ({}); "
    "sin, cos, asin, atan2 and cbrt differ from Apple's in the last bit on a few inputs"
)
CORETEXT_NOTE = (
    "LDS_CORETEXT of the LDS WebKitGTK (native/webkit 0084, 0183): CoreText's text rules over the profile's font set "
    "(advances in floating point, Apple Color Emoji's tracked advance, box and metrics, Safari's ascent rules, exact "
    "glyph boxes, macOS 27.2's cascade lists for fallback); plausible: CoreText's rasteriser and its hidden faces "
    "(.SF, .PingFang UI) do not run here, nor does PingFang (hvgl outlines) where this host cannot draw it"
)
# The engine-output rows 0084's rules change (a Mac's Safari): compared with the device's, INFO where they differ
CORETEXT_ROWS = ("render.text_scripts", "render.text_metrics", "render.emoji_metrics", "render.dom_rects")
PATH_NOTE = (
    "LDS_PATH_COVERAGE=apple of the LDS WebKitGTK (native/webkit 0086): an anti-aliased path's pixels as CoreGraphics "
    "fills them (exact area coverage of the path flattened into lines, fitted to macOS 27.2: a 2x2 arc as "
    "Safari's); plausible: gradients, blending, images and even-odd or self-crossing paths stay Skia's"
)
DSP_NOTE = (
    "LDS_AUDIO_DSP=apple of the LDS WebKitGTK (native/webkit 0026, 0090): the convolver and HRTF in vDSP's packed FFT "
    "layout, Apple's float libm and Apple Silicon's fused multiply-adds in the compressor, oscillator and analyser, "
    "as on Safari; the transform (GStreamer's, not Accelerate's) and the vector math stay this host's, so the output "
    "is Apple-shaped, not the device's"
)
VDSP_NOTE = (
    "LDS_AUDIO_DSP=apple of the LDS WebKitGTK (native/webkit 0026, 0090, 0108): Accelerate's FFT as an M4 or later "
    "computes it (vDSP_fft_zrip, 32-32768 points) and vDSP_vdbcon, macOS's cos and hypot in the analyser, "
    "Apple's float libm and fused multiply-adds, as on Safari; the vector math (convolver, biquad) stays this host's, "
    "so the output is Apple-shaped, not the device's"
)


def host_classes(env: dict[str, Any]) -> list[str]:
    """The profile's classes left to this host (environment.host_classes), and "text" for this host's own text stack
    (font_render system), which 0084's CoreText rules leave alone."""
    return [*(env.get("host_classes") or ()), *(["text"] if env.get("font_render") == "system" else [])]


def engine_output_patches(
    docs: dict[str, DeviceSnapshotDoc], features: Collection[str], host_classes: Collection[str] = ()
) -> dict[str, tuple[str, Any, str]]:
    """The engine-output rows (resolve.COMPARED) a WebKit session's patches change for this device, where the prefix
    has them: parameter -> (mechanism, accuracy, reason). The plan (resolve._Builder.webkit) and the report agree;
    `host_classes`: the profile's classes left to this host (environment.host_classes), which no patch changes."""
    device, out = engine_output(docs), {}
    for part in host_classes:
        device.pop(HOST_CLASS_KEYS.get(part, ""), None)
    if device.get("nan") == "arm" and "nan_canonical" in features:
        out["cpu.nan_sign"] = (PATCHED, "class", NAN_NOTE)
    if device.get("math_library") and "math_library" in features:
        doc = _source(docs)
        math = doc.value("cpu", "math") if doc else None
        apple = device["math_library"] == webkit.APPLE_MATH and "math_library_apple" in features
        known = MATH_APPLE_ALL if apple else MATH_CR_ALL
        exact = isinstance(math, dict) and all(math.get(k) == v for k, v in known.items())
        how = ("the device's captured values on the capture's inputs" if exact
               else "other values than the device's captured ones on some inputs" if isinstance(math, dict)
               else "the device's values were not captured: collector 1.1.0")  # fmt: skip
        note = (APPLE_MATH_NOTE if apple else MATH_NOTE).format(how)
        out["cpu.math"] = (PATCHED, "class" if exact else "plausible", note)
    if device.get("audio_dsp") == "apple" and "audio_dsp_apple" in features:
        note = VDSP_NOTE if "audio_vdsp_apple" in features else DSP_NOTE  # 0108: Accelerate's FFT and vdbcon
        out["audio.offline_render_hash"] = (PATCHED, "plausible", note)
    coretext = {"mac": "coretext_text", "ios": "coretext_ios"}.get(str(device.get("coretext")))
    if coretext in features and "text" not in host_classes:
        out.update(dict.fromkeys(CORETEXT_ROWS, (PATCHED, "plausible", CORETEXT_NOTE)))
    if device.get("path_coverage") == "apple" and "path_coverage_apple" in features and "raster" not in host_classes:
        out["render.canvas_geometry"] = (PATCHED, "plausible", PATH_NOTE)
    afp = device.get("fingerprinting_protections")
    if afp and PROTECTION_FEATURE["mac" if afp is True else afp] in features:
        out.update(dict.fromkeys(BROWSER_NOISE, (PATCHED, "class", SAFARI_PROTECTION)))
    return out


def webkit_expectations(docs: dict[str, DeviceSnapshotDoc]) -> dict[str, Any]:
    """The device's own values for the probe's parameters (None: not captured), read from its snapshot."""
    doc = _source(docs)

    def v(cat: str, name: str) -> Any:
        return doc.value(cat, name) if doc else None

    out: dict[str, Any] = {p: v(*p.split(".", 1)) for p in OBSERVED if p not in DEVICE_ROWS}
    for p, prefix in (("display.screen", "screen"), ("display.viewport", "inner")):
        size = {"width": v("display", f"{prefix}_width"), "height": v("display", f"{prefix}_height")}
        out[p] = size if any(x is not None for x in size.values()) else None
    out.update({row[1]: row[2] for row in device_plan(docs)})
    limits = merge_limits(v("gpu", "webgl.limits"), v("gpu", "webgl2.limits"))  # as the resolver plans them
    out.update({f"gpu.webgl.limits.{n}": limits.get(n) for n in LIMIT_NAMES})
    out["gpu.webgpu"] = v("gpu", "webgpu.available")
    out["gpu.webgpu.subgroup_sizes"] = gpu.subgroup_sizes(v("gpu", "webgpu.adapter"))
    gpu_limits = v("gpu", "webgpu.limits") if isinstance(v("gpu", "webgpu.limits"), dict) else {}
    out.update({f"gpu.webgpu.limits.{n}": gpu_limits.get(n) for n in WEBGPU_LIMITS})
    apis = v("capabilities", "apis") or {}
    out["apis"] = {k: apis.get(k) for k in _APIS if k in apis}
    return out


def probe_script(env: dict[str, Any]) -> str:
    """PROBE with its lists: the font candidates, the WebGL limits, the media types, key systems, keywords, colors
    and font keywords."""
    lists = {"__FONTS__": font_candidates(env), "__LIMITS__": LIMIT_NAMES, "__VIDEO_TYPES__": VIDEO_TYPES,
             "__AUDIO_TYPES__": AUDIO_TYPES, "__KEY_SYSTEMS__": KEY_SYSTEMS, "__CSS_KEYWORDS__": APPLE_KEYWORDS,
             "__COLORS__": sorted({c for t in APPLE_COLORS.values() for c in t}),
             "__FONT_KEYWORDS__": sorted({k for t in APPLE_FONT_SIZES.values() for k in t})}  # fmt: skip
    script = PROBE
    for name, value in lists.items():
        script = script.replace(name, json.dumps(value))
    return script


def font_candidates(env: dict[str, Any]) -> list[str]:
    """Families the probe looks for: the profile's set (and its aliases) and common host families it must hide."""
    fonts = env.get("fonts") or {}
    # not Safari's system font names (-apple-system), which name no family a device's probe lists (0084: they draw)
    names = [*fonts.get("families", []), *fonts.get("aliases", {})]
    return list(dict.fromkeys([*(f for f in names if f not in webkit.APPLE_SYSTEM_FAMILIES), *HOST_FONTS]))


def _unsupported(planned: ExpectedRow, seen: Any, key: str) -> ReportRow:
    """A planned row the WebKit session does not apply: the resolver's reason, or why the runner cannot."""
    return ReportRow(
        **planned.model_dump(exclude={"plan", "mechanism", "reason", "alternative", "accuracy"}),
        observed=seen,
        mechanism="UNSUPPORTED",
        result="UNSUPPORTED",
        reason=planned.reason if planned.plan == "UNSUPPORTED" else not_applied(key, planned.parameter),
        alternative=planned.alternative or ON_DEVICE,
    )


def _row(
    p: str,
    adapter: Adapter,
    device: Any,
    requested: Any,
    seen: Any,
    key: str,
    same: bool | None = None,
    features: frozenset[str] = frozenset(),
    acc: accuracy.Accuracy | None = None,
) -> ReportRow:
    """`requested`: what the resolver planned and the runner applies (None: nothing); `key`: its environment key, ""
    for the engine's own surface; `same`: whether the page shows what was requested (default: equal values); `acc`:
    the plan's accuracy where it is not the key's (a value derived from the device's platform, not captured).
    APPLIED: the page sees the requested value, or the engine's own value equals the device's (mechanism OWN);
    MISMATCH: requested, and the page shows another value; NOT_REQUESTED: the profile did not ask for it;
    UNSUPPORTED: the engine's own value differs and the backend has no mechanism for it."""
    row = ReportRow(
        adapter=adapter,
        parameter=p,
        source=device,
        requested=requested,
        observed=seen,
        mechanism=NONE,
        result="NOT_REQUESTED",
        reason="not requested by the profile: the WebKit engine's own value",
    )
    if requested is not None:
        how = applies(p, key, requested, features) or OWN  # _report routed the rest
        # a GPU identity the runner passes is the snapshot's strings (masked is WebKit's own "Apple GPU": OWN)
        acc = (acc if accuracy.working(how) else None) or accuracy.of(key, how, identity="device", parameter=p)
        if same is None:
            same = seen == requested
        if same:
            reason = plan_reason(key, how, parameter=p)
            return row.model_copy(update={"mechanism": how, "accuracy": acc, "result": "APPLIED", "reason": reason})
        why = "the WebKit engine shows another value than requested" + (f"; {NOTE[key]}" if key in NOTE else "")
        return row.model_copy(update={"mechanism": how, "accuracy": acc, "result": "MISMATCH", "reason": why})
    if key:
        return row
    if seen == device:
        acc = accuracy.of("", OWN, parameter=p)
        return row.model_copy(update={"mechanism": OWN, "accuracy": acc, "result": "APPLIED", "reason": OWN_REASON})
    why = ENGINE_REASON.get(p, "the WebKit engine's own value; the WebKit backend has no mechanism to change it")
    if p == "capabilities.apis.gpu_webgpu" and "webgpu" in features:  # the prefix has WebGPU, this device no adapter
        why = WEBGPU_OFF
    if p == "capabilities.apis.webrtc" and "webrtc" not in features:
        why = NO_WEBRTC
    return row.model_copy(
        update={"mechanism": "UNSUPPORTED", "result": "UNSUPPORTED", "reason": why, "alternative": ON_DEVICE}
    )


def _report(
    rows: list[ExpectedRow],
    env: dict[str, Any],
    expect: dict[str, Any],
    observed: dict[str, Any],
    surface: dict[str, Any],
    perf: dict[str, Any] | None = None,
    tls_row: ReportRow | None = None,
    features: frozenset[str] = frozenset(),
    build: dict[str, Any] | None = None,
    captured: DeviceSnapshotDoc | str | None = None,
    network_rows: dict[str, ReportRow] | None = None,
    patched: dict[str, tuple[str, Any, str]] | None = None,
    permissions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """`rows`: the resolver's plan for the session (WebKit rules: resolve._Builder.webkit); `env`: its environment;
    `captured`: the capture page's document on WebKit for the engine-output rows (resolve.COMPARED, BROWSER_NOISE),
    or why there is none;
    `surface`: the Apple-only navigator surface passed to the engine (webkit_surface); `perf`: the session's
    control-set measurement under the CPU quota (report.throttle_row), None when it was not measured; `tls_row`: the
    session's TLS fingerprint row (tls.report_row), None when it was not checked; `features`: the optional patches
    of the library the session ran on (webkit.features()); `build`: its prefix's verified manifest (webkit.build_info),
    an INFO row of the report; `patched`: the engine-output rows the session's patches change
    (engine_output_patches); `permissions`: the profile's permission states the runner answered."""
    out: list[ReportRow] = []
    vk = webkit.webgl_software(env, features)  # 0071's backend, or this host's GPU's
    port_gpu = "webgl_swiftshader" in features and not vk  # the port's stock backend: Mesa's texts are not its
    host_stack = "this host's GPU (the WebKit port's stock backend)" if port_gpu else "this host's WebKitGTK"
    if build:
        out.append(engine_build_row(build))
    planned = {r.parameter: r for r in rows}
    if observed.get("gpu.webgl.masked"):  # WebGL works and no unmasked value is obtainable
        observed = {**observed, "gpu.webgl.unmasked_vendor": MASKED, "gpu.webgl.unmasked_renderer": MASKED}
    for p, (adapter, key) in OBSERVED.items():
        plan, device, seen = planned.get(p), expect.get(p), observed.get(p)
        if p == "audio.base_latency" and "base_latency" in surface and plan is not None:  # 0025 set the device's rate
            key = "base_latency"
            plan = plan.model_copy(update={"plan": "APPLY", "requested": surface[key], "reason": NOTE[key]})
        if plan is not None and (
            plan.plan == "UNSUPPORTED" or (plan.plan == "APPLY" and applies(p, key, plan.requested, features) is None)
        ):
            out.append(_unsupported(plan, seen, key))
            continue
        if (key in ("webgl_caps", "webgpu_caps") or p.startswith("gpu.webgpu")) and (
            plan is None or plan.plan == "INFO"
        ):
            continue  # a row only where the resolver planned a restriction (resolve._Builder.webgl, _webgpu)
        requested = plan.requested if plan is not None and plan.plan == "APPLY" else None
        lacking: list[str] = []
        want, host_has = _int(requested), _int(seen)
        up = p == MIN_OFFSET or WEBGPU_LIMITS.get(p.removeprefix("gpu.webgpu.limits."), ("max",))[0] == "align"
        limit = p.startswith(("gpu.webgl.limits.", "gpu.webgpu.limits."))
        less = limit and want is not None and host_has is not None and (host_has > want if up else host_has < want)
        if plan is not None and less:  # a limit is never raised: this host has less than the device
            stack = SWIFTSHADER_GL if vk else host_stack
            why = f"{stack} allows only {host_has}; LDS cannot raise a limit"
            if p.startswith("gpu.webgpu."):  # Dawn's and SwiftShader's caps, the same on every host
                why = (f"needs an alignment of at least {host_has}" if up else f"allows at most {host_has}") + (
                    " on WebKit's adapter (Dawn on the prefix's SwiftShader with its raised limits); LDS cannot "
                    + ("lower an alignment" if up else "raise a limit")
                )
            causes = SWIFTSHADER_GL_LIMITS if vk else {} if port_gpu else HOST_GL_LIMITS
            if cause := causes.get(p.removeprefix("gpu.webgl.limits.")):
                why += f" ({cause})"
            out.append(_unsupported(plan.model_copy(update={"plan": "UNSUPPORTED", "reason": why}), seen, key))
            continue
        name = p.removeprefix("browser.")
        if name in ("pointer", "hover") and name in surface:  # the snapshot's value, through patch 0007
            requested, key = surface[name], name
        if p == "audio.base_latency" and "base_latency" in surface:  # 128 frames at the rate patch 0025 set
            requested, key = surface["base_latency"], "base_latency"
        same = None
        if p == "fonts.families" and isinstance(requested, list) and env.get("fonts"):
            # the system font's CSS names the row leaves out (-apple-system: no capture lists them) are not compared
            unlisted = {a for names in APPLE_SYSTEM_ALIASES.values() for a in names} - set(requested)
            # a Mac set's cascade faces (Chrome 0111, WebKit 0084): the probe finds them, no capture's probe names them
            unlisted |= set(MAC_CASCADE_FAMILIES) - set(requested)
            unlisted |= {APPLE_SYSTEM_FONT} - set(requested)  # SF's family (WebKit 0099): no capture's probe names it
            probe = {"method": "probe", "candidates": [f for f in font_candidates(env) if f not in unlisted]}
            listed = [f for f in env["fonts"].get("families") or [] if f not in unlisted]
            fonts = BrowserEnvironmentConfig.model_validate({"fonts": {**env["fonts"], "families": listed}})
            found = [f for f in seen if f not in unlisted] if isinstance(seen, list) else seen
            same = _fonts_match(fonts, {"fonts": probe})(found, None) is True
        if p == "capabilities.permission_states" and isinstance(requested, dict) and permissions:
            # the profile's own states; a denied camera or microphone reads "prompt" in WebKit (Safari too) until
            # the page asked (WebPageProxy::queryPermission)
            requested = {k: "prompt" if k in ("camera", "microphone") and permissions.get(k) == "denied"
                         else permissions.get(k, v) for k, v in requested.items()}  # fmt: skip
        if p == "capabilities.webrtc_codecs" and plan is not None and isinstance(requested, dict):
            actual = webrtc_lists(seen)
            if not actual:
                why = "WebRTC capabilities were unavailable in this session. Check the build and the UDP relay."
                out.append(_unsupported(plan.model_copy(update={"plan": "UNSUPPORTED", "reason": why}), None, key))
                continue
            seen = {name: actual.get(name) for name in requested}
            same = True
            for name, values in requested.items():
                if not isinstance(values, list) or name not in actual or not set(actual[name]).issubset(values):
                    same = False
                if isinstance(values, list):
                    lacking.extend(f"{name} {item}" for item in values if item not in actual.get(name, []))
        if p in PARTIAL and isinstance(requested, dict):  # the probe reads more than the device's capture lists
            same = isinstance(seen, dict) and all(seen.get(k) == v for k, v in requested.items())
        if p == "browser.languages" and isinstance(requested, list):  # WebKit (as Safari) shows the primary only
            same = seen == requested[:1]
        if p == "display.refresh_rate_hz" and isinstance(requested, int | float) and isinstance(seen, int | float):
            same = abs(seen - requested) <= FPS_TOLERANCE  # a measured rate: frame times jitter
        if (
            (p.endswith(".extensions") or p == "gpu.webgpu.features")
            and isinstance(requested, list)
            and isinstance(seen, list)
        ):
            lacking = sorted(str(x) for x in set(requested) - set(seen))
            same = set(seen) <= set(requested)  # the allow-list held; what this host lacks is a row of its own
        if requested is not None or device is not None:
            acc = plan.accuracy if plan is not None and plan.plan == "APPLY" else None
            out.append(_row(p, adapter, device, requested, seen, key, same, features, acc))
        if lacking and plan is not None:
            stack = SWIFTSHADER_GL if vk else host_stack if port_gpu else "this host's GPU stack (ANGLE on its GL)"
            why = f"{stack} lacks them; LDS cannot add a capability"
            gaps = SWIFTSHADER_GL_GAPS if vk else {} if port_gpu else HOST_GL_GAPS
            why += "".join(f"; {x}: {gaps[x]}" for x in lacking if x in gaps)
            if p == "gpu.webgpu.features":
                why = WEBKIT_ADAPTER_LACKS
            if p == "capabilities.webrtc_codecs":
                why = "The session's GStreamer WebRTC capabilities lack " + ", ".join(lacking) + "."
                if any(" av1/" in item for item in lacking):
                    why += " AV1 needs an encoder and rtpav1pay to send, a decoder and rtpav1depay to receive (rsrtp)."
            missing = {"parameter": f"{p}.missing_on_host", "requested": lacking, "plan": "UNSUPPORTED", "reason": why}
            out.append(_unsupported(plan.model_copy(update=missing), None, key))
    for k, device in (expect.get("apis") or {}).items():
        seen, on = (observed.get("apis") or {}).get(k), k in surface
        area: Adapter = "webgl" if k == "gpu_webgpu" else "browser"
        key = ("webgpu" if k == "gpu_webgpu" else k) if on else ""  # navigator.gpu: the build feature webgpu's
        out.append(_row(f"capabilities.apis.{k}", area, device, True if on else None, seen, key, features=features))
    for parameter, reason in (
        (WEBGPU_STATUS, "the engine created a WebGPU device and read back a submitted buffer copy"),
        (WEBGPU_CANVAS, "the rendered WebGPU canvas returned the expected pixel"),
    ):
        state = observed.get(parameter)
        if state == "ready":
            out.append(
                ReportRow(
                    adapter="webgl", parameter=parameter, observed=state, mechanism=OWN, result="INFO", reason=reason
                )
            )
        elif (
            isinstance(state, str)
            and state in WEBGPU_FAILURES
            and (state != "api_absent" or (expect.get("apis") or {}).get("gpu_webgpu"))
        ):
            out.append(
                ReportRow(
                    adapter="webgl",
                    parameter=parameter,
                    observed=state,
                    mechanism="UNSUPPORTED",
                    result="UNSUPPORTED",
                    reason=WEBGPU_FAILURES[state],
                    alternative=ON_DEVICE,
                )
            )
    # planned rows the probe does not observe: profile noise goes to the engine (INFO, as on Chromium); the WebKit
    # runner applies none of the others
    for r in rows:
        if r.parameter in ("fingerprint.noise", "fingerprint.noise_readback") and r.plan == "APPLY":
            noise = r.model_dump(exclude={"plan", "mechanism", "reason"})
            out.append(ReportRow(**noise, mechanism=PATCHED, result="INFO", reason=f"{r.reason}; {NOISE_UNVERIFIED}"))
        elif r.parameter == THROTTLE and r.plan == "APPLY":
            out.append(throttle_report(r, perf))
        elif r.parameter == tls.PARAMETER and r.plan == "APPLY" and tls_row is not None:
            out.append(tls_row)
        elif r.plan == "APPLY" and r.parameter in (network_rows or {}):
            out.append((network_rows or {})[r.parameter])
        elif (
            r.parameter == "gpu.backend" and r.plan == "APPLY" and applies(r.parameter, "webgl", r.requested, features)
        ):
            info = r.model_dump(exclude={"plan"})  # what draws, as engine_env chose it (the runtime's label)
            out.append(ReportRow(**{**info, "observed": webkit.webgl_rendering(env, features)}, result="INFO"))
        elif r.parameter in (RASTER, INTL) and r.plan in ("APPLY", "INFO"):
            info = r.model_dump(exclude={"plan"})
            out.append(ReportRow(**{**info, "observed": observed.get(r.parameter)}, result="INFO"))
        elif (r.parameter in COMPARED or r.parameter in BROWSER_NOISE) and r.parameter not in OBSERVED:
            out.append(_engine_output(r, captured, (patched or {}).get(r.parameter), env))
        elif r.parameter in CAPTURED_ROWS and r.plan == "APPLY":
            out.append(_captured_row(r, captured, features))
        elif r.parameter not in OBSERVED and r.plan in ("APPLY", "UNSUPPORTED"):
            out.append(_unsupported(r, None, ""))
    out = [on_this_port(r) for r in settle(out)]
    return {
        "engine": "webkit",
        "rows": [r.model_dump(mode="json") for r in out],
        "summary": dict(Counter(r.result for r in out)),
    }


# The reasons and mechanisms above name the LDS WebKitGTK (the Linux port's build); a report of another port's session
# names that port, which runs the same series with its own layer (native/webkit/mac, native/webkit/win), in this order
PORT_TEXTS = {
    "darwin": (("LDS-patched WebKitGTK", "LDS-patched WebKit for macOS"), ("LDS WebKitGTK", "LDS WebKit for macOS"),
               ("stock WebKitGTK", "stock WebKit"), ("WebKitGTK's", "the Cocoa port's"),
               ("the WebKitGTK", "the Cocoa port"), ("WebKitGTK", "the Cocoa port")),
    "win32": (("LDS-patched WebKitGTK", "LDS-patched WebKit for Windows"), ("LDS WebKitGTK", "LDS WebKit for Windows"),
              ("stock WebKitGTK", "stock WebKit"), ("WebKitGTK's", "the Windows port's"),
              ("the WebKitGTK", "the Windows port"), ("WebKitGTK", "the Windows port")),
}  # fmt: skip


def port_text(text: str | None, platform: str = sys.platform) -> str | None:
    """`text` naming this host's WebKit port instead of WebKitGTK (unchanged on Linux)."""
    if not text or "WebKitGTK" not in text:
        return text
    for old, new in PORT_TEXTS.get(platform, ()):
        text = text.replace(old, new)
    return text


def on_this_port(row: ReportRow) -> ReportRow:
    """A report row whose reason and mechanism name this host's WebKit port."""
    fixed = {k: port_text(getattr(row, k)) for k in ("reason", "mechanism")}
    return row.model_copy(update=fixed) if any(fixed[k] != getattr(row, k) for k in fixed) else row


def _engine_output(
    planned: ExpectedRow,
    captured: DeviceSnapshotDoc | str | None,
    patched: tuple[str, Any, str] | None = None,
    env: dict[str, Any] | None = None,
) -> ReportRow:
    """An engine-output row (resolve.COMPARED, BROWSER_NOISE) from the capture page's document on WebKit; a row LDS
    applies nothing to shows the engine's own value (mechanism NONE), as every WebKit row names one. `patched`: the
    (mechanism, accuracy, reason) of a patch that changes it (engine_output_patches): APPLIED when the session shows
    the device's value, else MISMATCH, or INFO for a plausible output that is not the device's by design. `env`: the
    session's environment (its zone, follow_exit and languages, compared_row's)."""
    seen = report_observed(captured, planned) if isinstance(captured, DeviceSnapshotDoc) else None
    if patched and planned.plan == "INFO" and planned.mechanism == patched[0]:  # the plan applied it (not noised)
        how, acc, why = patched
        base = planned.model_dump(exclude={"plan", "reason", "mechanism", "accuracy", "alternative"})
        if seen is None:
            detail = captured if isinstance(captured, str) else "no reading"
            result, why = "INFO", f"{why}; the session's capture did not observe it ({detail})"
        elif seen == planned.source:
            result = "APPLIED"
        else:
            result = "INFO" if acc == "plausible" else "MISMATCH"
        return ReportRow(**base, observed=seen, mechanism=how, accuracy=acc, result=result, reason=why)
    if planned.reason == COMPARED_REASON and isinstance(captured, DeviceSnapshotDoc):
        e = env or {}
        missing = set[str]()
        if planned.parameter == "render.form_controls" and not webkit.MAC:
            from lds.devicelab.fonts import env_platform

            fonts = e.get("fonts") or {}
            aliases = fonts.get("aliases") or {}
            families = [f for f in fonts.get("families") or [] if f not in aliases]
            if (
                env_platform(e) == "macos"
                and webkit.apple_system_family([*families, *aliases.values()]) == "sans-serif"
            ):
                missing = TEXT_CONTROLS
        row = compared_row(
            planned,
            seen,
            e.get("timezone"),
            bool(e.get("follow_exit", True)),
            e.get("languages"),
            missing_fonts=missing,
        )
    elif planned.reason == COMPARED_REASON:  # no document: nothing compared
        why = f"not compared: the capture page did not run on WebKit ({captured})"
        row = ReportRow(**planned.model_dump(exclude={"plan", "reason"}), result="INFO", reason=why)
    else:  # e.g. the device's default NaN: V8's switch, which JavaScriptCore has no counterpart of
        result = planned.plan if planned.plan in ("NOT_REQUESTED", "UNSUPPORTED") else "INFO"
        row = ReportRow(**planned.model_dump(exclude={"plan"}), observed=seen, result=result)
    return row if row.mechanism else row.model_copy(update={"mechanism": NONE})


def _captured_row(
    planned: ExpectedRow, captured: DeviceSnapshotDoc | str | None, features: frozenset[str]
) -> ReportRow:
    """An applied row only the capture page observes (CAPTURED_ROWS): APPLIED when the session's capture shows what was
    requested, else MISMATCH; INFO when the capture did not run or did not see it (no camera granted)."""
    key = CAPTURED_ROWS[planned.parameter]
    if (how := applies(planned.parameter, key, planned.requested, features)) is None:
        return _unsupported(planned, None, key)
    seen = report_observed(captured, planned) if isinstance(captured, DeviceSnapshotDoc) else None
    base = planned.model_dump(exclude={"plan", "mechanism", "reason"})
    if seen is None:
        detail = captured if isinstance(captured, str) else "no reading"
        why = f"{planned.reason}; the session's capture did not observe it ({detail})"
        return ReportRow(**base, observed=None, mechanism=how, result="INFO", reason=why)
    if seen == planned.requested:
        return ReportRow(**base, observed=seen, mechanism=how, result="APPLIED", reason=planned.reason)
    why = f"the WebKit engine shows another value than requested; {NOTE.get(key, planned.reason)}"
    return ReportRow(**base, observed=seen, mechanism=how, result="MISMATCH", reason=why)


def webrtc_run(docs: dict[str, DeviceSnapshotDoc], route: Route | None) -> dict[str, Any]:
    """webkit.run's WebRTC arguments for a device that has it and a session whose route has the UDP relay (patch
    0009); none otherwise: WebRTC stays off rather than send from this host."""
    doc = _source(docs)
    has = bool(((doc.value("capabilities", "apis") if doc else None) or {}).get("webrtc"))
    has = has and "webrtc" in webkit.features()  # a prefix without it (the Cocoa port's not_built): WebRTC stays off
    port = getattr(route, "udp_port", None)  # a route without the relay (or none): WebRTC stays off
    return {"build_features": ("webrtc",), "webrtc_relay": port} if has and port else {}


# Rows a WebKit session's patch applies that only the capture page observes (its camera tracks), judged from the
# session's capture document
CAPTURED_ROWS = {
    "audio.output_latency": "output_latency",
    "capabilities.camera_photo": "camera_photo",
    "capabilities.camera_modes": "camera_modes",
    "capabilities.camera_answers": "camera_modes",
    "capabilities.media_type_answers": "media_types",
}  # parameter -> resolver key


def wants_capture(rows: list[ExpectedRow]) -> bool:
    """Whether the plan has engine-output rows, or applied rows only the capture page observes, on WebKit."""
    return any(
        (r.plan == "INFO" and (r.parameter in COMPARED or r.parameter in BROWSER_NOISE))
        or (r.plan == "APPLY" and r.parameter in CAPTURED_ROWS)
        for r in rows
    )


def webkit_verify(
    env: dict[str, Any],
    docs: dict[str, DeviceSnapshotDoc],
    rows: list[ExpectedRow],
    *,
    font_dir: Path | None = None,
    timeout_ms: int = 20000,
    perf: dict[str, Any] | None = None,
    route: Route | None = None,
    tls_row: ReportRow | None = None,
    network_rows: dict[str, ReportRow] | None = None,
    permissions: dict[str, str] | None = None,
    echo: str = "",
) -> dict[str, Any]:
    """Run the surface probe on a real WebKit engine with the profile applied, compare to the device's snapshot and
    the resolver's plan (`rows`). `font_dir`: the Device Lab font library, added to the profile's font set as on
    Chromium; `perf`: the session's throttling measurement (webkit_control_set; report.throttle_row's shape); `route`:
    the session's TLS route (lds.devicelab.tls), `tls_row` its row; `network_rows`: the session's other network rows
    by parameter (HTTP/3, WebRTC ICE); `permissions`: session_permissions, the device's own when None;
    `echo`: the network echo the capture page reads (Settings → Diagnostics tls_echo_url) through the route."""
    features = webkit.features()
    permissions = session_permissions(docs) if permissions is None else permissions
    surface = webkit_surface(docs, features)
    script = probe_script(env)
    rtc = webrtc_run(docs, route)
    device = session_device(docs, env)
    page = _CapturePage()
    try:  # the probe page is LDS loopback: WebKit reaches it itself, past the route (as the capture page)
        out = webkit.run(env, page.probe_url(), action="call_async", script=script, font_dir=font_dir,
                         timeout_ms=timeout_ms, proxy=route.url if route else None,
                         bypass=[f"127.0.0.1:{page.server_port}"] if route else None, device=device,
                         permissions=permissions, **surface, **rtc)  # fmt: skip
    finally:
        page.shutdown()
        page.server_close()
    seen = json.loads(out["result"])
    captured: DeviceSnapshotDoc | str | None = None
    if wants_capture(rows):  # the capture page's own recipes, so both sides ran the same code
        try:
            captured = run_capture(env, docs, (), font_dir=font_dir, timeout_ms=max(timeout_ms, 60000), route=route,
                                   echo=echo, permissions=permissions)  # fmt: skip
        except (LdsError, RuntimeError, webkit.WebKitUnavailable) as e:
            captured = str(e)[:300]
    shown = {**surface, "webrtc": True} if rtc else dict(surface)
    if "webgpu" in webkit.device_switches(device, features)[0]:  # the run switched navigator.gpu on (Dawn's adapter)
        shown["gpu_webgpu"] = True
    rate = (env.get("audio_output") or {}).get("sample_rate")
    if "audio_sample_rate" in features and isinstance(rate, int) and _rate(rate):  # engine_env passed it (0025)
        shown["base_latency"] = AUDIO_FRAMES / rate
    return _report(rows, env, webkit_expectations(docs), seen, shown, perf, tls_row, features, webkit.build_info(),
                   captured, network_rows or {}, engine_output_patches(docs, features, host_classes(env)),
                   permissions or {})  # fmt: skip


ENGINE_BUILD = "NATIVE (LDS WebKitGTK prefix)"


def engine_build_row(build: dict[str, Any]) -> ReportRow:
    """Which engine the session ran: the LDS WebKitGTK prefix, as its manifest (checked against the library's SHA-256)
    records it, with the build features compiled in and those the GTK port cannot build."""
    built = ", ".join(build.get("features") or []) or "none"
    missing = ", ".join(sorted(build.get("not_built") or {})) or "none"
    return ReportRow(
        adapter="browser",
        parameter="browser.engine_build",
        observed=build,
        mechanism=ENGINE_BUILD,
        result="INFO",
        reason=f"WebKitGTK {build.get('webkit_version')} from {build.get('prefix')} (lds-webkit.json matches its "
        f"library); build features: {built}, each switched off unless a row of this report applies it; not buildable "
        f"on the GTK port: {missing} (native/webkit/README.md)",
    )


def throttle_report(planned: ExpectedRow, perf: dict[str, Any] | None) -> ReportRow:
    """Chromium's throttle row (report.throttle_row) for the cgroup quota, with the measured slowdown of the control
    set (its medians under the quota over those without it) and what the quota is."""
    row = throttle_row(planned, perf)
    seen = row.observed
    common = sorted(set(perf["base"]) & set(perf["measured"])) if perf else []
    if perf and common and isinstance(seen, dict):
        seen = {**seen, "slowdown": median(perf["measured"][n] / perf["base"][n] for n in common)}
    return row.model_copy(update={"observed": seen, "reason": f"{row.reason}; {QUOTA_NOTE}"})


# The capture page's verify mode posts its document, then leaves the state "running": the runner waits for that.
WAIT = """return await new Promise((done) => { const t = setInterval(() => {
  const s = document.querySelector('[data-state]')?.dataset.state;
  if (s && s !== 'running') { clearInterval(t); done(s); } }, 250); });"""


class _PageHandler(BaseHTTPRequestHandler):
    server: _CapturePage
    timeout = 30  # bound reads even when a local client stops sending

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/probe.html":
            self._reply(200, PROBE_PAGE, "text/html; charset=utf-8")
            return
        if path == "/headers":  # what the engine sent: Accept-Language (patch 0035)
            body = json.dumps({"accept_language": self.headers.get("Accept-Language")}).encode()
            self._reply(200, body, "application/json")
            return
        if path == "/capture-sw.js" and SERVICE_WORKER.is_file():  # the capture page's service worker (worker_scopes)
            self._reply(200, SERVICE_WORKER.read_bytes(), "text/javascript; charset=utf-8")
            return
        if path != "/lab.html":
            self.send_error(404)
            return
        self._reply(200, capture_page(self.server.echo), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        if url.path != "/result" or parse_qs(url.query).get("nonce") != [self.server.nonce]:
            self.send_error(404)
            return
        sizes = self.headers.get_all("Content-Length") or []
        if len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit() or "Transfer-Encoding" in self.headers:
            self.send_error(400)
            return
        if len(sizes[0]) > 10 or (length := int(sizes[0])) > MAX_BODY:
            self.send_error(413)
            return
        body = self.rfile.read(length)
        if not body or len(body) != length:
            self.send_error(400)
            return
        self.server.result = body
        self._reply(204, b"", "text/plain")

    def _reply(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # no access log on stderr


class _CapturePage(ThreadingHTTPServer):
    """The capture page at http://127.0.0.1:<port>/lab.html (the only origin its verify mode accepts, as in a Chromium
    session) and the document it posts back, for one WebKit run."""

    daemon_threads = True

    def __init__(self, echo: str = "") -> None:
        super().__init__(("127.0.0.1", 0), _PageHandler)
        self.echo = echo  # the network echo the page names (capture_page)
        self.nonce = secrets.token_urlsafe(16)
        self.result: bytes | None = None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def url(self, bench: tuple[str, ...]) -> str:
        # the full scan, as a Chromium session runs it (the session's audio server keeps GStreamer's device monitor up)
        query = {"mode": "verify", "bench": ",".join(bench), "fonts": "0", "nonce": self.nonce}
        return f"http://127.0.0.1:{self.server_port}/lab.html?{urlencode(query)}"

    def probe_url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/probe.html"


def run_capture(
    env: dict[str, Any],
    docs: dict[str, DeviceSnapshotDoc],
    bench: tuple[str, ...],
    *,
    font_dir: Path | None = None,
    timeout_ms: int = 120000,
    route: Route | None = None,
    cgroup: Path | float | None = None,
    echo: str = "",
    permissions: dict[str, str] | None = None,
) -> DeviceSnapshotDoc:
    """The capture page's document (verify mode: the full scan and the `bench` benchmarks) on WebKit with the profile
    applied, as a Chromium session captures it. `route`: the session's TLS route; WebKit reaches the (loopback)
    capture page itself, past the route, which may run in the profile's network namespace (lds.devicelab.tls) where
    this host's loopback does not exist; `cgroup`: a CPU quota cgroup the run joins; `echo`: the network echo the page
    reads through the route (capture_page), whose certificate WebKit takes as the route's proxy presents it;
    `permissions`: the profile's states, which the runner answers (a granted camera: the page reads its tracks)."""
    page = _CapturePage(echo)
    try:
        webkit.run(env, page.url(bench), action="call_async", script=WAIT, font_dir=font_dir, timeout_ms=timeout_ms,
                   cgroup=cgroup, proxy=route.url if route else None,
                   bypass=[f"127.0.0.1:{page.server_port}"] if route else None, device=session_device(docs, env),
                   trust=route.trust(echo) if route and echo else None,  # the proxy's leaf for the echo's host
                   permissions=permissions, **webkit_surface(docs, webkit.features()),
                   **webrtc_run(docs, route))  # fmt: skip
    finally:
        page.shutdown()
        page.server_close()
    try:
        posted = json.loads(page.result or b"null")
        if isinstance(posted, dict) and isinstance(posted.get("error"), str) and len(posted) == 1:
            raise LdsError("page_failed", f"the capture page failed on WebKit: {posted['error'][:500]}")
        return DeviceSnapshotDoc.model_validate(posted)
    except (ValueError, ValidationError) as e:
        raise LdsError("bad_capture", f"the capture page returned no valid document on WebKit: {e}"[:600]) from e


def webkit_control_set(
    env: dict[str, Any],
    docs: dict[str, DeviceSnapshotDoc],
    rate: float,
    versions: dict[str, int] | None,
    *,
    font_dir: Path | None = None,
    timeout_ms: int = 120000,
    route: Route | None = None,
) -> dict[str, float]:
    """Control-set medians of the capture page (verify mode) on WebKit with the profile applied, as a Chromium
    session measures them; above rate 1 the runner and its WebKit processes run under a cpu.max quota of 1/rate of
    one CPU (cpu_quota.cpu_quota). `versions`: only benchmarks of the target's versions (calibrate.control_medians);
    `route`: the session's TLS route; WebKit reaches the (loopback) capture page itself, past the route, which may
    run in the profile's network namespace (lds.devicelab.tls) where this host's loopback does not exist."""
    quota: AbstractContextManager[Path | float | None] = cpu_quota.cpu_quota(rate) if rate > 1 else nullcontext()
    with quota as cg:
        doc = run_capture(env, docs, CONTROL_SET, font_dir=font_dir, timeout_ms=timeout_ms, route=route, cgroup=cg)
    medians = control_medians(doc.benchmarks, versions)
    if not medians:
        errors = "; ".join(f"{b.name}: {b.error or b.stability}" for b in doc.benchmarks) or "none ran"
        raise LdsError("benchmarks_failed", f"no control-set benchmark ran correctly at rate {rate:g} ({errors})")
    return medians
