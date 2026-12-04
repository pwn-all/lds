// LDS browser diagnostics: reports what the page actually observes. It changes nothing.
"use strict";

const params = new URLSearchParams(location.search);
const nonce = params.get("nonce") || "";
const stun = params.get("stun") || "";
const wantCamera = params.get("camera") === "1";
const out = { started: Date.now(), errors: {} };

async function step(name, fn) {
  try {
    out[name] = await fn();
  } catch (e) {
    out.errors[name] = String((e && e.message) || e);
  }
}

async function sha256(text) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");
}

function mq(q) {
  return matchMedia(q).matches;
}

async function navigatorInfo() {
  const n = navigator;
  const info = {
    userAgent: n.userAgent, platform: n.platform, vendor: n.vendor, language: n.language,
    languages: Array.from(n.languages || []), hardwareConcurrency: n.hardwareConcurrency,
    deviceMemory: n.deviceMemory ?? null, maxTouchPoints: n.maxTouchPoints, cookieEnabled: n.cookieEnabled,
    webdriver: n.webdriver, pdfViewerEnabled: n.pdfViewerEnabled ?? null,
  };
  if (n.userAgentData) {
    info.userAgentData = {
      brands: n.userAgentData.brands, mobile: n.userAgentData.mobile, platform: n.userAgentData.platform,
      highEntropy: await n.userAgentData.getHighEntropyValues(
        ["architecture", "bitness", "model", "platformVersion", "fullVersionList", "wow64"]),
    };
  } else {
    info.userAgentData = null;
  }
  return info;
}

function screenInfo() {
  return {
    width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight,
    colorDepth: screen.colorDepth, pixelDepth: screen.pixelDepth, devicePixelRatio: devicePixelRatio,
    innerWidth: innerWidth, innerHeight: innerHeight, outerWidth: outerWidth, outerHeight: outerHeight,
    orientation: screen.orientation ? screen.orientation.type : null,
  };
}

function intlInfo() {
  const dtf = Intl.DateTimeFormat().resolvedOptions();
  return {
    timeZone: dtf.timeZone, locale: dtf.locale, numberLocale: Intl.NumberFormat().resolvedOptions().locale,
    timezoneOffsetMinutes: new Date().getTimezoneOffset(), dateString: new Date(0).toString(),
    sample: new Intl.DateTimeFormat(undefined, { dateStyle: "full", timeStyle: "long" }).format(new Date(0)),
  };
}

function inputAndMedia() {
  return {
    touchEvents: "ontouchstart" in window, pointerCoarse: mq("(pointer: coarse)"), hoverNone: mq("(hover: none)"),
    colorScheme: mq("(prefers-color-scheme: dark)") ? "dark" : "light",
    reducedMotion: mq("(prefers-reduced-motion: reduce)"), forcedColors: mq("(forced-colors: active)"),
  };
}

function webglInfo() {
  const c = document.createElement("canvas");
  const gl = c.getContext("webgl2") || c.getContext("webgl");
  if (!gl) return { available: false };
  const dbg = gl.getExtension("WEBGL_debug_renderer_info");
  return {
    available: true, debugRendererInfo: !!dbg,
    version: gl.getParameter(gl.VERSION), shadingLanguage: gl.getParameter(gl.SHADING_LANGUAGE_VERSION),
    vendor: gl.getParameter(gl.VENDOR), renderer: gl.getParameter(gl.RENDERER),
    unmaskedVendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
    unmaskedRenderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
    maxTextureSize: gl.getParameter(gl.MAX_TEXTURE_SIZE),
  };
}

async function webgpuInfo() {
  if (!navigator.gpu) return { available: false };
  const adapter = await Promise.race([navigator.gpu.requestAdapter(), new Promise((r) => setTimeout(() => r("timeout"), 3000))]);
  if (adapter === "timeout") return { available: null, timeout: true }; // slow, not off: the WebGPU row stays unverified
  if (!adapter) return { available: false };
  const i = adapter.info || {};
  return { available: true, vendor: i.vendor, architecture: i.architecture, device: i.device, description: i.description };
}

