# Install

LDS is two parts: the **server** (Python, with the web UI), and the **engines** it starts, which you build from this
repository: LDS Chromium for Chrome identities and LDS WebKit for Safari and iPhone identities. LDS runs profiles only on
an engine build that matches its checksums; stock Chromium, Google Chrome and the system's WebKit are never used. There are no installers or signed apps.

| | Linux (Ubuntu 26.04 reference; Fedora in a toolbox) | Windows 11+ | macOS 26+ on Apple Silicon |
|---|---|---|---|
| Chromium build | `native/chromium/build.sh` | `native/chromium/win/` | `native/chromium/mac/build.sh` |
| WebKit build | `native/webkit/build.sh` | `native/webkit/win/` | `native/webkit/mac/` |
| Installed to | `/opt/lds-chromium-<version>`, `/opt/lds-webkitgtk-<version>` | `%ProgramData%\LDS\lds-chromium-<version>` | `~/Library/Application Support/LDS/lds-chromium-<version>` |
| Network per profile | proxies, SSH; namespaces with a kill switch, WireGuard, OpenVPN (`lds-helper`) | proxies, SSH | proxies, SSH |
| Virtual cameras, microphone and speakers | yes; also a camera other apps see | yes | yes |
| Android Emulator profiles | yes (KVM) | not tested yet | not tested yet |

Current versions: Chromium **159.0.8154.112**, WebKit **2.54.5** (`python3 native/stable.py` names the current
stable releases; the recipes build only those).

## 1. Build the engines

Chromium takes about 4 hours on 8 cores and 25 GB of disk (Linux); WebKit about 10 CPU hours. Each recipe checks the
free disk and memory first and picks the number of jobs.

**Linux.**

```sh
native/chromium/build.sh ~/chromium-build /opt/lds-chromium-159.0.8154.112
sudo native/webkit/build.sh          # fetches Debian's webkit2gtk 2.54.5 source into ~/webkit-build, checks it, builds the prefix
```

The build prerequisites of each engine are in [native/chromium](../native/chromium/README.md) and
[native/webkit](../native/webkit/README.md). On Fedora and Silverblue build both inside a `toolbox`/`distrobox` with
Ubuntu 26.04; the results run on the host.

**Windows** (Visual Studio 2026 Build Tools with "Desktop development with C++" and ATL, Git, Python 3; ~30 GB of
sources):

```bat
powershell -File native\chromium\win\setup.ps1 -Root C:\cr
native\chromium\win\build.cmd C:\cr 16 %ProgramData%\LDS\lds-chromium-159.0.8154.112
rem LDS WebKit: first its helper builds, see native\webkit\README.md
powershell -File native\webkit\win\setup.ps1 -Src C:\wk\WebKit
native\webkit\win\build.cmd C:\wk\WebKit 16
py native\webkit\win\manifest.py C:\wk\WebKit
set LDS_WEBKIT_PREFIX=C:\wk\WebKit\WebKitBuild\Release
```

**macOS** (Xcode, not only the Command Line Tools; arm64 only):

```sh
native/chromium/mac/build.sh ~/cr 6 ~/Library/Application\ Support/LDS/lds-chromium-159.0.8154.112
```

