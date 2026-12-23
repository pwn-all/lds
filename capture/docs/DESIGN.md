# lds-capture design

What the page collects, how it judges, and why. [SIGNALS.md](SIGNALS.md) catalogues the signals.

## Modes

| | Static (GitHub Pages, any static host) | Server (`server/server.py`) |
|---|---|---|
| How the page knows | no `<meta name="lds-capture-server">`: no request is made to find out | the server writes the meta into `index.html` |
| Browser surfaces, runs, realms, verdict, exports | yes | yes |
| Requests | none (the page's own files only); WebRTC public address through a public STUN server only when the visitor ticks it, with a (!) saying that server sees the IP | the page's server only: `/api/net`, the echo, its own STUN; `/api/submit` on "Send to server" with a token or `/api/autosave` when the operator enables `--autosave` |
| TLS (JA3, JA4, every field in order), HTTP/2 (Akamai), header order, TCP SYN (p0f signature), QUIC Initial | "needs your own server" | the echo (`tls_echo.py`, its own TLS termination on its port) |
| p0f (OS, link/MTU, distance, uptime) | — | p0f's API socket, when p0f runs |
| WebRTC public address | opt-in public STUN | own STUN responder (RFC 8489 Binding) |

## Collection

lds-capture 1.1.0 uses collector 1.20.0 in `src/core`. It measures platform and UA-CH, CPU and math, GPU
(WebGL, WebGL2, WebGPU per power preference), display and media queries, audio (offline renders, noise, latency), fonts (probe or Local Font Access) and text metrics, browser
(languages, time zone and its engine data, inputs, headless inputs, worker scopes, iframe parity, navigator extras),
capabilities (APIs, codecs, MediaCapabilities, EME, WebRTC ICE and codecs, sensors, battery, connection, media
devices, speech voices, permissions, Intl output, system colors, media type answers), render (canvas geometry
and text, encoders, DOMRect, emoji, per-script text runs, canvas noise and default form controls).
The system's own font list (Local Font Access) leaves out names that work in a page: Windows lists Segoe UI Semibold as
a style of Segoe UI, a Mac lists neither Courier nor Times. `fonts.by_name` therefore has the names the probe finds, beside
the list in `fonts.families`.
Every name has a status, including when the browser cannot report a value. Benchmarks, camera and microphone
modes and the full list of installed fonts are optional.

`render.form_controls` measures the box and computed style of 18 controls in one 600 × 1200 CSS pixel frame
with no page stylesheet. The frame uses 100% text size adjustment where supported. If a control is missing or
the text field has no layout, the observation is unavailable. Changes count as measurement variation.

**The hardware and system detail** ([DEEP.md](DEEP.md), `src/core/collect/deep/`) follows the three runs, once: 51
observations that are measured, not asked for. They run one at a time, so that a timing is not taken while another probe
works, and they join the first run's snapshot under names of their own: no earlier observation changes its meaning. A
probe whose answer should not vary reads it twice in a row and notes whether both readings agree. The other ones keep
every sample. The probe that has crashed a browser (`capabilities.ai_availability`) runs near the end, and with
`--autosave` the runs are saved before the part begins. These observations take no part in the verdict or in the stable
ID yet.

**Order matters.** The page notes three things before it asks for the camera, because a granted camera changes them: the
device list, the WebRTC candidates (browsers hide local addresses until then) and the pointer events of the first taps.
A capture holds a screen wake lock where the browser has one.

**Nothing may lose the runs.** Every step between the last run and the first save has a deadline: the camera's answer,
the device list, the server, the workers, the page's own checks. The hardware detail waits at most 30 seconds for the save
before it, which then goes on beside it; the complete capture is sent up to four times (`src/app/keep.ts`). The saves of
one capture carry its `capture` id and a `stage`: the server stores a stage once, whatever is sent again, and links the
stages with `replaces`. The first run's document travels once, the list of installed fonts once per different list, and a
capture that would still be over 4 MiB goes without the later runs' documents (`left_out`). In a tab that is not in front
the camera request and the automatic start wait until it is.

**Clocks.** Safari's and WebKitGTK's clock has steps of 1 ms. There a benchmark sample is the mean of as many repeats as
fill 40 ms (its `repeats`), and `display.frame_pacing` takes the refresh rate from the whole span, not from one frame.

## Three runs: AVG ± threshold

The whole collection runs three times; each run is fresh (`newRun()`: new workers, frames and echo requests).
Every value is flattened to its leaves (arrays over 64 items count as one hashed value) and compared across runs:

- **Numbers** get LDS Device Lab's statistics (`src/core/stats.ts`, the same formulas as LDS's
  `backend/lds/devicelab/stats.py` and its control medians): **AVG** = mean, median, **± threshold** = the farther
  Tukey fence (Q1 − 1.5·IQR, Q3 + 1.5·IQR; quantiles by linear interpolation, R type 7) from the mean (exactly 0 when
  the readings are equal), and **stability** by Device Lab's benchmark rule: unstable when cv > 0.15, or when ≥ 25 %
  are outliers with cv > 0.05. A later reading outside AVG ± threshold is an outlier by that same rule. Benchmark
  medians (when benchmarks run) are compared the same way.