// What the tracking-protection settings change, as a page reads it (Infinity becomes null in JSON).
async function privacyInfo() {
  const n = navigator;
  const b = n.getBattery ? await n.getBattery() : null;
  return {
    rtcPeerConnection: typeof window.RTCPeerConnection,
    battery: b && { charging: b.charging, level: b.level, chargingTime: b.chargingTime, dischargingTime: b.dischargingTime },
    effectiveType: n.connection ? n.connection.effectiveType : null,
    globalPrivacyControl: n.globalPrivacyControl ?? null,
    doNotTrack: n.doNotTrack ?? null,
  };
}

// A common audio fingerprint graph: the sum of |samples| 4500..4999 of a compressed 10 kHz triangle.
async function offlineAudioSum() {
  const ctx = new OfflineAudioContext(1, 5000, 44100);
  const osc = ctx.createOscillator();
  osc.type = "triangle";
  osc.frequency.value = 10000;
  const comp = ctx.createDynamicsCompressor();
  for (const [k, v] of [["threshold", -50], ["knee", 40], ["ratio", 12], ["attack", 0], ["release", 0.25]]) comp[k].value = v;
  osc.connect(comp);
  comp.connect(ctx.destination);
  osc.start(0);
  const data = (await ctx.startRendering()).getChannelData(0);
  let sum = 0;
  for (let i = 4500; i < 5000; i++) sum += Math.abs(data[i]);
  return sum;
}

// WebGL limits LDS patch 0005 can lower (lds.schemas.environment.WEBGL_CLAMPABLE_LIMITS).
const CLAMPABLE = ["MAX_TEXTURE_SIZE", "MAX_CUBE_MAP_TEXTURE_SIZE", "MAX_RENDERBUFFER_SIZE", "MAX_VIEWPORT_DIMS",
  "MAX_3D_TEXTURE_SIZE", "MAX_ARRAY_TEXTURE_LAYERS"];

function glCaps(gl) {
  if (!gl) return null;
  const limits = {};
  for (const name of CLAMPABLE) {
    if (gl[name] === undefined) continue;  // WebGL2-only names in a WebGL1 context
    const v = gl.getParameter(gl[name]);
    limits[name] = v && v.length !== undefined ? Array.from(v) : v;
  }
  return { extensions: gl.getSupportedExtensions() || [], limits };
}

function webglCaps() {
  const off = typeof OffscreenCanvas === "function";
  const offCtx = (kind) => !!new OffscreenCanvas(1, 1).getContext(kind);
  return {
    webgl: glCaps(document.createElement("canvas").getContext("webgl")),
    webgl2: glCaps(document.createElement("canvas").getContext("webgl2")),
    offscreen: off ? { webgl: offCtx("webgl"), webgl2: offCtx("webgl2") } : null,
  };
}

// Width-probe fallback when Local Font Access is unavailable: it only finds candidates, never the full set.
const FONT_CANDIDATES = ["Arial", "Helvetica", "Helvetica Neue", "Times New Roman", "Times", "Courier New", "Courier",
  "Verdana", "Georgia", "Tahoma", "Trebuchet MS", "Segoe UI", "Calibri", "Cambria", "Consolas", "Lucida Grande",
  "Menlo", "Monaco", "SF Pro Text", "Roboto", "Noto Sans", "Noto Serif", "Open Sans", "Ubuntu", "Cantarell",
  "DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono", "Liberation Sans", "Liberation Serif", "Liberation Mono",
  "Droid Sans"];

async function fontsInfo() {
  let lfaError = null;
  if (window.queryLocalFonts) {
    try {
      const faces = await window.queryLocalFonts();
      return { method: "local_font_access", complete: true, faces: faces.length,
               families: [...new Set(faces.map((f) => f.family))].sort() };
    } catch (e) {
      lfaError = String((e && e.message) || e);
    }
  }
  const ctx = document.createElement("canvas").getContext("2d");
  const width = (font) => { ctx.font = `48px ${font}`; return ctx.measureText("mmmmmmmmmmlli1WwQ@#").width; };
  const bases = ["monospace", "sans-serif", "serif"];
  const base = bases.map(width);
  const families = FONT_CANDIDATES.filter((f) => bases.some((b, i) => width(`"${f}", ${b}`) !== base[i]));
  return { method: "probe", complete: false, candidates: FONT_CANDIDATES, families, lfaError };
}

