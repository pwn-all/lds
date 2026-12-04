# Inconsistency and detection signals

One catalogue of every signal LDS has observed or learned to detect while comparing its identities with real devices,
eleven antidetect browsers and the public fingerprint checkers (2026-11-14 to 2026-12-02). Each signal says what a page
or its server can measure, what it means, who flags it, which real devices show it anyway, how severe it is, and
whether lds-capture checks it.

## How to read it

| Column | Meaning |
|---|---|
| ID | Stable id, by surface (`UA-3`, `GPU-8`, `NZ6`). NZ1–NZ14 keep the numbers of the noise study. |
| Signal | What is compared. |
| Means | What a mismatch says about the browser. |
| Measure | Web API (page) or server-side reading. |
| Flagged by | Detector or study that flags it; references below. |
| False positives | Real devices or browsers that show it legitimately. A signal is never stricter than these allow. |
| Sev | **fail**: a combination no real device produces (contradiction, tampering, automation flag). **warn**: unusual; some real setups show it (privacy browsers, VMs, proxies, unusual hardware). **info**: a fact or a weak hint real devices often show. |
| lds-capture | `yes id`: checked by that signal of `src/app/checks.ts`. `no:` why not (most often: it needs a reference capture of the same device, which LDS Device Lab compares, or infrastructure the page does not have). |

References: "LDS comparison" is what LDS found comparing its identities with real devices, antidetect browsers and the
checkers; `DL` is LDS Device Lab's validator and report (`backend/lds/devicelab`); `LP` is the lie probe
(`public/realm-probe.js` here, LDS's lie probe there); `D §x` is part 2 of [DESIGN.md](DESIGN.md).

Three kinds of signal, and what a page can do with each:

1. **Self-consistency**: two readings of one browser that must agree (UA against Client Hints, page against worker,
   GPU against OS). A page decides alone. lds-capture checks these.
2. **Reference**: a value that is only wrong against the claimed device's own value (canvas hash, text widths,
   audio sums, emoji boxes). A page alone cannot judge it; LDS Device Lab compares it with a capture of that device.
   CreepJS and iphey compare with their own databases, which also flag real devices they do not know.
3. **Infrastructure**: needs a server (TLS, HTTP/2, TCP, STUN, headers: lds-capture's server mode), an IP database
   (time zone against IP) or a licence request (Widevine).

## Detector verdicts and what caused them

| Detector | Verdict | When the site showed it |
|---|---|---|
| iphey | **butterfly** (Browser: inconsistent) | The fonts a page can find did not fit the claimed OS: a Windows identity without the weight and instance names a real Windows 11 has ("Segoe UI Light", "Segoe UI Variable Display"); with the PC's own font files it passed. Canvas bytes were identical. |
| iphey | **leopard** | Mobile Chrome that denies the `idle-detection` permission; real GrapheneOS Pixels get it too (4 of 4 captures): the device's own verdict. |
| iphey | **whale** | Chromium builds under Google Chrome's name without Google's Widevine signature, and identities whose protected-content answers disagree with the user agent; with protected content blocked the verdict was Trustworthy (DRM-1). |
| iphey | **wine** | Every Chrome on iOS, a real iPhone's too (Unreliable 80, wine), so it is no sign of an identity. |
| iphey | **light** (Location) | Time zone or language disagree with the IP's location (an unlocated exit left UTC and en-US). |
| iphey | **meteor** | Together with butterfly for an antidetect's Windows identity on Linux without real Windows fonts (Unreliable, MX 70; Trustworthy 100 with the fonts); its Mac identity on a Mac got it with MX 90 (cause not known). |
| iphey | **bull** | Seen on one antidetect (Windows); cause not known. |
| iphey | BOT card red | A page thread busy for about 3 s (a software GPU compiling shaders); stock Chrome on the same host too. |
| iphey | WebRTC IP empty | No server-reflexive candidate (a proxy without UDP). Not decisive alone. |
| Pixelscan | **Masking detected** | The fonts did not fit the claimed OS (a family every Mac has was missing), or other values a page can compare disagreed: WebGL strings of the page and a worker, the user agent and `Sec-CH-UA`, own properties on `navigator`, canvas noise, platform against language, cores and memory. CPU architecture did not change it. |
| Pixelscan | **Collecting Data…** (no verdict) | A Windows identity without some of Windows' own families (real Chrome without "Sitka Small" too); iPhone identities and Safari with fingerprinting protection also stayed there (cause open). |
| Pixelscan | "Safari on Mac OS" without a version, then "Masking detected" | Safari with its fingerprinting protection, in about half of the tabs: real Safari 27.2 with the protection 20 of 40 runs, without it 3 of 3 passed. |
| Pixelscan | "Timezone spoofed"; "Potential Leak" | Zone against IP; no WebRTC address. |
| BrowserScan | **Canvas Tampering −5 %** | Noise on canvas exports only: an export and `getImageData` of the same canvas differ. |
| BrowserScan | **WebGL exception −5 %** | A WebGL renderer string answered by a script instead of the GPU process (a hooked `getParameter`). |
| BrowserScan | **Audio exception −5 %**; **IP addresses are different −10 %** | Audio noise; WebRTC address (often IPv6) or a changed exit against the HTTP address. |
| Pixelscan, BrowserScan | **Incognito Window**; −10 % | A storage quota of a few hundred MB (428–531 MB on an antidetect) instead of a normal profile's gigabytes. |
| FingerprintJS | `anti_detect_browser` | Reads the classic Office families (Century Gothic, Agency FB, Lucida Sans, MS Outlook, Monotype Corsiva, MT Extra); flagged a Windows 11 PC without Office. |
| CreepJS | lies | Prototype and descriptor tests on about 40 interfaces; Canvas 2d "lies" (`getPixelMods`: random 8×8 cells read back changed, also on real Safari 26+: "13 % rgba noise"). (D §2.18) |
| CreepJS | headless / stealth / like-headless | Headless: webdriver, HeadlessChrome in page or worker. Stealth: iframe proxy, `chrome` key late, constructible `chrome.runtime`, `Function.toString` proxy, worker WebGL ≠ page. Like-headless: 16 environment hints; real devices score 13–38 % (Pixel 13–19, iPhone 13, Safari 19, Windows 25, Mac Chrome 31 with a light theme). |
| CreepJS | Worker language red | Worker `navigator.language` ≠ `Intl` locale (or currency text differs): red on a real Mac Chrome too unless the UI language is first in the list. |
| CreepJS | Timezone and Intl red | Default speech voice language ≠ the locale (`voiceLangMismatch`). |
| CreepJS | Red hashes (WebGL, Canvas 2d, Audio, Math) | A value missing from its known lists: also red on real M4 Macs and other new devices. |
| Pixelscan | **Automated behavior detected** | A GoLogin Android identity and a real Edge 158 on Windows (a false positive); cause not known. |
| Pixelscan | **Collecting Data…** on an iPhone | iPhones on iOS 27, a real iPhone 17e too. |
| BrowserScan | **Different browser version −5 %**; **Different operating systems −5 %** | GoLogin Android (version); Octo and Kameleo Android and a DevTools-emulated Pixel 7 in one session of two (OS); cause not known. |
| iphey | no verdict ("Temporary value", alert "i20: Error: timeout", a JavaScript error) | One antidetect stayed at "Temporary value"; an AdsPower iPhone timed out; a browser whose WebGPU device cannot start showed a script error. |
| FingerprintJS | `os_mismatch` | An exit whose TCP/IP looks like another OS than the user agent. (TCP-2) |

---

## 1. User agent, Client Hints and navigator

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| UA-1 | UA OS ↔ Client Hints platform | changed UA, original hints | `navigator.userAgent`, `userAgentData.platform` | all checkers | Android desktop mode says Linux in both | fail | yes `ua_ch` |
| UA-2 | UA major ↔ brands major | same | `userAgentData.brands` | Pixelscan, CreepJS | — | fail | yes `ua_ch` |
| UA-3 | UA mobile ↔ hints mobile | same | `userAgentData.mobile` | CreepJS | iPadOS (no hints) | fail | yes `ua_ch` |
| UA-4 | UA OS ↔ `navigator.platform` | UA of another OS than the build | `navigator.platform` | CreepJS, DL `os_contradiction` | iPadOS: MacIntel with touch; Android: `Linux armv8l`/`aarch64`; desktop mode `Linux x86_64` | fail | yes `ua_platform` |
| UA-5 | Brand list shape: the build major's GREASE brand and order; "Google Chrome" only on Chrome; no brands on WebKit | a foreign build's or hard-coded brand list | `brands`, `Sec-CH-UA` | Pixelscan version detection | Edge, Brave, Opera have their own brand | fail | partly: brands on a non-Chromium engine, `ua_engine`; no per-major GREASE table |
| UA-6 | Full version: `uaFullVersion` is one of `fullVersionList`'s brands (real Edge: its own 158.0.4370.45 beside Chromium's 158.0.8127.89), the engine's major = UA major, a real release for the platform (158: Mac/Windows .89, Android .92, Linux .107 on 2026-12-02) | invented version | `getHighEntropyValues(['fullVersionList','uaFullVersion'])` | Pixelscan, CreepJS | Vanadium reports `158.0.0.0` | fail (major) / warn (release) | yes `ua_strings` (major); no release table |
| UA-7 | `platformVersion` range per OS: Windows `1–10` = Windows 10, `13+` = Windows 11 (`19.0.0` from 24H2, `15.0.0` 22H2–23H2); macOS `13–15`, `26–27` (the UA stays `10_15_7`); Android `10–17`; Linux `""` | stale or impossible OS version | `getHighEntropyValues(['platformVersion'])` | DL `ch_platform_version_implausible` | Vanadium reduces Android to `10.0.0` and model `K` | warn | yes `ua_strings` |
| UA-8 | Architecture and bitness ↔ UA and CPU (Apple Silicon `arm`; Windows x64 `x86`/`64`) | hints from another machine | `getHighEntropyValues(['architecture','bitness'])` | DL | Android desktop mode reports `x86` on ARM | warn | yes `cpu_arch` (with HW-5) |
| UA-9 | `wow64`, `formFactors` shape | template values | high-entropy hints | LDS comparison | — | info | no: no per-device table |
| UA-10 | `navigator.vendor` ↔ engine (`Google Inc.` Chromium, `Apple Computer, Inc.` WebKit) | host value under another engine | `navigator.vendor` | CreepJS | — | fail | yes `ua_strings` |
| UA-11 | `appVersion` = UA without `Mozilla/`; `productSub` `20030107` | edited UA, original rest | `navigator.appVersion`, `productSub` | CreepJS trash | — | fail | yes `ua_strings` |
| UA-12 | JavaScript engine ↔ UA engine (V8 "Cannot read properties of null", JSC "null is not an object") | another engine than the UA claims | standard error messages | DL `engine_mismatch`, BotD | every iOS browser is WebKit | fail | yes `ua_engine` |
| UA-13 | Engine API set ↔ UA: Chromium has `userAgentData` (secure pages), `deviceMemory`, `getBattery`, `connection`, `window.chrome`; Safari has `GestureEvent`, `ApplePaySession`, `window.browser` = `[object WebPageNamespace]` (not Chrome on iOS), no `userAgentData`/`deviceMemory`/`getBattery` | another engine | feature detection | CreepJS, FingerprintJS | privacy builds remove some (none seen) | fail | yes `ua_engine` |
| UA-14 | UA version ↔ engine features (features the claimed version must have) | older engine under a newer UA | feature detection by version | CreepJS trash, Pixelscan | — | warn | yes `ua_version` |
| UA-15 | Window, Navigator and HTMLElement key counts per version (158 adds Web Install) | version or flag mismatch | `Object.getOwnPropertyNames` counts | CreepJS | Finch trials add keys (`globalPrivacyControl`) | info | no: reference |
| UA-16 | `HeadlessChrome` in the UA of the page, a worker or HTTP | headless browser | `userAgent`, header | all | — | fail | yes `automation` |
| UA-17 | Client Hints in HTTP ↔ JavaScript (`Sec-CH-UA`, `-Mobile`, `-Platform`) | JS-only override | server headers | Pixelscan | — | fail | yes `headers` (server) |
| UA-18 | `Sec-CH-UA` present ↔ engine (Chromium sends it on https; Safari never) | another engine's network stack | server headers | — | Chromium on plain http sends none | fail | yes `headers` (server) |
| UA-19 | `X-Client-Data` to Google hosts only from Google Chrome with a variations seed; forks send none; forged integrity headers (`X-Browser-Validation`) | fork or forgery | headers seen by Google hosts | LDS comparison | Vanadium, Edge, unbranded Chromium | info | no: Google hosts only |
| UA-20 | Chrome on iOS's own page scripts: `__gCrWeb`, `gcrweb`, `_injected_*` globals (autofill, passkeys, printing, navigation) and `navigator.credentials` as an own property | expected under a CriOS user agent (a real iPhone's Chrome shows all of them); under another user agent, a hidden Chrome on iOS or copied globals | `window` keys, own properties of `navigator` | iphey wine on the CriOS identity (open) | every real Chrome on iOS | info (CriOS) / warn (other) | yes `ios_chrome`, `lies` |
| UA-21 | iOS version in the user agent ↔ browser: Safari from 26 keeps "iPhone OS 18_x" and names its own version after `Version/` (real iOS 27.2: `18_7`, `Version/27.2`; iOS 18.7.8: `18_7`, `Version/18.7.8`); Chrome on iOS writes the real version (`27_2_1`) | a hand-written user agent | `navigator.userAgent` | LDS comparison | an iPhone still on iOS 18.6.0 or 18.7.0 with Chrome writes `18_6`/`18_7` (warn, not fail) | fail (Safari 26+ unfrozen) / warn | yes `ios_ua` |
| UA-22 | Features under a phone user agent: Android Chrome 158 without WebGPU or `SharedWorker`, Android without `chrome.app`, an iPhone with Widevine or `performance.memory`, `Fence` and `browsingTopics` without `globalPrivacyControl` (`--disable-field-trial-config`) | a desktop build or flags under a phone identity | feature detection | LDS comparison | real Android Chrome lacks WebGPU on some phones (5 of 17 captures); an iPhone with Blink is caught by UA-12/UA-13 | info | partly: UA-12, UA-13 (`ua_engine`); the rest no: no per-device table |

