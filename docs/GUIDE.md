# Guide

Everyday tasks in the web UI. Everything here is also available through the REST API ([API.md](API.md), interactive
reference at `/api/docs` of your server) and, for most tasks, the `lds` command line.

## 1. First start

Install LDS and build the engines ([INSTALL.md](INSTALL.md)), then:

```sh
lds doctor      # what is ready and what is missing, per feature
lds serve       # http://127.0.0.1:8765
```

Open the one-time link `…/#/setup?token=…` that `lds serve` prints and create the administrator (password of at least
10 characters). The server listens on `127.0.0.1` only; another team member runs their own instance with their own
data directory (`LDS_DATA_DIR`) and port.

## 2. Profiles

**Profiles → New profile.** Pick a template (Desktop Windows, Desktop macOS, Android phone, Android tablet, iPhone
layout and others) or a Device Lab configuration profile; the template fills the identity. New profiles start with the
privacy protections on (see §6); every setting can be changed before **Save**.

The editor's tabs:

| Tab | What you set |
|---|---|
| General | name, group, tags, the engine build, the template |
| Browser | user agent, languages, time zone, locale |
| Device | viewport, screen, pixel ratio, platform, CPU threads, memory, touch, location |
| Fonts | the identity's font set |
| Privacy | graphics identity, profile noise, tracking protection, sensors |
| Network | the profile's network, isolation, following the exit, tracker blocking, QUIC |
| Camera | cameras, microphone and speakers |
| Permissions | what sites may use without asking |
| Storage | third-party cookies, keeping or clearing site data, cookie import and export |
| Automation | agent access and how agents type and point |
| Advanced | extra browser settings |

The badge next to the title (**Valid**, **Warning**, caveats) sums up the consistency check; each warning says what to
change. **Start** launches the profile: its window opens on your desktop when the server runs in your desktop session,
otherwise on a private display you see in **Live View**. **Stop** closes it; **Clone** copies the settings with a new
noise seed.

From the command line:

```sh
lds profile list
lds profile create --config profile.yaml     # a profile from a YAML or JSON file
lds profile start <id>
lds profile stop <id>
```

**Import from browser** (Profiles → Import from browser) takes `Bookmarks` and `Preferences` of a Chrome, Edge or
Brave profile: bookmarks, languages and start pages.

## 3. Networks

**Network Center → New network**: Direct, HTTP, HTTPS, SOCKS4, SOCKS4a, SOCKS5 (with UDP where the proxy supports it),
SSH; on Linux also WireGuard and OpenVPN (`.conf` / `.ovpn` import). **Import** takes proxy lists. **Test** checks a
network before you use it: the exit IP and its place, IPv6, DNS resolvers, UDP and WebRTC.

Set up the checks once in **Settings → Diagnostics**: an IP-echo URL (for example `https://api.ipify.org`), and
optionally a GeoIP database (`.mmdb`: MaxMind GeoLite2-City or DB-IP City Lite) for the exit's city, country and time
zone, looked up locally. LDS contacts nothing you did not configure.

