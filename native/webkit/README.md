# Building LDS WebKit

Safari and iPhone identities (Safari, Chrome on iOS) run on LDS's own WebKit build, made from the WebKit release in
`VERSION` (**2.54.5**) with the changes in this directory. The system's WebKit is never used. LDS finds the build by
itself and checks it against its manifest before every session.

## Linux

Ubuntu 26.04 or Debian 13 (Fedora and Silverblue: inside a `toolbox` or `distrobox` with Ubuntu 26.04 or Debian 13).
About 10 CPU hours and 30 GB of disk. Enable the `deb-src` entries of your APT sources first.

```sh
sudo apt build-dep webkit2gtk
sudo apt install cargo libssl-dev libbrotli-dev python3-jinja2 python3-cairo python3-gi-cairo ninja-build
cargo install cargo-c --version 0.10.13 --locked --bin cargo-cinstall
sudo install -m 0755 "${CARGO_HOME:-$HOME/.cargo}/bin/cargo-cinstall" /usr/local/bin/
sudo native/webkit/build.sh
```

The version above works with Debian 13's Rust 1.85 and uses `cbindgen` 0.28. Debian's `cargo-c` package uses
`cbindgen` 0.27, which skips Rust 2024 `#[unsafe(no_mangle)]` exports and writes empty `librice` headers.
Installing `cargo-cinstall` in `/usr/local/bin` makes it available under `sudo`. Skip the two installation steps
for `cargo-cinstall` if the build account already has a working version.

Without arguments the recipe downloads Debian's source package of the release into `~/webkit-build`, checks it against
the pinned checksums, builds it and installs it into `/opt/lds-webkitgtk-<version>`. `native/webkit/build.sh SRC DEST`
takes an unpacked source tree and another destination; the destination is fixed at build time, so build it where it
will run.

## Windows 11+

Visual Studio 2026 (Community or Build Tools) with "Desktop development with C++", LLVM (clang-cl), CMake, Ninja,
Python 3, Perl, Ruby, gperf, Rust with `cargo-c`, and the GStreamer MSVC SDK (runtime and development, installed to
`C:\gstreamer\1.0\msvc_x86_64`). About 2.5 GB of memory per job. From a "x64 Native Tools" prompt:

```bat
powershell -ExecutionPolicy Bypass -File native\webkit\win\setup.ps1 -Src C:\wk\WebKit
powershell -ExecutionPolicy Bypass -File native\webkit\win\build-flite.ps1
powershell -ExecutionPolicy Bypass -File native\webkit\win\build-rice.ps1
powershell -ExecutionPolicy Bypass -File native\webkit\win\build-core-math.ps1
py native\webkit\win\build-webgpu.py C:\wk\deps 16
native\webkit\win\build.cmd C:\wk\WebKit 16
py native\webkit\win\manifest.py C:\wk\WebKit
```

The helper builds go to `C:\wk\deps` once per version; the result stays in `C:\wk\WebKit\WebKitBuild\Release`, where
the last step adds what it needs at run time and its manifest. Point LDS at it before `lds serve`:
`set LDS_WEBKIT_PREFIX=C:\wk\WebKit\WebKitBuild\Release` (or copy that directory to
`%ProgramData%\LDS\lds-webkit-2.54.5`, where LDS looks by itself).

## macOS (Apple Silicon)

Xcode (not only the Command Line Tools), Git and Python 3.

```sh
git clone --depth 1 --branch webkitgtk-2.54.5 https://github.com/WebKit/WebKit.git ~/wk
LDS="$PWD"   # this repository
(cd ~/wk && for p in "$LDS"/native/webkit/patches/*.patch "$LDS"/native/webkit/mac/patches/*.patch; do git apply "$p"; done)
python3 native/webkit/mac/build-webgpu.py ~/wk ~/wk-deps 6
(cd ~/wk && Tools/Scripts/build-webkit --release --architecture=arm64 --only="Everything up to MiniBrowser" -jobs 6 \
  GCC_TREAT_WARNINGS_AS_ERRORS=NO LDS_DEPS="$HOME/wk-deps" LDS_ANGLE_VULKAN=YES LDS_DAWN=YES)
python3 native/webkit/mac/manifest.py ~/wk
```

## Safari 27 sessions on Linux

