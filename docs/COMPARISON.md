# LDS compared with antidetect browsers

Live runs of 2026-11-29 – 2026-12-02. Every product was installed and run by the LDS project on its own Windows and
macOS hosts, with the product's default settings for the device class, on the plan the project had; LDS ran its own
builds from this repository. Nothing here is a vendor's claim: each cell is a result someone can reproduce with the
same versions, the same detectors and the same method, and each can change as products and detectors change.

## Method

**Identities.** One per device class and product: a Windows PC with Chrome, a MacBook with Chrome (and Safari where the
product has it), an Android phone with Chrome, an iPhone with Safari or Chrome on iOS. LDS used profiles built from
captures of the same real devices (Windows 11 PC, MacBook Air M4, Pixel 9a with Google Chrome and with GrapheneOS'
Chromium, iPhone with Safari and with Chrome on iOS) and, for Windows, also its stock `desktop-windows` template.

**What each cell holds:** `iphey · Pixelscan · BrowserScan · CreepJS "like headless" % · lie probe · rows ≠ device`

| Column | What it is |
|---|---|
| iphey | G: "Trustworthy" (100); R: a flag, with iphey's own label (whale, butterfly, bull, wine, leopard); S: no verdict |
| Pixelscan | G: consistent and no masking; R: Pixelscan's label (Masking, Automated); S: no verdict |
| BrowserScan | the score in %, with the reason when below 100; `*`: 5 points off for an exit change during the session, an artefact of that run |
| CreepJS | "like headless" in %; lower is closer to a real browser |
| Lie probe | G: the values a page reads agree with each other everywhere it can read them and show no sign of being altered; R: some do not |
| Rows ≠ device | rows of the capture page that differ from the real device, "different / all", place-bound rows (IP, time zone) left out. For LDS also "MISMATCH 0": LDS's Device Lab report of the profile built from that device's capture, where every row is either applied as the device has it or listed as unsupported with the reason |

**Rules.** A build you make yourself counts in LDS's favour; cloud services, accounts and vendor fingerprint databases
are not counted against it. A spoof a page can detect does not count as better. Gecko-based products are out of scope
(LDS is Chromium and WebKit only). Network exits were residential proxies: a new exit for every site and run, one exit
for a whole session.

## Results

| Product | Windows | macOS | Android | iPhone |
|---|---|---|---|---|
| **LDS · Chrome** | G · G · 100 · 25 · G · 39/156 (template); MISMATCH 0 (from the capture) | G · G · 100 · 25 · G · MISMATCH 0 | Google Chrome: G · G · 100 · 19 · G · MISMATCH 0; GrapheneOS Chromium: R leopard¹ · G · 100 · 19 · G · MISMATCH 0 | Chrome on iOS (WebKit): R wine² · S · 100 · 13 · G · MISMATCH 0 |
| **LDS · Safari** | — (no Safari on Windows) | G · G/R³ · 100 · 19 · G · MISMATCH 0 | — | Safari (WebKit): G · S⁴ · 100 · 13 · G · MISMATCH 0 |
| Multilogin X | R whale + butterfly · G · 100 · 25 · R · 51/152 | R whale · R Masking · 90\* · 25 · — · 86/154 | not on the plan tested | not offered |
| GoLogin | G · G · 100 · 31 · R · 51/152 | G · R Masking · 100 · 25 · R · 80/154 | G · R Automated · 95 (version) · 38 · R · 87/156 | not offered |
| AdsPower | R butterfly + bull · G · 100 · 25 · R · 47/152 | G · G · 100 · 25 · R · 85/154 | G · S · 100 · 31 · R · 84/155 | Chrome on iOS: S (timeout) · R · 100 · 19 · R · 69/138 |
| Dolphin{anty} | R butterfly · R Masking · 100 · 25 · R · 48/152 | G · R Masking · 90\* · 25 · R · 88/154 | not offered ("soon") | not offered ("soon") |
| Kameleo | R whale · R Masking · 95 (canvas) · 25 · R · 45/152 | R whale · R Masking · 90\* · 25 · R · 75/154 | G · G · 95 (OS) · 50 · R · 83/158 | Safari: G · S · 100 · 38 · R · 82/141 |
| Octo Browser | G · G · 95 (canvas) · 25 · G · 44/152 | G · R Masking · 90\* · 31 · G · 75/154 | G · G · 95 (OS) · 38 · G partly⁵ · 80/158 | not offered |
| Undetectable | G · G · 90 (IP) · 25 · R · 42/152 | G · R Masking · 100 · 25 · R · 79/154 | S · G · 100 · 25 · R · 81/155 | Chrome on iOS: G⁶ · S · 100 · 38 · G partly⁵ · 80/138 |
| Linken Sphere | G · G · 95 (audio) · 25 · G · 51/152 | G · R Masking · 90\* · 25 · G · 80/154 | not on the plan tested | not on the plan tested |
| Fury | G · G · 100 · 25 · R (noise) · 47 | G · R Masking · 100 · 25 · R (noise) · 69 | G · G · 100 · 44 · R · 80 | not offered |
| Donut Browser | G · G · 100 · 25 · R · 55 | not on the plan tested (Pro) | not on the plan tested (Pro) | not on the plan tested (Pro) |