LDS WebKit on macOS: [native/webkit](../native/webkit/README.md#macos-apple-silicon).

LDS finds builds in these places by itself (Settings → Browser builds → Refresh); `chromium_path` in the configuration
names another one.

## 2. Install the server

```sh
cd frontend && npm ci && npm run build && cd ..       # the web UI, into backend/lds/web/dist
python3 -m venv ~/.local/share/lds-venv
~/.local/share/lds-venv/bin/pip install '.[tls]'     # tls (curl_cffi): Safari's TLS/HTTP2 fingerprint in WebKit sessions
~/.local/share/lds-venv/bin/lds doctor               # what is missing, per feature
~/.local/share/lds-venv/bin/lds serve                # http://127.0.0.1:8765
```

On Windows: `py -3.12 -m venv %LOCALAPPDATA%\lds-venv` and `%LOCALAPPDATA%\lds-venv\Scripts\lds serve`. The first
start prints a one-time link `http://127.0.0.1:8765/#/setup?token=…` to create the administrator. Optional extras:
`media` (a static ffmpeg for Linux, Windows and macOS), `wasm` (WASM steps in automation flows), `keyring`.

## 3. What `lds doctor` checks (Linux)

| Component | Needed for | Check |
|---|---|---|
| Python ≥ 3.12 | everything | `python3 --version` |
| A verified LDS Chromium build | browser profiles | `lds doctor` → `chromium_build` |
| An AppArmor profile for the build (Ubuntu 23.10+) | the browser sandbox as a regular user | `lds doctor` → `sandbox` |
| `xvfb` (`xvfb-run`) on a server without a display | headed windows on a private display per launch; without it profiles run headless (`HeadlessChrome` in the user agent) | `lds doctor` → `xvfb` |
| No host Chromium policies `Proxy*`, `DnsOverHttps*`, `WebRtc*` in `/etc/chromium/policies`, `/etc/opt/chrome/policies` | the profiles' proxies, DoH and WebRTC (a `ProxyMode: direct` policy would send profile traffic from the host's IP) | `lds doctor` → `policies` |
| `ffmpeg` (or the `media` extra; `LDS_FFMPEG` names a binary) | virtual cameras, the media library, virtual microphones | `lds doctor` → `ffmpeg` |
| `fontconfig` | profile font sets and the font library; required by Safari sessions | `lds doctor` → `fc-list`, `webkit` |
| Open Linux desktop fonts: `fonts-dejavu-core`, `fonts-liberation`, `fonts-noto-core`, `fonts-noto-color-emoji` (or files in the font library) | profiles that keep the host's identity | `lds doctor` → `fonts` |
| Your own Mac and Windows fonts: `lds fonts import PATH... [--platform mac\|windows\|android\|linux]` (or Device Lab → Import / Export → Font library) | identities of another OS: files, folders, zip/tar; each identity uses only its OS's files. On macOS 26+ also `/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved/PingFangUI.ttc` | `GET /api/v1/device-lab/fonts` |
| Open fonts in the library: `lds fonts fetch` | Android's fonts, Noto CJK and emoji from their official sources, with their licences; Windows and macOS hosts need them for Android identities | `lds fonts sets` |
| `lds-helper` (root) with `iproute2`, `nftables`, `wireguard-tools`, `openvpn`, `v4l2loopback-dkms`, `clang` | per-profile network isolation, WireGuard, OpenVPN, a camera other apps see | `GET /api/v1/capabilities` |
| Android SDK (`platform-tools`, `emulator`, `cmdline-tools`, a system image) and KVM | Android Emulator profiles | `GET /api/v1/devices/sdk` |
| A GeoIP `.mmdb` (MaxMind GeoLite2-City or DB-IP City Lite) | city, country and time zone of an exit, looked up locally | Settings → Diagnostics |

Ubuntu/Debian: `sudo apt install python3-venv ffmpeg fontconfig xvfb wireguard-tools openvpn nftables iproute2 v4l2loopback-dkms clang`,
fonts: `sudo apt install fonts-dejavu-core fonts-liberation fonts-noto-core fonts-noto-color-emoji`.

## Chromium sandbox (Ubuntu 23.10+)