Patches 0109–0116 form the `safari27` feature. The backend selects each switch from the device’s global
keys and interface members. For unmeasured behavior it uses the release, with `DisposableStack` as a
27.3 indicator when the browser reports a reduced version. MediaSessionCoordinator on Mac and
RemotePlayback are also available in 27.2. The runner sets WebKitSettings before creating the view.
`LDS_SAFARI_KEYS` overrides individual native bindings and `JSC_ldsIteratorZip` selects zip and zipKeyed.
`LDS_SAFARI_27=mac` or `ios` and `JSC_ldsSafari27` select 27.3 defaults. For an Arm identity on this
path, `JSC_ldsArmRelaxedSIMD` also selects Arm relaxed SIMD results and scalar Wasm arithmetic NaNs.
With these settings absent the build keeps its previous behavior. Run
`tests/integration/test_webkit_safari27.py` against the installed prefix.

## Images, media and texts of an Apple identity

Each patch does nothing without its variable. The backend sets them for the Safari release the profile presents.

| Patch | Variable or preference | What a page gets |
|---|---|---|
| 0117 | `LDS_IMAGE_ENCODER=safari` | PNG and JPEG of `toDataURL()` and `toBlob()` in the containers Safari writes |
| 0118 | the `CanvasColorSpace` feature | `colorSpace: "display-p3"` for 2D canvas and `ImageData` |
| 0119 | `LDS_IMAGE_DECODERS=heif,tiff` | HEIC, HEIF and TIFF images, and their names in `Accept`, where the host has libheif (with an HEVC decoder) and libtiff |
| 0120 | `LDS_MEDIA_REQUESTS=safari` | the headers and ranges of Safari's media element: a two-byte probe, then the file |
| 0121 | `LDS_UI_LOCALE=<locale>` | form validation messages and control labels in Safari's words |
| 0122 | `LDS_HYPHENATION_DIR`, `LDS_HYPHENATION_LOCALES` | `hyphens: auto` for the languages Safari hyphenates, with the dictionaries `build.sh` puts into `share/hyphen` (`hyphenation.py` merges their patterns as libhyphen needs them) |
| 0123 | `LDS_MEDIA_CAPABILITIES=safari`, `LDS_MEDIA_GRID` | MediaCapabilities and WebCodecs answers of the device: supported, smooth and power efficient by codec, size and frame rate |

## Where LDS looks for builds

| OS | Location |
|---|---|
| Linux | `/opt/lds-webkitgtk-<version>` (or `LDS_WEBKIT_PREFIX`) |
| Windows | `%ProgramData%\LDS\lds-webkit-<version>` (or `LDS_WEBKIT_PREFIX`) |
| macOS | `~/Library/Application Support/LDS/lds-webkit-<version>` |

`lds doctor` shows the WebKit build LDS will use.

## WebRTC on the GStreamer ports

Patch 0125 binds the relay sockets of an Apple identity in the range 49152–65535. Patches 0126–0128 and 0238
select the Safari RTP profile with `LDS_SAFARI_RTC=27` for every Apple identity. The number identifies the profile.
Patch 0130 uses `LDS_WEBRTC_CODECS` to limit audio and video codecs and header extensions separately for
senders and receivers. Missing capture lists keep the full profile, subject to GStreamer availability.
WebRTC AV1 needs the rsrtp plugin's `rtpav1pay` and `rtpav1depay` in addition to the video codec. The session
report lists missing capabilities under `capabilities.webrtc_codecs.missing_on_host`.

The local offer sets the payload numbers and extension IDs used by the packetizers. The answer keeps the
peer's assignments. BUNDLE shares one socket among media sections with the same ICE credentials. Two peers in
one web process can use their private mDNS names to exchange data through Rice without a public STUN server.

Patch 0238 makes a call what libwebrtc, Safari's engine, makes of it. A description names its senders with
`msid`, `cname` and `ssrc` lines, and the packets carry them. An answer takes the tracks added before the offer
came. The side of the first offer controls ICE. Each connection has an ECDSA certificate of its own or the
page's. VP8, VP9 and AV1 go out in RED, H.264 and H.265 without it. `getStats()` counts the connection's own
packets, frames, samples and ICE checks and reports them under libwebrtc's names. Media sections get libwebrtc's
names and places, header extensions its numbers, and `negotiationneeded` fires when its check says so. A section
that one side refuses keeps its place for a later track, sections of an answer without a group have transports of
their own, and offers to receive video name `flexfec-03`. When a later description prefers another codec, the sender
changes its encoder and keeps the `ssrc`, the sequence numbers and the clock.