1. iphey flags the real phone in the same way.
2. The real iPhone (Chrome 158 on iOS 27.2.1) gets the same verdict: Unreliable, wine.
3. Pixelscan's verdict for Safari 27.2 itself changes from tab to tab (consistent in about half of them); LDS's Safari
   identity behaves the same way.
4. The real iPhone gets no Pixelscan verdict either.
5. No sign of altered values, but a few values that differ from the reference set.
6. The real Chrome on iOS does not get this green (footnote 2): ahead on the detector, not on fidelity to the
   device.

**Rows ≠ device** come from three comparison scripts of different rounds; numbers compare within a column, not across
rows of different scripts (Fury and Donut: a later script without a denominator). What LDS cannot reproduce on the
host it ran on is listed as `UNSUPPORTED` with the reason (Windows 15 rows, Mac 16, Android 4–17, iPhone 25).

### Engines

| Product | Engine | Against Chromium 158.0.8127.107 | Open |
|---|---|---|---|
| LDS | Chromium 158.0.8127.107; WebKit 2.54 (Linux, Windows, macOS) | current stable | yes, you build it |
| Multilogin X | Mimic 157.4 | one major behind | no |
| GoLogin | Orbita 157.0.8103.39 | one major behind | no |
| AdsPower | SunBrowser 157.0.8103.15 (158 as an optional download) | one major behind | no |
| Dolphin{anty} | Anty 158.0.8127.89 | release .89 | no |
| Kameleo | Chroma 158.0.8127.37 | release .37 | no |
| Octo Browser | Octium 158.2615.7 (158.0.8127.37) | release .37 | no |
| Undetectable | Chromium 158.0.8127.37 | release .37 | no |
| Linken Sphere | ls.exe 158.0.8127.43 | release .43 | no |
| Fury | core 158.0.8127.89 | release .89 | 47 patches open (BSD), app AGPL; the core is a prebuilt binary |
| Donut Browser | Wayfern 156.0.8078.86 | two majors behind | app open (AGPL), engine closed |

App versions: Multilogin X 12.18.1, GoLogin 4.48.20, AdsPower 8.11.17, Dolphin{anty} 2026.329, Kameleo 5.5.0, Octo
Browser 3.2.7, Undetectable 2.19.0, Linken Sphere 2.28.4, Fury 0.7.8, Donut Browser 0.36.0.

## Reading it

**Where LDS is ahead**
- Only LDS had iphey, Pixelscan and BrowserScan green on both desktop identities. Pixelscan flagged "Masking" on the
  macOS identity of most other products, and on the Windows identity of Dolphin{anty} and Kameleo.
- The lie probe was clean on every LDS identity; among the others only Octo and Linken Sphere on desktop, and Octo's
  Android and Undetectable's iPhone in part.
- Mobile identities: CreepJS "like headless" 19 (Android) and 13 (iPhone) for LDS against 25–50 and 19–38. The
  mobile identities of the commercial products showed traits of a desktop PC in their graphics, math and audio output;
  only LDS ran iPhone identities on a WebKit engine.
- Fewer rows away from the real Windows 11 PC (39 against 42–51; 32 against 47 and 55 in the later script), and a
  profile built from the device's capture with no MISMATCH.
- The engine is the current stable Chromium, built by you from open source.

**Where others are ahead**
- iphey on the Chrome-on-iOS identity: Undetectable green, LDS "wine" (footnotes 2 and 6).
- Two CreepJS rows of the macOS identity against Octo: the WebGL hash and the platform hint "Apple". LDS gives both
  as Chrome on the real MacBook does.
- Not fingerprint quality, and so not scored: Fury's signed macOS build and free MCP server, Donut's Xray proxy
  protocols. LDS publishes no binaries: you build it.

## Known limits of LDS

- Apple and Microsoft fonts are not shipped; identities need your own font files for their OS.
- On a Mac host, Windows identities cannot be reproduced faithfully: run them on a Linux or Windows host.
- One build presents one Chrome version: LDS cannot show an older Chrome major than the one it is built from.
- LDS does not forge Google's integrity headers or DRM attestation, by design.
- Graphics hardware the host does not have is rendered in software.
- LDS reports what it applied; it does not promise that no site can tell a profile from the device.