function codecsInfo() {
  // What media a page can play: Google Chrome has H.264/AAC/MP3, plain Chromium builds do not.
  const v = document.createElement("video");
  const types = {
    h264: 'video/mp4; codecs="avc1.42E01E"', aac: 'audio/mp4; codecs="mp4a.40.2"', mp3: "audio/mpeg",
    vp9: 'video/webm; codecs="vp9"', av1: 'video/mp4; codecs="av01.0.05M.08"', opus: 'audio/webm; codecs="opus"',
  };
  const out = {};
  for (const [name, type] of Object.entries(types)) {
    out[name] = { canPlay: v.canPlayType(type), mse: !!(window.MediaSource && MediaSource.isTypeSupported(type)) };
  }
  return out;
}

function audioInfo() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return { available: false };
  const ctx = new AC();
  const res = { available: true, sampleRate: ctx.sampleRate, maxChannelCount: ctx.destination.maxChannelCount,
                baseLatency: ctx.baseLatency };
  ctx.close();
  return res;
}

async function canvasInfo() {
  const c = document.createElement("canvas");
  c.width = 240;
  c.height = 60;
  const ctx = c.getContext("2d");
  ctx.fillStyle = "#f60";
  ctx.fillRect(10, 10, 100, 30);
  ctx.fillStyle = "#069";
  ctx.font = "16px sans-serif";
  ctx.fillText("LDS canvas check", 12, 30);
  const first = c.toDataURL();
  const second = c.toDataURL();
  const res = { hash: await sha256(first), stableWithinPage: first === second };
  if (window.OfflineAudioContext) {  // LDS profile noise changes exports and offline audio only
    const [a, b] = [await offlineAudioSum(), await offlineAudioSum()];
    Object.assign(res, { audioSum: a, audioStableWithinPage: a === b });
  }
  return res;
}

async function permissionsInfo() {
  const names = ["geolocation", "notifications", "camera", "microphone", "clipboard-read", "persistent-storage"];
  const res = {};
  for (const name of names) {
    try {
      res[name] = (await navigator.permissions.query({ name })).state;
    } catch (e) {
      res[name] = "unsupported";
    }
  }
  return res;
}