- **Other values** are stable or changing.
- A change in a **measurement** (method `measurement`, timings, latencies, live readings such as battery, network
  estimate and heap) is expected. A change in a **deterministic** value is listed as **noise or randomisation**
  (canvas or audio farbling, an antidetect's per-read jitter). Per-profile noise that is the same on every read
  (Brave's per-site seed, LDS's static profile noise) is invisible to repetition; known-answer tests catch it: the
  collectors' readbacks (`render.canvas_noise`, `audio.noise`) and the page's own (`src/app/noise.ts`): a known image
  whose every pixel differs from its neighbours (noise that spares flat areas still lands on it) must come back
  unchanged through `getImageData()` and through `toDataURL()` → `<img>` → canvas; an offline-rendered constant 0.1
  must stay float32 0.1 (its low mantissa bits are set).

## Tampering: eleven realms

`public/realm-probe.js` (LDS's lie probe, rewritten for any engine) runs in the page, an about:blank frame, a frame
in that frame, a srcdoc frame, a sandboxed srcdoc frame, a worker started by the frame, and dedicated (URL, blob:,
nested), shared and service workers. For about 110 fingerprint APIs (55 in workers) it checks what a native member never shows:

| Flag | Native rule |
|---|---|
| `source-text`, `text-name` | `Function.prototype.toString` gives `function name() { [native code] }` with the function's own name (a V8 Proxy shows an empty name) |
| `name` | `name` is the key (getters: `get key`) |
| `own-toString`, `toString-differs` | no own `toString`; `f.toString()` equals the prototype's |
| `foreign-proto` | methods and getters inherit from this realm's `Function.prototype` |
| `keys`, `constructible`, `not-constructible`, `callable` | own keys are exactly `length`, `name`; methods are no constructors; DOM constructors are and throw without `new` |
| `descriptor` | WebIDL shape (configurable; enumerable for IDL members, not for JavaScript builtins) |
| `instance-own` | nothing is defined on `navigator` or `screen` themselves |
| `no-receiver-check`, `foreign-error`, `stack`, `stack-frames` | a member called on a foreign object throws (or rejects with) a TypeError of its realm; in V8 no JavaScript frame sits between the throw and the caller |
| `toString-differs-across-realms` | a fresh frame's pristine `toString` reads the same text (window realms) |

The values every realm must report alike (navigator, UA-CH, Intl, time zone offsets, WebGL in OffscreenCanvas, a
canvas drawing's hash, screen, window position, outer size, pointer and plugin count in windows, and in server mode the headers the server saw on each
realm's request) are compared across realms, and CSS media queries built from the JavaScript screen values must
match in the CSS engine. No rule mutates the prototype of a native function.

## Verdict

Every signal is listed with its status, value and an explanation behind (?). [SIGNALS.md](SIGNALS.md) catalogues
every inconsistency LDS has observed or learned to detect, with its source, the real devices that show it anyway, its
severity and the check here that covers it.

| Group | Signals |
|---|---|
| Consistency | UA ↔ Client Hints (OS, version, mobile); UA ↔ `navigator.platform`; navigator strings (vendor, appVersion, productSub, full version, platformVersion); the JavaScript engine and API set ↔ the UA's engine; features ↔ the UA's version; CPU architecture (NaN sign) ↔ hints and GPU; memory and thread values; GPU ↔ OS (Direct3D/Metal/Adreno/Mesa; software renderers warn); shader backend ↔ OS; GPU limits ↔ each other and the GPU; fonts ↔ OS (system font, family count, Windows 11 fonts ↔ platformVersion, emoji font); system font keywords and colors ↔ OS; speech voices ↔ OS and browser; codecs and content protection ↔ browser and GPU; media device order; permission states; time zone name ↔ clock offsets; languages (Chromium's UI-language Intl locale); screen, window and input plausibility; CSS ↔ JavaScript; worker and frame values |
| Device hardware | cameras: a phone has some (one is listed before permission, all after), front and back (facingMode, Android's "camera N, facing back"), a back camera with torch/zoom/focus or 4:3 modes; webcams on a phone, phone cameras on a desktop and virtual cameras (OBS, ManyCam …) are flagged. Microphones and speakers: a phone has a microphone; WebKit lists speakers only after a capture permission, Chromium its default one at once. Motion sensors on an Android phone (iOS needs a gesture-bound permission: info). Speed: benchmark medians against per-class ranges from real devices (`src/app/speed-ranges.json`, built by `scripts/speed_ranges.py`, only min/max per class with the number of devices; advisory). Real cores: one worker against 2 × hardwareConcurrency workers. Timer resolution: 0.1 ms in Chromium, 1 ms in WebKit |
| Tampering | lies in any realm; WebGL answers a native engine never gives (renderer before `getExtension`, limits not enforced, listed extensions missing, renderer read rate); getter cost and the stack API |
| Automation | webdriver, Headless UA, driver globals, stealth traces (constructible `chrome.runtime`, iframe proxy), notification permission bug, no `window.chrome` or plugins on desktop Chrome, plugins ↔ PDF viewer, SwiftShader in workers, outer size 0; the CDP console probe (weak since V8's 2025 fix, so a warning); like-headless hints (information) |
| Noise | changes between runs; canvas and audio known-answer readbacks; the PNG export round trip and the offline constant; canvas paths (sub-rectangle, OffscreenCanvas, cleared canvas, 64 px shift); WebGL `readPixels` ↔ PNG ↔ `drawImage`; audio buffers; element rects across APIs and the 1/64 px grid, `measureText('')` |
| Network | TLS GREASE, cipher list, ML-KEM and ECH ↔ the UA's browser; HTTP/2 SETTINGS, window and pseudo-header order ↔ the UA's engine; TCP initial TTL ↔ UA OS; HTTP User-Agent, Accept-Language, Client Hints and DNT ↔ JavaScript, Global Privacy Control from Chrome; p0f OS ↔ UA OS; WebRTC (STUN) address ↔ HTTP address; WebRTC candidates without a STUN server (server-reflexive ones are invented) |

Verdict: any fail → **Inconsistent**, any warning → **Needs attention**, else **Consistent**. Proxies and VPNs make
the TCP/p0f and WebRTC rows differ by design, so those warn rather than fail.

## Stable ID and hashes

The stable ID hashes (cyrb53, 53 bits, no secure context needed) the canonical JSON of the stable components (OS,
architecture, CPU count and memory, math, GPU strings, WebGL extensions, limits and precision, screen, colour depth,
DPR, gamut, audio rate, channels and render hash, fonts, coverage, time zone, languages, browser family and engine,
codecs, canvas, text metrics, emoji, DOMRect and default form controls) that stayed the same across runs.
With every component available the ID covers up to 38 components. The page lists excluded components next to the ID
and displays hashes for each surface and value. The ID excludes version numbers and window sizes. The report includes
the ID whenever you send a capture or the server saves it automatically.

## Exports

- **Export for LDS**: the first run's `lds.device-snapshot` document, exactly what LDS's Device Lab imports
  (Device Lab → Import).
- **Export JSON**: `lds-capture.report` v1: the three runs, the realms, the server's view and the analysis.
- **Send to server** (server mode only, off until pressed, needs a token): `{snapshot, report}`, which LDS imports as a
  capture run.
- **Autosave** sends the snapshot and report automatically to `/api/autosave` without a token. The page shows
  the storage notice on opening.

## What is not done (and why)

- No IP geolocation or ASN: it needs a database whose licence the deployer chooses; the time zone ↔ IP check is
  therefore not made.
- No behavioural (mouse/keyboard) bot score, no port scans, no DNS-leak test.
- No Gecko-specific checks (project rule); the page uses standard web APIs only.
- JA4T and JA4H strings are not emitted (FoxIO License 1.1): the raw SYN fields and the p0f signature are.