Ubuntu restricts unprivileged user namespaces through AppArmor. The LDS Chromium build needs its own profile (the path
is your build's `chrome`):

```sh
sudo sed "s#CHROME_PATH#/opt/lds-chromium-159.0.8154.112/chrome#" packaging/apparmor/lds-chromium.template \
  > /etc/apparmor.d/lds-chromium && sudo apparmor_parser -r /etc/apparmor.d/lds-chromium
```

or the helper's `apparmor.allow_userns` method. LDS never starts Chromium with `--no-sandbox`.

## Privileged helper (Linux)

Needed for per-profile network isolation with a kill switch, WireGuard and OpenVPN, and a virtual camera other apps
see.

```sh
sudo python3 -m venv /opt/lds/venv && sudo /opt/lds/venv/bin/pip install .
sudo install -D -m 644 packaging/helper.toml.example /etc/lds/helper.toml
sudoedit /etc/lds/helper.toml        # allowed_uids = [your uid], runtime_python = <your venv>/bin/python
sudo mkdir -p /etc/netns /etc/wireguard
sudo install -m 644 packaging/systemd/lds-helper.service /etc/systemd/system/
sudo systemctl enable --now lds-helper
```

## Offline bundle (Linux)

On a machine with network: `scripts/build-offline-bundle.sh dist/` writes
`dist/lds-<version>-offline-linux-x86_64-cpXY.tar.gz` (the LDS wheel with the UI built in, wheels of every dependency
with `SHA256SUMS`, `install.sh`, systemd units, the helper's example configuration), for the build machine's Python.
On the target: `tar xzf lds-*-offline-*.tar.gz && cd lds-*-offline-* && ./install.sh`, then `lds serve`. Engine builds
and the Android SDK are not in the bundle: copy your builds to `/opt/lds-chromium-…` and `/opt/lds-webkitgtk-…`.

## Android SDK

```sh
sdkmanager --install "platform-tools" "emulator" "system-images;android-34;google_apis;x86_64"
sudo chmod -R a+rX /opt/android-sdk     # when root installed the SDK and a regular user runs LDS
```

x86/x86_64 images need `/dev/kvm`. Without KVM a test stand can set `android_software_fallback = true` or
`LDS_ANDROID_SOFTWARE_FALLBACK=1` (slow; snapshots need KVM).

## systemd user service (Linux)

`install.sh` of the offline bundle writes `~/.config/systemd/user/lds.service`: `systemctl --user enable --now lds`.
A server restart keeps running profiles. Keep `Delegate=yes` in the unit: Device Lab needs it to match a Safari
session's speed to the device (systemd 251+); without it that row says `lds.service needs Delegate=yes`.

## Weekly Chromium autobuild (optional, Linux)

`packaging/chromium_autobuild.py` (a root timer, Sundays 03:00) asks Google's version history for the current Linux
Stable; when it is newer than the verified builds in `/opt/lds-chromium-*`, it builds it with `native/chromium/build.sh`
into `/opt/lds-chromium-<version>-candidate` (`nice 19`, idle I/O, half the cores), runs the native tests on it as the
user `lds` and writes `report.json` and `summary.txt` to `/var/lib/lds-autobuild/<version>/`. It never switches
builds: LDS does not pick candidates, you switch after a green acceptance. `lds doctor` (`candidate`) and capabilities
(`browser.engine_candidate`) show the candidate and its result.

It needs a root-owned clone in `/opt/lds/src` writable only by root (the service runs its scripts as root), a user
`lds` with a venv with `.[dev]`, `Xvfb`, a Khronos WebGL checkout in `~lds/.cache/lds-tests/khronos-webgl` and about
50 GB free.

```sh
sudo git clone https://github.com/pwn-all/lds /opt/lds/src
sudo install -m 644 /opt/lds/src/packaging/tmpfiles.d/lds-chromium-build.conf /etc/tmpfiles.d/
sudo systemd-tmpfiles --create /etc/tmpfiles.d/lds-chromium-build.conf
sudo install -m 644 /opt/lds/src/packaging/systemd/lds-chromium-autobuild.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now lds-chromium-autobuild.timer
sudo /usr/bin/python3 /opt/lds/src/packaging/chromium_autobuild.py --check-only   # compare versions only
```

Options (`--min-free-gb`, `--jobs`, `--test-user`, `--test-python`, `--state-dir`) go into `LDS_AUTOBUILD_ARGS` in
`/etc/lds/autobuild.env`; the log is `journalctl -u lds-chromium-autobuild`.