The build changes three libraries for this. `rice/` lets WebKit set the ICE role. `gstreamer/` delivers data
messages up to 256 KiB whole, gives the DTLS handshake of a Safari session libwebrtc's cipher suites, groups,
signature algorithms and kind of certificate, ends a call whose later description has another fingerprint, and lets
webrtcbin make an offer from the applied description instead of from the last offer it made.

What still differs from Safari:

- The handshake is DTLS 1.2.
- The retransmission `ssrc` changes with each further offer.
- `restartIce()` asks for a negotiation, and the ICE credentials stay the same.
- Media sections share one socket and one set of ICE credentials before the answer comes too.

Three corrections of Patch 0238 hold for every session, with a Safari identity or without: the ICE user name
fragment keeps its case, a packet finds its section by `mid`, and a buffer list goes out one datagram per buffer.

## Safari platform defaults

Patch 0131 reads `LDS_SAFARI_PLATFORM` (`mac`, `iphone`, `ipad`) for Safari 27 and browsers on iOS 27.
This selects the editing behavior before the first document and the iOS media buffer budget. The runner
sets the corresponding WebKit preferences before view creation, including the worker preferences.

Patches 0132–0138 select declarative push bindings, SVG and form control styles, focus colors, payment
button CSS, text metrics and media controls. The declarative push preference is independent of the
PushManager constructor. No push service is installed. `LDS_FOCUS_LIGHT` and `LDS_FOCUS_DARK` supply
the captured focus ring in RRGGBBAA.

Patches 0139–0144 apply Cocoa focus and editing conventions, iOS input and media behavior, canvas and
cache limits, and CJK and Arabic font choices. The GTK touch sequence uses `touch_input` radius and force
when supplied and otherwise uses 12 CSS pixels and 0.45. Mac smooth scrolling assumes natural scrolling
unless disabled by the device. The input deltas already describe the requested motion.

Patch 0145 converts the required Apple Pay request fields and reports the error of a dismissed session.
Patch 0146 links the GTK build to libbrotlienc and libbrotlidec for Safari 27 compression streams.
Run `tests/integration/test_webkit_safari_platform.py` against the new installation.

## Behavior per Safari release

`LDS_SAFARI_PLATFORM` and the captured version decide between Safari 27.2 and 27.3 where the two differ.

| Patch | What follows Safari |
|---|---|
| 0239 | `decodeAudioData()`: the converter to the context's rate, and which encoder padding is left out. |
| 0240 | The options of public key credentials, read in Safari's order and with its errors. |
| 0241 | Frames of a WebGL canvas and of a video keep their format and the canvas its context. |
| 0242 | `large_viewport`: `100lvh` is `100svh` and the bars of a phone's browser. |
| 0243 | Recorder containers and boxes, Clear Key and xHE-AAC answers, decoding answers per codec string. |
| 0244 | Mathematical functions, system colors, control texts, touch events, image decoder, gzip header. |
| 0245 | Interfaces, their members and errors, JavaScript built-ins and WebGPU messages. |
| 0246 | CSS properties, functions, selectors, media and container queries, form control sheets. |
| 0247 | `MediaSource` and `ManagedMediaSource` in dedicated workers, with handles for media elements. |
| 0248 | Layout: tables, columns, rounded clips, lists, form controls and scrolling. |
| 0249 | Pages: navigation, history, frames, storage, workers, fetch and media elements. |
| 0250 | CoreText on macOS and iOS 27: line boxes, `kern` tables beside GPOS, Tifinagh and runes, emoji and Urdu after system fonts. |
| 0251 | `navigator.permissions` answers "denied" for notifications and push in a tab on iOS, a private one too. |

Run `tests/integration/test_webkit_safari_releases.py`, `test_webkit_apple_values.py`, `test_webkit_recorder.py`,
`test_webkit_encoders.py` and `test_webkit_worker_media.py` against the installed build.

## Safari GPU profiles

On Linux, patches 0190–0194 configure the prefix's software GPU for Safari 27.2 and later with
`LDS_SAFARI_GPU`. Dawn and SwiftShader must be rebuilt together with WebKit. Their layout and
shader cache data changed. The runner passes captured WebGPU limits, WebGL uniform alignment,
point size and LOD bias. The WGSL subgroup language features default to Safari 27.3 or later.
The prefix also builds the shared Chromium GPU patches.