In the profile's **Network** tab:
- pick the network; on Linux, **OS isolation** runs the profile in its own network space with a kill switch (needs the
  privileged helper, [INSTALL.md](INSTALL.md#privileged-helper-linux));
- **Follow the exit**: time zone, languages and location follow the network's exit at each start;
- **Block trackers and ads by domain** uses the lists you import in **Settings → Network → Import file…** (hosts files
  or one domain per line; LDS downloads none);
- **Disable QUIC** turns HTTP/3 off for the profile.

## 4. Cameras and microphones

**Camera Studio → New camera**: the name pages see, and a source: a photo, a video, a test pattern or a live stream
(RTSP, RTMP, SRT, a URL); **Media library** holds your files. Attach it in the profile's **Camera** tab. On Linux a
camera can also be a system-wide device other apps see, or the host's own camera.

**Virtual microphone and speakers** (profile → Camera → Microphone): pages see a microphone and speakers with the names
you give; the microphone plays a sound file, a tone or a live stream, and can be switched while the profile runs.

## 5. Device Lab: profiles from your own devices

1. **Device Lab → Device Capture → Scan Device** reads the device the page is open on; **Run Benchmarks** measures its
   speed; **Save snapshot**. To capture another device:
   - **a phone on your network**: Import / Export → **LAN capture**: pick this machine's private address, a lifetime
     and a number of submissions, open the shown `https://…` link on the phone (compare the certificate fingerprint
     shown in LDS), scan, send;
   - **any browser**: Import / Export → **Download capture page**, open the file there, scan, **Export JSON**, then
     import the file here;
   - **[lds-capture](https://github.com/pwn-all/lds-capture)**: the capture page as its own app (GitHub Pages or your
     server); **Export for LDS**, then import the file here.
2. **My Devices** lists devices and their snapshots; a snapshot never changes.
3. **Configuration Profiles → New profile**: a snapshot plus your choices (each setting from the device, a preset or
   your own value). The **Validator** says what fits together and what this host can apply.
4. **LDS Sessions → Start**: a session runs the configuration profile on the matching engine (Chrome identities on LDS
   Chromium, Safari and iPhone identities on LDS WebKit) with a profile's network. The **report** lists every
   parameter: requested, observed by the page, applied or not and why. **Live View** opens the running session;
   **Open the browser profile** turns a Chrome configuration into an everyday profile.
5. **Benchmarks** compares runs with the device's; **Calibrate** matches the session's speed to the device.
6. **Capabilities** shows what this host can apply, per parameter group and device platform.
7. **Import / Export** moves devices, snapshots and configuration profiles between machines (`.ldslab`).

## 6. Privacy

New profiles start with: the device's graphics identity, per-profile noise on canvas, WebGL and audio exports,
Global Privacy Control, tracking-parameter stripping, a fixed battery status, a typical 4G connection, third-party
cookies blocked, tracker blocking on proxy and SSH networks, fewer background requests of the browser, motion sensors
blocked, WebGPU off, protected media off. Do Not Track and "keep no site data" are opt-in. Each has a **(?)** in the
**Privacy** and **Storage** tabs.

**Profile password** (`lds profile password <id>` or the API): while the profile is closed its browser data is
encrypted; LDS asks for the password at start.

## 7. Fonts

Identities of another OS need that OS's fonts, which LDS does not ship:

```sh
lds fonts import ~/Downloads/mac-fonts.zip --platform mac     # your own files: folders, files, zip or tar
lds fonts import "C:\Windows\Fonts" --platform windows
lds fonts fetch                                               # open fonts: Android, Noto CJK and emoji
lds fonts fetch emoji-3d                                      # Noto 3D Emoji (218 MiB): Android captures that measured it
lds fonts sets                                                # what the library holds per set
```

Or **Device Lab → Import / Export → Font library → Import fonts**. Each identity uses only the files of its own OS. On macOS 26+ also
import `/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved/PingFangUI.ttc` (Chinese text).
The licence of the fonts you import is your responsibility.

## 8. Live View and diagnostics

**Live View** (the eye icon of a running profile) shows the page and takes your input; **Share tab** gives a
view-only link for a set time; **Record actions** turns what you do into a flow. **Diagnostics**
(profile → Diagnostics) shows what sites see: the address, DNS, WebRTC, time zone, and whether the values agree with
each other. **Diagnostics → Run doctor** checks the installation, as `lds doctor` does.

## 9. Agents and automation

Turn on **Automation** in the profile, create a token in **Settings → API tokens**, and connect your agent: MCP for
Claude Code, Codex, Cursor and others, OpenAI-style function calling for other models, or the Python, Node and Rust
SDKs ([AGENTS.md](AGENTS.md)). Playwright and Puppeteer connect to a running profile with a full token:

```python
from playwright.async_api import async_playwright
async with async_playwright() as p:
    browser = await p.chromium.connect_over_cdp("ws://127.0.0.1:8765/api/v1/profiles/<id>/cdp?token=<token>")
```

**Automation → Flows** records and replays steps without code; **handoff** passes a page to a person in Live View.

## 10. Moving and backing up

**Profiles → Export** writes a `.ldsprofile` package: without secrets, with secrets (encrypted with a passphrase), or
with the browser data of a stopped profile. **Import** on the other machine shows a preview first. **Snapshots…**
keeps restorable copies of a profile's data, optionally encrypted. Cookies alone: **Storage → Export / Import cookies**
of a running profile (the file is not encrypted: delete it after use).

## 11. Android (Linux)

**Android → New device** creates an Android Emulator device from a system image (install the Android SDK first,
[INSTALL.md](INSTALL.md#android-sdk)); set its location, sensors and battery, send SMS and calls, install APKs and use a
virtual camera. Needs KVM.

## 12. LDS as your desktop browser

`lds default-browser` (Linux desktops) makes LDS the default browser: links open in the profile set in
**Settings → Links from other programs**, or LDS asks which one. `lds open URL` does the same from a script.