## 2. CPU, memory and architecture

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| HW-1 | `deviceMemory` ∉ {0.25, 0.5, 1, 2, 4, 8, 16, 32} | invented value | `navigator.deviceMemory` | CreepJS trash, DL `range` | — | fail | yes `device_memory` |
| HW-2 | `hardwareConcurrency` not a positive integer, or above 256 | invented value | `navigator.hardwareConcurrency` | CreepJS, DL | — | fail | yes `device_memory` |
| HW-3 | Odd thread count (15) on a consumer device | spoofed count | same | DL | VMs, big.LITTLE phones (odd counts exist) | info | no: real devices have them |
| HW-4 | `navigator.cpuPerformance` class ↔ thread count (2 threads with class 3) | spoofed count | `cpuPerformance` | LDS comparison | — | warn | no: no class table (HW-12 measures the cores) |
| HW-5 | NaN sign of `Infinity − Infinity` stored in a Float32Array (x86 255, ARM 127) ↔ UA-CH architecture | an x86 host under an ARM identity, or the reverse | `new Uint8Array(new Float32Array([NaN-ish]).buffer)[3]` | FingerprintJS `architecture` | Android desktop mode reports `x86` on ARM; WebAssembly keeps the host's | warn | yes `cpu_arch` |
| HW-6 | GPU ↔ CPU architecture: Apple GPU with `x86`, Adreno/Mali with `x86` | impossible pair | renderer, UA-CH architecture | Dolphin `hardware_incompatible`, DL `gpu_cpu_mismatch` | Intel Macs (Intel GPU, `x86`) | fail | yes `cpu_arch` |
| HW-7 | Recursion depth / stack frame size (x86 vs ARM64 frames, environment size) | host architecture | recursion until RangeError | CreepJS stack | twofold variation on real Chrome | info | no: reference |
| HW-8 | `Math` last bits (`tanh(0.123)`, `exp10f` paths) per libm (Apple, glibc, UCRT, bionic) | host C library | Math results | CreepJS Math | — | info | no: reference |
| HW-9 | `jsHeapSizeLimit` ↔ memory class | host value | `performance.memory` | DL | — | info | no: reference |
| HW-10 | Storage quota of a few hundred MB on Chrome (real profiles: gigabytes; Safari on an iPhone gives 1000 MB, Chrome on the same iPhone 39322 MB) | a private window or a profile in memory | `navigator.storage.estimate()` | Pixelscan "Incognito Window", BrowserScan −10 % | Incognito windows | warn | yes `storage_quota` |
| HW-11 | Timer resolution ↔ engine (Chromium 0.1 ms, WebKit 1 ms) | another engine, or a clamped timer | `performance.now()` steps | lds-capture | cross-origin-isolated pages get finer timers | warn | yes `timer` |
| HW-12 | Real parallel cores ↔ `hardwareConcurrency` (one worker against 2 × hardwareConcurrency workers) | a count only reported | worker speed-up | LDS comparison | busy machines; WebKit caps the count at 8, so a Mac with more cores runs more in parallel | warn | yes `cores` |
| HW-13 | Benchmark medians ↔ real devices of the claimed class: a phone faster than any phone on three or more, or two or more GPU workloads slower than 3× any real GPU under a hardware GPU's name | an emulator on a PC; software rendering under another GPU's name | benchmarks | DL | one slow GPU workload on a real iGPU (power saving, a background tab), a slow CPU (thermal limits, a VM, JavaScript without its optimizing compiler: a real Brave on a Mac): information; a software renderer is not compared with GPUs | warn | yes `speed` (when benchmarks run) |
| HW-14 | JavaScript recursion depth ↔ device (iphey "Stack Overflow Counter"): JavaScriptCore on an iPhone (1 MB main-thread stack) 9271 in 13 real captures on iOS 27.2 (Safari and Chrome), Safari on a Mac 53231–53232 in 11; V8 10 000–19 000 on every platform | a desktop engine or another stack size under an Apple identity | depth of a plain recursion | iphey | another JavaScriptCore release moves it by a few frames (information beyond 1 %); V8 is not compared | warn (beyond ±30 %) / info | yes `js_stack` |

