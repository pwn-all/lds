# Benchmark: lds-capture against CreepJS, FingerprintJS, Pixelscan, iphey and BrowserScan

Measured on 2026-12-02 with the page code of this directory (the commit that adds this file). The same browsers went
through every tool in one session each: real browsers, which must pass, and antidetect profiles, device emulation and
automation, which the tools should catch. LDS's own identities ran too; they are listed apart (LDS is the product
whose identities this page was built to check).

## Summary

- **No false positive on a real browser.** Every real-browser run is Consistent: Google Chrome and Microsoft Edge on
  Windows (also Chrome on a software GPU) and the 76 runs from real phones and computers (Windows PCs and VMs, Linux,
  Android, iPhone Safari and Chrome, Mac Chrome, Safari and Brave). Two false positives found on the way (real Edge, a
  blocked Fonts permission) are fixed in this commit. Among the other tools, Pixelscan called real Edge "automated".
- **Every antidetect, emulation and automation subject is flagged** (11 of 11; CreepJS 9,
  Pixelscan 3, BotD 2, iphey 2, BrowserScan 2). Phone identities on a desktop (every
  antidetect's, and DevTools device mode) fail on several independent signals; the Windows identities of Kameleo and
  Octo, which iphey, Pixelscan and BrowserScan pass, are caught by their own tampering (a hooked getter, hidden cores,
  an unsigned Widevine).
- **Every tell another tool caught is read here too.** The one that was missing (iphey's "whale": Widevine's licence
  request in clear) was added during the benchmark. Two CreepJS tells stay information on purpose, because real
  devices show them (the default voice's language, a worker's language).
- **Not compared, by design:** IP, proxy, location and DNS. lds-capture judges the browser and its own connection.
- **Slower by design:** a capture takes 50–100 s (three runs) against 2–5 s for the others.

## How it was measured

**Tools** (their public pages as they were that day):

| Tool | What it reports | Counted as a flag here |
|---|---|---|
| lds-capture | Consistent / Needs attention / Inconsistent, every signal named with its value | Needs attention or Inconsistent |
| [CreepJS](https://abrahamjuliot.github.io/creepjs/) | headless, stealth and like-headless scores, lies, red blocks | headless or stealth above 0 %, or a red block other than Audio (Audio is red on real Chrome too). Like-headless is a probability (real Chrome on Windows: 25 %): shown, not counted |
| [FingerprintJS](https://fingerprintjs.github.io/fingerprintjs/) (open source) | a visitor identifier and a confidence score; no verdict | used for the visitor-ID comparison |
| [BotD](https://fingerprintjs.github.io/BotD/main/) (FingerprintJS's open-source bot detection) | bot: true/false, a bot kind | bot: true |
| [Pixelscan](https://pixelscan.net/fingerprint-check) | consistent / inconsistent with its reasons | inconsistent for a browser-side reason (masking, automated behaviour) |
| [iphey](https://iphey.com/) | Trustworthy / Suspicious / Unreliable with cards and codes | a browser-side code or card (whale, butterfly, diver …); a verdict built only on the location or IP card is not counted |
| [BrowserScan](https://www.browserscan.net/) | authenticity score with deductions | a browser-side deduction (bot control, OS or version mismatch, tampering); IP and time-zone-by-IP ones are not counted |

**IP, location and DNS are out of scope by design.** lds-capture judges the browser and its own network stack (TLS,
HTTP/2 and header order, the TCP SYN through p0f, the WebRTC address its own STUN server sees). It uses no IP database
and runs no DNS test. The other tools' IP, proxy, datacenter, location and time-zone-by-IP verdicts are shown as
"(ip)" and never counted, for any tool. Subjects ran through a residential exit or directly from the test hosts;
that changes only those rows. For the same reason the p0f and WebRTC-address
rows of lds-capture are not counted for antidetects: run directly from a Windows host, a phone identity shows that
host's TCP stack, which a proxy would hide.

**One session per subject.** Each subject opened the pages in one browser session, each in its own tab: lds-capture
in server mode (its TLS/HTTP/2 echo, STUN and p0f; the stored run re-judged afterwards with this commit's page code),
CreepJS, FingerprintJS, BotD, Pixelscan, iphey, BrowserScan. The pages were driven over the DevTools protocol without
`Runtime.enable` (reads through `Runtime.evaluate` only); the pointer moved, the page scrolled, nothing was clicked.
Antidetect profiles were new test profiles with the product's defaults, deleted afterwards.

**Real browsers.** Google Chrome 158 and Microsoft Edge 158 headed on a Windows desktop (Intel UHD 770), the same
Chrome on Direct3D's software adapter (WARP, what a virtual machine without a GPU driver gives), and the runs of real
devices sent to the public collection page: 30 runs from the collection page — Windows Chrome on a PC and in virtual machines (7), Linux Chrome (4), Mac Chrome
and Brave (5), Mac Safari (6), iPhone Safari (3) and Chrome (2), Android Chrome (3) — and 46 earlier runs of the first
capture page (collector 1.0–1.13: Android Chrome, Samsung Internet and GrapheneOS's browser 14, Mac Chrome 9, Mac
Safari 9, iPhone Safari 7 and Chrome 3, Windows 3, Linux 1; judged on their observations only, as they carry no runs,
realms or server view). The other tools could not be run on those devices after the
fact; their cells are empty there.

## Results

| Subject | Class | lds-capture | CreepJS (headless/stealth/like-headless; red blocks) | BotD | Pixelscan | iphey | BrowserScan | FingerprintJS confidence |
|---|---|---|---|---|---|---|---|---|
| Google Chrome 158, Windows (headed) | real | Consistent | h0 s0 lh25% | human | consistent | Trustworthy | 90 (IP addresses are different: ip) | 0.6 |
| Microsoft Edge 158, Windows (headed) | real | Consistent | h0 s0 lh25% | human | **inconsistent**: Automated behavior detected | Trustworthy | 90 (Different time zones: ip) | 0.6 |
| Google Chrome 158, Windows, software GPU (WARP) | real | Consistent | h0 s0 lh25% | human | inconsistent (ip) | Unreliable (location/IP) | 90 (Different time zones: ip) | 0.6 |
| Google Chrome, macOS, headless | automation | **Inconsistent**: ✗automation | h67 s0 lh38%; red WebGL | **bot** headless_chrome | **inconsistent**: Automated behavior detected | Unreliable (location/IP) | 80 (Different time zones, IP addresses are different: ip) | 0.5 |
| Safari's engine in a windowless WKWebView harness, macOS | automation | Attention: !automation | h0 s0 lh13% | human | no verdict | Trustworthy | 100 | 0.5 |
| LDS Windows template | lds | Attention: !speed, !canvas_export, !audio_export, !tcp, !p0f, !audio_paths | h0 s0 lh25% | human | inconsistent (ip) | Trustworthy | 100 | 0.6 |
| LDS macOS Chrome | lds | Attention: !speed, !p0f | h0 s0 lh25%; red WebGL | human | inconsistent (ip) | Trustworthy | 100 | 0.5 |
| LDS macOS Safari (WebKit) | lds | Attention: !speed, !p0f | h0 s0 lh19%; red CSS Media Queries, Screen, WebGL | human | inconsistent (ip) | Trustworthy | 90 (IP addresses are different: ip) | 0.3 |
| LDS Android (Pixel 9a) | lds | Attention: !speed | h0 s0 lh19%; red WebGL | human | inconsistent (ip) | **Unreliable** (leopard) | 100 | 0.4 |
| LDS iPhone Safari (WebKit) | lds | Attention: !speed, !p0f | h0 s0 lh13%; red WebGL | human | inconsistent (ip) | Trustworthy | 90 (IP addresses are different: ip) | 0.3 |
| LDS iPhone Chrome (WebKit) | lds | Attention: !speed, !p0f | h0 s0 lh19%; red WebGL | human | inconsistent (ip) | **Unreliable** (wine) | 90 (IP addresses are different: ip) | 0.3 |
| Kameleo 5.5 · Windows | antidetect | Attention: !screen, !cores, !getter_cost | h0 s0 lh25%; red Intl, Timezone | human | inconsistent (ip) | **Unreliable** (whale) | 100 | 0.6 |
| Kameleo 5.5 · Android | antidetect | **Inconsistent**: ✗gpu_backend, !sensors, !speed, !cores, !tcp, !p0f +3 | h0 s0 lh44%; red Intl, Timezone, WebGL | human | inconsistent (ip) | Trustworthy | 100 | 0.4 |
| Kameleo 5.5 · iPhone Safari | antidetect | **Inconsistent**: ✗http2, ✗ua_engine, ✗gpu_backend, !cores, !timer, !tls +7 | h0 s0 lh38%; red WebGL | human | inconsistent (ip) | Trustworthy | 100 | 0.7 |
| Octo 3.2 · Windows | antidetect | Attention: !cores | h0 s0 lh25%; red Worker | human | inconsistent (ip) | Trustworthy | 100 | 0.6 |
| Octo 3.2 · Android | antidetect | **Inconsistent**: ✗gpu_backend, ✗gpu_caps, ✗webgl_probe, !ua_fonts, !sensors, !speed +4 | h0 s0 lh38%; red Intl, Timezone, Worker | human | inconsistent (ip) | Trustworthy | 95: **Different operating systems** | 0.4 |
| AdsPower 8.11 · Android | antidetect | **Inconsistent**: ✗ua_fonts, ✗realm_values, ✗cam_count, ✗gpu_backend, ✗webgl_probe, !audio_devices +5 | h0 s0 lh31%; red WebGL, Worker | human | inconsistent (ip) | — | 100 | 0.7 |
| Chrome DevTools device mode (Pixel 7) on Windows Chrome | emulation | **Inconsistent**: ✗ua_gpu, ✗ua_fonts, ✗ua_voices, ✗realm_values, ✗cam_count, ✗gpu_backend +6 | h0 s0 lh38% | human | inconsistent (ip) | Unreliable (location/IP) | 90 (Different time zones: ip) | 0.7 |
| Chrome 158 headless + --enable-automation (Linux) | automation | **Inconsistent**: ✗automation, !inputs | h100 s0 lh50%; red WebGL | **bot** headless_chrome | **inconsistent**: Masking detected, Automated behavior detected | **Unreliable** (diver) | 75: **Bot Control** (Different time zones, IP addresses are different: ip) | 0.7 |
| Chrome 158 headless, stealth flags (Linux) | automation | Attention: !screen, !automation, !inputs | h0 s0 lh50%; red WebGL | human | **inconsistent**: Masking detected | Unreliable (location/IP) | 80 (Different time zones, IP addresses are different: ip) | 0.7 |

Legend: lds-capture — ✗ a failed signal, ! a warning (ids as in the page and in `docs/SIGNALS.md`); `tcp` and `p0f`
under an antidetect or an LDS identity run directly from a host are that host's TCP stack and are not counted. CreepJS
— h/s/lh = headless, stealth, like-headless %. "(ip)" — a verdict or deduction about the network, not counted.

The lds-capture cells are the runs the collection page stored, re-judged with this commit. The Widevine check is new
in this commit, so those runs do not have it; this commit's page, opened in the same Kameleo and Octo Windows profiles,
adds `!widevine` to both, and gives real Chrome and Edge a pass on it. BrowserScan's "Different operating systems" on
the DevTools-emulated Pixel 7 came in one of two identical sessions.

### Score

| Tool | Real browsers flagged (false positives) | Antidetect, emulation and automation subjects flagged |
|---|---|---|
| lds-capture | 0 of 3 | 11 of 11 |
| CreepJS | 0 of 3 | 9 of 11 |
| BotD | 0 of 3 | 2 of 11 |
| Pixelscan | 1 of 3: Microsoft Edge 158, Windows (headed) | 3 of 11 |
| iphey | 0 of 3 | 2 of 11 |
| BrowserScan | 0 of 3 | 2 of 11 |

Real-device runs on the collection page (not run through the other tools): all Consistent with this commit's code — the 30 runs of the page as it is now and the 46 of the first capture page.

### Every tell another tool caught, and lds-capture

What the other tools flagged on the browser side across all antidetect, emulation and automation subjects here (and
on 20 earlier same-day runs of GoLogin, Undetectable, Octo, AdsPower and Kameleo phone, Mac and Windows profiles,
re-judged with this commit), grouped by what it is:

| Tell | Caught by | lds-capture |
|---|---|---|
| Headless or automated Chrome (HeadlessChrome UA, `webdriver`) | CreepJS headless, BotD, Pixelscan "automated behavior", iphey "diver", BrowserScan "Bot Control" | **fail** `automation` |
| Headless Chrome with the stealth flags (UA without "Headless", AutomationControlled off) | Pixelscan "Masking detected", CreepJS WebGL red | **warn** `automation` (a worker renders with SwiftShader), `ua_gpu`, `screen` |
| A phone user agent on a desktop (DevTools device mode, every antidetect's Android and iPhone identity) | BrowserScan "Different operating systems" / "Different browser version" (Octo, Kameleo, GoLogin, DevTools in one of two sessions), CreepJS WebGL red (some), Pixelscan "automated behavior" (GoLogin) | **fail** on every one: Direct3D shaders under a phone GPU (`gpu_backend`), the desktop GPU (`ua_gpu`), no Roboto / Helvetica Neue (`ua_fonts`), workers keeping the desktop's values (`realm_values`), V8 under a Safari user agent and Chrome's TLS/HTTP/2 under Safari (`ua_engine`, `http2`, `tls`), plus x86 NaN, cameras, speed |
| Widevine licence request in clear: an unsigned Chromium under Google Chrome's name | iphey "whale" (Kameleo; Octo sends the same request and passed) | **warn** `widevine` (Kameleo and Octo; added by this benchmark, see below) |
| Default speech voice in another language than the browser's | CreepJS Time zone and Intl red | `voice_language` **information**: 9 of the 30 real-device runs here have exactly that (the system speaks another language than the browser asks pages in) |
| A worker's `navigator.language` unlike the `Intl` locale | CreepJS Worker red | `worker_language` **information**: real Chrome does it whenever its UI language is not first in the list |
| A GPU missing from CreepJS's list | CreepJS WebGL red | not a tell (real Apple M4 and recent phones are red there too); the GPU's own consistency is judged instead |

The two CreepJS rows lds-capture keeps as information are not missed: the row is shown with its value. Warning on
them would flag the real devices that show them every day.

What only lds-capture caught: the hooked `navigator.userAgent` getter (Kameleo: 18–20× the cost of a native getter),
`hardwareConcurrency` lower than the cores that really run in parallel (Kameleo 13.9 for 8, Octo 13.2 for 8), a
window larger than the screen, Windows' system font and colours under a phone or Mac identity, an x86 CPU's NaN under
an iPhone or ARM Client Hints, Chrome's TLS and HTTP/2 under a Safari user agent, a phone faster than any phone, and a
WebKit view without a window (outer size 0, a headless harness). On the Windows identities of Kameleo and Octo, where
iphey, Pixelscan and BrowserScan all pass, these are the catches.

### LDS identities (not scored)

Six LDS identities (Windows template, macOS Chrome, macOS Safari on WebKit, Android from a Pixel 9a, iPhone Safari
and Chrome on iOS, both WebKit) ran on a Linux host without a GPU, directly (no proxy). Every competitor passes them
on the browser side except where the real device itself is flagged (iphey's leopard on a GrapheneOS Pixel and wine on
Chrome on iOS, CreepJS's WebGL red for GPUs missing from its list). lds-capture gives none of them a failure and each
"Needs attention" for what really is different from the device: WebGL rendered in software under a hardware GPU's
name (several workloads slower than any real GPU), and on the Windows template the profile's static noise, which the
known-answer tests read back (canvas and audio exports). These are leads for LDS, and catches no other tool makes.

## Gaps checked

### IP intelligence and DNS leaks: not part of this page

By design lds-capture uses no IP database (GeoIP, DB-IP, IPtoASN), makes no proxy/VPN/datacenter/ASN lookup and
runs no DNS-leak test. The page's own network signals stay: what its server sees of the connection (TLS ClientHello, HTTP/2
settings, header order, the TCP SYN through p0f) and the WebRTC address its own STUN server sees against the HTTP
address. Pixelscan's, iphey's and BrowserScan's location, proxy and time-zone-by-IP verdicts are therefore not a gap
here; they are left out of every count above.

### Visitor ID across visits

FingerprintJS's open-source library hashes its sources (fonts, canvas, audio, screen, plugins …) and keeps nothing in the
browser; the benchmark used 37 candidate components for the lds-capture stable ID.
With default form controls included, lds-capture 1.1.0 uses up to 38 components and omits any that changed
between its three runs.
Same browser and profile, three visits with the browser restarted between them, then an incognito context:

| Browser | Visit 1 | Visit 2 (restart) | Visit 3 (restart) | Incognito context | Window resized | Language changed |
|---|---|---|---|---|---|---|
| Google Chrome 158, Windows, headed | an lds ID, an FPJS ID | same, same | same, same | same, same | — | — |
| Google Chrome 158, macOS, headless | an lds ID, an FPJS ID | same, same | same, same | same, same (a new profile: headless Chrome on the Mac exits when a context closes) | same, same | both change |
| Google Chrome 158, Linux, headless | an lds ID, an FPJS ID | same, same | same, same | same, same | same, same | both change |

Both IDs survive restarts, an incognito context and a window resize; both change with the browser's language (the
language is a component of each, by design: a person who switches language is a different presentation). The time
zone and the device pixel ratio (browser zoom) are in lds-capture's ID as well. lds-capture's ID is computed in the
page and never sent on its own; it is a consistency aid, not a tracking product (FingerprintJS's commercial
service adds server-side storage and matching, which is not comparable).

### Speed on a phone-class CPU

| | lds-capture | CreepJS | FingerprintJS |
|---|---|---|---|
| What the visitor waits for | three full collections (50–100 s), with a progress bar | one collection (about 2 s) | one collection (about 2 s) |
| Mac (Apple silicon) headless Chrome, CPU unthrottled | 60 s to the verdict; 10 long tasks, 0.4 s blocking, longest 0.27 s | 2.2 s, 0.03 s blocking | 2.2 s, 0 blocking |
| CPU throttled ×4 (Lighthouse's mid-range phone) | 78 s; 202 long tasks, 8.7 s blocking, longest 1.1 s | 2.1 s, 0.09 s | 2.1 s, 0 |
| CPU throttled ×6 | 91 s; 334 long tasks, 20 s blocking, longest 1.65 s | 2.1 s, 0.22 s | 2.2 s, 0.01 s |
| Real phones (iPhone Safari and Chrome on iOS) | 49–50 s for the three runs | — | — |
| Page weight | 346 kB uncompressed (JS 312 kB, 114 kB gzipped), no third-party requests | | |
| Lighthouse mobile performance (first load) | 100 | 84 | 98 (Pixelscan 30, BrowserScan 70, iphey did not finish) |

Throttling slows only the main thread (workers run at full speed), so the throttled figures are a lower bound. The
page stays usable during the capture on a phone (no input is needed, the progress bar updates), but it is the slowest
of the tools by design: three runs, eleven realms and the known-answer tests cost a minute. The longest main-thread
task under ×6 throttling (1.65 s) is the one place that is visibly janky; splitting the realm probes across frames of
the event loop would shorten it. This is a speed note, not a detection gap.

### Accessibility and what a person sees

| Page | Lighthouse accessibility / best practices (first load) | axe on the result, 390×844 |
|---|---|---|
| lds-capture | 100 / 96 (a missing favicon) | 1: the scrolling tables could not be focused by keyboard — fixed here (`tabindex`, a named region) |
| CreepJS | 64 / 100 | 5, including 187 contrast failures; no h1, no main landmark |
| FingerprintJS demo | 56 / 100 | 7: no `lang`, 26 unnamed links, the viewport forbids zoom |
| Pixelscan | 82 / 73 | 6, including an image without alt text |
| iphey | — (Lighthouse: page hung) | 2: invalid ARIA attributes (6), contrast (6) |
| BrowserScan | 84 / 96 | 4, including invalid ARIA; its result did not appear within 120 s at the phone size |

- **lds-capture**: the verdict card first (counts, run time, stable ID), every signal with the value it read and a
  (?) explanation; no advertising, no IP address on screen; one column on a phone. The cost is the 50–100 s wait.
- **CreepJS**: a long monospace page of hashes; the judgement is spread over percentages inside sections, nothing is
  explained, the IP address is printed.
- **FingerprintJS / BotD**: an identifier, a confidence score and raw JSON; no judgement (BotD: bot true/false).
- **Pixelscan**: advertising above the verdict; five cards without per-signal reasons; a "how to fix it" upsell;
  slow to load.
- **iphey**: a large verdict and five cards with one-line reasons; the animal codes are not explained.
- **BrowserScan**: the IP address first, some fields behind a sign-in, a percentage with short deduction reasons;
  the IP text overflows a 390 px screen.

## Fixed while measuring

Found by this benchmark and fixed in the same commit (the first three with test vectors in `tests/`):

- **Real Microsoft Edge was "Inconsistent".** The check wanted `uaFullVersion` to equal Chromium's full version; Edge
  reports its own (158.0.4370.45) beside Chromium's (158.0.8127.89). `uaFullVersion` now has to be one of
  `fullVersionList`'s brands (`ua_strings`, SIGNALS UA-6).
- **A blocked Fonts permission gave a false failure.** Chrome answers `queryLocalFonts()` with an empty list when the
  site's Local Fonts permission is blocked; the collector took that as a machine without fonts and the page failed
  "no Segoe UI, every windows has it". An empty list now counts as a refusal and the canvas probe runs (checked on
  real Chrome with the permission blocked: Consistent, 110 families).
- **iphey's "whale" was the one tell another tool showed that lds-capture did not.** On desktop Chromium under a
  Windows or macOS user agent the page now reads Widevine's first message itself (`widevine`, DRM-1): real
  Chrome and Edge ask for the service certificate first (privacy mode, message type 4); Kameleo's and Octo's unsigned
  Chromium builds send a licence request whose client info anyone can read (type 1: Windows, x86-64, ChromeCDM) and
  get a warning; a client OS or architecture unlike the user agent's fails. Only the message type and five
  `client_info` names are kept; Android is skipped (it asks the person); blocked protected content gives nothing.
- **Keyboard access**: the three scrolling result tables take focus and are named regions (axe
  `scrollable-region-focusable`).

Fixed earlier the same evening from the collection page's real-device runs:
software rendering in a virtual machine, Safari's fingerprinting protection across realms and in audio, a slow CPU
(power saving, JavaScript without its JIT as in Brave or Lockdown Mode), a single slow GPU workload and an Android
phone without motion readings (GrapheneOS's sensor switch) are information, not warnings, and the layout grid is
checked in device pixels too (a real Pixel at DPR 2.55). With these
fixes every real-device run above is Consistent.

## Reproduce

The page: `npm ci && npm run build`, served by `server/server.py` (README). The drivers used here (DevTools-protocol
page visits, the Windows desktop runner, the re-judging of stored runs with `src/app/checks.ts`) are not part of this
directory; the stored runs are re-judged with `analyze()` exactly as `src/app/session.ts` calls it.