async function storageInfo() {
  const prev = localStorage.getItem("lds_marker");
  const marker = String(Date.now());
  localStorage.setItem("lds_marker", marker);
  sessionStorage.setItem("lds_session", marker);
  const prevCookie = (document.cookie.match(/(?:^|; )lds_cookie=([^;]*)/) || [])[1] || null;
  document.cookie = `lds_cookie=${marker}; max-age=31536000; path=/; SameSite=Lax`;
  const idb = await new Promise((resolve) => {
    const req = indexedDB.open("lds_diag", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("kv");
    req.onerror = () => resolve({ error: String(req.error) });
    req.onsuccess = () => {
      const db = req.result;
      const tx = db.transaction("kv", "readwrite");
      const store = tx.objectStore("kv");
      const get = store.get("marker");
      get.onsuccess = () => {
        store.put(marker, "marker");
        tx.oncomplete = () => { db.close(); resolve({ previous: get.result ?? null }); };
      };
    };
  });
  const estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
  return {
    origin: location.origin, localStoragePrevious: prev, cookiePrevious: prevCookie, indexedDB: idb, marker,
    serviceWorker: "serviceWorker" in navigator, quota: estimate ? estimate.quota : null,
  };
}

async function mediaInfo() {
  const before = await navigator.mediaDevices.enumerateDevices();
  const res = {
    devicesBeforePermission: before.map((d) => ({ kind: d.kind, label: d.label, hasId: !!d.deviceId })),
  };
  if (!wantCamera) return res;
  let changed = 0;
  navigator.mediaDevices.addEventListener("devicechange", () => { changed += 1; });
  const stream = await navigator.mediaDevices.getUserMedia({ video: true });
  const track = stream.getVideoTracks()[0];
  res.track = { label: track.label, settings: track.getSettings(), capabilities: track.getCapabilities ? track.getCapabilities() : null };
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  await video.play();
  let frames = 0;
  const t0 = performance.now();
  await new Promise((resolve) => {
    const tick = () => {
      frames += 1;
      if (performance.now() - t0 < 2000) video.requestVideoFrameCallback(tick);
      else resolve();
    };
    video.requestVideoFrameCallback(tick);
  });
  res.measuredFps = Math.round((frames / ((performance.now() - t0) / 1000)) * 10) / 10;
  res.videoSize = { width: video.videoWidth, height: video.videoHeight };
  const after = await navigator.mediaDevices.enumerateDevices();
  res.devicesAfterPermission = after.map((d) => ({ kind: d.kind, label: d.label, hasId: !!d.deviceId }));
  stream.getTracks().forEach((t) => t.stop());
  res.trackStateAfterStop = track.readyState;
  res.devicechangeEvents = changed;
  return res;
}

async function webrtcInfo() {
  const servers = stun ? [{ urls: `stun:${stun}` }] : [];
  const pc = new RTCPeerConnection({ iceServers: servers });
  const candidates = [];
  const errors = [];  // ICE errors name the local address that tried (hostCandidate) and the server's address
  pc.createDataChannel("lds");
  const done = new Promise((resolve) => {
    pc.onicecandidate = (e) => {
      if (!e.candidate) return resolve();
      const c = e.candidate;
      candidates.push({ type: c.type, protocol: c.protocol, address: c.address, port: c.port,
                        relatedAddress: c.relatedAddress, relatedPort: c.relatedPort, raw: c.candidate });
    };
    pc.onicecandidateerror = (e) => {
      errors.push({ address: e.address, port: e.port, hostCandidate: e.hostCandidate, url: e.url,
                    errorCode: e.errorCode, errorText: e.errorText });
    };
    setTimeout(resolve, 8000);  // STUN names resolved through a slow proxy need the time
  });
  await pc.setLocalDescription(await pc.createOffer());
  await done;
  pc.close();
  return { stun: stun || null, candidates, errors };
}

// The endpoints of Settings → Diagnostics, requested like any site's script would: through the profile's network.
async function probe(url) {
  const opts = { cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" };
  try {
    const r = await fetch(url, { ...opts, signal: AbortSignal.timeout(8000) });
    return { url, status: r.status, body: (await r.text()).slice(0, 8192) };
  } catch (e) {
    // an opaque (no-cors) request tells an unreadable answer (no CORS header) from no route at all
    const reachable = await fetch(url, { ...opts, mode: "no-cors", signal: AbortSignal.timeout(5000) })
      .then(() => true, () => false);
    return { url, error: String((e && e.message) || e), reachable };
  }
}

async function networkInfo() {
  const names = [...params.keys()].filter((k) => k.startsWith("net_"));
  const answers = await Promise.all(names.map((k) => probe(params.get(k))));
  return Object.fromEntries(names.map((k, i) => [k.slice(4), answers[i]]));
}

(async () => {
  await step("navigator", navigatorInfo);
  await step("screen", screenInfo);
  await step("intl", intlInfo);
  await step("input", inputAndMedia);
  await step("webgl", webglInfo);
  await step("webgl_caps", webglCaps);
  await step("webgpu", webgpuInfo);
  await step("privacy", privacyInfo);
  await step("fonts", fontsInfo);
  await step("codecs", codecsInfo);
  await step("audio", audioInfo);
  await step("canvas", canvasInfo);
  await step("permissions", permissionsInfo);
  await step("storage", storageInfo);
  await step("media", mediaInfo);
  await Promise.all([step("webrtc", webrtcInfo), step("network", networkInfo)]);
  out.finished = Date.now();
  document.getElementById("state").textContent = "done";
  await fetch(`result?nonce=${encodeURIComponent(nonce)}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(out),
  });
})();
