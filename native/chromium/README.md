# Building LDS Chromium

LDS runs Chrome identities only on its own Chromium build: **Chromium 159.0.8154.112** (the current Stable; `VERSION`
pins the source and its checksum) with the changes in this directory. Build it once per machine and per Chromium
release; LDS finds the result by itself and checks it against its manifest before every start.

`python3 native/stable.py` tells whether the pinned version is still the current Stable; the recipes build only that.
Before downloading anything, each recipe checks the free disk and memory and picks how many jobs to run.

## Linux (x86_64)

Ubuntu 26.04 or Debian, about 25 GB of disk, 4 hours on 8 cores. Fedora and Silverblue: inside a `toolbox` or
`distrobox` with Ubuntu 26.04; the result runs on the host.

```sh
sudo apt install build-essential git python3 curl xz-utils ninja-build
native/chromium/build.sh ~/chromium-build /opt/lds-chromium-159.0.8154.112
```

The first argument is the work directory (sources and build tree), the second where the build is installed. Running the
same command again after an update rebuilds only what changed.

GitHub Actions runs the same recipe (`.github/workflows/chromium-linux.yml`) on pushes to `main` (and `ci/**`) that
change the Linux build inputs here or the browser tests, and on demand (Actions → Chromium (Linux x64) → Run workflow):
the build runs in stages of about 5 hours on the 4-core runners, then its tests run against it. A commit that changes
none of the build inputs is tested on the build it already has. The build is attached to the run as the artifact
`lds-chromium-linux-x64` (kept 14 days), and on `main`, when the tests pass, published under
[Releases](https://github.com/pwn-all/lds/releases) as `lds-chromium-<version>-linux-x64.tar.xz` with `SHA256SUMS`.
Verify `sha256sum -c SHA256SUMS` and unpack into `/opt`
(`sudo tar --no-same-owner -xJf lds-chromium-<version>-linux-x64.tar.xz -C /opt`), which creates
`/opt/lds-chromium-<version>`. The archive has the licences of what the build contains (`CREDITS.html`, `licenses/`).

## Windows 11+

Visual Studio 2026 or its Build Tools with "Desktop development with C++" and ATL, Git and Python 3 on `PATH`; about
60 GB for the source tree.

```bat
powershell -ExecutionPolicy Bypass -File native\chromium\win\setup.ps1 -Root C:\cr
native\chromium\win\build.cmd C:\cr 16 %ProgramData%\LDS\lds-chromium-159.0.8154.112
```

`setup.ps1` checks out the release and the Windows SDK it needs; `build.cmd` builds, runs the build's tests and
installs into the last argument. The second argument is the number of jobs (about 2.5 GB of memory each).

## macOS (Apple Silicon)

Xcode (not only the Command Line Tools) and Git. Intel Macs are not supported.

```sh
mkdir -p ~/cr && cd ~/cr
git clone https://chromium.googlesource.com/chromium/tools/depot_tools.git
export PATH="$HOME/cr/depot_tools:$PATH"
cat > .gclient <<'GCLIENT'
solutions = [{"name": "src", "url": "https://chromium.googlesource.com/chromium/src.git@refs/tags/159.0.8154.112",
              "managed": False, "custom_deps": {}, "custom_vars": {}}]
target_os = ["mac"]
GCLIENT
gclient sync --no-history
cd -   # back to the LDS checkout
native/chromium/mac/build.sh ~/cr 6 ~/Library/Application\ Support/LDS/lds-chromium-159.0.8154.112
```

## Where LDS looks for builds

| OS | Location |
|---|---|
| Linux | `/opt/lds-chromium-<version>` |
| Windows | `%ProgramData%\LDS\lds-chromium-<version>` |
| macOS | `~/Library/Application Support/LDS/lds-chromium-<version>` |

Another location: `chromium_path` in the configuration or `LDS_CHROMIUM`. Settings → Browser builds → Refresh picks up
a new build; `lds doctor` shows which build is in use.

## Chrome identities

Patch 0136 sets `--lds-ice-ports=high` for Apple and Windows devices and `--lds-ice-ports=linux` for Android
and Linux. It applies to ephemeral P2P UDP binds, including sockets behind the relay. Explicit port policies
take precedence. For Google Chrome identities `--lds-href-translate` exposes the anchor attribute in Blink.
It leaves the browser's translation service and API key checks unchanged.

## Software WebGPU

| Build feature | SwiftShader mode | Execution |
|---|---|---|
| `swiftshader_subgroups` (0182) | `sg<min>-<max>` in `--lds-swiftshader` | Compute subgroups of 4 to 128 lanes. Dawn requests twice the minimum if it fits, otherwise the minimum. An explicit shader width requires full subgroups. |
| `swiftshader_buffers` (0183) | `limits` | Device buffer tiers up to 4 GiB minus four bytes. Allocations over 1 GiB produce an out-of-memory error, or RangeError for initial mappings. |
| `swiftshader_atomic_vec2u` (0184) | `ext` | `atomic-vec2u-min-max` compares both storage words atomically, with the second word most significant. |

With no width selected the driver retains four lanes. The final subgroup can be partial. Votes,
reductions and shuffles use the active lanes of the current loop iteration. Wide compute groups
elect the lowest active lane, fold in ascending lane order and return zero for a shuffle from
a missing or inactive source. Fragment shaders report the selected width with one active quad,
including helpers. Quad operations use the original four-lane vector.

## Video of hardware encoders and decoders

An identity whose measured media grid has hardware encoders gets their streams from encoders in software.

| Build feature | What it does |
|---|---|
| `hardware_video` (0194) | `--lds-hardware-video=mac\|android\|win[:BASELINE,HIGH]` with the two H.264 decoder configurations of the device, in hexadecimal. OpenH264's output is rewritten in the syntax of that encoder: parameter sets, slice headers, NAL types and CABAC of the High profile. Applies to WebCodecs and `MediaRecorder`. A running encoder changes its bitrate and frame rate; a new size or rate control starts another one. Without the configurations those of Apple silicon and of Google Tensor stand in. |
| `hardware_frames` (0195) | Decoded frames have the pixel format, range and visible size of the device's decoder. Files below 360 lines are decoded in software, as Chrome does. |
| `hevc_encoder` (0196) | HEVC Main from kvazaar, in WebCodecs and `MediaRecorder`, where the grid has the encoder. A Mac's has two temporal layers and a quantizer for each picture, as on Apple silicon. `build.sh` takes the pinned release and checks its SHA-256. |
| `fonts_unlisted` (0197) | `queryLocalFonts()` leaves out the families the profile's fontconfig hides from it, as a device's own list leaves out names that still work in CSS and `local()`: a Mac lists neither Courier nor Times. |
| `arm_resampler` (0198) | `decodeAudioData()` and the context's own conversion between sample rates give an arm64 device's samples (`--lds-audio-arch`): four lanes, without fused operations. |
| `device_color_order` (0199) | WebCodecs gives the frames of pictures and canvases in the byte order of an Android device (`--lds-api-platform=android`): `RGBA` and `RGBX`, where a desktop's are `BGRA` and `BGRX`. |
| `policy_denied` (0199) | `document.featurePolicy` names the features the device's browser itself allows no page, whatever the page's header says (`--lds-policy-denied`). |

The pixels and the sizes of the packets are those of the software encoders. kvazaar's coding tree blocks are 64
pixels wide, those of VideoToolbox 32.
