# lds-capture design

What the page collects, how it judges, and why. Part 1 is the design as built; part 2 is the research it rests on
(what CreepJS, FingerprintJS, Pixelscan, iphey, BrowserScan, BrowserLeaks, AmIUnique, Cover Your Tracks, sannysoft,
Incolumitas and the network fingerprints read and how they judge, with sources).

## Part 1. The design as built

### Modes

| | Static (GitHub Pages, any static host) | Server (`server/server.py`) |
|---|---|---|
| How the page knows | no `<meta name="lds-capture-server">`: no request is made to find out | the server writes the meta into `index.html` |
| Browser surfaces, runs, realms, verdict, exports | yes | yes |
| Requests | none (the page's own files only); WebRTC public address through a public STUN server only when the visitor ticks it, with a (!) saying that server sees the IP | the page's server only: `/api/net`, the echo, its own STUN; `/api/submit` on "Send to server" with a token or `/api/autosave` when the operator enables `--autosave` |
| TLS (JA3, JA4, every field in order), HTTP/2 (Akamai), header order, TCP SYN (p0f signature), QUIC Initial | "needs your own server" | the echo (`tls_echo.py`, its own TLS termination on its port) |
| p0f (OS, link/MTU, distance, uptime) | — | p0f's API socket, when p0f runs |
| WebRTC public address | opt-in public STUN | own STUN responder (RFC 8489 Binding) |

### Collection

lds-capture 1.1.0 uses collector 1.18.0 in `src/core`. It measures platform and UA-CH, CPU and math, GPU
(WebGL, WebGL2, WebGPU per power preference), display and media queries, audio (offline renders, noise, latency), fonts (probe or Local Font Access) and text metrics, browser
(languages, time zone and its engine data, inputs, headless inputs, worker scopes, iframe parity, navigator extras),
capabilities (APIs, codecs, MediaCapabilities, EME, WebRTC ICE and codecs, sensors, battery, connection, media
devices, speech voices, permissions, Intl output, system colors, MixVisit's media types), render (canvas geometry
and text, encoders, DOMRect, emoji, per-script text runs, canvas noise and default form controls).
Every name has a status, including when the browser cannot report a value. Benchmarks, camera and microphone
modes and the full list of installed fonts are optional.

`render.form_controls` measures the box and computed style of 18 controls in one 600 × 1200 CSS pixel frame
with no page stylesheet. The frame uses 100% text size adjustment where supported. If a control is missing or
the text field has no layout, the observation is unavailable. Changes count as measurement variation.

### Three runs: AVG ± threshold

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

### Tampering: eleven realms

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
match in the CSS engine. CreepJS's lie tests (part 2, §2.18) are covered by these rules except those that mutate
prototypes of native functions.

### Verdict

Every signal is listed with its status, value and an explanation behind (?). [SIGNALS.md](SIGNALS.md) catalogues
every inconsistency LDS has observed or learned to detect, with its source, the real devices that show it anyway, its
severity and the check here that covers it.

| Group | Signals |
|---|---|
| Consistency | UA ↔ Client Hints (OS, version, mobile); UA ↔ `navigator.platform`; navigator strings (vendor, appVersion, productSub, full version, platformVersion); the JavaScript engine and API set ↔ the UA's engine; features ↔ the UA's version; CPU architecture (NaN sign) ↔ hints and GPU; memory and thread values; GPU ↔ OS (Direct3D/Metal/Adreno/Mesa; software renderers warn); shader backend ↔ OS; GPU limits ↔ each other and the GPU; fonts ↔ OS (system font, family count, Windows 11 fonts ↔ platformVersion, emoji font); system font keywords and colors ↔ OS; speech voices ↔ OS and browser; codecs and content protection ↔ browser and GPU; media device order; permission states; time zone name ↔ clock offsets; languages (Chromium's UI-language Intl locale); screen, window and input plausibility; CSS ↔ JavaScript; worker and frame values |
| Device hardware | cameras: a phone has some (one is listed before permission, all after), front and back (facingMode, Android's "camera N, facing back"), a back camera with torch/zoom/focus or 4:3 modes; webcams on a phone, phone cameras on a desktop and virtual cameras (OBS, ManyCam …) are flagged. Microphones and speakers: a phone has a microphone; WebKit lists speakers only after a capture permission, Chromium its default one at once. Motion sensors on an Android phone (iOS needs a gesture-bound permission: info). Speed: benchmark medians against per-class ranges from real devices (`src/app/speed-ranges.json`, built by `scripts/speed_ranges.py`, only min/max per class with the number of devices; advisory). Real cores: one worker against 2 × hardwareConcurrency workers. Timer resolution: 0.1 ms in Chromium, 1 ms in WebKit |
| Tampering | lies in any realm; WebGL answers a native engine never gives (renderer before `getExtension`, limits not enforced, listed extensions missing, renderer read rate); getter cost and the stack API |
| Automation | webdriver, Headless UA, driver globals, stealth traces (constructible `chrome.runtime`, iframe proxy), notification permission bug, no `window.chrome` or plugins on desktop Chrome, plugins ↔ PDF viewer, SwiftShader in workers, outer size 0; the CDP console probe (weak since V8's 2025 fix, so a warning); CreepJS's like-headless hints (information) |
| Noise | changes between runs; canvas and audio known-answer readbacks; the PNG export round trip and the offline constant; canvas paths (sub-rectangle, OffscreenCanvas, cleared canvas, 64 px shift); WebGL `readPixels` ↔ PNG ↔ `drawImage`; audio buffers; element rects across APIs and the 1/64 px grid, `measureText('')` |
| Network | TLS GREASE, cipher list, ML-KEM and ECH ↔ the UA's browser; HTTP/2 SETTINGS, window and pseudo-header order ↔ the UA's engine; TCP initial TTL ↔ UA OS; HTTP User-Agent, Accept-Language, Client Hints and DNT ↔ JavaScript, Global Privacy Control from Chrome; p0f OS ↔ UA OS; WebRTC (STUN) address ↔ HTTP address; WebRTC candidates without a STUN server (server-reflexive ones are invented) |

Verdict: any fail → **Inconsistent**, any warning → **Needs attention**, else **Consistent**. Proxies and VPNs make
the TCP/p0f and WebRTC rows differ by design, so those warn rather than fail.

### Stable ID and hashes

The stable ID hashes (cyrb53, 53 bits, no secure context needed) the canonical JSON of the stable components (OS,
architecture, CPU count and memory, math, GPU strings, WebGL extensions, limits and precision, screen, colour depth,
DPR, gamut, audio rate, channels and render hash, fonts, coverage, time zone, languages, browser family and engine,
codecs, canvas, text metrics, emoji, DOMRect and default form controls) that stayed the same across runs.
The page lists excluded components next to the ID and displays hashes for each surface and value. The ID
excludes version numbers and window sizes. The report includes the ID whenever you send a capture or the
server saves it automatically.

### Exports

- **Export for LDS**: the first run's `lds.device-snapshot` document, exactly what LDS's Device Lab imports
  (Device Lab → Import).
- **Export JSON**: `lds-capture.report` v1: the three runs, the realms, the server's view and the analysis.
- **Send to server** (server mode only, off until pressed, needs a token): `{snapshot, report}`, which LDS imports as a
  capture run.
- **Autosave** sends the snapshot and report automatically to `/api/autosave` without a token. The page shows
  the storage notice on opening.

### What is not done (and why)

- No IP geolocation or ASN: it needs a database whose licence the deployer chooses; the time zone ↔ IP check is
  therefore not made.
- No behavioural (mouse/keyboard) bot score, no port scans, no DNS-leak test (part 2, §3).
- No Gecko-specific checks (project rule); the page uses standard web APIs only.
- JA4T and JA4H strings are not emitted (FoxIO License 1.1, part 2 §5): the raw SYN fields and the p0f signature are.

---

## Part 2. Research: what fingerprint tools collect and how they judge (2026-12-02)

Purpose: the input for choosing lds-capture's universal set of surfaces, consistency checks, lie checks, headless
checks, the stable ID and the noise test (3 runs). Every row cites a source: `[n]` is a public source from §6,
"LDS comparison" is what LDS found comparing its identities with real devices, antidetect browsers and the checkers,
`LP` is LDS's lie probe (its checks are this repository's `public/realm-probe.js`), `CAT` is the collector catalog
(`src/core/collect/catalog.ts` and `scopes.ts`).

Conventions:
- Closed sites (Pixelscan, iphey, BrowserScan, BrowserLeaks, sannysoft) are described by what they show and flag:
  their public pages plus our measured runs. No code of theirs is copied or proposed.
- "(unverified)": not confirmed from a source opened for this document.
- Gecko-only checks that the tools carry are left out (project rule: no Firefox work).
- Real browsers that protect privacy (Safari Advanced Fingerprinting Protection, Brave) are not labelled as lying.
  FingerprintJS skips canvas and audio on Safari 17+ for that reason [17], and CreepJS has Brave-specific branches [6].

---

### 1. Tools overview

| Tool | Open / closed | Licence (exact, link) | What it is for | How it presents a verdict |
|---|---|---|---|---|
| CreepJS | open | MIT [1]. The README adds a trademark policy: the name "CreepJS" may not be used for commercial products or public websites, and public forks must be renamed [1] | Research and education about anti-fingerprinting weaknesses. Not meant as a library [1] | Hash per section. Red "lies (N)" and "trash (N)" lists. Headless, "like headless" and stealth shown as % of flags that fired. "FP ID" plus a "Fuzzy" hash [3][6] |
| FingerprintJS (OSS) | open | **MIT from v5.0.0** [9][10]. v4.x was **BSL 1.1** (v4.0.0 LICENSE: Change Date four years after each release, Change License MIT) [11]. v3.x MIT [12]. Latest release v5.3.0 (2026-10-07) [18] | Client-side visitor identifier | `visitorId` hash plus `confidence.score` (a constant per platform), no verdict [14][15] |
| BotD | open | MIT (LICENSE of v2.0.0, 2025-11-04, and of v1.9.1) [19] | Client-side bot detection | `{bot: true, botKind}` or `{bot: false}`, first detector that fires [19] |
| fpscanner (A. Vastel) | open | MIT (GitHub licence field) [20] | Self-hosted fingerprinting and bot detection. The old "Fingerprint Scanner" tests on sannysoft link to it [44] | per-test result (unverified beyond the repo description) |
| MixVisit (backend of iphey) | lite client open, server closed | `mixvisit-service/mixvisit`: MIT [54]. iphey's own code is closed | Fingerprint plus reputation | see iphey |
| Pixelscan | closed | none published | "Fast multi-check tool for detection analysis" [45]: fingerprint, proxy and bot cards | Fingerprint card: "consistent/inconsistent", "Masking detected/No masking detected". It can stay on "Collecting Data…" |
| iphey | closed | none published | "How trustworthy is your identity": tiles Browser, Location, IP address, Hardware, Software [46] | Trustworthy / Suspicious / Unreliable, a score and a codename (whale, butterfly, wine, light) |
| BrowserScan | closed | none published | Sections: summary, IP, location, hardware, browser, software, port scan, DNS leak, bot detection [47] | "Browser fingerprint authenticity: N %" with per-item deductions (e.g. "WebGL exception −5 %"), bot check "Normal" [47] |
| BrowserLeaks | closed | none published | Raw test pages: IP, JS, WebRTC, canvas, WebGL, WebGPU, fonts, ClientRects, CSS media queries, Client Hints, TLS (JA3/JA4), HTTP/2 (Akamai), QUIC, TCP/IP, DNS [48] | Raw values, no overall verdict [48] |
| AmIUnique | site closed; old source open | Old version `DIVERSIFY-project/amiunique`: MIT (last push 2020). The FAQ says the new version will be open-sourced "soon" [49][50]. Android app: AGPL-3.0 [51] | Uniqueness research | Uniqueness plus statistics per attribute. The formula is not published on the FAQ [49] |
| EFF Cover Your Tracks | open | AGPL-3.0 [53] | Tracker-protection and uniqueness test | Uniqueness score against "visitors we've observed recently" [52]. Totals are recomputed per 45-day epoch [53] |
| bot.sannysoft.com | closed page | none published | Classic headless tests ("Intoli.com tests + additions", fpscanner) [44] | Per-row "passed" or "failed" [44] |
| bot.incolumitas.com, Incolumitas blog | page closed; TCP/IP tool `zardaxt` proprietary ("All Rights Reserved") [43] | — | Bot and proxy detection: behavioural score, latency, WebRTC, TCP/IP OS, open ports, datacenter IP, DNS leak, time zone, proxy headers [41][42] | Behavioural score from 0 (bot) to 1 (human) plus per-test results [42] |
| FoxIO JA4 / JA4+ | open | **JA4: BSD 3-Clause** (`LICENSE-JA4`). **JA4S, JA4H, JA4L, JA4LS, JA4X, JA4SSH, JA4T, JA4TS, JA4TScan, JA4D, JA4D6 and later methods: FoxIO License 1.1, patent pending** [21][22][23] | Network fingerprints | Fingerprint strings |
| Akamai HTTP/2 fingerprint | paper | White paper (Black Hat EU 2017). No licence terms for the format found (unverified) [27] | Passive HTTP/2 client fingerprint | `S[;]\|WU\|P[,]#\|PS[,]` string [27] |
| p0f v3 | open | GNU LGPL ("Distributed under the terms and conditions of GNU LGPL" in `p0f.c`; the unofficial mirror ships LGPL 2.1 text). Latest release on the author's page: 3.09b [28][29] | Passive TCP/IP OS and link fingerprint | OS guess, distance, link type, uptime, NAT and `bad_sw` flags through a unix-socket API [28] |
| tls.peet.ws (TrackMe) | open | GPL-3.0 [30] | Echo of TLS, HTTP/2 and HTTP/1 fingerprints | Raw JSON (JA3, JA4, Akamai string; other fields unverified) |
| rebrowser-bot-detector | open, no licence detected | GitHub reports no licence, so all rights are reserved by default (unverified whether a licence exists elsewhere) [39] | Puppeteer and Playwright leak tests (CDP) | per-test |
| headless-cat-n-mouse | open | Apache-2.0, last push 2021 [55] | Historic headless detections versus evasions | per-test |

---

### 2. Surfaces

**Verdict classes that the tools use** (lds-capture should keep them apart and name each one):
1. *fact*: a value, no judgement;
2. *inconsistent*: two readings that must agree do not (HTTP against JS, page against worker, OS against fonts);
3. *tampered (lie)*: the API was changed in JS (prototype, toString, descriptors, Proxy), as CreepJS "lies" [2];
4. *implausible (trash)*: a value outside what real devices give (CreepJS "trash" [4]);
5. *noised*: readings differ between repeats, or known-answer tests fail;
6. *privacy protection*: noise or blocking that a real privacy browser applies by design;
7. *automation*: headless, webdriver or CDP evidence.

#### 2.1 navigator / UA / Client Hints

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | `navigator.*` (UA, appVersion, platform, HC, deviceMemory, plugins, mimeTypes, `userAgentData` with high-entropy values); the same in workers [5][6] | Prototype lies on every Navigator getter [2]. **Trash**: appVersion ≠ UA, extra spaces, gibberish UA, deviceMemory not in {0.25 … 32}, "available memory > device memory", **UA version contradicts the version estimated from CSS, JS and Window features** [4]. **Worker**: page ≠ worker for platform, UA, HC or deviceMemory ("does not match worker scope"); worker platform OS ≠ UA OS; JS engine ≠ UA engine; UA-CH version ≠ UA version; fake `platformVersion` [5] |
| FingerprintJS | `userAgentData` (brand names without GREASE brands and **without versions**, mobile, platform, architecture, bitness, model, platformVersion), platform, vendor, vendorFlavors, osCpu, HC, deviceMemory, languages, plugins, pdfViewerEnabled, cookiesEnabled [13][17] | No judgement; the values only feed the hash |
| BotD | UA, appVersion, productSub, languages, plugins, mimeTypes, webdriver, `window.external`, `eval.toString().length`, `Function.prototype.bind`, error trace, notification permission, `connection.rtt`, `process`, window size, distinctive globals [19] | Each detector checks expected values for the claimed engine (e.g. eval length, productSub) and returns a bot kind |
| Pixelscan | HTTP UA and JS UA; `Sec-CH-UA*` and `userAgentData`; worker UA; own properties on `navigator`; platform against language; cores and memory | Any of them inconsistent gave "Masking detected" |
| iphey | Browser and Software tiles. The server compares the visit with a database of real users [46] | Observed: unsigned Chromium builds under Chrome's name, and protected-content answers that disagree with the UA, got "whale"; Chrome on iOS gets "wine" even on a real iPhone |
| BrowserScan | Browser, OS, headers against JS [47] | Authenticity % with deductions |
| BrowserLeaks | `/client-hints`: HTTP and JS hints side by side [48] | Shows them, no verdict |
| sannysoft | UA (HeadlessChrome), webdriver, `window.chrome`, permissions, plugins length and type, languages [44] | Per-row failed |

**Universal choice for lds-capture.**
- Read: UA, appVersion, platform, vendor, HC, deviceMemory, `languages`, and UA-CH low- and high-entropy values
  (brands, fullVersionList, platform, platformVersion, architecture, bitness, model, wow64, formFactors). Read them
  in the page, all three worker kinds and an iframe (CAT has `ua_data`, `worker_scopes`, `iframe_parity`).
  Server mode adds the UA header and `Sec-CH-UA*` (sent with `Accept-CH`/`Critical-CH`).
- Checks:
  - HTTP ≡ JS for UA and UA-CH;
  - page ≡ workers ≡ iframe;
  - UA OS ≡ `platform` ≡ UA-CH platform;
  - UA major ≡ UA-CH major ≡ the version range estimated from features (CreepJS idea);
  - Windows: `platformVersion` major ≥ 13 means Windows 11 [36];
  - deviceMemory in the allowed set; HC plausible;
  - JS engine (from errors and math, §2.14) ≡ the UA's engine.
- A worker's `navigator.language` that differs from the Intl locale is **info only**: real Chrome does this
 .

#### 2.2 Screen / window

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | `screen.*`, DPR, `matchMedia` | Lie "failed matchMedia" when `(device-width/height)` ≠ screen; lie "lied dpr" when `(resolution: Ndppx)` ≠ DPR (not checked on WebKit); width > 800 with no taskbar lowers entropy [7]. Like-headless: `noTaskbar` (screen = avail), `hasVvpScreenRes` (inner or visualViewport = screen) [3] |
| FingerprintJS | screenResolution, colorDepth, screenFrame (rounded to 10 px; skipped on Safari 17+) [17] | Hash only |
| BotD | window size [19] | outer size checks (exact rule unverified) |
| LP | CSS against JS (device-width, resolution, color, width, height); `outer == inner`; outer > screen | `outer == inner` and outer > screen are caught without any reference |

**Universal choice.**
- Read: screen and avail (with left/top), inner, outer, screenX/Y, DPR, color and pixel depth, orientation type and
  angle, visualViewport, `getScreenDetails()` when granted (CAT `display.*`).
- Checks:
  - media queries ≡ JS values;
  - avail ≤ screen; inner ≤ outer; on desktop outer ≤ screen;
  - orientation ≡ dimensions;
  - DPR plausible for the UA's OS and form factor.
- Weak hints, info only: screen = avail; inner = screen.

#### 2.3 GPU / WebGL / WebGPU

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Parameters, extensions, unmasked vendor and renderer, image hash; the renderer in a worker [5][6] | **Trash**: renderer confidence A/C/F (known parts, extra spaces, broken `ANGLE (...)` structure, gibberish); "suspicious gpu"; "suspicious capabilities"; "webgl/webgl2 mirrored params mismatch" [4][7]. **Stealth** `hasBadWebGL`: page renderer ≠ worker renderer. **Like-headless** `hasSwiftShader` [3]. The stable ID keeps a compressed GPU name (model digits zeroed) only when confidence ≠ low [6]. A params hash missing from its list is red even for a real Apple M4 |
| FingerprintJS | `webGlBasics` (version, vendor, renderer, unmasked, GLSL); `webGlExtensions` (context attributes, parameters, shader precisions, extensions, extension parameters, unsupported extensions) [17] | Hash only |
| BotD | vendor and renderer [19] | "Brian Paul" / "Mesa OffScreen" gives headless_chrome |
| Pixelscan | WebGL strings of the page and of a worker | Inconsistent strings gave "Masking detected" |
| BrowserScan | Unmasked strings | "WebGL exception −5 %" for a renderer string answered by a script |
| LP | Answers without `getExtension`; extension object identity; params as new typed arrays; limits actually enforced | A spoofed answer before `getExtension` or a claimed GPU with SwiftShader pixels is caught without any reference |

**Universal choice.**
- Read: WebGL1/2 strings, all parameters, precisions, extensions and their parameters, context attributes, a small
  render hash, and the translated-shader language. WebGPU: adapter info, features, limits, preferred canvas format,
  and every adapter per `powerPreference` (CAT `gpu.*` has all of these).
- Checks:
  - page ≡ worker ≡ iframe for strings and params;
  - renderer string ≡ OS (ANGLE D3D11 means Windows, Metal means Mac, Adreno/Mali means Android);
  - WebGPU vendor and architecture ≡ WebGL renderer;
  - the renderer is well-formed (CreepJS confidence idea, own implementation);
  - SwiftShader or llvmpipe on a desktop UA is info (it can be a VM).
- No "known GPU list" verdict: real new GPUs fail such lists.

#### 2.4 Canvas

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Image, paint, text "A" and emoji data URLs; text-metrics sums; emoji set [7] | **Lies**: `getPixelMods` (random 8×8 canvas drawn and copied, pixels compared); "pixel data modified" (a cleared canvas must read all zeros); "metric noise detected" (`measureText('')` box values not integers). **Trash**: a 2×2 low-entropy image not in its per-engine known list gives "suspicious pixel data" [7] |
| FingerprintJS | Winding, geometry image, text image [17] | Text drawn once and encoded twice; if the two differ: "unstable", excluded from the ID. Skipped on Safari 17+ (noised in private mode) [17] |
| Pixelscan | Canvas noise | Gave "Masking detected" |
| BrowserScan | Canvas hash | "Canvas Tampering" flag (as a check we listed; rule unverified) |
| iphey | Canvas hash (MixVisit) | Compared with real-user data |
| LP | Known pixels; PNG decode ≡ `getImageData`; sub-rectangle ≡ whole; `drawImage` copy; `put`→`get` round-trip; 64 px shift invariance; element ≡ OffscreenCanvas ≡ worker | Each a separate integrity flag |

**Universal choice.** CAT already has `canvas_geometry`, `canvas_text`, `canvas_encoders`, `canvas_noise` and
`canvas_cpu`. Add LP's known-answer and cross-path set (§2.19) and run it in the page, a worker and an iframe. No
"known image list" verdict (CreepJS's list is per engine and goes stale); a hash is a *fact*.

#### 2.5 Fonts, text metrics, DOMRect, SVG, emoji

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | FontFace loads of a list; system fonts as a "platform hint"; DOMRect, emoji DOMRect, SVG `getComputedTextLength`, TextMetrics [1][3] | **Lies** in `Element.getClientRects`: "equal elements mismatch", "failed math calculation", "failed unshift calculation", "unknown ghost dimensions", "unknown rotate dimensions"; SVG "failed unshift calculation". **Trash**: "<OS> system and fonts are uncommon" [7]. Platform hint "Arial" can show on a real Mac |
| FingerprintJS | Width probe of a family list; `fontPreferences`: widths for default, apple (`-apple-system-body`), serif, sans, mono, min (1px), system (`system-ui`) [17] | Hash only |
| Pixelscan | Font families of the claimed OS | Mac: a missing family gave "Masking detected". Windows: a missing family gave no verdict ("Collecting Data…") |
| iphey | Font families | Too few Windows families on a Windows UA gave "butterfly" |
| BrowserLeaks, AmIUnique, BrowserScan | Font list, ClientRects [48][49][47] | Shown, no rule published |
| LDS comparison | ClientRects against IntersectionObserver and the 1/64 px LayoutUnit grid | Noise off the grid is caught without any reference |

**Universal choice.**
- Read: family set by width probe (canvas and DOM), `document.fonts.check` (only its *false* answers mean
  something: LP note), FontFace `local()` loads, `queryLocalFonts` under a user gesture, text metrics, DOMRect of
  glyph runs, SVG text length, emoji metrics per script, and CSS system font keywords (CAT `fonts.*`,
  `render.text_metrics`, `dom_rects`, `emoji_metrics`, `text_scripts`).
- Checks:
  - families exclusive to one OS ≡ the UA's OS;
  - canvas width ≡ DOM width for the same font;
  - rects on the 1/64 grid and ≡ Range/IntersectionObserver rects;
  - repeats equal.

#### 2.6 Audio

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Offline oscillator → compressor → analyser; sample sums; frequency and time-domain sums [7] | **Lies**: "audio is fake"; "getChannelData and copyFromChannel samples mismatch"; "sample noise detected" (a known value written with `copyToChannel` must read back unchanged); AnalyserNode frequency lie. **Trash**: every sample unique ("N unique samples of N is too high"); "suspicious frequency data". A known-sums list per engine [7] |
| FingerprintJS | Triangle oscillator at 10 kHz → compressor; hash of samples 4500–5000; `audioBaseLatency` [17] | Skipped on Safari 17+ ("KnownForAntifingerprinting") [17] |
| Pixelscan | Audio fingerprint | Judged against the claimed OS (rule unpublished) |
| iphey | Audio hash | Compared with real-user data |
| LDS comparison | Oscillator antisymmetry; `ConstantSource(0.5)` must render exactly 0.5 | Catches added noise without any reference |

**Universal choice.**
- CAT `audio.*` already covers the offline render hash, compressor sum, rates, latencies, `noise` and
  `buffer_integrity`.
- Keep the known-answer checks: ConstantSource exact, `copyToChannel`→`getChannelData`, copy ≡ get, antisymmetry.
- Hash = *fact*; it decides nothing alone.

#### 2.7 Speech voices

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | `speechSynthesis.getVoices()`, warmed up at start [2] | 0 voices shows "blocked" |
| LP | Voice list | A Mac identity with 0 voices, or Windows voices (David, Mark, Zira) on a non-Windows UA |

**Universal choice.**
- Read: name, lang, `localService`, default and `voiceURI`, after `voiceschanged` with a timeout (CAT
  `speech_voices`).
- Checks:
  - local voice vendor ≡ UA OS (Microsoft names mean Windows, Apple names mean Apple);
  - default voice language ≈ `languages[0]` (soft).
- 0 voices is *info*: many real Linux and headless setups have none (unverified per distribution).

#### 2.8 Media devices and codecs

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | mimeTypes, device counts [6] | Plugin lies "missing mimetype", "invalid mimetype" [2] |
| iphey (MixVisit) | "Mime Types": media type answers (`canPlayType`, `MediaSource.isTypeSupported`, `MediaRecorder.isTypeSupported`), hashed | Hash compared with real users |
| AmIUnique | Audio and video formats [49] | Statistics |
| iphey | EME (Widevine) | "whale" for unsigned Chromium builds under Chrome's name |
| LDS comparison | `enumerateDevices` before permission | Anomalies: 3 devices with 128-character `groupId` (GoLogin) |

**Universal choice.**
- Read: `canPlayType`, MSE, MediaRecorder, `MediaCapabilities.decodingInfo`, WebCodecs `isConfigSupported` and
  `RTCRtpSender.getCapabilities` over a fixed list. Read the shape of `enumerateDevices()` before permission (count
  per kind, empty labels, id lengths). Probe EME key systems for presence only. CAT has `video_codecs`,
  `audio_codecs`, `media_caps`, `eme`, `webrtc_codecs`, `media_devices` and `mixvisit_mime`.
- Checks: codec answers ≡ engine and OS of the UA; device shape ≡ engine.
- `generateRequest()` runs once, only for desktop Chromium under a Windows or macOS user agent (Android asks the person
  about protected content), and keeps only the first message's type and the `client_info` names (OS, architecture, model,
  CDM version; no client token, no certificate): a VMP-signed Chrome or Edge asks for the service certificate first (privacy mode),
  an unsigned build sends its client info in clear (iphey's "whale"; benchmark, `BENCHMARK.md`). Blocked protected
  content gives nothing.

#### 2.9 Time zone, Intl, locale

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Intl time zone; offset history (year 1113) to "measure" the location; `Date` string; Intl module [8] | **Lies** on `Date.getTimezoneOffset`, `Intl.DateTimeFormat.resolvedOptions` and `Intl.RelativeTimeFormat.resolvedOptions` taint the section [8]. Worker: `localeEntropyIsTrusty` (engine currency locale ≡ system); `localeIntlEntropyIsTrusty` (language list contains the Intl locale) [5] |
| FingerprintJS | timezone, `dateTimeLocale` [13] | Hash only |
| iphey, BrowserScan, Incolumitas | JS time zone against the IP's time zone [46][47][42] | Mismatch lowers trust (iphey FAQ) or is a separate test (Incolumitas) |
| Pixelscan | Platform against language | Gave "Masking detected" |

**Universal choice.**
- Read: `resolvedOptions()` (time zone, locale, calendar, numbering), offsets in January and July,
  `Date.toString()` zone name, `longOffset`, the count of `supportedValuesOf('timeZone')` (tz data version),
  and formatted outputs (CAT `timezone`, `locale`, `intl`, `intl_output`, `timezone_engine`).
- Checks:
  - IANA name ≡ offsets (including past years);
  - equal in every realm;
  - JS time zone ≡ IP time zone (server mode or the client's IP lookup);
  - locale ≈ languages (soft, Chrome's UI-language quirk).

#### 2.10 Workers and service workers

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Worker scope: UA, platform, HC, deviceMemory, language, time zone, UA-CH, WebGL renderer through OffscreenCanvas [5] | See §2.1 and §2.3; `hasHeadlessWorkerUA` [3] |
| Pixelscan | Worker UA and WebGL strings | Gave "Masking detected" |
| LDS comparison | Server-side headers of the worker *script* request | GoLogin sent a full UA without UA-CH on worker script requests |
| LP | Integrity flags in each of 10 realms (top, frames, dedicated, shared, service) | Any realm that differs |

**Universal choice.**
- Read: dedicated, shared and service worker, plus a same-origin iframe and a sandboxed or srcdoc iframe (sannysoft
  Canvas3/4 use sandboxed iframes [44]). CAT `worker_scopes` and `iframe_parity` exist.
- Compare one fixed key set across realms.
- Server mode also logs the headers of worker script requests.

#### 2.11 Permissions

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | `permissions.query({name:'notifications'})` and `Notification.permission`; lies on `Permissions.query` [3][2] | Like-headless `hasPermissionsBug`: query says "prompt" while `Notification.permission` is "denied"; `notificationIsDenied` [3] |
| BotD | notification permissions [19] | Same family of rule |
| sannysoft | "Permissions" row [44] | failed or passed |

**Universal choice.**
- Read: a fixed list of names (geolocation, notifications, camera, microphone, clipboard, midi,
  persistent-storage, window-management, local-fonts …). Record the state, or the error for names the engine does
  not support (CAT `permissions`).
- Checks: `Notification.permission` ≡ query; the set of supported names ≡ the UA's engine and version.

#### 2.12 Sensors

| Tool | Reads | How it judges |
|---|---|---|
| BrowserScan | Hardware section (touch, media devices) [47] | Rule unpublished |
| Others | No public sensor rule found (unverified) | — |

**Universal choice.**
- Read: Generic Sensor constructors, DeviceMotion/Orientation presence and whether events fire within a short
  window (CAT `sensors`).
- Check: a mobile UA with no motion events, or a desktop UA with them, is *info* (no source treats it as a lie).

#### 2.13 Battery and network information

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | `connection.downlinkMax` presence, as `noDownlinkMax` [3] | Like-headless flag |
| BotD | `connection.rtt` [19] | rtt rule (exact threshold unverified) |
| sannysoft | `navigator.getBattery` details [44] | Shown |
| LP | `effectiveType`, `saveData` (rtt and downlink are noised per origin by Chromium, LP note) | Host 3G on a profile is a leak |

**Universal choice.**
- Read: battery (level, charging, times) and connection (`effectiveType`, `rtt`, `downlink`, `saveData`) (CAT
  `battery`, `connection`).
- Check: API presence ≡ engine (Safari exposes neither, unverified per version).
- The values are *volatile*: never part of the ID.

#### 2.14 Math and errors (engine fingerprints)

| Tool | Reads | How it judges |
|---|---|---|
| FingerprintJS | `math`: acos … log1p and composite expressions; `architecture`: sign byte of `Infinity − Infinity` in a Float32 (255 on x86, other on ARM) [17] | Hash only |
| CreepJS | Math module (lies `Math.<fn>`), console error messages, "JS Runtime (Math)", "JS Engine (Console Errors)" [1][7] | A Math function lie taints the section |
| BotD | `eval.toString().length`, error trace, `Function.prototype.bind` [19] | Must match the claimed engine |
| iphey | Stack overflow counter (recursion depth) | Not judged: real Chrome varies twofold |

**Universal choice.**
- Read: error message texts for a fixed set of errors, stack format, `eval.toString().length`, native
  `toString` text, Math results, NaN sign, and recursion depth as info (CAT `cpu.math`, `nan_sign`, `libm_trig`,
  `js_engine`).
- Checks: inferred engine ≡ UA engine; NaN-sign architecture ≡ UA-CH `architecture`.

#### 2.15 CSS and media queries

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | System styles, computed style, `cssmedia` (prefers-*, hover, pointer, any-*, color-gamut, forced colors, screen query) [6] | Like-headless: `hasKnownBgColor` (`ActiveText` renders `rgb(255, 0, 0)`), `prefersLightColor` [3] |
| FingerprintJS | colorGamut, invertedColors, forcedColors, monochrome, contrast, reducedMotion, reducedTransparency, hdr [13] | Hash only |
| BrowserLeaks | `/css`: media queries brute-forced **in pure CSS**, no JS [48] | Shown |
| LP | CSS against JS: device-width/height, resolution, color, width/height | Any mismatch |
| LDS comparison | pointer and hover on desktop | `pointer: none` / `hover: none` on a desktop UA is a server-console leak |

**Universal choice.**
- Read media features twice: `matchMedia`, and pure CSS (`@media` → computed custom property, the BrowserLeaks
  idea). Also read system colors, scrollbar width and system font keywords (CAT `media_features`,
  `system_colors`, `scrollbar`, `apple_system_colors`), and the engine's default form controls in a blank frame: each
  control's box and computed style, as the UA stylesheet and the platform's theme draw it (Android's chooser-only date
  fields, a desktop OS's widths and colours; CAT `render.form_controls`, collector 1.18.0).
- Checks:
  - CSS ≡ JS;
  - pointer and hover ≡ mobile flag and `maxTouchPoints`;
  - color-gamut and dynamic-range ≡ GPU and OS (soft).

#### 2.16 WebRTC

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Host candidate, STUN candidate, foundation and IP, codec capabilities, device counts [6] | Shown |
| BrowserScan | WebRTC, WebRTC STUN, IP count over 7 days [47] | IP leak compared with the HTTP IP |
| iphey | "WebRTC IP" | `null` is not decisive alone |
| Incolumitas | STUN reveals the real IP behind a proxy [41] | WebRTC IP ≠ HTTP IP means proxy |
| LDS comparison | Candidates without any STUN configured | srflx candidates with no STUN server (GoLogin, port 1234) are fake |

**Universal choice.**
- Read: candidates with no ICE servers (expect one mDNS `.local` host in Chrome). Then candidates with
  **our own STUN** in server mode. On GitHub Pages a third-party STUN sends the visitor's IP to that third party:
  opt-in only, and say so.
- Checks:
  - srflx IP ≡ HTTP IP;
  - a raw private IP in a host candidate is info (policy or extension);
  - srflx without STUN is a lie;
  - codec list ≡ engine.

#### 2.17 Headless, automation, CDP

| Tool | Reads | How it judges |
|---|---|---|
| CreepJS | Three groups [3]. **like headless**: `noChrome`, `hasPermissionsBug`, `noPlugins`, `noMimeTypes`, `notificationIsDenied`, `hasKnownBgColor`, `prefersLightColor`, `uaDataIsBlank`, `pdfIsDisabled`, `noTaskbar`, `hasVvpScreenRes`, `hasSwiftShader`, `noWebShare`, `noContentIndex`, `noContactsManager`, `noDownlinkMax`. **headless**: `webDriverIsOn` (webdriver true, missing where it must exist, or lied), `hasHeadlessUA`, `hasHeadlessWorkerUA`. **stealth**: `hasIframeProxy` (srcdoc iframe exposes `contentWindow` before insertion), `hasHighChromeIndex` (`chrome` among the last 50 window keys), `hasBadChromeRuntime` (`chrome.runtime.sendMessage`/`connect` constructible or with `prototype`), `hasToStringProxy` (lies on `Function.toString`), `hasBadWebGL` | Each group = % of its flags that are true; "like headless" is grey below 100 %, the other two are red from the first flag [3]. Our profiles that pass every other check still score 13–38 % like-headless |
| BotD | 19 detectors, including distinctive globals (`callPhantom`, `__nightmare`, `_WEBDRIVER_ELEM_CACHE`, Selenium `/^([a-z]){3}_.*_(Array\|Promise\|Symbol)$/`, `__webdriver_*` document keys), webdriver, UA, `process`, WebGL Mesa OffScreen, window size [19] | First hit gives `botKind` |
| sannysoft | WebDriver, "WebDriver Advanced", Chrome object, permissions, plugins, broken image dimensions [44] | failed or passed |
| Castle, rebrowser | CDP `Runtime.enable` leak: console serializes an Error and reads its `stack` getter | Fixed in V8 in May 2025 ("Apply getter guard throughout error preview", Chrome 137/138 per secondary sources); rebrowser says `prepareStackTrace` and `name` are still read (unverified) [37][39] |
| LDS comparison | Getter cost (44–113× slower when hooked); WebGL answers before `getExtension`; `outer == inner`; `pointer: none`; CDP visible only to another CDP client | Without any reference |
| Incolumitas | Behavioural score from mouse and keyboard [42] | 0..1, < 0.5 bot |

**Universal choice.** Two separate scores, both listing every flag by name:
- **automation** (direct evidence):
  - webdriver true, or its descriptor or prototype wrong;
  - HeadlessChrome in the UA of the page, a worker or HTTP;
  - known automation globals;
  - the CDP console probe (weak after the V8 fix; report it as "may be DevTools open");
  - fake srflx;
- **headless-like** (environment hints, never "bot" alone): the CreepJS like-headless set, SwiftShader,
  screen = avail, `outer == inner`, pointer none on desktop, 0 plugins on desktop Chrome.

No behavioural score: it needs interaction and a model.

#### 2.18 Lies and tampering

**CreepJS prototype lie tests** (`queryLies`). They run on each getter or method of about 40 interfaces (Navigator,
Screen, Canvas, WebGL, AudioBuffer, Date, Intl, Element, DOMRect, FontFace, Permissions, OffscreenCanvas, GPU …).
`Function.prototype.toString` comes from a hidden nested ("phantom/behemoth") iframe, so a hook installed only in
the top realm shows [2]:

| Test | One line |
|---|---|
| failed illegal error | Reading the getter on the bare prototype (`Navigator.prototype.userAgent`) must throw TypeError |
| failed undefined properties | `navigator`/`screen` must not have an own descriptor for the property |
| failed call interface error | `new fn(); fn.call(proto)` must throw TypeError |
| failed apply interface error | The same with `apply` |
| failed new instance error | `new fn()` must throw TypeError |
| failed class extends error | `class X extends fn {}` must throw TypeError (not on WebKit) |
| failed null conversion error | `setPrototypeOf(fn, null).toString()` must throw TypeError |
| failed toString | `toString` text of the function and of its `toString` must be the native form |
| failed "prototype" in function | Native methods and getters have no `prototype` |
| failed descriptor | No own `arguments`, `caller`, `prototype`, `toString` descriptors |
| failed own property | No own `arguments`, `caller`, `prototype`, `toString` (`hasOwnProperty`) |
| failed descriptor keys / own property names / own keys names | Own keys must be exactly `length,name` |
| failed object toString error | `Object.create(fn).toString()` must throw TypeError with the native stack frame (Proxy shows `Object.toString`) |
| failed at incompatible proxy error | Reading `fn.arguments`/`caller` must throw the native TypeError |
| failed at toString incompatible proxy error | The same on `fn.toString` |
| failed at too much recursion error | A prototype cycle through `Object.create(fn)` must throw TypeError |
| *Advanced, only when toString or `Permissions.query` already lied:* failed at too much recursion __proto__ error, failed at chain cycle error, failed at chain cycle __proto__ error, failed at reflect set proto, failed at reflect set proto proxy, failed at instanceof check error, failed at define properties | Proxy-specific behaviour on prototype cycles, `Reflect.setPrototypeOf`, `instanceof` stack frames, `defineProperty` on the function |
| failed descriptor.value undefined | A non-function, non-constant data property where a getter is expected |
| failed prototype test execution | The test itself threw |

Value-level lies elsewhere in CreepJS: screen matchMedia and DPR (§2.2); canvas pixels and metrics (§2.4); audio
(§2.6); ClientRects and SVG (§2.5); plugins and mimeTypes; page against worker (§2.1) [2][5][7].

**LP flags** (ours, 10 realms): `text`, `name`, `own-toString`, `toString-differs`, `foreign-proto`,
`setter-text`, `not-constructible`/`constructible`, `keys`, `moved` (defined on the wrong prototype level), `desc`
(configurable and enumerable not as WebIDL), `instance-own`, `no-receiver-check`, `no-stack-marker`, `frames`
(extra stack frames from a hook), `foreign-error`, `callable` (DOM constructor without `new`),
`data-not-function`. Cross-realm: `toString-differs-across-realms`, `values-differ-across-realms` (the frame's
pristine function applied to our receiver), `frame-reads-differ`, extra globals. Per-call cost timing.

**Pixelscan** flagged own properties on `navigator` and an iframe that differs from the page.

**Universal choice.** Use LP's flag set, which covers the CreepJS ideas with stack- and descriptor-exact rules,
over a target list the size of CreepJS's. Run it in every realm. A flag means *tampered* only when the
engine-native expectation is certain for the detected engine; on an engine without a reference, report *info*.

#### 2.19 Noise detection by repeated renders and readouts

| Tool | Method | Result |
|---|---|---|
| FingerprintJS | Text image encoded twice | "unstable", excluded [17] |
| CreepJS | Random 8×8 copy compare; cleared-canvas zero read; `measureText('')` integers; audio trap value via `copyToChannel`/`copyFromChannel`; unique-sample count | lie or trash [7] |
| Pixelscan | Canvas noise test | Masking |
| LP | Known pixels and samples; PNG ≡ `getImageData`; sub-rectangle ≡ whole; `drawImage` copy; 64 px shift; element ≡ Offscreen ≡ worker; ConstantSource 0.5; ClientRects grid; audio antisymmetry; noise visible without a reference | per-check flags |

**Universal choice (3 runs).**
- Runs:
  - run 1 and run 2 in the same document (catches per-call noise);
  - run 3 in a fresh realm (new iframe and worker, catches per-realm noise);
  - optional: compare with the previous visit kept in `localStorage` (per-session noise, client-side only).
- Per-profile noise that is constant on every repeat is visible only to known-answer and cross-path tests. Label it
  "noised (stable)", not "lie".
- Labels: *stable*, *noised per call*, *noised per realm or session*, *noised stable*, *privacy protection*
  (Safari 17+ or Brave detected).

---

### 3. Network side (own server mode)

| Layer | Record raw | Derived | Notes |
|---|---|---|---|
| TLS | Full ClientHello: record and handshake version, ciphers (GREASE kept with positions), extensions **in wire order**, supported_groups, key_share groups, signature_algorithms, ALPN, supported_versions, psk modes, compress_certificate, ECH (GREASE or real), padding | **JA3** (MD5 of version, ciphers, extensions, groups, point formats, in wire order). **JA4** = `t13d1516h2_8daaf6152771_b186095e22b6` form: protocol, version, SNI d/i, counts, first/last ALPN characters; sha256-12 of *sorted* ciphers; sha256-12 of *sorted* extensions without SNI and ALPN, then signature algorithms in wire order; GREASE ignored [24] | Since Chrome 110 (merged in 109 per [33]) the extension order is permuted per connection, with `pre_shared_key` kept last [31][32][33]. **JA3 changes per connection, JA4 stays** [24][33]. Chrome 131 offers X25519MLKEM768 (0x11EC) and dropped Kyber 0x6399 (Kyber since 124) [34]. ECH on by default in Chrome 117 per chromestatus; sources differ on rollout [35]. Own references: Chrome 157/158 JA4 `t13d1517h2_8daaf6152771_cb7bf5808d99`, Safari 27.2 `t13d2013h2_a09f3c656075_7f0f34a4126d` |
| HTTP/2 | SETTINGS (id:value in order), WINDOW_UPDATE increment, PRIORITY frames, pseudo-header order, HEADERS priority, header order | **Akamai** `S[;]\|WU\|P[,]#\|PS[,]`: `WU` "00" when absent, `P` "0" when absent, pseudo-headers as `m,a,s,p` letters [27] | Chrome `1:65536;2:0;4:6291456;6:262144\|15663105\|0\|m,a,s,p`; Safari `2:0;3:100;4:2097152;9:1\|10420225\|0\|m,s,a,p` |
| HTTP/1.1 | Header names in order and case, values | none required. JA4H exists, but it is FoxIO-licensed [25] (§5) | Used when h2 is not negotiated, and for worker script requests (§2.10) |
| TCP/IP | SYN: TTL, DF, IP ID, window, options layout, MSS, window scale, timestamps, SACK, ECN | p0f signature `ver:ittl:olen:mss:wsize,scale:olayout:quirks:pclass` [28]. JA4T form `window_options_mss_wscale` (e.g. `29200_2-4-8-1-3_1424_7`) [26] (FoxIO License) | MSS below 1460 means tunnel overhead (e.g. 1424 → 36 bytes) [26]. Windows sends no timestamp option, Unix does [26] |
| p0f API | Query over the unix socket: **21 bytes** = magic `0x50304601` (native endian), address type (4 or 6), 16 address bytes (IPv4 left-aligned) [28] | Response: magic `0x50304602`, status (`0x00` bad query, `0x10` OK, `0x20` no match), then `first_seen`, `last_seen`, `total_conn`, `uptime_min`, `up_mod_days`, `last_nat`, `last_chg` (4 bytes each), `distance` (2 bytes), `bad_sw`, `os_match_q` (1 byte each), `os_name`, `os_flavor`, `http_name`, `http_flavor`, `link_type`, `language` (32 bytes each) [28] | At most 20 API connections by default; entries expire after 120 min [28]. `bad_sw`: 1 = OS differs from UA, 2 = outright mismatch [28]. Run p0f as a separate process |
| IP / ASN / geo | Client IP, ASN, country, region, IANA time zone (from a local database), datacenter range | — | Database licences differ per provider (unverified; check before shipping one) |
| STUN | Own STUN (UDP 3478; optionally 443) | srflx mapped address | Compare with the HTTP IP (§2.16). A proxy without UDP gives no srflx |
| QUIC (optional) | Initial ClientHello | JA4 with `q` prefix [24] | CAT has `quic_hello` |

**Cross-checks the verdict sites make, and lds-capture's version:**

| Cross-check | Who does it | lds-capture rule |
|---|---|---|
| TCP/IP OS (p0f, SYN) ≡ UA OS | Incolumitas [40][41], p0f `bad_sw` [28], BrowserLeaks shows [48] | *inconsistent* with a note: a proxy or VPN exit makes the SYN the exit's, so this flags "proxy", not "lie" |
| TLS family ≡ UA family | JA4 users; Pixelscan does not state it (unverified) | Chrome UA ≥ 110 needs GREASE, ECH GREASE, MLKEM (≥ 131) and **a varying wire order across the 3 runs**. A fixed order on a Chrome UA is *inconsistent* |
| HTTP/2 Akamai ≡ UA family | Akamai paper use case: spoofed UA [27] | Same |
| HTTP UA and CH ≡ JS UA and CH | Pixelscan, BrowserLeaks [48] | *inconsistent* |
| IP time zone ≡ JS time zone | iphey [46], BrowserScan [47], Incolumitas [42] | *inconsistent* (soft: travellers, VPN users) |
| WebRTC IP ≡ HTTP IP | BrowserScan [47], Incolumitas [41], CreepJS shows [6] | *inconsistent*: "WebRTC leak" |
| Latency: browser RTT vs TCP handshake RTT | Incolumitas [41] | optional, server mode |
| Datacenter IP, open ports, DNS leak, proxy headers | Incolumitas [41], BrowserScan (ports 22, 3389) [47] | Datacenter IP and proxy headers only. Port scans and DNS servers are out of scope (invasive or extra infrastructure) |

---

### 4. Stable ID

**How FingerprintJS makes `visitorId`** [13][15][16][17]:
- Every source result is a component `{value}` or `{error}`. The canonical string joins `key:JSON(value)` (or
  `key:error`) over the keys sorted, separated by `|`, and hashes it with x64 MurmurHash3-128 (`x64hash128`).
  There is no fuzziness.
- Stability is handled inside the sources:
  - the canvas text image is encoded twice; when the two differ, both canvas images become "unstable";
  - Safari 17+ skips canvas, audio and screen frame;
  - screen frame is rounded to 10 px;
  - UA-CH brands keep names only (no versions, no GREASE).
- Version policy: IDs stay the same within a minor version; some can change because of stability fixes [16]. The
  vendor says hashes become unstable over intervals longer than about 2 weeks, and the README says accuracy is
  "significantly lower" than the paid product [56].
- `confidence.score` is a constant per platform: Android 0.4, Safari 0.3 or 0.5, Windows 0.6, Mac 0.5, other 0.7
  [14].

**How CreepJS makes "FP ID"** [6]:
- It hashes a reduced `creep` object.
- A section whose lies fired is dropped (navigator, screen, canvas, WebGL, audio, time zone, fonts), as is any
  section flagged lower-entropy.
- Brand and full versions are dropped. The GPU is compressed, and dropped when its confidence is low.
- Screen and time zone are kept only when the worker locale is trustworthy.
- A `forceRenew` constant changes the ID when the algorithm changes.
- A separate "Fuzzy" hash is shown.

**Stability classes** (from the handling above and our runs):

| Class | Components | Why |
|---|---|---|
| Stable (device) | OS family, UA-CH platform, architecture, bitness, model; NaN-sign architecture; HC; deviceMemory; screen width, height, DPR, color depth; unmasked GPU vendor and renderer; WebGL parameters and precisions; WebGPU adapter info and limits; font family set; Math results; local voice list | Changes only with hardware, OS reinstall or a font install |
| Stable unless noised | Canvas geometry and text hashes, audio hash, DOMRect and text metrics, emoji metrics | Use only when all 3 runs agree and the known-answer tests pass |
| Semi-stable | Browser major and full version, UA-CH platformVersion, codec answers, WebGL extension list, time zone, languages, locale, color-gamut, HDR | Monthly browser updates, OS updates, travel, user settings |
| Volatile (never in the ID) | IP, WebRTC candidates, inner/outer size, avail size, window position, screen frame, battery, connection, storage quota, permission states, media-device labels, color scheme, timing, JS heap, CDP and headless flags | Change per session, window or setting |

**Recommendation for lds-capture.**
- **Device ID** = SHA-256 (WebCrypto) over the canonical JSON of the stable classes, only from components that
  are lie-free and equal in all 3 runs. List the components used next to the ID.
- **Browser ID** = device ID inputs plus engine, browser family and major version, and codec answers.
- Do not copy FingerprintJS's Murmur code: WebCrypto is native.
- Excluded components are listed with their reason ("noised", "lied", "volatile").
- The previous ID stays only in the visitor's `localStorage`, to show "what changed since your last visit".
  Nothing is sent anywhere in Pages mode.

---

### 5. Licences and reuse

| Source | Licence | May we copy code into MIT lds-capture? |
|---|---|---|
| CreepJS | MIT, plus a trademark policy on the name [1] | Yes, with the MIT notice. Do not use the name "CreepJS" for our page or product; "ideas from CreepJS" in credits is fine |
| FingerprintJS v5.x | MIT [9] | Yes, with notice. Take only from v5 tags; never from v4.x (BSL 1.1) [11] |
| FingerprintJS v4.x | BSL 1.1 [11] | No: study only |
| BotD | MIT [19] | Yes, with notice |
| fpscanner | MIT [20] | Yes, with notice |
| MixVisit lite | MIT [54] | Yes, with notice. `mixvisit.ts` re-implements the 58-type list and the hash recipe as checker pages that use MixVisit show them; no code copied; the list is data |
| AmIUnique (old) | MIT [50] | Yes, with notice (code from 2020, mostly stale) |
| headless-cat-n-mouse | Apache-2.0 [55] | Compatible; keeps a NOTICE (stale since 2021) |
| JA4 (TLS client) | BSD 3-Clause [21] | Yes, with notice. Implementing the algorithm is fine |
| JA4+ (JA4H, JA4T, JA4S, JA4L, JA4X, …) | FoxIO License 1.1, patent pending [22][23] | **No.** Non-commercial only, and "providing the software on a hosted or managed service basis to others is not a non-commercial purpose" [22]. Record raw TCP and HTTP fields; do not emit JA4T or JA4H strings unless FoxIO confirms (our reading, not legal advice) |
| Akamai HTTP/2 format | Paper [27] | Implementing the published format is fine (no licence terms found; patents unverified) |
| p0f v3 | GNU LGPL [29] | Do not vendor its code or `p0f.fp` into the MIT tree. Run the user-installed p0f as a separate process and talk to it over its socket API (arm's length) |
| TrackMe (tls.peet.ws) | GPL-3.0 [30] | No: study only |
| EFF Cover Your Tracks | AGPL-3.0 [53] | No: study only |
| AmIUnique Android app | AGPL-3.0 [51] | No: study only |
| zardaxt (Incolumitas) | Proprietary, "All Rights Reserved" [43] | No: ideas from the public blog only |
| rebrowser-bot-detector | No licence found [39] | No: study only |
| Pixelscan, iphey, BrowserScan, BrowserLeaks, sannysoft page | Closed | Behaviour only: their observable behaviour, never their code |

**Recommendation.**
- Write all collector, lie, headless, network and ID code ourselves in TypeScript (server parts in the server's
  language).
- Credit the ideas in a CREDITS section with links: CreepJS, FingerprintJS, BotD, fpscanner, Intoli, JA4, the
  Akamai paper, p0f, Incolumitas, BrowserLeaks.
- Copy MIT/BSD code only when it saves real work; when we do, add it to the repo's `THIRD_PARTY_NOTICES.md`.
- Keep JA4+ methods, GPL/AGPL code and closed-site code out.

---

### 6. Sources

Opened for this document unless marked "found" (seen in search results, not opened).

1. https://github.com/abrahamjuliot/creepjs (README, LICENSE; GitHub licence field MIT)
2. https://github.com/abrahamjuliot/creepjs/blob/master/src/lies/index.ts
3. https://github.com/abrahamjuliot/creepjs/blob/master/src/headless/index.ts
4. https://github.com/abrahamjuliot/creepjs/blob/master/src/trash/index.ts
5. https://github.com/abrahamjuliot/creepjs/blob/master/src/worker/index.ts
6. https://github.com/abrahamjuliot/creepjs/blob/master/src/creep.ts
7. https://github.com/abrahamjuliot/creepjs/tree/master/src — `canvas`, `audio`, `screen`, `domrect`, `svg`,
   `navigator`, `webgl`, `math`, `fonts`, `webrtc` modules; `utils/helpers.ts`
8. https://github.com/abrahamjuliot/creepjs/blob/master/src/timezone/index.ts
9. https://github.com/fingerprintjs/fingerprintjs/blob/master/docs/licensing.md
10. https://github.com/fingerprintjs/fingerprintjs/blob/master/docs/migration/v4_v5.md
11. https://github.com/fingerprintjs/fingerprintjs/blob/v4.0.0/LICENSE (BSL 1.1); also `v4.6.2/LICENSE`
12. https://github.com/fingerprintjs/fingerprintjs/blob/v3.4.2/LICENSE (MIT)
13. https://github.com/fingerprintjs/fingerprintjs/blob/master/src/sources/index.ts
14. https://github.com/fingerprintjs/fingerprintjs/blob/master/src/confidence.ts
15. https://github.com/fingerprintjs/fingerprintjs/blob/master/src/agent.ts
16. https://github.com/fingerprintjs/fingerprintjs/blob/master/docs/version_policy.md
17. https://github.com/fingerprintjs/fingerprintjs/tree/master/src/sources — `canvas.ts`, `audio.ts`,
    `screen_frame.ts`, `user_agent_data.ts`, `architecture.ts`, `math.ts`, `font_preferences.ts`, `webgl.ts`
18. https://github.com/fingerprintjs/fingerprintjs/releases (v5.3.0, 2026-10-07; v5.0.0, 2025-10-22)
19. https://github.com/fingerprintjs/BotD (LICENSE at `main` and `v1.9.1-release`; `src/detectors/`,
    `src/sources/distinctive_properties.ts`, `src/types.ts`)
20. https://github.com/antoinevastel/fpscanner
21. https://github.com/FoxIO-LLC/ja4 (README, "Licensing"; `LICENSE-JA4`)
22. https://github.com/FoxIO-LLC/ja4/blob/main/LICENSE (FoxIO License 1.1)
23. https://github.com/FoxIO-LLC/ja4/blob/main/License%20FAQ.md
24. https://github.com/FoxIO-LLC/ja4/blob/main/technical_details/JA4.md
25. https://github.com/FoxIO-LLC/ja4/blob/main/technical_details/JA4H.md
26. https://foxio.io/blog/ja4t-tcp-fingerprinting
27. https://blackhat.com/docs/eu-17/materials/eu-17-Shuster-Passive-Fingerprinting-Of-HTTP2-Clients-wp.pdf
    (Segal, Fridman, Shuster, Akamai, 2017)
28. https://lcamtuf.coredump.cx/p0f3/README and https://lcamtuf.coredump.cx/p0f3/ (3.09b)
29. https://github.com/p0f/p0f (unofficial mirror: `p0f.c` header "GNU LGPL", `docs/COPYING` LGPL 2.1)
30. https://github.com/pagpeter/TrackMe (GPL-3.0; serves tls.peet.ws)
31. https://groups.google.com/a/chromium.org/g/blink-dev/c/bYZK81WxYBo (Intent to Ship: ClientHello extension
    permutation) — found
32. https://chromestatus.com/feature/5124606246518784 — found; explainer
    https://github.com/dadrian/clienthello-randomization/blob/main/EXPLAINER.md — found
33. https://github.com/net4people/bbs/issues/220 — found
34. https://security.googleblog.com/feeds/posts/default/2000612611712315557 ("A new path for Kyber on the web",
    2024-09-13) — found
35. https://chromestatus.com/feature/6196703843581952 (ECH) — found
36. https://learn.microsoft.com/en-us/microsoft-edge/web-platform/how-to-detect-win11 — found
37. https://blog.castle.io/why-a-classic-cdp-bot-detection-signal-suddenly-stopped-working-and-nobody-noticed/ —
    found; also https://blog.castle.io/how-to-detect-scripts-injected-via-cdp-in-chrome-2/ — found
38. https://incolumitas.com/pages/TCP-IP-Fingerprint/ — found
39. https://github.com/rebrowser/rebrowser-bot-detector (licence field empty)
40. https://incolumitas.com/2021/03/13/tcp-ip-fingerprinting-for-vpn-and-proxy-detection/ — found
41. https://incolumitas.com/2021/10/16/7-different-ways-to-detect-proxies/
42. https://bot.incolumitas.com/
43. https://github.com/NikolaiT/zardaxt (LICENSE: proprietary)
44. https://bot.sannysoft.com/
45. https://pixelscan.net/ (public page has no rule text; observed behaviour)
46. https://iphey.com/
47. https://www.browserscan.net/
48. https://browserleaks.com/
49. https://amiunique.org/faq
50. https://github.com/DIVERSIFY-project/amiunique (MIT)
51. https://github.com/AmIUniqueTools/AmIUniqueApp (AGPL-3.0)
52. https://coveryourtracks.eff.org/learn and https://coveryourtracks.eff.org/about
53. https://github.com/EFForg/cover-your-tracks (AGPL-3.0; 45-day epoch in README)
54. https://github.com/mixvisit-service/mixvisit (MIT)
55. https://github.com/paulirish/headless-cat-n-mouse (Apache-2.0)
56. https://github.com/fingerprintjs/fingerprintjs (README "Accuracy") and
    https://github.com/fingerprintjs/fingerprintjs/blob/master/docs/comparison.md

Local: `src/core/collect/catalog.ts`, `scopes.ts`, `mixvisit.ts` (CAT); LDS's lie probe, ported as
`public/realm-probe.js` (LP).