## 3. Screen, window and input

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| SCR-1 | Available area larger than the screen | edited values | `screen.avail*` | DL `avail_exceeds_screen` | — | fail | yes `screen` |
| SCR-2 | Phone UA with a screen over 1100 CSS px, or without touch | desktop under a phone UA | `screen`, `maxTouchPoints` | DL `mobile_without_touch` | — | fail | yes `screen` |
| SCR-3 | Inner size larger than the outer window (desktop) | edited window values | `innerWidth`, `outerWidth` | LP | — | fail | yes `screen` |
| SCR-4 | Outer window larger than the screen (desktop) | window of another machine | `outer*` vs `screen` | LDS comparison | a window spanning two monitors | warn | yes `screen` |
| SCR-5 | Outer = inner on desktop (no window frame) | headless or a frameless window | `outer*` vs `inner*` | LP | fullscreen, kiosk; seen on a real Mac Chrome | info | yes `screen` |
| SCR-6 | Screen = available area on desktop (no taskbar or Dock) | headless, Xvfb | `screen` vs `avail*` | CreepJS `noTaskbar` | hidden Dock; Safari's protection makes it so | info | yes `like_headless` |
| SCR-7 | Inner or visual viewport = screen | headless | `innerWidth`, `visualViewport` | CreepJS `hasVvpScreenRes` | fullscreen; phones | info | yes `like_headless` |
| SCR-8 | CSS media queries ↔ JavaScript (`device-width`, `device-height`, `resolution`, `width`; `color` = colorDepth / 3, so a colorDepth of 32 matches nothing: Chrome reports 24 or 30) | JS-only override | `@media` into a custom property and `matchMedia` | CreepJS, LP | phones have fractional CSS widths (±1 px); Brave reports a common screen size in JavaScript and the window as the device in CSS; Safari's `innerWidth` is the visual viewport, narrower than the CSS width while the page is zoomed in (pinch, or iOS zooming to a focused editable under 16 px: 16/15 on real iPhones, 402 against 377): the width query is compared at `innerWidth` × `visualViewport.scale` too, and an older capture's width-only mismatch with the collected `innerWidth` 1–4× wider is information | fail | yes `css_js` |
| SCR-9 | `devicePixelRatio` in the top window ↔ frames ↔ `resolution` (an iPhone page scaled to fit read 1.19 at the top and 3 in frames) | engine scaling bug or JS override | realms | CreepJS, LP | — | fail | yes `realm_values` |
| SCR-10 | Orientation type ↔ dimensions (`portrait` with width > height) | edited screen | `screen.orientation.type` | — | — | fail | yes `screen` |
| SCR-11 | `devicePixelRatio` unusual for the OS | zoom or edited value | `devicePixelRatio` | DL `dpr_unusual` | browser zoom changes it | info | no: zoom |
| SCR-12 | Host monitors: `isExtended`, `getScreenDetails()` | host topology | Window Management API | | real multi-monitor users | info | no: fact |
| SCR-13 | `screenX`/`screenY` in a (sandboxed) frame ≠ the top window's (10 vs 0) | override that missed a realm | realms | LP on an antidetect | — | fail | yes `realm_values` |
| SCR-14 | `screenX − clientX`, `screenY − clientY` of a pointer event ↔ window chrome (Windows 8/87, Mac 0/88) | host window layout | a real pointer event | Pixelscan mouse test | — | warn | no: needs a person's pointer event |
| SCR-15 | Pointer and hover ↔ form factor: `pointer: none` on desktop (server console), `fine` on a phone | host input | `matchMedia('(pointer: …)')`, `(hover: …)` | iphey, LP | headless Linux, kiosks | warn | yes `inputs` |
| SCR-16 | Refresh rate odd (31.9 Hz, 62.5 Hz) | software output, remote desktop | rAF cadence | LDS comparison | throttled tabs, VRR | info | no: measurement |
| SCR-17 | `prefers-reduced-motion`, `prefers-color-scheme` from a remote session | host settings | `matchMedia` | CreepJS like-headless | users who set them | info | no: fact |
| SCR-18 | CSS system colors ↔ OS defaults (Highlight: Windows `#0078d4`, Mac `#80bcfe` 60 %, Android `#33b5e5` 40 %; LinkText/ActiveText on Windows `#0066cc`) | another OS's palette | `getComputedStyle` of system colors | CreepJS like-headless `hasKnownBgColor`, DL | users who change the accent or highlight color | warn | yes `system_look` |
| SCR-19 | Phone visual viewport rounded to whole pixels (411.05 vs 411.43) | engine viewport model | `visualViewport` | LP | — | info | no: reference |
| SCR-20 | Window chrome height (Chrome Windows maximised: inner 945 of 1032) | template window | `innerHeight` vs `availHeight` | LDS comparison | info bars, bookmarks bar | info | no: reference |
| SCR-21 | Safari's Advanced Fingerprinting Protection: screen = available = outer = viewport, `screenX/Y` 0, a hidden frame's screen 0×0 | real Safari 26+ | `screen`, frames | CreepJS Screen and CSS Media Queries red | every real Safari 26+ | info | yes `realm_values` (WebKit frames' screen: info) |
| SCR-22 | Safari's protection on an iPhone: the screen is the first of 320×568, 375×667, 390×844, 414×896 at least as wide as the device, available = screen, `outerHeight` = `innerHeight` (699 where Chrome on the same phone gives 844) | — (a real iPhone) | `screen`, `outer*` | LDS comparison | — | info | partly: recognised as Safari AFP (§6) |
| SCR-23 | A Mac identity with a Windows host's display: `color-gamut` sRGB, DPR 1 at 1440×900 or 1920×1080, the available area cut at the bottom (a taskbar) instead of the menu bar at the top | the host's display under a Mac | `matchMedia('(color-gamut: p3)')`, `screen.avail*` | LDS comparison | a Mac mini or MacBook on an external sRGB 1080p monitor gives the same; a Mac with the menu bar hidden and the Dock at the bottom | info | no: real Macs give the same values |
| SCR-24 | iPadOS Safari in its default desktop mode (how a real iPad looks): a Mac user agent (`Version/27.x`) and `MacIntel` in the page and frames, but touch points (5), an iPad's screen (756×1158, 834×1210, 1024×1366), every worker reporting `navigator.platform` "iPad" and the shared worker sending the iPad user agent (`iPad; CPU OS 18_7 … Mobile/15E148`), and in landscape the screen kept in portrait with the available area turned (1024×1366 against 1366×1024) | — (a real iPad); a Mac user agent without touch showing it is a fake | `maxTouchPoints`, realm values, `screen` | 2026-12-03) | — | info (`device_mode`); the same values without touch: fail | yes `device_mode`, `realm_values`, `screen` (LDS has no iPad identity yet) |

## 4. GPU: WebGL and WebGPU

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| GPU-1 | Renderer ↔ OS (Direct3D only on Windows; Metal / Apple GPU only on Apple; Adreno, Mali, Xclipse, PowerVR on Android; Mesa on Linux) | GPU strings from another machine | `UNMASKED_RENDERER_WEBGL` | Pixelscan, CreepJS, DL `renderer_os_mismatch` | — | fail | yes `ua_gpu` |
| GPU-2 | Software renderer (SwiftShader, llvmpipe, Microsoft Basic Render Driver) | under Windows or Linux: a virtual machine, remote desktop or no GPU driver (real Windows Chrome in a VM: WARP); WARP under another OS, or software under a Mac or phone user agent, contradicts it | same | CreepJS `hasSwiftShader`, BotD | VMs, GPU-less PCs | info (Windows, Linux) / warn (SwiftShader under macOS, iOS, Android) / fail (WARP off Windows) | yes `ua_gpu` |
| GPU-3 | No `WEBGL_debug_renderer_info` on desktop Chrome | masked GPU | `getExtension` | Pixelscan Masking, BrowserScan | Brave and Firefox hide it | warn | yes `gpu_caps` |
| GPU-4 | Translated shader language ↔ OS (`hlsl` Windows Direct3D, `msl` Apple Metal, `spirv`/`essl` Android, `glsl`/`spirv` Linux) | the host's graphics backend under another OS | `WEBGL_debug_shaders.getTranslatedShaderSource` | LDS comparison | Macs forced to OpenGL give `glsl` | fail | yes `gpu_backend` |
| GPU-5 | Per-format sample counts above `MAX_SAMPLES` (4 with [16, 8, 4, 2]; 32 with [8, 4, 2, 1]) | limits from two sources | `MAX_SAMPLES`, `getInternalformatParameter(RENDERBUFFER, RGBA8, SAMPLES)` | LP, DL | through ANGLE (Metal, Direct3D, SwiftShader, GLES) the largest RGBA8 count equals `MAX_SAMPLES` on every real device; a native GLES driver on Android (a real phone, Chrome 149, "Mali-G715" without ANGLE: [16, 8, 4] with `MAX_SAMPLES` 4) answers above it: information | fail | yes `gpu_caps` |
| GPU-6 | `MAX_SAMPLES` ↔ renderer class (Chrome on an M4 MacBook Air 4, on an M5 Pro Mac mini 8; iPhone 8; Intel UHD on Direct3D 16; Mali on Vulkan 16, on OpenGL ES 4) | limits of another GPU | same | DL | the value differs between chips of one family | info | no: reference (per chip) |
| GPU-7 | Mobile GPU ↔ shader precision: Adreno, Mali, Xclipse compute fragment `mediump` in binary16 (10 bits); desktop and Apple GPUs in fp32 (23) | desktop GPU under a phone's strings | `getShaderPrecisionFormat(FRAGMENT_SHADER, MEDIUM_FLOAT)` | LDS comparison | — | warn | yes `gpu_caps` |
| GPU-8 | Apple GPU without ASTC compressed textures | a non-Apple GPU under Apple strings | `getSupportedExtensions` | LDS comparison | — | warn | yes `gpu_caps` |
| GPU-9 | `MAX_TEXTURE_SIZE`, `MAX_CUBE_MAP_TEXTURE_SIZE`, `MAX_RENDERBUFFER_SIZE` not a power of two, or below the WebGL minimum | edited limits | `getParameter` | DL `limit_not_pow2`, `limit_below_minimum` | — | fail | yes `gpu_caps` |
| GPU-10 | `UNMASKED_RENDERER_WEBGL` answered before `getExtension('WEBGL_debug_renderer_info')` (stock: `null` and `INVALID_ENUM`) | JavaScript or a careless engine patch | fresh context, `getParameter(0x9246)`, `getError()` | LP | — | fail | yes `webgl_probe` |
| GPU-11 | Limits not enforced: a texture one texel above `MAX_TEXTURE_SIZE` accepted | limits only reported | `texImage2D(max + 1)`, `getError()` | LDS comparison | — | fail | yes `webgl_probe` |
| GPU-12 | Extension list inconsistent: listed but `getExtension` null; extension object not the same on a second call | list edited in JavaScript | `getSupportedExtensions`, `getExtension` twice | LP | Brave makes new extension objects | fail | yes `webgl_probe` |
| GPU-13 | Renderer call rate above 100 per ms (Chrome: about 8; the answer crosses to the GPU process) | answer from JavaScript | count `getParameter(UNMASKED_RENDERER_WEBGL)` | BrowserScan "WebGL exception −5 %" | — | warn | yes `webgl_probe` (Chromium) |
| GPU-14 | `failIfMajorPerformanceCaveat` context fails while the renderer claims hardware | software WebGL under hardware strings | `getContext('webgl', {failIfMajorPerformanceCaveat: true})` | | — | warn | yes `webgl_probe` |
| GPU-15 | Worker (OffscreenCanvas) renderer ≠ page renderer | override that missed workers | realms | CreepJS stealth `hasBadWebGL`, Pixelscan | — | fail | yes `realm_values` |
| GPU-16 | WebGPU adapter vendor ↔ WebGL vendor (an NVIDIA or Apple WebGL string beside the host's Intel adapter); architecture ↔ Dawn's table; subgroup sizes ↔ architecture; WebGPU 2D limit 8192 beside WebGL 16384 | adapter from another source | `requestAdapter().info`, `limits` | LDS comparison | — | warn | partly: vendor, `gpu_caps` |
| GPU-17 | WebGPU features and limits ↔ the claimed GPU (9 features vs 21) | host or invented adapter | `adapter.features`, `limits` | LDS comparison | — | warn | no: reference |
| GPU-18 | `requestDevice` refusal type (Dawn `OperationError` where Blink throws `TypeError`) | feature list edited | `requestDevice({requiredFeatures})` | LDS comparison | — | fail | no: needs the advertised-but-missing feature |
| GPU-19 | Software render timing (fill 148 ms vs 0.5 ms) | no GPU | benchmarks | LDS comparison | VMs | warn | yes `speed` (HW-13) |
| GPU-20 | Shader arithmetic error (`sin` 2⁻¹²·⁶ SwiftShader vs 2⁻²³ GPU; noise distorts it) | software GPU, noise | `webgl.math` | LDS comparison | — | info | no: reference |
| GPU-21 | GPUs per `powerPreference` (one on Windows, Apple Silicon, Android; two on dual-GPU Macs) | host topology | WebGL and WebGPU per preference | LDS comparison | — | info | no: fact |
| GPU-22 | Extension list ↔ version (`WEBGL_shader_pixel_local_storage` from 158; PVRTC on Apple) | old engine, software GPU | `getSupportedExtensions` | LDS comparison | — | info | no: reference |
| GPU-23 | Context-creation error text names the host GPU | host leak | `webglcontextcreationerror` | | — | info | no: needs a failing context |
| GPU-24 | Same WebGL pixels across identities | linkability | readback hash | LDS comparison | same-model devices | info | no: needs two identities |
| GPU-25 | A checker's audio and WebGL values ↔ the device's GPU: they follow the GPU (a software renderer and an Apple GPU give different ones, whatever the noise) | a software or another GPU | the checker's own page | LDS comparison | — | info | no: reference |
| LNK-1 | Profiles on one host can be linked: without noise canvas, audio and the font hash are byte-identical across all of a host's profiles; FingerprintJS merged two seeds on one exit into one visitorId | many identities, one machine | the same hashes across visits | FingerprintJS | — | info | no: needs several visits (server side) |

## 5. Canvas

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| CNV-1 | Raster class: CPU SIMD path (NEON, AVX2, AVX-512), Intel vs AMD reciprocal estimates, Skia vs CoreGraphics path coverage (2×2 arc `185/229/47` on Safari, a Blink-only value from Skia) | host CPU or engine | canvas hashes, CreepJS `imageDataLowEntropy` | CreepJS Canvas 2d | same-class devices share it | info | no: reference |
| CNV-2 | 2D canvas drawn by a software GPU | no GPU | canvas hash | CreepJS red hash | Android draws canvas on its GPU | info | no: reference |
| CNV-3 | `toDataURL('image/webp')` gives WebP on a Safari UA (Safari answers PNG) | another engine | data URL prefix | | — | fail | yes `ua_engine` |
| CNV-4 | Canvas text width ↔ DOM text width for the same font (> 1 px) | text drawn with another font in one path | `measureText` vs a span's width | LP `layout-vs-measureText` | a text-size setting (iOS Dynamic Type, Android font scale) scales every DOM text alike: two texts with one DOM ÷ canvas ratio are information (iphey's SVG showed 0.88 on a real iPhone's Chrome; the capture page's DOM text was unscaled there) | warn | yes `text_geometry` |
| CNV-5 | Encoder bytes (zlib, libpng versions) | host libraries | export hashes | (WK build) | — | info | no: reference |

## 6. Noise and randomisation

Real Safari 26+ (Advanced Fingerprinting Protection, on for all browsing), Brave and Tor add noise by design: a noise
sign alone is never "fail". lds-capture recognises three protections by their signature and reports them as
"Privacy protection" (information, `privacy_protection`); the same readings in another browser still warn or fail:

| Protection | Recognised by | Signals that become information |
|---|---|---|
| Safari AFP | WebKit with a Safari user agent (not Chrome, Firefox, Edge, Opera or Google's app on iOS), and noise within Safari's sizes: a constant off by at most 1e-3, export pixels by at most 3, at most 64 WebGL or canvas pixels, no sub-rectangle or cleared-canvas change, audio buffers intact, realm differences in screen, canvas and workers without a WebGL context only, run-to-run changes in audio and render values only (a real iPhone: 4.4e-5, 3 WebGL pixels, 2 shifted pixels, a played buffer 255/256; a real Mac: audio noise alone in some runs) | `canvas_noise`, `audio_noise`, `canvas_export`, `audio_export`, `webgl_readback`, `canvas_paths`, `audio_paths`, `noise`, `realm_values` |
| Brave Shields | `navigator.brave` or a Brave brand; farbled WebGL strings "Brave" | the same noise signals plus `plugins` (PDF plugins among invented ones), `device_order` (a shuffled list), `webgl_probe` (new extension objects only), `css_js` (only when CSS reports the window as the device while JavaScript reports a common screen size) |
| Samsung Internet | `SamsungBrowser/` or a Samsung Internet brand | `audio_noise`, `audio_export`, `noise` (audio only: real Galaxy phones, a constant off by 6e-7 to 8e-7) | Per-profile noise that is the same on every read is invisible to repetition; known-answer
tests (a known image or constant read back) catch it. Use values with low bits set and pixels unlike their neighbours
(NZ12): noise that spares 0.5 or flat areas misses simple probes.

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| NZ1 | PNG export ≠ `getImageData` of the same canvas (an antidetect: 7 pixels, by up to 254) | noise on exports only | `toDataURL` → `<img>` → canvas vs `getImageData` | BrowserScan Canvas Tampering, Pixelscan Masking, LP | Safari 26+ (half of its tabs get Pixelscan's Masking), Brave | warn | yes `canvas_export` |
| NZ2 | Known pixels, `putImageData`→`getImageData`, a sub-rectangle and a repeated read not exact | readback noise | known fill, round trip, sub-rectangle of a whole read | LP, CreepJS | Safari 26+, Brave | warn | yes `canvas_noise`, `canvas_export`, `canvas_paths` (sub-rectangle) |
| NZ3 | Pixel-aligned rectangles shifted by 64 px read back different | noise keyed to the pixel's position | draw at x and x + 64 | LP | Safari 26+ with its protection (its noise differs there too); otherwise none for pixel-aligned fills. Curves differ with position in every engine (real Chrome 158: an arc moved by 64 px differs in 7 edge pixels, its points rounded in float at another magnitude), so the test draws no curves | warn | yes `canvas_paths` |
| NZ4 | Noise changes between reads, runs, origins or a sandboxed frame | per-call or per-realm random noise | repeat, three runs | LP, capture page | Brave per session (stable within a page); a person's doing is not noise: the window resized between runs (a permission bar, the address bar, DevTools: inner size, viewport units, visual viewport), devices connected or listed with names once allowed, an audio output switched (the context's rate and channels), and Safari's `Selection.modify` answers, which follow the page's focus (a real Mac's Safari: a word move of 4 in the first run, 5 later): information | warn | yes `noise`, `canvas_noise` |
| NZ5 | Element canvas ≠ OffscreenCanvas for the same scene | noise or hook on one path | `getImageData` of both | LP | — | warn | yes `canvas_paths` |
| NZ6 | WebGL `readPixels` ≠ PNG export ≠ `drawImage` into 2D | noise on one WebGL path | the three paths | LP | Safari 26+ (noises all WebGL readouts) | warn | yes `webgl_readback` |
| NZ7 | WebGL flat fill not exact | noise touches flat color | `clearColor`, `readPixels` | LP | Safari 26+ | warn | yes `webgl_readback` |
| NZ8 | Offline audio constant ≠ its value (0.5; 0.1 whose low mantissa bits are set) | audio noise | `ConstantSourceNode` render | LP, capture page | Safari 26+, Samsung Internet | warn | yes `audio_noise`, `audio_export` |
| NZ9 | A buffer replayed through `AudioBufferSourceNode` comes back changed | audio noise | known buffer → render | LP | Safari 26+ | warn | yes `audio_paths` |
| NZ10 | Element rects disagree between `getBoundingClientRect`, `getClientRects`, `IntersectionObserver` | rect noise on one API | the three APIs on one element | LP, CreepJS DOMRect lies | — | fail | yes `text_geometry` |
| NZ11 | Noised rects off the 1/64 px LayoutUnit grid, in CSS pixels and in device pixels | rect noise | fractional part × 64, and × 64 × devicePixelRatio (Chromium lays out in device pixels and truncates) | LP | a fractional device pixel ratio or zoom (a real Pixel at 2.55: 10.5 reads 10.4963, on the device grid: passes); transforms | warn | yes `text_geometry` |
| NZ12 | Probes blind to noise that spares 0.5 or flat areas | method | — | LDS comparison | — | info | yes (design of `noise.ts`) |
| NZ13 | BrowserScan Canvas Tampering | see NZ1 | — | BrowserScan | — | warn | yes `canvas_export` |
| NZ14 | Renderer string before `getExtension` | see GPU-10 | — | LP | — | fail | yes `webgl_probe` |
| NZ15 | `measureText('')` box values not zero | text-metric noise | `measureText('')` | CreepJS "metric noise" | — | warn | yes `text_geometry` |
| NZ16 | A cleared canvas does not read all zeros | readback noise | `clearRect`, `getImageData` | CreepJS "pixel data modified" | — | warn | yes `canvas_paths` |
| NZ17 | `copyToChannel` → `getChannelData` changed; `getChannelData` ≠ `copyFromChannel` | audio buffer hook | AudioBuffer round trip | CreepJS "sample noise", "samples mismatch" | Brave farbles buffers | fail | yes `audio_paths` |
| NZ18 | Every rendered sample unique; oscillator antisymmetry broken | additive audio noise | render statistics | CreepJS trash, SentinelFP | — | info | no: NZ8 catches it first |
| NZ19 | Low bits masked away give the host's or class's value back | linkable noise | cross-profile masks | LDS comparison | — | info | no: needs two identities |
| NZ20 | Readout slower by 2–4 ns per pixel | noise cost | timing | | — | info | no: timing |
| NZ21 | Noise only on small or `willReadFrequently` canvases | partial noise | sizes | LDS comparison | — | info | partly: the page's known-answer canvases are CPU (`willReadFrequently`) ones |

## 7. Fonts and text

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| FNT-1 | The OS's own system font missing (Segoe UI, Helvetica Neue, Roboto) | fonts of another system | width probe / Local Font Access | Pixelscan, iphey | Chrome answers `queryLocalFonts()` with an empty list when the site's font permission is blocked: that is a refusal (the page falls back to the probe), not a machine without fonts | fail | yes `ua_fonts` |
| FNT-2 | Another OS's fonts present (Segoe UI with Segoe UI Emoji off Windows; Apple Color Emoji off Apple; Noto Color Emoji on Windows or Apple) | host fonts under an identity | same | CreepJS platform hint, Pixelscan | users who install fonts | warn | yes `ua_fonts` |
| FNT-3 | Too few fonts for the OS (with this page's candidate list real devices find: Windows 11 106, macOS 161–163, iOS 97, Android 27–30) | empty or foreign font set | family count | Pixelscan Masking / Collecting Data, iphey butterfly | trimmed systems | warn | yes `ua_fonts` |
| FNT-4 | Windows 11 fonts ↔ `platformVersion` (Segoe UI Variable Display/Text/Small, Segoe Fluent Icons only on 11) | another Windows version's fonts | families, hints | LDS comparison | — | warn | yes `ua_fonts` |
| FNT-5 | Typographic family names found on Windows ("Segoe UI Variable", "Sitka"): Chrome there resolves DirectWrite names ("Segoe UI Variable Display", "Sitka Small") only | fontconfig-style name matching | width probe | LDS comparison | — | warn | yes `ua_fonts` |
| FNT-6 | CSS system font keywords ↔ OS (Chrome on Windows: `menu`, `small-caption`, `status-bar` = Segoe UI, others Arial; Chrome on Mac and Android: Arial; Safari: `system-ui`, `-apple-menu`, `-apple-status-bar`) | another OS's or engine's defaults | `getComputedStyle` of `font: menu` … | CreepJS platform hint | — | warn | yes `system_look` |
| FNT-7 | `system-ui` width = serif; monospace = serif | no system font, broken fallback | FingerprintJS `fontPreferences` widths | LDS comparison | — | warn | yes `ua_fonts` |
| FNT-8 | `-apple-system` as a family: Chrome on Mac falls back to the standard font, Safari uses SF | wrong alias | width | LDS comparison | — | info | no: reference |
| FNT-9 | Hidden CoreText faces (`.SF Arabic`, `.PingFang UI SC`) found by name, or never drawn | spoofed list, no Mac fonts | name probe, widths after `system-ui` | LDS comparison | — | info | no: reference |
| FNT-10 | `local()` matching (fontconfig ignores spaces; Mac matches exactly) | Linux font matching | `@font-face local()` loads | CreepJS Fonts load | — | info | no: reference |
| FNT-11 | Generic and fallback fonts per language and script (ja sans-serif = Hiragino; Windows `ru` monospace = Courier New; U+2581 = MS PGothic; Mac cascade by class) | host fallback rules | widths per `lang` | iphey | — | info | no: reference |
| FNT-12 | Text arithmetic: CoreText 16.16 advances, kerning, GX instances, optical size, line metrics, synthetic bold, `hvgl` PingFang, DirectWrite and GDI advances | FreeType under a Mac or Windows identity | `measureText`, DOM and Range widths and boxes | CreepJS textMetrics, DL | font file versions between OS releases | info | no: reference |
| FNT-13 | Script coverage (tofu) ↔ OS | missing fonts | `.notdef` comparison per script | DL `fonts.coverage` | — | info | no: reference |
| FNT-14 | Form control geometry (macOS checkbox 12 px vs Adwaita 16) | another toolkit | control boxes | DL | — | info | no: reference |
| FNT-15 | Font sets equal across two OS identities | linkability | font hash | LDS comparison | — | info | no: needs two identities |
| FNT-16 | Classic Office families (Century Gothic, Agency FB, Lucida Sans, MS Outlook, Monotype Corsiva …): Office installs them together, Windows alone has none; a few of them without the rest, or any on a phone or Linux | fonts picked by hand | width probe | FingerprintJS | none on a PC without Office (information: FingerprintJS may count it against the PC) | warn | yes `office_fonts` |
| FNT-17 | iOS font set: none of a Mac's own families (Geneva, Monaco, Lucida Grande, Tahoma, Skia … : every Mac lists them, no iPhone), all of iOS's (Noto Sans Adlam, Armenian, Kannada, Myanmar, Carlito, Microsoft JhengHei, STIX Two Text), and on iOS 27 no Kefa (iOS 18.7.8 had it) | a Mac's or desktop font set under an iPhone | width probe | LDS comparison | Safari shows web pages system fonts only; an iPad is not measured | warn | yes `ua_fonts` |
| FNT-18 | "GB18030 Bitmap" (NISC18030.ttf, bitmap strikes only) on a Mac: every Mac has it and CoreText draws it; fontconfig's no-bitmaps rule drops it | a non-Mac host or fontconfig-listed fonts under a Mac | width probe (collector 1.16) | Pixelscan ("Collecting Data…" without it) | — | warn | yes `ua_fonts` |
| FNT-19 | A Windows Server font set under a Windows user agent: Gulim, Dotum or MingLiU present (Server installs every supplemental font) and Mongolian Baiti missing (every Windows 10 and 11 has it) | a server or VPS | width probe | LDS comparison | Windows 11 with Korean or Chinese supplemental fonts still has Mongolian Baiti | warn | yes `ua_fonts` |
| FNT-20 | CJK `system-ui` fallback on macOS per browser: Chrome 158 ignores the content language (Japanese Han: Hiragino Kaku Gothic ProN W3 for 100–500, W6 for 600–900); Safari takes the hidden .HiraKakuInterface steps W0, W1, W2, W4, W5, W5, W6, W7, W8 | Chrome under a Safari identity or a non-Mac host | glyph boxes per weight with `lang` ja/ko/zh | LDS comparison | — | info | no: one Mac's reference only (the Mac host is gone) and Han advances are 1 em in every CJK font, so widths alone do not separate them; needs a glyph-box probe checked on several real Macs |
| FNT-21 | A Mac's font count off a Mac: "PingFang HK" draws as Heiti, so a width probe finds 145 families instead of 146 | a non-Mac host | width probe | LDS comparison | — | info | no: reference |

## 8. Emoji, DOMRect and SVG

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| EMO-1 | Emoji font ↔ OS (Apple Color Emoji advance `round(max(s, min(1.25 s, s/2 + 12)))`; Segoe UI Emoji; Noto COLRv1 vs CBDT) | host emoji font | emoji widths, boxes | CreepJS emoji sets, DL `emoji_metrics` | — | info | partly: emoji fonts by name, `ua_fonts` |
| EMO-2 | Text-presentation symbols (✌ U+270C) drawn by the emoji font (line height 42 vs 37) | wrong font policy | line height | LDS comparison | — | info | no: reference |
| RCT-1 | DOMRect, SVGRect, textMetrics hashes | text engine | CreepJS hashes | CreepJS | — | info | no: reference |
| RCT-2 | Rect float error on a scaled page (10.499999 for 10.5) | engine scaling | rects | LP | — | info | no: only pages without a viewport |

## 9. Audio

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| AUD-1 | `sampleRate` and `baseLatency` ↔ OS (Mac 48000 Hz and 256 frames; Windows 44100 or 48000 and 10 ms) | host audio stack | `AudioContext` | LDS comparison | external or Bluetooth outputs | info | no: reference |
| AUD-2 | `outputLatency` ↔ device | host output | `AudioContext.outputLatency` | LDS comparison | — | info | no: reference |
| AUD-3 | Offline render and compressor reduction by engine and CPU (Chrome −20.538288116455078 on Mac and Windows, Android −20.535268783569336, Safari −20.538284301757812) | host arithmetic | CreepJS audio graph | CreepJS audio, Pixelscan audio OS group | — | info | no: reference |
| AUD-4 | Analyser frequency sum outside the real range | analyser noise | `getFloatFrequencyData` sum | CreepJS | — | info | no: reference |
| AUD-5 | Resampler, `decodeAudioData` SIMD path | host CPU | decoded output | LDS comparison | — | info | no: not modelled |
| AUD-6 | A phone at 44100 Hz: phones mix at 48000 Hz (32 of 32 real iPhone and Android captures); every emulated phone profile tested showed 44100 (a PC's sound card) | a PC under a phone identity | `AudioContext.sampleRate` | LDS comparison | a headset at 44.1 kHz | info alone / warn with another sign of a desktop or emulator (GPU, x86, cameras, touch, speed) | yes `audio_rate` |

## 10. Speech

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| SPK-1 | Microsoft voices off Windows; Apple voices off Apple | host OS voices | `speechSynthesis.getVoices()` | CreepJS voices, LP | — | fail | yes `ua_voices` |
| SPK-2 | Google network voices (`localService` false, "Google …") on Safari, iOS or Android | Chrome desktop's list under another browser | same | CreepJS | — | fail | yes `ua_voices` |
| SPK-3 | Flite voices (kal, slt, rms, awb) under a Safari UA | stock WebKitGTK | same | | — | fail | yes `ua_voices` |
| SPK-4 | Safari or iPhone with no voices (real: 68 or more, all local) | missing voice list | same | CreepJS "blocked" | — | warn | yes `ua_voices` |
| SPK-5 | Default voice language ↔ language and locale | voice of another region | default voice | CreepJS Timezone/Intl red | OS language unlike the browser's | info | yes `voice_language` |
| SPK-6 | Windows voices by system locale (Hedda for de), Android one TTS voice named in the system language, Mac voices by region | template list | voice names | LDS comparison | — | info | no: reference |
| SPK-7 | Voice list grows or the default changes during a visit | late or edited list | three runs | LDS comparison | Chrome on Mac loads its own voices late | warn | yes `noise` |
| SPK-8 | No local voice on Windows Chrome (only Google's) | OS without voices | `localService` | — | real PCs without Microsoft voices | info | no: real PCs show it |
| SPK-9 | No voice in the browser's language where the list should have one (Google Chrome on a desktop has Google's voices in 14 languages; Safari lists 40 and more): English voices only beside German | a voice list of another system | voice languages vs `languages[0]` | LDS comparison | Chromium builds without Google's voices on an OS with one language pack | warn | yes `voice_language` |
| SPK-10 | Voice count on Android Chrome: real Pixel, Samsung, Xiaomi and vivo phones list 0 voices (GrapheneOS 1); antidetect Android profiles list 76–92 with the default "Assamese India", or a Windows or Google list | a desktop's or copied voice list | `speechSynthesis.getVoices()` | CreepJS ("blocked" on real phones) | a phone whose TTS engine reports voices to Chrome (not seen) | info | yes `android_voices` |
| SPK-11 | Windows voice-list rule: voices in SAPI token order with the default moved first, names always English; a Windows in language X carries only X's TTS pack (a de PC: Hedda, Katja, Stefan, not David, Mark, Zira beside them); a real Windows 11 PC may list only Google's 19 voices | a copied or mixed list | voice names and order | LDS comparison | language packs added by the user | info | partly: SPK-6, SPK-8 |

## 11. Media: codecs, DRM, devices and camera

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| MED-1 | Chrome UA on Windows, Mac or Android without H.264 | Chromium build without proprietary codecs | `MediaSource.isTypeSupported` | MixVisit Mime Types | — | warn | yes `codecs` |
| MED-2 | AV1 hardware decode ↔ GPU generation (Apple M3+ and Intel Gen 12+ yes; Apple M1/M2 no) | codec answers of another machine | `mediaCapabilities.decodingInfo(av01).powerEfficient` | DL | — | warn | yes `codecs` (Apple) |
| MED-3 | iPhone UA with `MediaSource` (iPhone has only `ManagedMediaSource`) | desktop engine | feature detection | | iPad has both | warn | yes `ua_engine`, `media_types` |
| MED-4 | HEVC answers disagree between MSE, MediaCapabilities and WebRTC | patched answers | three APIs | LDS comparison | — | info | no: reference |
| MED-5 | Mime-type hash (iphey "Mime Types"), MediaRecorder defaults | engine and OS codec set | MixVisit's 58 types | iphey | — | warn | yes `media_types` (Apple: MED-7) |
| MED-6 | WebRTC codecs ↔ GPU (H.264 High, H.265) | software decoders | `RTCRtpReceiver.getCapabilities` | LDS comparison | timing of the GPU process | info | no: reference |
| MED-7 | Safari's media types (real iPhones and Macs on Safari 27, every capture): `canPlayType` answers 3GPP, 3GPP2, QuickTime, AVI, MPEG, AAC+, `audio/basic`, `audio/vnd.wave` and HEVC as `hvc1`, nothing for `hev1`, Ogg video or Matroska; an iPhone has no MediaSource; a Mac's MediaSource takes Ogg, QuickTime, 3GPP, MPEG-TS, AAC+ and `hev1` | another media stack (GStreamer, Chromium) under Safari: an LDS Mac Safari identity's MediaSource refuses those containers (GStreamer MSE parses MP4, WebM and MPEG/AAC/FLAC/Opus audio only) | MixVisit's 58 types: `canPlayType`, `MediaSource.isTypeSupported`, `MediaRecorder.isTypeSupported` | iphey Mime Types | AV1 recording depends on the chip (not checked) | warn | yes `media_types` |
| DRM-1 | Widevine's first message: a licence request with the client id in clear (no privacy mode) under a Google Chrome or Edge brand; its `client_info` OS or architecture ≠ UA | a Chromium build without Google's VMP signature (antidetects; LDS when a profile allows protected content); a foreign OS | `generateRequest()` with a Widevine PSSH, the first message parsed (SignedMessage type 4 = service-certificate request in real Chrome/Edge; type 1 = clear licence request) — desktop Chromium under a Windows/macOS UA only (Android asks the person) | iphey whale | ungoogled Chromium-style builds name themselves "Chromium" and are not judged; protected content blocked: nothing read | warn (clear request) / fail (OS, architecture) | yes `widevine` |
| DRM-2 | Safari UA without FairPlay (`com.apple.fps`) | another engine | `requestMediaKeySystemAccess` | | — | warn | yes `eme` |
| DRM-3 | Chrome UA without Widevine | Chromium build, or protected content blocked | same | LDS comparison | Chrome set to "Don't allow sites to play protected content" (LDS's default) | info | yes `eme` |
| DEV-1 | `enumerateDevices` order ↔ engine (audioinput, videoinput, audiooutput) | invented list | kinds in order | LDS comparison | Brave shuffles the list | warn | yes `device_order` |
| DEV-2 | Ids, labels or 128-character group ids before permission | invented list | `deviceId`, `groupId`, `label` | LDS comparison | — | fail | no: the collector keeps no ids |
| DEV-3 | Devices listed but `getUserMedia` fails at once without a prompt | invented list | `getUserMedia` | LDS comparison | — | warn | no: opens a prompt |
| DEV-4 | No devices on desktop (CreepJS "blocked"); no audio output on iPhone | server, or iOS | `enumerateDevices` | CreepJS | servers; every iPhone has no audiooutput | info | yes `audio_devices` |
| DEV-5 | Camera label format and language ("Name (VID:PID)", localized Mac names), microphone order | template devices | labels after permission | LDS comparison | — | info | no: reference |
| DEV-6 | Camera first-open mode (`resizeMode` crop-and-scale), mode ladder, portrait rotation (480×640), photo capabilities | file or fake camera | `getSettings`, `applyConstraints`, `ImageCapture` | DL `camera_answers` | — | info | no: optional camera modes, reference |
| DEV-7 | Microphone constraints (`echoCancellation` modes, `channelCount`) | host audio stack | `getCapabilities` | DL | — | info | no: reference |
| DEV-8 | Synthetic camera frame (test pattern) | fake device | frames | LDS comparison | — | warn | no: needs camera access |
| DEV-9 | Cameras ↔ device: a phone without cameras, or one camera once all are listed | desktop under a phone UA | `enumerateDevices`, camera modes | lds-capture | phones whose cameras are blocked | warn | yes `cam_count` |
| DEV-10 | Camera kinds ↔ device: phone cameras (facing, "camera N, facing back") on a desktop, webcams on a phone, virtual cameras (OBS, ManyCam …), a phone's back camera without torch, zoom, focus or 4:3 modes | file or virtual camera, another device's camera | labels, `getCapabilities()` | LDS comparison | external webcams on tablets | warn | yes `cam_kind` |
| DEV-11 | Microphones and speakers ↔ engine (WebKit lists speakers only once the page may use a camera or microphone; Chromium lists its default speaker; a phone has a microphone) | another engine's list | `enumerateDevices` | lds-capture | a grant kept from an earlier visit (labels show it) | warn | yes `audio_devices` |

## 12. Permissions, sensors, battery, network information

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| PRM-1 | `Notification.permission` denied while the query says prompt | headless Chrome | both | CreepJS `hasPermissionsBug`, BotD, sannysoft | — | warn | yes `automation` |
| PRM-2 | Permission names ↔ engine (Safari throws TypeError for `idle-detection`, `background-sync`; Chromium knows them) | another engine | `permissions.query` | (WK, DL) | — | fail | yes `ua_engine` |
| PRM-3 | `idle-detection` denied on mobile Chrome | blocked permission | `permissions.query` | iphey leopard | real GrapheneOS Pixels, a real Mac Chrome | info | yes `permissions` |
| PRM-4 | Every permission denied | automation granted some, denying the rest | `permissions.query` | LDS comparison | users who block everything | warn | yes `permissions` |
| PRM-5 | Blocked sensors' error (`NotAllowedError` vs `NotReadableError`) | template | Generic Sensor errors | LDS comparison | — | info | no: reference |
| SNS-1 | Android UA without device motion readings | desktop engine or emulator | `devicemotion` | LDS comparison | sensors turned off in the browser (permission denied: information); iOS asks first (information); GrapheneOS's per-app Sensors permission, off by default (a real Pixel): information when no other emulation sign (desktop GPU, x86, cameras, touch, speed) fires | warn | yes `sensors` |
| SNS-2 | Battery stub (charging, level 1, no times) on a phone | fixed battery | `getBattery()` | LDS comparison | Vanadium does it | info | no: real browsers do it |
| SNS-3 | `connection.effectiveType` from the host (3g), `downlinkMax` only on Android | host link | `navigator.connection` | CreepJS `noDownlinkMax` | — | info | yes `like_headless` |

## 13. Time zone, locale and languages

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| LOC-1 | Time zone name ↔ clock offsets (January, July) | one of them changed | `Intl` vs `getTimezoneOffset` | CreepJS lies, Pixelscan | — | fail | yes `timezone` |
| LOC-2 | Zone, offsets and locale in every realm | override that missed a realm; zone change half applied (10–50 s) | realms | CreepJS Worker, LP | — | fail | yes `realm_values` |
| LOC-3 | Zone and language ↔ IP location | proxy without matching settings | IP geolocation | iphey light, Pixelscan Timezone spoofed, BrowserScan | travellers, VPN users | warn | no: needs an IP database |
| LOC-4 | UTC or `Etc/*` on a consumer device | unlocated exit, server | `Intl` zone | DL `timezone_utc` | users who choose UTC | info | no: weak |
| LOC-5 | Time zone data version (America/Asuncion offset, count of `supportedValuesOf('timeZone')`) | old engine data | offsets, zone count | LDS comparison | old OS versions | info | no: reference |
| LOC-6 | A zone Chrome on Windows cannot return (Asia/Samarkand for Uzbekistan) | zone set outside Windows' mapping | `Intl` zone | LDS comparison | — | info | no: needs the Windows table |
| LOC-7 | `navigator.language` ≠ `languages[0]`; empty `languages` | edited list | navigator | CreepJS | — | fail | yes `languages` |
| LOC-8 | `Intl` locale ↔ languages (soft) | locale override | `resolvedOptions().locale` | CreepJS | OS or browser UI in another language than the first preferred one (a real Mac Chrome: languages en-US, Intl ru) | info | yes `languages` |
| LOC-9 | Chromium's `Intl` locale is its UI locale: a region only for `en-US`, `en-GB`, `es-419`, `fr-CA`, `pt-BR`, `pt-PT`, `zh-CN`, `zh-HK`, `zh-TW` (`de-DE` from Chrome is impossible); Microsoft Edge formats in its UI locale with the region (a real Edge: `cs-CZ` beside languages `cs, en`), so the rule is Chrome's only | locale set by script or emulation | `resolvedOptions().locale` | LDS comparison | — | warn | yes `languages` |
| LOC-10 | Worker `navigator.language` ≠ `Intl` locale | CreepJS Worker language red | worker values | CreepJS | real Chrome unless the UI language is first | info | yes `worker_language` |
| LOC-11 | `Accept-Language` ↔ `navigator.languages` (first entry; WebKitGTK writes `q=0.90` where Safari writes `q=0.9`; Vanadium sends one language in JS and the full header) | JS-only override, another stack | server header | CreepJS-style checks | Vanadium (ReduceAcceptLanguage) | fail (first) / warn (format) | yes `headers` (server) |
| LOC-12 | Chrome's default language list per UI language (ja: `ja, en-US, en`) | template list | `languages` | LDS comparison | users edit the list | info | no: user-editable |
| LOC-13 | Keyboard layout ↔ language and OS | host layout | `keyboard.getLayoutMap()` | LDS comparison | users with other layouts | info | no: fact |
| LOC-14 | `document.lastModified` in the host's zone | zone override missed it | `document.lastModified` | LDS comparison | — | warn | no: depends on the server's headers |
| LOC-15 | Intl output (month names, currency text) ↔ locale | ICU data, override | formatted strings | LDS comparison | — | info | no: reference |

## 14. Workers and realms

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| RLM-1 | Page, frames (about:blank, srcdoc, nested, sandboxed) and dedicated, shared and service workers report different UA, platform, cores, memory, languages, hints, Intl, WebGL, screen, DPR | override that missed a realm | the same values in eleven realms | CreepJS Worker, Pixelscan, LP | Safari's protection gives frames their own screen and salts canvas per realm; a worker without any WebGL context (a real iPhone's shared and service workers in one capture of two) names no other GPU: warn, under Safari's protection information; an iPad in desktop mode keeps "iPad" and the iPad user agent in its workers (SCR-24) | fail | yes `realm_values` |
| RLM-2 | Headers of requests from a worker (User-Agent, Accept-Language) ≠ the page's; an antidetect's worker requests carried a full Chrome version and no `Sec-CH-UA` | network override that missed workers | each realm's fetch to the server | LDS comparison | Chrome sends Client Hints from the window only, so only User-Agent and Accept-Language are compared | fail | yes `realm_values` (server) |
| RLM-3 | OffscreenCanvas text in workers drawn with another font or another noise | worker font settings, hook | text hash per realm | LP | Safari 26+ noise per page | warn | yes `realm_values` |
| RLM-4 | Window globals differ from a fresh frame's | injected globals | key lists | LP | browser extensions | info | no: extensions |
| RLM-5 | `measureText` of one text in one family differs between workers and the window | noise or a hook on the window's canvas only | OffscreenCanvas `measureText` per realm | LP on an antidetect | font settings of workers in some builds | warn | yes `realm_values` |
| RLM-6 | Frames' outer size, pointer and plugins ≠ the page's: antidetect sandbox and cross-origin frames showed a desktop's (outer 2560×1392 against 2095×1152 elsewhere; DPR 1, window 945×1012, landscape, `pointer: fine`, PDF plugins under a phone) | an override that missed frames | the same values in the page and its frames | LDS comparison | Safari's protection gives a frame its own outer size (information) | fail (pointer, plugins) / warn (outer size) | yes `realm_values` |

## 15. API tampering

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| LIE-1 | Source text, `name`, own keys, own `toString`, prototype, constructibility of a native member | JavaScript hook | `Function.prototype.toString`, `Reflect.ownKeys`, `Reflect.construct` | CreepJS lies, LP | JSC formats (handled per engine) | fail | yes `lies` |
| LIE-2 | Descriptor shape (WebIDL), member moved down the chain, data property where a getter belongs, own property on `navigator`/`screen` | `defineProperty` override | descriptors | CreepJS, Pixelscan, LP | — | fail | yes `lies` |
| LIE-3 | Receiver checks, error realm, extra JavaScript stack frames, DOM constructor callable without `new` | wrapper function | calls on foreign receivers | CreepJS, LP | — | fail | yes `lies` |
| LIE-4 | A fresh frame's pristine `toString` reads another text; its pristine function returns another value | top-realm-only hook | cross-realm calls | CreepJS phantom iframe, LP | — | fail | yes `lies` |
| LIE-5 | Getter cost: a hooked getter 3–100× slower than a native one (`navigator.userAgent` against `navigator.onLine`) | C++ or JS stub per call | timing loops | LP | load spikes (median of rounds); real Chrome measured 2.1–4.3×, real Edge 3.2–12× (its user-agent override list), so it warns above 25× | warn | yes `getter_cost` |
| LIE-6 | `Error.prepareStackTrace` defined or `Error.stackTraceLimit` changed (V8's default 10; JavaScriptCore's is 100) | stack hiding | `Error` statics | LP | pages and libraries may set them | warn | yes `getter_cost` |
| LIE-7 | Prototype key lists differ from the engine's | added or removed members | `Reflect.ownKeys(proto)` | LP | versions | info | no: reference |

## 16. Automation and headless

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| AUT-1 | `navigator.webdriver` true | WebDriver or `--remote-debugging-pipe` without the switch | navigator | all | — | fail | yes `automation` |
| AUT-2 | Automation globals (`cdc_…`, `__webdriver_…`, `__selenium…`, `__playwright…`, `__pwInitScripts`, `callPhantom`, `_phantom`, `__nightmare`, `domAutomation`, `_Selenium_IDE_Recorder`) | driver leftovers | window keys | BotD, sannysoft | — | fail | yes `automation` |
| AUT-3 | Console arguments read by a DevTools protocol client (Playwright and Puppeteer enable Runtime) | CDP `Runtime.enable` | getter hits of a logged Error | rebrowser, Castle | open DevTools | warn | yes `cdp` |
| AUT-4 | Stealth: `chrome.runtime` functions constructible; a srcdoc frame has `contentWindow` before insertion | stealth plugin | `new chrome.runtime.sendMessage`, detached frame | CreepJS stealth | — | fail | yes `automation` |
| AUT-5 | No `window.chrome` or no plugins on desktop Chrome | headless | navigator | sannysoft, CreepJS | — | warn | yes `automation` |
| AUT-6 | Software renderer in a worker; `outerWidth` 0 | headless | worker WebGL, window | CreepJS | — | warn | yes `automation` |
| AUT-7 | Like-headless hints: no Chrome object, permissions bug, no plugins or mime types, denied notifications, ActiveText red, light scheme, blank hints, no PDF viewer, no taskbar, viewport = screen, SwiftShader, no Web Share, Content Index, Contacts, `downlinkMax` | headless-like environment | 16 checks | CreepJS like-headless | real devices score 13–38 % | info | yes `like_headless` |
| AUT-8 | `pdfViewerEnabled` ↔ plugins (true: 5 PDF plugins, 2 mime types; false: none) | edited plugins | navigator | CreepJS `pdfIsDisabled`, sannysoft | Brave mixes invented plugins into the PDF ones (a real Brave: 7) | fail | yes `plugins` |
| AUT-9 | Untrusted events, injected bindings (`__playwright__binding__`), custom formatters | client artifacts | events, globals | | — | warn | partly: globals, `automation` |
| AUT-10 | Open DevTools port, `DevToolsActivePort` | local control channel | not visible to pages (Local Network Access) | LDS comparison | — | info | no: not page-visible |
| AUT-11 | Behaviour: mouse paths, keystroke timing, untrusted focus | scripted input | event streams | Incolumitas | — | info | no: needs interaction and a model |

## 17. TLS

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| TLS-1 | No GREASE in the ClientHello of a Chrome or Safari UA | HTTP library | server: ClientHello | JA4 users | — | fail | yes `tls` (server) |
| TLS-2 | Cipher list hash (JA4 part b) ↔ UA family (Chromium `8daaf6152771`, Safari `a09f3c656075`) | another TLS stack | server: JA4 | JA4 users | — | fail (Chromium) / warn (Safari) | yes `tls` (server) |
| TLS-3 | Chrome 131+ without X25519MLKEM768 (`0x11ec`) or without ECH GREASE (`0xfe0d`) | older or other stack | server: groups, extensions | LDS comparison | enterprise policy can turn them off | warn | yes `tls` (server) |
| TLS-4 | Chrome 110+ with one extension order across connections (Chrome permutes it; JA3 changes, JA4 stays) | other stack | server: several connections | LDS comparison | connection reuse shows one hello | info | no: reused connections |
| TLS-5 | Extension count by brand (Chrome 158 17 with Trust Anchor IDs; Brave, Samsung 16) | brand mismatch | JA4 part a | LDS comparison | field trials | info | no: trial-dependent |
| TLS-6 | TURN over TLS with an OpenSSL ClientHello under Safari | another ICE stack | TURN server | LDS comparison | — | fail | no: needs a TURN server |

## 18. HTTP/2 and headers

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| H2-1 | Pseudo-header order ↔ UA family (Chromium `m,a,s,p`; Safari `m,s,a,p`) | another HTTP stack | server: HEADERS frame | Akamai fingerprint (D §3) | — | fail | yes `http2` (server) |
| H2-2 | SETTINGS and WINDOW_UPDATE ↔ family (Chrome `1:65536;2:0;4:6291456;6:262144` and `15663105`; Safari `2:0;3:100;4:2097152;9:1` and `10420225`) | another HTTP stack | server: preface | WHOX | — | fail | yes `http2` (server) |
| H2-3 | Header set and order (Chrome 18 headers; impersonation libraries add or reorder) | another stack | server: header order | LDS comparison | — | info | no: per-version table |
| HDR-1 | `User-Agent` header ≠ `navigator.userAgent` | JS-only override | server | Pixelscan | — | fail | yes `headers` (server) |
| HDR-2 | `Sec-GPC: 1` or `globalPrivacyControl` true from a Google Chrome UA (Chrome sends neither by default; Brave does) | privacy setting of another browser | header, navigator | LDS comparison | Chrome users with a GPC extension | warn | yes `headers` |
| HDR-3 | `DNT` header ↔ `navigator.doNotTrack` | JS-only override | server | — | — | fail | yes `headers` (server) |
| HDR-4 | `nextHopProtocol` shows a proxy hop | local TLS proxy | Resource Timing | | — | info | no: reference |
| HDR-5 | `fetch()` header order on Apple devices: Safari on an iPhone sends Cache-Control before Sec-Fetch-Dest, Chrome on the same iPhone and Safari on a Mac the other way round (19 real captures; every Chromium: Cache-Control first) | a proxy writing another browser's order | the echo's ordered headers | LDS comparison | — | warn | yes `header_order` |
| HDR-6 | Chrome on iOS uses Apple's TLS and HTTP/2 stack: its ClientHello and HTTP/2 are Safari's, so a CriOS user agent must show Safari's JA4 and Akamai fingerprint | Chromium's network stack under Chrome on iOS | TLS and HTTP/2 echo | LDS comparison | — | fail | yes `tls`, `h2` (by engine, not brand) |

## 19. TCP/IP

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| TCP-1 | Initial TTL ↔ UA OS (Windows 128, others 64) | the connection is another system's | server: SYN | Incolumitas, p0f `bad_sw` | every proxy and VPN | warn | yes `tcp` (server) |
| TCP-2 | p0f OS ↔ UA OS | same | p0f | p0f, BrowserLeaks | same; behind a tunnel p0f names its endpoint (a real Windows PC: "Linux 2.2.x-3.x, IPIP or SIT, distance 16"): information when the link is a tunnel (IPIP, SIT, GRE, IPsec, OpenVPN, WireGuard) | warn | yes `p0f` (server) |
| TCP-3 | MSS below 1460 (1424: 36 bytes of tunnel) | VPN or tunnel | server: SYN options | JA4T users | PPPoE, mobile links | info | yes `tcp` (value) |
| TCP-4 | Browser RTT ≠ TCP handshake RTT | proxy | server timing | Incolumitas | — | info | no: needs timing on both ends |

## 20. WebRTC

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| RTC-1 | Server-reflexive address ≠ HTTP address (same IP family) | WebRTC leak around a proxy | STUN | BrowserScan, Incolumitas | split tunnels | warn | yes `webrtc` |
| RTC-2 | Server-reflexive candidates with no STUN server configured (two identical srflx on port 1234) | invented candidates | `RTCPeerConnection({iceServers: []})` | LDS comparison | — | fail | yes `webrtc_ice` |
| RTC-3 | A raw IP in host candidates where the browser would name it by mDNS (`.local`): desktop Chrome, Safari and iPhones without a camera or microphone permission (an antidetect put the exit's public IP there) | policy, extension or an invented candidate | candidates, permission states, device labels | BrowserLeaks | once camera or microphone is allowed (now or on an earlier visit) Chrome and Safari show local addresses; Chrome on Android phones shows local IPv4 without any permission (7 of 9 real Android captures): information there | warn | yes `webrtc_ice` (kind only: the page keeps no addresses) |
| RTC-4 | `RTCPeerConnection` missing on Chrome | WebRTC removed | feature detection | Pixelscan stalls | — | warn | yes `webrtc_ice` |
| RTC-5 | ICE-TCP host candidates under Safari (Safari gathers UDP only) | another ICE stack | candidate protocols | | — | warn | yes `webrtc_ice` |
| RTC-6 | No server-reflexive address through a proxy without UDP | iphey WebRTC IP empty, Pixelscan Potential Leak | STUN | iphey, Pixelscan, CreepJS "blocked" | many proxies | info | yes `webrtc` |
| RTC-7 | Server-reflexive candidate the page's own STUN server never saw (invented port) | synthetic answer | own STUN log | LDS comparison | — | info | no: needs the STUN log in the analysis |
| RTC-8 | WebRTC IPv6 against HTTP IPv4 | dual stack | families | BrowserScan −10 % | dual-stack users | info | yes `webrtc` (compares one family) |
| RTC-9 | Candidate line format (generation, network-cost), codec list | another ICE stack | candidate text | LDS comparison | — | info | no: reference |

## 21. IP and network context

| ID | Signal | Means | Measure | Flagged by | False positives | Sev | lds-capture |
|---|---|---|---|---|---|---|---|
| NET-1 | Datacenter ASN | hosting exit | IP database | Incolumitas, iphey | VPN users | info | no: needs a database |
| NET-2 | DNS servers, DoH bypassing the proxy | resolver leak | DNS test domains | BrowserLeaks | — | info | no: needs DNS infrastructure |
| NET-3 | Page reaching loopback or the LAN | host exposed | fetch to private ranges | | — | info | no: probing the visitor's network |
| NET-4 | Geolocation API ↔ IP | host position | `getCurrentPosition` | iphey | — | info | no: needs permission |