| Feature | Setting | Execution |
|---|---|---|
| `swiftshader_subgroups` (0182) | `LDS_SWIFTSHADER_SUBGROUPS` | Compute uses the captured subgroup range, defaulting to 32 lanes for Apple GPUs. Fragments use one active quad at that width. Without the setting SwiftShader uses four lanes. |
| `swiftshader_buffers` (0183, 0210) | `LDS_SWIFTSHADER_BUFFERS=mac` | Mac buffer and binding limits up to 2 GiB minus four bytes. Allocations remain limited to 1 GiB. |

ANGLE decodes PVRTC1 on upload, includes the provoking vertex in Vulkan pipeline state and
uses the Metal translator for debug shader source. Run `tests/integration/test_webkit_safari_gpu.py`
on the installed prefix to check worker and page rendering, limits, compute and translation.

Patches 0200–0208 use the same platform switch for WebCodecs audio packets, AVC and HEVC access units, color
conversion, VP9 frame flags and decoded NV12 frames. H.264 has the parameter sets and slice headers of
VideoToolbox in WebCodecs, in recordings (Patch 0243) and, in the constrained High profile, in calls (Patch
0238). AV1 comes from libaom with the settings of libwebrtc, which Safari uses. The build script takes libaom
from Debian; without it AV1 comes from GStreamer's `av1enc`. Run `tests/integration/test_webkit_codecs.py` with
the `safari_webcodecs` build feature.

## Safari error messages

On GTK the `safari_messages` feature uses the platform selected by `LDS_SAFARI_PLATFORM`.
Patches 0220–0221 link WGSLCore into WebKit and validate shaders in the GPU process before
passing accepted code to Dawn. Run `tests/integration/test_webkit_safari_messages.py`
against the installed build for page and worker diagnostics.

## Partitioned cookies on Linux

`0230-lds-partitioned-cookies.patch` adds `partitioned_cookies`. The runner sets
`LDS_PARTITIONED_COOKIES` for WebKit identities from 26.2. Device Lab sessions
keep their private, temporary stores. For persistent use pass the same private
directory as `cookie_profile` to successive `webkit.run` or `webkit.Live.start`
calls. Keep `cookies.sqlite` and `cookies.sqlite.chips` together when moving
or clearing that stopped profile. On Linux, use
`lds.services.webkit_cookies.export_profile(directory)`,
`import_profile(directory, json_text)` and `clear_profile(directory)`
with an initialized, stopped profile. These operations lock both jars
together. The JSON includes HttpOnly cookies and must be kept private.
Restoring merges persistent cookies and rejects an ambiguous partition.
Device Lab's temporary sessions have no profile to export. The Chromium
CDP cookie service cannot open a WebKit session.

To test the store without building WebKit, set `SRC` to a patched tree and run
the following from the repository root.

```sh
tmp=$(mktemp -d)
c++ -std=c++23 -I"$SRC/Source/WebCore/platform/network/soup" native/webkit/tests/partitioned-cookies.cpp \
    -o "$tmp/test" $(pkg-config --cflags --libs libsoup-3.0 sqlite3)
"$tmp/test" "$tmp/cookies"
```

## External video textures on Linux

Patch 0231 adds `external_texture` for WebKit identities from 26.2.
`LDS_EXTERNAL_TEXTURE` enables snapshots of the video or WebCodecs frame
in shared memory. Dawn samples the uploaded planes on the device that
imported the texture. The GPU process checks dimensions and byte counts
before upload. Run `tests/integration/test_webkit_external_texture.py`
with ffmpeg and the patched prefix for render and compute readbacks.

The Dawn patch `dawn/0232-lds-automatic-layout.patch` limits automatically
inferred layouts to the device's bind group count. Dawn's internal array has
sixteen slots, which a device with four or eleven groups rejects.

## Host candidates after capture permission on Linux

Patch 0237 adds `safari_lan_candidates`. Safari stops hiding the device's
addresses from a page the person let use a camera or microphone. There
`LDS_RTC_LAN_ADDRESS`, an address on a home network made for the profile,
stands in place of the mDNS name in the candidates and descriptions. Two
connections of one page still reach each other through it. It is never an
address of the machine and nothing is sent to it.
