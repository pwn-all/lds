<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Local Device Studio" width="520">
  </picture>
</p>

<p align="center"><b>Browser profiles built from captures of real devices.</b><br>
Windows, macOS, Android and iPhone identities on your own machine, every value set inside the engine.</p>

<p align="center">
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/badge/licence-MIT-2ea44f"></a>
  <a href="native/chromium/README.md"><img alt="LDS Chromium 159.0.8154.112" src="https://img.shields.io/badge/Chromium-159.0.8154.112-1a73e8"></a>
  <a href="native/webkit/README.md"><img alt="LDS WebKit 2.54.5" src="https://img.shields.io/badge/WebKit-2.54.5-7b3fe4"></a>
  <a href="#quick-start"><img alt="Linux, Windows 11+, macOS on Apple Silicon" src="https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20Windows%2011%2B%20%C2%B7%20macOS%20arm64-555"></a>
  <img alt="No cloud, no account, no telemetry" src="https://img.shields.io/badge/cloud-none-0a7f5a">
</p>

<p align="center"><a href="#quick-start">Quick start</a> · <a href="docs/GUIDE.md">Guide</a> ·
<a href="docs/COMPARISON.md">Comparison</a> · <a href="https://github.com/pwn-all/lds-capture">lds-capture</a> ·
<b>English</b> · <a href="README.ru.md">Русский</a> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/profiles-dark.png">
    <img src="docs/screenshots/profiles.png" alt="LDS: the profile list with Windows, macOS, Android and iPhone profiles, their builds and networks" width="900">
  </picture>
</p>

**Local Device Studio (LDS)** is a local studio of browser profiles. Capture a real phone, tablet or computer once
with its own browser, and LDS builds a profile that reads like that device: **LDS Chromium 159.0.8154.112** for Chrome
identities and **LDS WebKit 2.54.5** for Safari and iPhone identities. Values are set natively inside the engines, with
no injected JavaScript. Each profile gets its own network, and a report says, row by row, what was applied and what
could not be. Everything runs on your machine: no vendor account, no cloud, no telemetry.

## What you get

<table>
<tr>
<td width="50%" valign="top">

### 📱 Identities from real devices
- **Windows** and **macOS** Chrome, **macOS Safari**, **Android** Chrome, **iPhone** Safari and Chrome on iOS
- Built from a capture of a device: screen and window, touch, sensors, fonts, codecs, graphics, audio, voices,
  keyboard, media devices; or from a template
- Graphics, audio and text output of the device's class, not only its strings
- Your own Apple and Microsoft fonts, used only by identities of their OS

</td>
<td width="50%" valign="top">

### 🔬 Device Lab
- Capture a device over your LAN, from a file, or import an export of
  [lds-capture](https://github.com/pwn-all/lds-capture), the capture page as a standalone app
- Snapshots stay unchanged; changed settings become a new profile
- A report per session: what was requested, what the page observed, and `MISMATCH` or `UNSUPPORTED` with the reason
  where it differs
- Benchmarks against the device, the profile's speed matched to it

</td>
</tr>
<tr>
<td valign="top">

### 🌐 A network per profile
- Direct, HTTP(S), SOCKS4a, SOCKS5 with UDP, SSH on every platform; WireGuard and OpenVPN with a kill switch on Linux
- WebRTC and QUIC follow the profile's route; no local addresses are exposed
- Time zone, languages and location can follow the proxy's exit
- Built-in checks of the exit IP, IPv6, DNS resolvers, WebRTC and time zone

</td>
<td valign="top">

### 🛡️ Privacy by default
- The device's graphics identity, never the host's
- Optional per-profile noise on canvas, WebGL and audio exports
- Tracker blocking, Global Privacy Control, Do Not Track, tracking-parameter stripping
- Third-party cookie blocking, password-encrypted profiles; protected media off unless a profile allows it

</td>
</tr>
<tr>
<td valign="top">

### 🤖 Built for AI agents
- MCP server (HTTP and stdio) for Claude Code, Codex, Qwen Code, Cursor; the same tools as OpenAI-style functions for
  other models; SDKs for Python, Node and Rust, a REST API and a CLI
- Playwright and Puppeteer through an authenticated connection, no open debugging port
- Live View with hand-off to a person and shareable view links, a flow recorder
- Typing and pointing at a person's pace for the device class

</td>
<td valign="top">

### 🔍 Honest and open
- Every parameter says whether it was applied; nothing is dropped silently
- Engine builds are checked against their checksums before a profile starts; stock Chrome is never used
- Open source end to end: server, UI, engine changes, build recipes and tests
- Virtual cameras (photo, video, test pattern, live stream), microphones and speakers on every platform

</td>
</tr>
</table>

<table>
<tr>
<td width="50%"><img src="docs/screenshots/profile-device.png" alt="Profile editor: the device's screen, platform, CPU, memory, touch and location"></td>
<td width="50%"><img src="docs/screenshots/live-view.png" alt="Live View of a running profile"></td>
</tr>
<tr>
<td align="center"><sub>Profile editor: the identity's device values</sub></td>
<td align="center"><sub>Live View: watch, take over, hand back to an agent</sub></td>
</tr>
</table>

More screenshots, light and dark: [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md).

## How it works

```mermaid
flowchart LR
  A["📱 Your device<br/>capture page or lds-capture"] --> B["Snapshot"]
  B --> C["Profile"]
  N["🌐 Profile network<br/>proxy · SSH · WireGuard · OpenVPN"] --> D
  N --> E
  C --> D["LDS Chromium 159"]
  C --> E["LDS WebKit 2.54"]
  D --> R["📋 Report<br/>requested · observed · applied"]
  E --> R
```

Chrome identities run as browser profiles on LDS Chromium. Safari and iPhone identities run as Device Lab sessions on
LDS WebKit, with live view and agent control. You build both engines from this repository:
[native/chromium](native/chromium/README.md), [native/webkit](native/webkit/README.md).

## Platforms

| | Linux | Windows 11+ | macOS (Apple Silicon) |
|---|:---:|:---:|:---:|
| Chrome identities: Windows, macOS, Android, iPhone layout | ✅ | ✅ | ✅ |
| Safari and iPhone identities | ✅ | ✅ | ✅ |
| Device Lab: capture, profiles, sessions, reports | ✅ | ✅ | ✅ |
| Live View, agents (MCP, REST, CLI, Playwright/Puppeteer) | ✅ | ✅ | ✅ |
| Proxies and SSH, WebRTC and QUIC through them, network checks | ✅ | ✅ | ✅ |
| Tracker blocking and privacy protections | ✅ | ✅ | ✅ |
| Virtual cameras: photo, video, test pattern, live stream | ✅ | ✅ | ✅ |
| Virtual microphone and speakers | ✅ | ✅ | ✅ |
| Your own fonts per identity | ✅ | ✅ | ✅ |
| The browser window on your desktop | ✅ | ✅ | ✅ |
| Per-profile network isolation with a kill switch, WireGuard, OpenVPN | ✅ | — | — |
| A virtual camera other apps see; the host's own camera in a profile | ✅ | — | — |
| Android Emulator profiles | ✅ (KVM) | not tested yet | not tested yet |

## How LDS compares

Live runs of 2026-11-29 – 2026-12-02 on Windows and macOS hosts: each product's default identity for the device class,
checked on four public detectors and with a lie probe. Full table, method and caveats: [docs/COMPARISON.md](docs/COMPARISON.md).
The current engines, checked locally on 2026-12-23: all green.

| Product | Engine | Windows identity | macOS identity | Android | iPhone | Lie probe | Source |
|---|---|:---:|:---:|:---:|:---:|:---:|---|
| **LDS** | Chromium 158.0.8127.107, WebKit 2.54 | 🟢 🟢 100 | 🟢 🟢 100 | 🟢 🟢 100 | Safari 🟢 ⚪ 100, Chrome on iOS 🔴¹ ⚪ 100 | clean on every identity | open, you build it |
| Multilogin X | Mimic 157.4 | 🔴 🟢 100 | 🔴 🔴 90² | not on the tier tested | — | flags | closed |
| GoLogin | Orbita 157.0.8103.39 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🔴 95 | — | flags | closed |
| AdsPower | SunBrowser 157.0.8103.15 | 🔴 🟢 100 | 🟢 🟢 100 | 🟢 ⚪ 100 | Chrome on iOS ⚪ 🔴 100 | flags | closed |
| Dolphin{anty} | Anty 158.0.8127.89 | 🔴 🔴 100 | 🟢 🔴 90² | — | — | flags | closed |
| Kameleo | Chroma 158.0.8127.37 | 🔴 🔴 95 | 🔴 🔴 90² | 🟢 🟢 95 | Safari 🟢 ⚪ 100 | flags | closed |
| Octo Browser | Octium 158.0.8127.37 | 🟢 🟢 95 | 🟢 🔴 90² | 🟢 🟢 95 | — | clean on desktop | closed |
| Undetectable | Chromium 158.0.8127.37 | 🟢 🟢 90 | 🟢 🔴 100 | ⚪ 🟢 100 | Chrome on iOS 🟢 ⚪ 100 | flags | closed |
| Linken Sphere | ls.exe 158.0.8127.43 | 🟢 🟢 95 | 🟢 🔴 90² | not on the tier tested | not on the tier tested | clean on desktop | closed |
| Fury | 158.0.8127.89 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🟢 100 | — | flags (noise) | patches open, engine binary |
| Donut Browser | Wayfern 156.0.8078.86 | 🟢 🟢 100 | not on the tier tested | not on the tier tested | not on the tier tested | flags | app open, engine closed |

<sub>Cells: iphey · Pixelscan · BrowserScan score in %. 🟢 consistent, 🔴 flagged, ⚪ no verdict, — no such identity.
Lie probe: whether the values a page reads are consistent with each other. ¹ The real iPhone with Chrome on iOS gets
the same iphey verdict. ² 5 points off for an exit change during the competitor's session, an artefact of that run.
A detector's verdict proves little either way; LDS does not promise to be undetectable.</sub>

## Quick start

LDS has no installers or signed apps: you build the two engines from source with the recipes in this repository, then
install the server with pip. Building takes hours (Chromium alone: about 4 hours on 8 cores and 25 GB of disk), and a
rebuild after an update takes minutes to an hour.

Requirements on every OS: Python 3.12+, Node.js 20+ (for the web UI), Git, and the build tools of the OS below.

<details open>
<summary><b>Ubuntu 26.04</b> (the reference platform)</summary>

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/build.sh ~/chromium-build /opt/lds-chromium-159.0.8154.112      # ~4 h on 8 cores
sudo native/webkit/build.sh        # Safari and iPhone identities: fetches Debian's webkit2gtk 2.54.5, ~10 CPU hours
sudo apt install python3-venv ffmpeg fontconfig xvfb wireguard-tools openvpn nftables iproute2
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds doctor     # checks the builds, the sandbox, network tools, fonts
~/.local/share/lds-venv/bin/lds serve      # http://127.0.0.1:8765, prints a one-time setup link
```

Per-profile network isolation, WireGuard, OpenVPN and the system-wide virtual camera need the privileged helper;
the browser sandbox needs an AppArmor profile on Ubuntu: [docs/INSTALL.md](docs/INSTALL.md).

</details>

<details>
<summary><b>Fedora / Fedora Silverblue</b></summary>

The Linux build recipes use Ubuntu 26.04 libraries: build inside a `toolbox` or `distrobox` with Ubuntu 26.04, then
run LDS on the host from `/var/opt` and your home directory (no kernel modules needed: cameras are engine file cameras).

```sh
toolbox create --distro ubuntu --release 26.04 lds-build && toolbox enter lds-build
# inside: the Ubuntu steps above up to `lds serve`
```

</details>

<details>
<summary><b>Windows 11+</b></summary>

Visual Studio 2026 (Build Tools) with "Desktop development with C++" and ATL, Git, Python 3.12+ and Node.js; about
30 GB for Chromium's sources.

```bat
git clone https://github.com/pwn-all/lds lds && cd lds
powershell -File native\chromium\win\setup.ps1 -Root C:\cr
native\chromium\win\build.cmd C:\cr 16 %ProgramData%\LDS\lds-chromium-159.0.8154.112
rem LDS WebKit: first its helper builds, see native\webkit\README.md
powershell -File native\webkit\win\setup.ps1 -Src C:\wk\WebKit
native\webkit\win\build.cmd C:\wk\WebKit 16
py native\webkit\win\manifest.py C:\wk\WebKit
set LDS_WEBKIT_PREFIX=C:\wk\WebKit\WebKitBuild\Release
cd frontend && npm ci && npm run build && cd ..
py -3.12 -m venv %LOCALAPPDATA%\lds-venv && %LOCALAPPDATA%\lds-venv\Scripts\pip install .[tls]
%LOCALAPPDATA%\lds-venv\Scripts\lds serve
```

Prerequisites and where the builds go: [native/chromium](native/chromium/README.md#windows-11),
[native/webkit](native/webkit/README.md#windows-11).

</details>

<details>
<summary><b>macOS on Apple Silicon</b></summary>

Xcode (not only the Command Line Tools), Python 3.12+ and Node.js. Intel Macs are not supported.

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/mac/build.sh ~/cr 6 ~/Library/Application\ Support/LDS/lds-chromium-159.0.8154.112
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds serve
```

LDS WebKit for Safari identities on macOS: [native/webkit](native/webkit/README.md#macos-apple-silicon).

</details>

Then open the printed link, create the administrator, capture a device in **Device Lab → Capture** (or import an
lds-capture export) and build a profile from it. Step by step: [docs/GUIDE.md](docs/GUIDE.md).

## Good to know

- **Not undetectable, not an anonymity tool.** Each profile is one consistent identity. LDS reproduces what it can
  measure and says what it cannot; it never claims to *be* the physical device.
- **You build it.** No binaries, installers or signed apps are published; the recipes pin every input and check it.
- **Some things stay the host's.** Graphics hardware the host does not have is rendered in software, and a Mac host
  cannot run Windows identities faithfully: run those on Linux or Windows. The report marks each such row.
- **Fonts are yours to bring.** LDS ships no Apple or Microsoft fonts: `lds fonts import PATH...` copies your own files
  (from your Mac or Windows PC); their licence is your responsibility. On macOS 26+ also import
  `/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved/PingFangUI.ttc` for Chinese text.
- **Documentation** is in English; the [comparison](docs/COMPARISON.md) has the full results and its caveats.

## Documentation

| | |
|---|---|
| [Install](docs/INSTALL.md) · [Guide](docs/GUIDE.md) · [Configuration](docs/CONFIGURATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) | setting up and everyday tasks |
| [API](docs/API.md) · [AI agents](docs/AGENTS.md) | REST, MCP, SDKs |
| [Building Chromium](native/chromium/README.md) · [Building WebKit](native/webkit/README.md) | the two engines, per platform |
| [Comparison](docs/COMPARISON.md) · [Screenshots](docs/SCREENSHOTS.md) | LDS next to other tools; the UI |
| [Security](SECURITY.md) · [Development](docs/DEVELOPMENT.md) | reporting a vulnerability; tests and contributing |
| [lds-capture](https://github.com/pwn-all/lds-capture) | the capture page as its own app: GitHub Pages or your server |

## Disclaimer

LDS is for lawful research, testing, education and privacy protection only. It is published as source code, without
warranty, and you alone are responsible for how you build and use it; third-party names are trademarks of their owners,
and test results describe specific tests on specific dates. If you capture devices of other people, you are the
controller of that data. Read the full [DISCLAIMER.md](DISCLAIMER.md) before use.

## Licence

MIT, see [LICENSE](LICENSE). Third-party parts and their terms: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
