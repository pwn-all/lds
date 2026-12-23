#!/usr/bin/env bash
# Builds the LDS WebKitGTK into its own prefix (native/webkit/README.md, Build).
#   native/webkit/build.sh [SRC [DEST]]
# SRC: the source tree of Debian's webkit2gtk package of a WebKitGTK stable release (dpkg-source -x: Debian's patches
# applied, debian/ included); default ~/webkit-build/webkit2gtk-<release>, fetched from Debian for VERSION's release or
# the current stable's (below). Only stable releases are built. LDS_WEBKIT_PATCHES: another patch
# series than native/webkit/patches.
# DEST: the prefix, default /opt/lds-webkitgtk-<upstream version>. Its path is compiled in (the web, network and GPU
# processes, the injected bundle, translations): a prefix runs only where it was built for, so build it for its place.
# Steps: the LDS patches (patchtool.py apply), the package's own configuration (debian/rules: flags, options) plus the
# LDS options below, ninja, `cmake --install` into a staging directory, strip as dh_strip does, then the staged prefix
# replaces DEST with lds-webkit.json, the manifest LDS checks before it runs a WebKit session.
# LDS_WEBKIT_STAGE=plan lists Ninja work; build compiles in place; install also stages the output.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/../ninja.sh"
source "$HERE/VERSION"  # the WebKitGTK release the series is for, as Debian's source package (its patches, debian/rules)
# A build is of the current stable: a newer release than VERSION's is built in its place, and the
# series must apply to it (patchtool stops otherwise: rebase it). LDS_BUILD_PINNED=1 builds VERSION's, or the SRC given.
if [ "${LDS_BUILD_PINNED:-0}" != 1 ]; then
  newer="$(python3 "$HERE/../stable.py" webkitgtk "$WEBKITGTK_VERSION")" || {
    echo "LDS_BUILD_PINNED=1 builds $WEBKITGTK_VERSION without asking" >&2; exit 1; }
  if [ -n "$newer" ]; then
    eval "$newer"  # KEY=VALUE lines, each value of a strict pattern (stable.py)
    echo "WebKitGTK $WEBKITGTK_VERSION is the current stable, newer than native/webkit/VERSION: building it"
  fi
fi
SRC="${1:-$HOME/webkit-build/webkit2gtk-$WEBKITGTK_VERSION}"
if [ ! -e "$SRC" ]; then  # Debian's source package, each file checked by its pin
  dl="$(mktemp -d)"
  pool=https://deb.debian.org/debian/pool/main/w/webkit2gtk
  orig="webkit2gtk_$WEBKITGTK_VERSION.orig.tar.xz" deb="webkit2gtk_$DEBIAN_VERSION.debian.tar.xz"
  for f in "webkit2gtk_$DEBIAN_VERSION.dsc" "$orig" "$deb"; do curl -fsSL -A lds-build -o "$dl/$f" "$pool/$f"; done
  printf '%s  %s\n' "$ORIG_SHA256" "$dl/$orig" "$DEBIAN_SHA256" "$dl/$deb" | sha256sum -c --quiet
  mkdir -p "$(dirname "$SRC")" && dpkg-source --no-check -x "$dl/webkit2gtk_$DEBIAN_VERSION.dsc" "$SRC"
  rm -rf "$dl"
fi
SRC="$(cd "$SRC" && pwd)"
PATCHES="$(realpath -- "${LDS_WEBKIT_PATCHES:-$HERE/patches}")"
[ -f "$SRC/debian/rules" ] || { echo "$SRC has no debian/rules: SRC is the webkit2gtk package tree" >&2; exit 2; }
PACKAGE="$(dpkg-parsechangelog -l "$SRC/debian/changelog" -SVersion)"
UPSTREAM="${PACKAGE%%-*}"
if [ "$UPSTREAM" != "$WEBKITGTK_VERSION" ] && [ "${LDS_BUILD_PINNED:-0}" != 1 ]; then
  echo "$SRC is WebKitGTK $UPSTREAM, the release to build is $WEBKITGTK_VERSION (LDS_BUILD_PINNED=1 builds $UPSTREAM)" >&2
  exit 2
fi
DEST="$(realpath -m -- "${2:-/opt/lds-webkitgtk-$UPSTREAM}")"
BUILD="$(realpath -m -- "${LDS_WEBKIT_BUILD_DIR:-$SRC/build-lds}")"
# what this machine can build with: its free disk and memory (native/preflight.py), the jobs its memory feeds
JOBS="$(python3 "$HERE/../preflight.py" webkit "$BUILD" "${JOBS:-}")" || exit 1
STAGE="${LDS_WEBKIT_STAGE:-install}"
case "$STAGE" in
  plan|build|install) ;;
  *) echo "LDS_WEBKIT_STAGE must be plan, build or install" >&2; exit 2 ;;
esac
NINJA="$(command -v "${LDS_NINJA:-ninja}")" || { echo "Ninja executable not found" >&2; exit 1; }
NINJA="$(realpath "$NINJA")"
LOCK="${LDS_WEBKIT_BUILD_LOCK:-/run/lock/lds-webkit-build.lock}"  # one WebKit build on this host at a time
[ -e "$LOCK" ] || (umask 022 && : > "$LOCK")
exec 9<"$LOCK"
flock 9
check_ninja_cache "$NINJA" "$BUILD"

# The features LDS adds to the package's configuration (Ubuntu turns Gamepad and speech synthesis off and leaves the
# rest at the port's default, off). Each sits behind a WebKit preference, so nothing reaches a page unless the LDS
# runner switches it on for the device (patch 0008); unset, a session has the stock package's surface.
LDS_OPTIONS=(
  -DENABLE_WEB_RTC=ON -DUSE_GSTREAMER_WEBRTC=ON -DUSE_LIBRICE=ON  # librice is not packaged for Ubuntu: built below
  -DENABLE_GAMEPAD=ON
  -DENABLE_SPEECH_SYNTHESIS=ON -DUSE_FLITE=ON  # libspiel is not packaged for Ubuntu
  -DENABLE_ENCRYPTED_MEDIA=ON
  -DENABLE_LEGACY_ENCRYPTED_MEDIA=ON
  -DENABLE_MEDIA_SOURCE_IN_WORKERS=ON
  -DENABLE_DEVICE_ORIENTATION=ON -DENABLE_ORIENTATION_EVENTS=ON
  -DENABLE_TEXT_AUTOSIZING=ON -DENABLE_WEBKIT_OVERFLOW_SCROLLING_CSS_PROPERTY=ON
  -DENABLE_WEBKIT_TOUCH_CALLOUT_CSS_PROPERTY=ON
  # no feature switch: PaymentRequest and the Picture-in-Picture API reach a page only with patch 0043's LDS_APPLE_PAY
  # and 0044's LDS_PICTURE_IN_PICTURE, the manifest features apple_pay and picture_in_picture
  -DENABLE_PAYMENT_REQUEST=ON -DENABLE_PICTURE_IN_PICTURE_API=ON
  # 2.54 turns two Swift prototypes on where it finds Swift 6.3 (none here): off, as the package builds them
  -DENABLE_SWIFT_DEMO_URI_SCHEME=OFF -DENABLE_BACK_FORWARD_LIST_SWIFT=OFF
)
# manifest feature name <- the CMake options that make it
FEATURES=(
  "webrtc:ENABLE_WEB_RTC USE_GSTREAMER_WEBRTC USE_LIBRICE" "gamepad:ENABLE_GAMEPAD" "speech_synthesis:ENABLE_SPEECH_SYNTHESIS"
  "encrypted_media:ENABLE_ENCRYPTED_MEDIA" "device_orientation:ENABLE_DEVICE_ORIENTATION"
  "legacy_encrypted_media:ENABLE_LEGACY_ENCRYPTED_MEDIA"
  "media_source_workers:ENABLE_MEDIA_SOURCE_IN_WORKERS"
  "orientation_events:ENABLE_ORIENTATION_EVENTS" "text_autosizing:ENABLE_TEXT_AUTOSIZING"
  "overflow_scrolling_css:ENABLE_WEBKIT_OVERFLOW_SCROLLING_CSS_PROPERTY"
  "touch_callout_css:ENABLE_WEBKIT_TOUCH_CALLOUT_CSS_PROPERTY" "webgpu:USE_DAWN"
)
# GStreamer's WebRTC library (gst-plugins-bad) is not a build dependency of the package. Without its -dev package on
# the host, the Ubuntu packages are unpacked into the build directory, and what runs is installed into the prefix (no
# package of the host changes).
# libaom is Safari's AV1 encoder of WebCodecs (LDSLibaomEncoder.cpp); GStreamer's plugin of the runtime needs the same
# library.
DEV_PC=(gstreamer-webrtc-1.0 aom)
DEV_DEBS=(libgstreamer-plugins-bad1.0-0 libgstreamer-plugins-bad1.0-dev libaom3 libaom-dev)

DEPS="$BUILD/lds-deps"
DEPS_LIB=""
if ! pkg-config --exists "${DEV_PC[@]}"; then
  if [ "$(cat "$DEPS/.done" 2>/dev/null)" != "${DEV_DEBS[*]}" ]; then
    rm -rf "$DEPS" && mkdir -p "$DEPS/debs"
    (cd "$DEPS/debs" && apt-get download "${DEV_DEBS[@]}")
    for d in "$DEPS"/debs/*.deb; do dpkg-deb -x "$d" "$DEPS/root"; done
    for pc in "$DEPS"/root/usr/lib/*/pkgconfig/*.pc; do sed -i "s|^prefix=.*|prefix=$DEPS/root/usr|" "$pc"; done
    echo "${DEV_DEBS[*]}" > "$DEPS/.done"
  fi
  DEPS_LIB="$(dirname "$(ls -d "$DEPS"/root/usr/lib/*/pkgconfig)")"
  export PKG_CONFIG_PATH="$DEPS_LIB/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  export LD_LIBRARY_PATH="$DEPS_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"  # the introspection step runs the library
fi

# librice (WebKit's ICE agent with its sockets in the network process, which patch 0009 sends through the profile's
# network) is not packaged for Ubuntu: its C libraries are built from the pinned crates (sha256 of crates.io) with
# cargo-c and installed into the prefix. 2.54 wants 0.4.2 or later, and 0.4.3 for its socket
# timeouts and ICE-TCP's active connections (RICE_CHECK_VERSION(0, 4, 3) in RiceBackend.cpp).
RICE_VERSION=0.4.3
RICE_CRATES=("rice-proto 317f44f4204b7b156ad8eb1986501b2b3f5f2f61d52376f245c2611caf8298ac"
             "rice-io 8c74248b0a924f80614da29ceb6194f0d94bb41e539cb63e87e3dd1bae620047")
RICE="$DEPS/rice"
# with native/webkit/rice: the role of the side that makes the first offer
RICE_STAMP="$RICE_VERSION $(cat "$HERE"/rice/*.patch | sha256sum | cut -d' ' -f1)"
if [ "$(cat "$RICE/.done" 2>/dev/null)" != "$RICE_STAMP" ]; then
  [ -d "$HOME/.cargo/bin" ] && PATH="$HOME/.cargo/bin:$PATH"
  command -v cargo-cinstall > /dev/null || { echo "librice needs cargo-cinstall (see native/webkit/README.md)" >&2; exit 1; }
  rm -rf "$RICE" && mkdir -p "$RICE/src"
  for c in "${RICE_CRATES[@]}"; do
    name="${c%% *}" sum="${c#* }" crate="$RICE/src/${c%% *}-$RICE_VERSION.crate"
    curl -fsSL -A lds-build -o "$crate" "https://crates.io/api/v1/crates/$name/$RICE_VERSION/download"
    echo "$sum  $crate" | sha256sum -c --quiet
    tar -C "$RICE/src" -xzf "$crate"
    for p in "$HERE/rice/$name-$RICE_VERSION"-*.patch; do
      [ ! -e "$p" ] || patch -s -p1 -F0 -d "$RICE/src/$name-$RICE_VERSION" < "$p"
    done
    (cd "$RICE/src/$name-$RICE_VERSION" && TMPDIR="$RICE" CARGO_TARGET_DIR="$RICE/target" PKG_CONFIG_PATH="$RICE/root/lib/pkgconfig" \
      nice -n 10 cargo cinstall --release --locked -j "$JOBS" --prefix="$RICE/root" --libdir=lib)
  done
fi
# Debian 13's cargo-c with cbindgen 0.27 silently omits Rust 2024 exports. Check the declarations
# WebKit uses even on a cache hit, since an earlier build may have marked stub headers complete.
if ! c++ -std=c++20 -fsyntax-only -x c++ -include "$RICE/root/include/rice/rice-proto.h" \
    -include "$RICE/root/include/rice/rice-io.h" - <<'CPP'
RiceAgent* agent = rice_agent_new(true, true);
RiceAddress* address = rice_address_new_from_string("localhost");
RiceSockets* sockets = rice_sockets_new_with_notify(nullptr, nullptr, nullptr);
auto* role = rice_agent_set_controlling;
CPP
then
  rm -f "$RICE/.done"
  echo "librice header check failed. Check the compiler output and cargo-c installation (native/webkit/README.md)." >&2
  exit 1
fi
echo "$RICE_STAMP" > "$RICE/.done"
# The run path of the binaries is the prefix, also while they build: an older librice there would be the one they load.
if [ -e "$DEST/lib/librice-proto.so.0" ] && ! grep -q rice_agent_set_controlling "$DEST/lib/librice-proto.so.0"; then
  echo "$DEST holds a build with an older librice: move it away first" >&2
  exit 1
fi
export PKG_CONFIG_PATH="$RICE/root/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export LD_LIBRARY_PATH="$RICE/root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

# WebRTC's AV1 (most Apple devices offer it): rtpav1pay and rtpav1depay are only in GStreamer's Rust
# plugins (gst-plugin-rtp, MPL-2.0), which Debian and Ubuntu do not package. The pinned crate with those two elements
# alone registered: its other payloaders would compete with gst-plugins-good's. 0.14 is the last for Rust 1.85.
RSRTP_VERSION=0.14.5
RSRTP_SHA256=ea0b5775d49e2f58b43e2fab9154273a8848a467cbf0d9573ec97c4dc2d51401
RSRTP="$DEPS/rsrtp"
if [ "$(cat "$RSRTP/.done" 2>/dev/null)" != "$RSRTP_VERSION $RSRTP_SHA256" ]; then
  [ -d "$HOME/.cargo/bin" ] && PATH="$HOME/.cargo/bin:$PATH"
  rm -rf "$RSRTP" && mkdir -p "$RSRTP/src"
  curl -fsSL -A lds-build -o "$RSRTP/rsrtp.crate" "https://crates.io/api/v1/crates/gst-plugin-rtp/$RSRTP_VERSION/download"
  echo "$RSRTP_SHA256  $RSRTP/rsrtp.crate" | sha256sum -c --quiet
  tar -C "$RSRTP/src" --strip-components=1 -xzf "$RSRTP/rsrtp.crate"
  sed -i '/::register(plugin)?;/{/av1::/!d}' "$RSRTP/src/src/lib.rs"
  [ "$(grep -c '::register(plugin)?;' "$RSRTP/src/src/lib.rs")" = 2 ] || { echo "gst-plugin-rtp: unexpected plugin_init" >&2; exit 1; }
  (cd "$RSRTP/src" && TMPDIR="$RSRTP" CARGO_TARGET_DIR="$RSRTP/target" RUSTFLAGS="-Awarnings" \
    nice -n 10 cargo cinstall --release --locked -j "$JOBS" --prefix="$RSRTP/root" --libdir=lib)
  rm -rf "$RSRTP/target"
  echo "$RSRTP_VERSION $RSRTP_SHA256" > "$RSRTP/.done"
fi

# GStreamer's WebRTC elements (webrtcbin, DTLS, SRTP, SCTP: gst-plugins-bad; webrtcbin also wants libnice's elements,
# even with WebKit's own ICE agent) and what they load (libnice with UPnP, libsrtp2) are not installed on the host: the
# Ubuntu packages are unpacked and these plugins and libraries go into the prefix (lib/gstreamer-1.0, found through
# GST_PLUGIN_PATH), no package of the host changes. The decoders of the Apple devices' media types
# come the same way: gst-libav (H.264, HEVC, AAC, AC-3, E-AC-3 with the host's libavcodec), the parsers of
# gst-plugins-bad (h264parse, h265parse, av1parse) and its AV1 decoder (libaom); patch 0033 limits what pages are told
# to the device's types.
# MPEG-TS (tsdemux, and HLS's segments) and H.264 encoding for MediaRecorder's MP4 (x264, gst-plugins-ugly): Safari
# plays and records both (Safari 27.2); patch 0033 still tells pages only the device's types.
# HLS (WEBKIT_GST_ENABLE_HLS_SUPPORT) needs the legacy hlsdemux of gst-plugins-bad (hls): WebKit demotes the
# adaptivedemux2 demuxers of gst-plugins-good, which fetch segments without WebKit (GStreamerCommon.cpp).
# MediaRecorder runs in uritranscodebin (gst-plugins-bad transcode, MediaRecorderPrivateGStreamer::preparePipeline):
# without it every new MediaRecorder() throws NotSupportedError, as Safari never does.
# The OpenGL plugin of gst-plugins-base (opengl; a separate package few hosts have) carries WebKit's video sink: without
# it a <video> is painted from BGRx copies, and new VideoFrame(video) says BGRX where Safari says NV12.
RUNTIME_DEBS=(gstreamer1.0-plugins-bad libgstreamer-plugins-bad1.0-0 gstreamer1.0-nice libnice10 libsrtp2-1
              libgupnp-igd-1.6-0 libgupnp-1.6-0 libgssdp-1.6-0 gstreamer1.0-libav gstreamer1.0-plugins-ugly
              gstreamer1.0-gl libgraphene-1.0-0)
# libx264's SONAME varies by release (libx264-165 on Ubuntu 26.04, libx264-164 on Debian 13).
X264_DEB="$(apt-cache depends gstreamer1.0-plugins-ugly | awk '/Depends: libx264-[0-9]+/{print $2; exit}')"
[ -n "$X264_DEB" ] || { echo "could not find libx264 package for gstreamer1.0-plugins-ugly" >&2; exit 1; }
RUNTIME_DEBS+=("$X264_DEB")
# HEVC encoding: every Apple device records it (MediaRecorder) and encodes it (WebCodecs).
X265_DEB="$(apt-cache depends gstreamer1.0-plugins-bad | awk '/Depends: libx265-[0-9]+/{print $2; exit}')"
[ -n "$X265_DEB" ] || { echo "could not find libx265 package for gstreamer1.0-plugins-bad" >&2; exit 1; }
RUNTIME_DEBS+=("$X265_DEB")
RUNTIME_PLUGINS=(webrtc srtp nice libav videoparsersbad aom opusparse mpegtsdemux x264 x265 hls transcode
                 opengl)
RUNTIME_LIBS=(libgstwebrtc-1.0 libgstwebrtcnice-1.0 libgstsctp-1.0 libnice libsrtp2 libgupnp-igd-1.6 libgupnp-1.6
              libgssdp-1.6 libgstcodecparsers-1.0 libx264 libx265 libgstmpegts-1.0 libgstadaptivedemux-1.0 libgsturidownloader-1.0
              libgraphene-1.0)
# Ubuntu 26.04 moved libgstcodecparsers out of libgstreamer-plugins-bad1.0-0.
if apt-cache show libgstreamer-plugins-extra1.0-0 >/dev/null 2>&1; then
  RUNTIME_DEBS+=(libgstreamer-plugins-extra1.0-0)
fi
RUNTIME="$DEPS/runtime"
if [ "$(cat "$RUNTIME/.done" 2>/dev/null)" != "${RUNTIME_DEBS[*]}" ]; then  # unpacked for this list of packages
  rm -rf "$RUNTIME" && mkdir -p "$RUNTIME/debs"
  (cd "$RUNTIME/debs" && apt-get download "${RUNTIME_DEBS[@]}")
  for d in "$RUNTIME"/debs/*.deb; do dpkg-deb -x "$d" "$RUNTIME/root"; done
  echo "${RUNTIME_DEBS[*]}" > "$RUNTIME/.done"
fi

# GStreamer's WebRTC, SCTP and DTLS elements (calls, data channels and handshake) from the pinned source with
# native/webkit/gstreamer: the package's split a message over 64 KiB, which Safari takes whole, signal a wrong
# fingerprint for a connection's own certificate, offer OpenSSL's cipher suites where Safari offers libwebrtc's, and go
# on from descriptions that nobody applied. The host's minor release, whose libraries they use.
case "$(pkg-config --modversion gstreamer-1.0)" in
  1.26.*) BAD_VERSION=1.26.11 BAD_SHA256=110fb82795f0e569b1e27b12ab9699d35c7762e1ff4db95335d6ac8d1442af3d ;;
  1.28.*) BAD_VERSION=1.28.10 BAD_SHA256=d1f977b31a955f2e4056bf76e4140aedb6514dd4ac6cf827677053b6778b37ae ;;
  *) echo "no pinned gst-plugins-bad source for GStreamer $(pkg-config --modversion gstreamer-1.0)" >&2; exit 1 ;;
esac
BAD="$DEPS/gst-plugins-bad"
BAD_STAMP="$BAD_VERSION $BAD_SHA256 $(cat "$HERE"/gstreamer/*.patch | sha256sum | cut -d' ' -f1)"
if [ "$(cat "$BAD/.done" 2>/dev/null)" != "$BAD_STAMP" ]; then
  rm -rf "$BAD" && mkdir -p "$BAD/src"
  curl -fsSL -A lds-build -o "$BAD/bad.tar.xz" \
    "https://gstreamer.freedesktop.org/src/gst-plugins-bad/gst-plugins-bad-$BAD_VERSION.tar.xz"
  echo "$BAD_SHA256  $BAD/bad.tar.xz" | sha256sum -c --quiet
  tar -C "$BAD/src" --strip-components=1 -xJf "$BAD/bad.tar.xz" "gst-plugins-bad-$BAD_VERSION/"{ext/{sctp,dtls,webrtc},gst-libs/gst/webrtc/webrtc-priv.h}
  for p in "$HERE"/gstreamer/*.patch; do patch -s -p1 -F0 -d "$BAD/src" < "$p"; done
  # the flags of their meson.build and of usrsctp's, which is linked in
  BAD_FLAGS=(-shared -fPIC -O2 -g0 -w -fvisibility=hidden -pthread -Wl,-z,defs -DGST_USE_UNSTABLE_API
             -DPACKAGE='"gst-plugins-bad"' -DPACKAGE_VERSION="\"$BAD_VERSION\"" -DVERSION="\"$BAD_VERSION\""
             -DGST_PACKAGE_NAME='"GStreamer Bad Plug-ins (LDS)"' -DGST_PACKAGE_ORIGIN='"https://gstreamer.freedesktop.org"')
  (cd "$BAD/src/ext/sctp" && nice -n 10 cc "${BAD_FLAGS[@]}" \
    -D__Userspace__ -DSCTP_SIMPLE_ALLOCATOR -DSCTP_PROCESS_LEVEL_LOCKS -D_GNU_SOURCE -DHAVE_SYS_QUEUE_H \
    -DHAVE_LINUX_IF_ADDR_H -DHAVE_LINUX_RTNETLINK_H -DHAVE_NETINET_IP_ICMP_H -DHAVE_STDATOMIC_H \
    -DSCTP_STDINT_INCLUDE='<stdint.h>' \
    -Iusrsctp/usrsctplib -Iusrsctp/usrsctplib/netinet -Iusrsctp/usrsctplib/netinet6 $(pkg-config --cflags gstreamer-sctp-1.0) \
    -o "$BAD/libgstsctp.so" ./*.c usrsctp/usrsctplib/*.c usrsctp/usrsctplib/netinet/*.c usrsctp/usrsctplib/netinet6/*.c \
    $(pkg-config --libs gstreamer-sctp-1.0 gstreamer-base-1.0))
  (cd "$BAD/src/ext/dtls" && nice -n 10 cc "${BAD_FLAGS[@]}" $(pkg-config --cflags gstreamer-1.0 openssl) \
    -o "$BAD/libgstdtls.so" ./*.c $(pkg-config --libs gstreamer-1.0 openssl))
  BAD_PC=(gstreamer-webrtc-1.0 gstreamer-sctp-1.0 gstreamer-app-1.0 gstreamer-rtp-1.0 gstreamer-sdp-1.0 gio-2.0)
  (cd "$BAD/src/ext/webrtc" && nice -n 10 cc "${BAD_FLAGS[@]}" -I../../gst-libs $(pkg-config --cflags "${BAD_PC[@]}") \
    -o "$BAD/libgstwebrtc.so" ./*.c $(pkg-config --libs "${BAD_PC[@]}") \
    -L"$(ls -d "$RUNTIME"/root/usr/lib/*-linux-gnu)" -l:libgstwebrtcnice-1.0.so.0)
  echo "$BAD_STAMP" > "$BAD/.done"
fi

# Open-source libhyphen dictionaries for the 21 languages Safari hyphenates (patch 0122: LDS_HYPHENATION_DIR points
# here inside the bubblewrap sandbox), in UTF-8 and with the patterns merged as libhyphen needs them (hyphenation.py).
# Finnish, Ukrainian and Greek are the TeX patterns, whose break points are Safari's; pinned by commit and SHA-256.
HYPHEN_DEBS=(hyphen-en-us hyphen-en-gb hyphen-de hyphen-fr hyphen-es hyphen-it hyphen-pt-pt hyphen-nl
             hyphen-sv hyphen-no hyphen-da hyphen-pl hyphen-cs hyphen-hu hyphen-ru hyphen-hr hyphen-sk hyphen-ca)
HYPHEN_TEX_COMMIT=5684c0f51c0b81133db2efbe60a408b4155a3ff5
HYPHEN_TEX=(
  "ccabb0b3f403eca9999c0cd73b75d16b0220f2052d8f6aad2f98b5f1854dc027 hyph-fi.pat.txt"
  "48c8640eb073bee879fb3d57cd91068bf70129b0bb8f7f5db6ecf9e056b57d1e hyph-uk.pat.txt"
  "ae58ac05e9c88dcfa6a2ebecb2fd6aebb08c3f36c4bf3c4e96984c0a2a71ad2e hyph-el-monoton.pat.txt"
)
HYPHEN="$DEPS/hyphen"
HYPHEN_STAMP="${HYPHEN_DEBS[*]} ${HYPHEN_TEX[*]} $(sha256sum < "$HERE/hyphenation.py")"
if [ "$(cat "$HYPHEN/.done" 2>/dev/null)" != "$HYPHEN_STAMP" ]; then
  rm -rf "$HYPHEN" && mkdir -p "$HYPHEN/debs" "$HYPHEN/root" "$HYPHEN/tex" "$HYPHEN/utf8"
  (cd "$HYPHEN/debs" && apt-get download "${HYPHEN_DEBS[@]}")
  for d in "$HYPHEN"/debs/*.deb; do dpkg-deb -x "$d" "$HYPHEN/root"; done
  for f in "${HYPHEN_TEX[@]}"; do
    curl -fsSL -A lds-build -o "$HYPHEN/tex/${f#* }" \
      "https://raw.githubusercontent.com/hyphenation/tex-hyphen/$HYPHEN_TEX_COMMIT/hyph-utf8/tex/generic/hyph-utf8/patterns/txt/${f#* }"
  done
  (cd "$HYPHEN/tex" && printf '%s\n' "${HYPHEN_TEX[@]/ /  }" | sha256sum -c --quiet)
  python3 "$HERE/hyphenation.py" "$HYPHEN/root/usr/share/hyphen" "$HYPHEN/tex" "$HYPHEN/utf8"
  echo "$HYPHEN_STAMP" > "$HYPHEN/.done"
fi

# CORE-MATH (MIT licence; correctly rounded libm functions) is the LDS math library "cr" that JavaScriptCore loads with
# JSC_ldsMathLibrary=cr (patch 0028) from lib/lds-math/libcr.so: the files it needs, pinned by commit and SHA-256,
# compiled with the host's C compiler (no -ffast-math: the functions need IEEE arithmetic).
CORE_MATH_COMMIT=a3fe413fd752f827c1b0ee87715167f59181d396
CORE_MATH_FILES=(
  "81830875362f4d477637de58eecd6d458db108cc90c40904fca3694807b86de3 LICENSE"
  "ecd6173837214367f0140c038c615a4f37d27795c0cc74e16bdaa59f7df8cff1 src/binary64/acos/acos.c"
  "ca517d3b64191614bad37213dad652f09c16c2b1e5355090715f36105209befe src/binary64/acosh/acosh.c"
  "75b6c144edfb405e916c84931d37e718470948b28c2475b95a2d2459965b2b4d src/binary64/asin/asin.c"
  "0d15a17f72dc95b296a611dab973e72c5fa80cda8674218b71e5a5e667f92b22 src/binary64/asinh/asinh.c"
  "2d62a4d780f233fd0460b8e6076880fcb9d2f55280ead5799180983b6b77c863 src/binary64/atan/atan.c"
  "404b0db90e536f8248101544d0fcad9141fd76b2a6cc3d189dd80dbfc865bd91 src/binary64/atan2/atan2.c"
  "41264d54812a8ce2b3f8ca4c8c033094df7cbf2d214da1c7555783328171b921 src/binary64/atan2/tint.h"
  "5f0fb27971fcb545e4ce5ae05e2578f328c57d2d46ad8a1c41387f128ecaa537 src/binary64/atanh/atanh.c"
  "0a86b7a8f433dfa4610023767102ea19eb3642ea6982871c61c956148837dde4 src/binary64/cbrt/cbrt.c"
  "a64b819dc4e1b7da24dbe0f3076b389bd6f67d671f9c0708a13d89d6f888f259 src/binary64/cos/cos.c"
  "aa9e80b3fe3fa4aa0b3b2abf11a9fe184f0170c5faa042ad80dcd4698417842b src/binary64/cosh/cosh.c"
  "65af7f572ce97327b63700dd76bd6bf753c087fe326c83c7dbbd674ab168a84d src/binary64/exp/exp.c"
  "f33b7d36cdfe319d52d57cb048d8f72ccaf1e9b7038dd74672e0c8ee6a99c033 src/binary64/expm1/expm1.c"
  "73f778e1ca7656fa473fc48e934ac5d359d4fd7d3c2d8ebcaa2edd5ff09b3eb5 src/binary64/log/log.c"
  "9eb5878abe785c3ef4c232255ed6d9d71a80ea70252f983a38756f10abc7e515 src/binary64/log/dint.h"
  "32eae639bee4d0f77721c7abc9322a58eb05d6303be49386961b6399fe4de066 src/binary64/log10/log10.c"
  "3bdfe6175e6d107506badbaf3f6cd1005165bee4e601827d1f1da2560f84d264 src/binary64/log10/dint.h"
  "068da268a928d8f18792e6a9ae8a0c54291925788b4e8c3b3c3c33daac220666 src/binary64/log1p/log1p.c"
  "2097e97c8955de82c0c5df22997ba13617e148ef691c2a86f01ece4cc2310ace src/binary64/log2/log2.c"
  "b14c65a1d1367f49a0d3e00e65370c3e9dd0fd004fe00e30cdad2a9887954562 src/binary64/pow/pow.c"
  "8e28930b514f1f439011cb201c738c6b8940f321f03f4679362e7f6b7893fd6a src/binary64/pow/pow.h"
  "c62a9788d872c314c743a821602d6819e5c13113b70f6d4a5d0076695dc413ef src/binary64/pow/dint.h"
  "32de9c10388056e2294339e3302c3695cdf4abc87ca790ad48917d9794bfb6e4 src/binary64/pow/qint.h"
  "c8a94aff114e7c2fa314b4f74575a0c2dfcdb8fb116c48a6244ab914304fb905 src/binary64/sin/sin.c"
  "bafb6b0e42c69607ee36d00b5d72724c4662881e1152cdc0adc02c4bdbf3edb6 src/binary64/sinh/sinh.c"
  "dd662b7af88a86d85e01b88c57f9df4b6019ddfd02120ca381b5ba42283987ae src/binary64/tan/tan.c"
  "e89441340424ea7d137269ce4626b9c1426c37fade09c0853c0ffcca606fb111 src/binary64/tanh/tanh.c"
)
CORE_MATH="$DEPS/core-math"
if [ ! -e "$CORE_MATH/.done-$CORE_MATH_COMMIT" ]; then
  rm -rf "$CORE_MATH" && mkdir -p "$CORE_MATH/src" "$CORE_MATH/obj"
  for entry in "${CORE_MATH_FILES[@]}"; do
    sum="${entry%% *}" path="${entry#* }"
    mkdir -p "$CORE_MATH/src/$(dirname "$path")"
    curl -fsSL -A lds-build -o "$CORE_MATH/src/$path" \
      "https://gitlab.inria.fr/core-math/core-math/-/raw/$CORE_MATH_COMMIT/$path"
    echo "$sum  $CORE_MATH/src/$path" | sha256sum -c --quiet
  done
  for c in "$CORE_MATH"/src/src/binary64/*/*.c; do
    nice -n 10 "${CC:-cc}" -O2 -fPIC -std=gnu11 -I"$(dirname "$c")" -c "$c" -o "$CORE_MATH/obj/$(basename "$c" .c).o"
  done
  "${CC:-cc}" -shared -Wl,-soname,libcr.so -o "$CORE_MATH/libcr.so" "$CORE_MATH"/obj/*.o -lm
  touch "$CORE_MATH/.done-$CORE_MATH_COMMIT"
fi
# The library "apple" (JSC_ldsMathLibrary=apple, patch 0180): the same functions, with Apple's own sin, cos, tan, acos,
# atan and inverse hyperbolic ones (math/apple.c; without contraction: each fused multiply-add is written out there),
# which call CORE-MATH's under the names core_* where Apple's are not known.
nice -n 10 "${CC:-cc}" -O2 -fPIC -std=gnu11 -ffp-contract=off -Wall -c "$HERE/math/apple.c" -o "$CORE_MATH/apple.o"
apple_core=()
for f in acos atan cos sin; do
  objcopy --redefine-sym "cr_$f=core_$f" "$CORE_MATH/obj/$f.o" "$CORE_MATH/core_$f.o"
  apple_core+=("$CORE_MATH/core_$f.o")
done
"${CC:-cc}" -shared -Wl,-soname,libapple.so -Wl,-z,defs -o "$CORE_MATH/libapple.so" \
  "$CORE_MATH/apple.o" "${apple_core[@]}" $(find "$CORE_MATH/obj" -name '*.o' ! -name acos.o ! -name acosh.o \
    ! -name asinh.o ! -name atan.o ! -name atanh.o ! -name cos.o ! -name sin.o ! -name tan.o | sort) -lm

# GitHub's archive of a commit (its SHA-256 pinned) unpacked into a directory: archive URL DIR SHA256
github_archive() {
  local file; file="$(mktemp -p "$DEPS" archive.XXXXXX)"
  curl -fsSL -A lds-build -o "$file" "https://github.com/$1/archive/$2.tar.gz"
  echo "$4  $file" | sha256sum -c --quiet
  mkdir -p "$3" && tar -C "$3" --strip-components=1 -xzf "$file" && rm -f "$file"
}

# zlib 1.3.1 (madler's; the zlib licence): the deflate of every canvas PNG (Skia's encoder on libpng), in lib/ ahead of
# the host's libz.so.1, so a profile's PNG bytes are the same on every host: Fedora's libz is zlib-ng (other bytes for
# the same pixels), Ubuntu's is this release; the Windows port takes the same one (win/ports/zlib)
ZLIB_VERSION=1.3.1
ZLIB_SHA256=9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23  # the release's zlib-1.3.1.tar.gz
ZLIB="$DEPS/zlib"
if [ "$(cat "$ZLIB/.done" 2>/dev/null)" != "$ZLIB_VERSION $ZLIB_SHA256" ]; then
  rm -rf "$ZLIB" && mkdir -p "$ZLIB/src"
  curl -fsSL -A lds-build -o "$ZLIB/zlib.tar.gz" \
    "https://github.com/madler/zlib/releases/download/v$ZLIB_VERSION/zlib-$ZLIB_VERSION.tar.gz"
  echo "$ZLIB_SHA256  $ZLIB/zlib.tar.gz" | sha256sum -c --quiet
  tar -C "$ZLIB/src" --strip-components=1 -xzf "$ZLIB/zlib.tar.gz" && rm -f "$ZLIB/zlib.tar.gz"
  (cd "$ZLIB/src" && CC="${CC:-cc}" CFLAGS="-O2" ./configure --prefix="$ZLIB/root" --shared >/dev/null \
     && nice -n 10 make -s -j"$JOBS" && make -s install)
  echo "$ZLIB_VERSION $ZLIB_SHA256" > "$ZLIB/.done"
fi

# libpng 1.6.59 (the libpng licence), on that zlib: the PNG writer of every canvas export (rows, filters, chunks) and
# the reader of every page's PNG, in lib/ ahead of the host's, so a later host libpng cannot change the bytes; the
# newest release (CVE-2026-46675's fix included), the same as the Windows port's (win/ports/libpng)
PNG_VERSION=1.6.59
PNG_SHA256=2540302a1844ad2b2b501977abecfa850f265f97b78f065a712ab4074a89f5b5  # pnggroup/libpng's v1.6.59 archive
PNG="$DEPS/libpng"
if [ "$(cat "$PNG/.done" 2>/dev/null)" != "$PNG_VERSION $PNG_SHA256 $ZLIB_VERSION" ]; then
  rm -rf "$PNG" && mkdir -p "$PNG"
  github_archive pnggroup/libpng "v$PNG_VERSION" "$PNG/src" "$PNG_SHA256"
  cmake -G Ninja -S "$PNG/src" -B "$PNG/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PNG/root" \
    -DCMAKE_INSTALL_LIBDIR=lib -DPNG_SHARED=ON -DPNG_STATIC=OFF -DPNG_TESTS=OFF -DPNG_TOOLS=OFF -DPNG_FRAMEWORK=OFF \
    -DZLIB_ROOT="$ZLIB/root" -DZLIB_INCLUDE_DIR="$ZLIB/root/include" -DZLIB_LIBRARY="$ZLIB/root/lib/libz.so" >/dev/null
  nice -n 10 ninja -C "$PNG/build" -j "$JOBS" >/dev/null && cmake --install "$PNG/build" >/dev/null
  echo "$PNG_VERSION $PNG_SHA256 $ZLIB_VERSION" > "$PNG/.done"
fi

# HarfBuzz 15.2.0 (the Old MIT licence) with native/webkit/harfbuzz's patches: the shaper of every page's text, in lib/
# ahead of the host's libharfbuzz.so.0 (Ubuntu 26.04 has 12.3.2, Fedora its own), the Windows port's (win/ports/harfbuzz).
# Its LDS patch is CoreText's Arabic marks for a Safari identity (LDS_CORETEXT=mac or ios, manifest feature coretext_marks):
# off that parameter it is the release. FreeType, GLib and Graphite2 as the host's library, which GTK loads beside it.
HB_VERSION=15.2.0
HB_SHA256=e2ec49090744383cdbe7df808c1cedaafba06a97be8dc4211fe546ba585f12cb  # the release's harfbuzz-15.2.0.tar.xz
HB="$DEPS/harfbuzz"
HB_PATCHES_SHA="$(cat "$HERE"/harfbuzz/*.patch | sha256sum | cut -d' ' -f1)"
if [ "$(cat "$HB/.done" 2>/dev/null)" != "$HB_VERSION $HB_SHA256 $HB_PATCHES_SHA" ]; then
  rm -rf "$HB" && mkdir -p "$HB/src"
  curl -fsSL -A lds-build -o "$HB/harfbuzz.tar.xz" \
    "https://github.com/harfbuzz/harfbuzz/releases/download/$HB_VERSION/harfbuzz-$HB_VERSION.tar.xz"
  echo "$HB_SHA256  $HB/harfbuzz.tar.xz" | sha256sum -c --quiet
  tar -C "$HB/src" --strip-components=1 -xJf "$HB/harfbuzz.tar.xz" && rm -f "$HB/harfbuzz.tar.xz"
  for p in "$HERE"/harfbuzz/*.patch; do patch -s -d "$HB/src" -p1 --fuzz=0 --no-backup-if-mismatch < "$p"; done
  cmake -G Ninja -S "$HB/src" -B "$HB/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON -DHB_HAVE_FREETYPE=ON \
    -DHB_HAVE_GLIB=ON -DHB_HAVE_GRAPHITE2=ON -DHB_HAVE_ICU=OFF -DHB_BUILD_SUBSET=OFF -DHB_BUILD_RASTER=OFF \
    -DHB_BUILD_VECTOR=OFF -DHB_BUILD_GPU=OFF -DHB_BUILD_UTILS=OFF >/dev/null
  nice -n 10 ninja -C "$HB/build" -j "$JOBS" harfbuzz >/dev/null
  echo "$HB_VERSION $HB_SHA256 $HB_PATCHES_SHA" > "$HB/.done"
fi

# Apple's ICU (manifest feature apple_icu): Intl's locales, time zones, formats and collation from
# Apple's data. The source is apple-oss-distributions/ICU at the newest Apple release with published sources, pinned by
# commit and SHA-256 (of GitHub's archive of the commit), built with ICU's own configure for Linux as a second ICU next
# to the host's, which the rest of the web process keeps (harfbuzz-icu links it): its sonames carry the suffix "apple"
# (libicuucapple.so.78) and its symbols _78_apple (u_init_78_apple, namespace icu_78_apple), and its data is
# icudt78l.dat built from Apple's data sources, in share/icuapple/<version> of the prefix (the path is compiled in).
# Apple's headers turn renaming off (uconfig.h) and hide the C++ API (utypes.h): ICU's sources need the C++ API while
# they build (as Apple's makefile passes it; WebKit uses the C API only), and the renaming switch and the suffix go to
# the top of uconfig.h, as ICU's configure asks, so that WebKit compiles against the suffixed names. From Apple's
# makefile: UCONFIG_NO_MF2 and the stack protector; RELRO and immediate binding as WebKit's flags have them.
APPLE_ICU_TAG=ICU-76142.5.1.200  # macOS 26.5's (distribution-macOS macos-265): ICU 78.1, CLDR 48; 27.x not published
APPLE_ICU_COMMIT=b7321cfa96c67c5985d04e0ae7fa0f5a95e29ba7
APPLE_ICU_SHA256=542435dc8e3adf0f6ad04024c86940b838200151ecbd1d5607196a3b13f34903
# Time zones: Apple ships its zone rules in TimeZoneData, which it does not publish, so the
# sources' data stays at tz 2024b (America/Asuncion -04 in July, no America/Coyhaique). ICU's own update files of the
# tz release Chromium 158 carries (unicode-org/icu-data tzdata/icunew/<version>/44, for ICU 4.4 and later; zoneinfo64
# and metaZones byte for byte Chromium 158's) replace them before the data builds, pinned by commit and SHA-256. 2026f
# is published too, but generated for ICU 79 (CLDR 49): its metaZones drops metazones ICU 78's locale data names.
ICU_TZ_VERSION=2026e
ICU_TZ_COMMIT=bae5ca647fa41703393dbf00240ec1b807a9c353
ICU_TZ_FILES=("zoneinfo64 c154153a7371a12b3aaa839ca40112ab9aba956be752588134bacae360b37893"
              "metaZones 55ba858327677222e9526acce34db10bee4fed14ccefc9df5b90452ab76f8c61"
              "timezoneTypes 18ad140d21818711b882e8536e24a472b9828e5700a6ecdaa0444b34c42eaec0"
              "windowsZones 7addd9b95977b860d540d29796a655b8fe7247a0fdf9641f6f759b5442041312")
APPLE_ICU="$DEPS/apple-icu"
APPLE_ICU_ROOT="$APPLE_ICU/stage$DEST"  # installed for DEST, copied into the prefix by apple_icu_install
if [ "$(cat "$APPLE_ICU/.done" 2>/dev/null)" != "$APPLE_ICU_COMMIT tz $ICU_TZ_VERSION $DEST" ]; then
  rm -rf "$APPLE_ICU" && mkdir -p "$APPLE_ICU/build"
  curl -fsSL -A lds-build -o "$APPLE_ICU/icu.tar.gz" \
    "https://github.com/apple-oss-distributions/ICU/archive/$APPLE_ICU_COMMIT.tar.gz"
  echo "$APPLE_ICU_SHA256  $APPLE_ICU/icu.tar.gz" | sha256sum -c --quiet
  tar -C "$APPLE_ICU" -xzf "$APPLE_ICU/icu.tar.gz"
  icu_src="$APPLE_ICU/ICU-$APPLE_ICU_COMMIT/icu/icu4c/source"
  for tzfile in "${ICU_TZ_FILES[@]}"; do
    read -r tzname tzsum <<< "$tzfile"
    curl -fsSL -A lds-build -o "$icu_src/data/misc/$tzname.txt" \
      "https://raw.githubusercontent.com/unicode-org/icu-data/$ICU_TZ_COMMIT/tzdata/icunew/$ICU_TZ_VERSION/44/$tzname.txt"
    echo "$tzsum  $icu_src/data/misc/$tzname.txt" | sha256sum -c --quiet
  done
  (cd "$APPLE_ICU/build" && CFLAGS=-fstack-protector-strong CXXFLAGS=-fstack-protector-strong \
    CPPFLAGS="-DU_SHOW_CPLUSPLUS_API=1 -DU_SHOW_INTERNAL_API=1 -DUCONFIG_NO_MF2=1" \
    LDFLAGS="-Wl,-z,relro,-z,now" nice -n 10 "$icu_src/runConfigureICU" Linux --prefix="$DEST" \
    --with-library-suffix=apple --with-data-packaging=archive --enable-rpath --disable-extras --disable-samples \
    --disable-tests)
  hdr="$icu_src/common/unicode/uconfig.h"
  { cat "$APPLE_ICU/build/uconfig.h.prepend"; echo "#define U_DISABLE_RENAMING 0"; cat "$hdr"; } > "$hdr.lds"
  mv "$hdr.lds" "$hdr"
  nice -n 10 make -C "$APPLE_ICU/build" -j "$JOBS"
  cp "$APPLE_ICU/ICU-$APPLE_ICU_COMMIT/icu/LICENSE" "$icu_src/../LICENSE"  # install-icu wants it beside source/, Apple keeps it one up
  make -C "$APPLE_ICU/build" install DESTDIR="$APPLE_ICU/stage"
  echo "$APPLE_ICU_COMMIT tz $ICU_TZ_VERSION $DEST" > "$APPLE_ICU/.done"
fi
ICU_OPTIONS=(-DICU_INCLUDE_DIR="$APPLE_ICU_ROOT/include" -DICU_UC_LIBRARY_RELEASE="$APPLE_ICU_ROOT/lib/libicuucapple.so"
             -DICU_I18N_LIBRARY_RELEASE="$APPLE_ICU_ROOT/lib/libicui18napple.so"
             -DICU_DATA_LIBRARY_RELEASE="$APPLE_ICU_ROOT/lib/libicudataapple.so")

# a stamp of what a dependency is built from: its pins and the patches applied to it
# A stage's stamp: its pins, the hunks Dawn and SwiftShader take from the LDS Chromium series (subtree.py, as applied
# below) and their own patches; not the whole series, whose other patches (0095's noise) rebuilt both for nothing.
patch_stamp() {
  { printf '%s\n' "$@"
    python3 "$HERE/subtree.py" third_party/dawn "$HERE"/../chromium/patches/*-lds-swiftshader-*.patch
    python3 "$HERE/subtree.py" third_party/swiftshader "$HERE"/../chromium/patches/*.patch
    cat "$HERE"/swiftshader/*.patch "$HERE"/dawn/*.patch; } | sha256sum | cut -d' ' -f1
}

# Dawn (BSD-3; patches 0067-0069): WebGPU's implementation, built from the commit of Google's release
# v20261119.211954 (its GitHub archive pinned by SHA-256, the dependencies a Vulkan build needs at its DEPS' commits,
# jinja2 and markupsafe the host's python3-jinja2) as a static libwebgpu_dawn.a with Tint, linked into libwebkit2gtk,
# whose version script keeps its symbols inside. Two changes: the LDS Chromium series' Dawn change for SwiftShader
# (patch 0055: primitive-index without geometry shaders, native/webkit/subtree.py; not 0028's LDS_DAWN_LIMITS, which
# WebCore does itself and which is for Chromium's Dawn revision) and native/webkit/dawn/'s (room for 16 bind groups).
# WebCore's WebGPU runs on its Vulkan backend, on a CPU adapter only (0068: the prefix's SwiftShader, below).
DAWN_COMMIT=b18147774e331c5ec1b34fb3d7b87c95371e377f
DAWN_SHA256=22cfe1c61825ce5398b1df448b17a4dff515badf997bd26f56d2a0b68c8164c2
DAWN_DEPS=(  # directory, GitHub repository, commit (Dawn's DEPS; abseil: the upstream commit of Chromium's copy), SHA-256
  "third_party/abseil-cpp abseil/abseil-cpp d9b93ccc244c39cb02fc9a3413dbeeed0ac95e70 4717b24cc9ffc0d4ca5cff83375ccd41e5830d07b3c7b03798de90592be2e31b"
  "third_party/spirv-headers/src KhronosGroup/SPIRV-Headers 50184103b19027f5c7080060712d6a9470cf59ee f99691e2b5b3330d4b8a1d8fd88ff55516d6fad7f279bc0fbaf86fdcbf942c9e"
  "third_party/spirv-tools/src KhronosGroup/SPIRV-Tools 326b40880bd4a4e60b1b6b9cf31560b2f040de81 340efa7e278c19cd26dbdabb93d58eb2bf0bf79ba3abaaac5b29b6aeec0135fa"
  "third_party/vulkan-headers/src KhronosGroup/Vulkan-Headers b26454f3ccd67e704117a39295fa13935fd3804c af327ef162a7a049249585e189671c4cc312f0bb3cf1e26279a47711c5f0b48c"
  "third_party/vulkan-utility-libraries/src KhronosGroup/Vulkan-Utility-Libraries 1b1e6773b3e00269a67d2d83d9268513d8cc9e1c 02283255ac2de37aa531d249bf16052d02035dba3da0d7c09dcc9af8356f1cd2"
  "third_party/webgpu-headers/src webgpu-native/webgpu-headers a1dc77409bb2b8bd80540cbf4b8db219e123e909 57821050e8eb31295a259bd29f5c0b6ff5c228fd2e77f7cf03c32652c29c23ad"
)
DAWN="$DEPS/dawn"
DAWN_STAMP="$(patch_stamp "$DAWN_COMMIT" "${DAWN_DEPS[@]}")"
if [ "$(cat "$DAWN/.done" 2>/dev/null)" != "$DAWN_STAMP" ]; then
  python3 -c "import jinja2, markupsafe" || { echo "Dawn's generators need python3-jinja2 (apt-get install python3-jinja2)" >&2; exit 1; }
  rm -rf "$DAWN" && mkdir -p "$DAWN"
  github_archive google/dawn "$DAWN_COMMIT" "$DAWN/src" "$DAWN_SHA256"
  for d in "${DAWN_DEPS[@]}"; do read -r dir repo commit sum <<< "$d"; github_archive "$repo" "$commit" "$DAWN/src/$dir" "$sum"; done
  (cd "$DAWN/src" && python3 "$HERE/subtree.py" third_party/dawn "$HERE"/../chromium/patches/*-lds-swiftshader-*.patch \
     | patch -s -p1 --fuzz=0 --no-backup-if-mismatch \
   && for p in "$HERE"/dawn/*.patch; do patch -s -p1 --fuzz=0 --no-backup-if-mismatch < "$p"; done)
  jinja="$(python3 -c 'import jinja2, os; print(os.path.dirname(jinja2.__file__))')"
  markupsafe="$(python3 -c 'import markupsafe, os; print(os.path.dirname(markupsafe.__file__))')"
  cmake -G Ninja -S "$DAWN/src" -B "$DAWN/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$DAWN/sdk" \
    -DCMAKE_INSTALL_LIBDIR=lib64 -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DDAWN_ENABLE_INSTALL=ON -DDAWN_BUILD_MONOLITHIC_LIBRARY=STATIC \
    -DBUILD_SHARED_LIBS=OFF -DDAWN_BUILD_SAMPLES=OFF -DDAWN_BUILD_TESTS=OFF -DDAWN_BUILD_PROTOBUF=OFF \
    -DTINT_BUILD_TESTS=OFF -DTINT_BUILD_CMD_TOOLS=OFF -DTINT_BUILD_IR_BINARY=OFF -DDAWN_USE_GLFW=OFF \
    -DDAWN_ENABLE_DESKTOP_GL=OFF -DDAWN_ENABLE_OPENGLES=OFF -DDAWN_ENABLE_NULL=ON -DDAWN_ENABLE_VULKAN=ON \
    -DDAWN_USE_X11=OFF -DDAWN_USE_WAYLAND=OFF -DTINT_BUILD_GLSL_WRITER=OFF -DTINT_BUILD_GLSL_VALIDATOR=OFF \
    -DTINT_BUILD_HLSL_WRITER=OFF -DTINT_BUILD_MSL_WRITER=OFF -DTINT_BUILD_SPV_READER=OFF \
    -DDAWN_ENABLE_SPIRV_VALIDATION=OFF -DDAWN_JINJA2_DIR="$jinja" -DDAWN_MARKUPSAFE_DIR="$markupsafe"
  nice -n 10 ninja -C "$DAWN/build" -j "$JOBS"
  cmake --install "$DAWN/build"
  echo "$DAWN_STAMP" > "$DAWN/.done"
fi
DAWN_OPTIONS=(-DUSE_DAWN=ON -DDawn_DIR="$DAWN/sdk/lib64/cmake/Dawn")

# ANGLE's Vulkan backend (patch 0071: WebGL on the prefix's SwiftShader, Chromium's software path, the same on every
# host): what WebKit's ANGLE copy lacks of it, at ANGLE's DEPS commits: the Vulkan headers, the SPIR-V headers (GitHub
# archives, pinned) and VulkanMemoryAllocator's one header (Chromium's mirror commit; the file pinned by SHA-256)
ANGLE_VK="$DEPS/angle-vulkan"
ANGLE_VK_DEPS=(
  "vulkan-headers KhronosGroup/Vulkan-Headers c46850864f4661461b0f6cb9922c058ffea4915e 539ff8eaa4abf22fddbd98225c68a0c5ddb940075a4048c8b7f5d04449070a4e"
  "spirv-headers KhronosGroup/SPIRV-Headers 86f980c731e62ae4eaf383d320449d71687936bf d11ef011d0788ed002d7cc96224d298f43b126cabe887cd4d46199cb19ecf386"
)
ANGLE_VMA_COMMIT=7e55b011e16182fc349149abbd3aaf3b1db46421
ANGLE_VMA_SHA256=fed1e5069f5a014ea4c71391a43620d87f8b200d66ac7f0877abb404f1f59d12
if [ "$(cat "$ANGLE_VK/.done" 2>/dev/null)" != "${ANGLE_VK_DEPS[*]} $ANGLE_VMA_COMMIT" ]; then
  rm -rf "$ANGLE_VK" && mkdir -p "$ANGLE_VK/vma/include"
  for d in "${ANGLE_VK_DEPS[@]}"; do read -r dir repo commit sum <<< "$d"; github_archive "$repo" "$commit" "$ANGLE_VK/$dir" "$sum"; done
  curl -fsSL -A lds-build "https://chromium.googlesource.com/external/github.com/GPUOpen-LibrariesAndSDKs/VulkanMemoryAllocator/+/$ANGLE_VMA_COMMIT/include/vk_mem_alloc.h?format=TEXT" \
    | base64 -d > "$ANGLE_VK/vma/include/vk_mem_alloc.h"
  echo "$ANGLE_VMA_SHA256  $ANGLE_VK/vma/include/vk_mem_alloc.h" | sha256sum -c --quiet
  echo "${ANGLE_VK_DEPS[*]} $ANGLE_VMA_COMMIT" > "$ANGLE_VK/.done"
fi
ANGLE_VK_OPTIONS=(-DUSE_ANGLE_VULKAN=ON -DLDS_ANGLE_VULKAN_DIR="$ANGLE_VK")

# SwiftShader (Apache-2.0): the Vulkan device WebGPU runs on, the same on every host (no host's Mesa),
# from the commit LDS Chromium 158 builds (its DEPS; GitHub's archive pinned by SHA-256), with the LDS Chromium
# series' SwiftShader changes (native/webkit/subtree.py: raised limits and features behind LDS_SWIFTSHADER_LIMITS,
# LDS_SWIFTSHADER_EXT, GPU math and filtering behind LDS_SWIFTSHADER_RENDER, LDS_SWIFTSHADER_THREADS, which the
# runner sets) and native/webkit/swiftshader/'s (16 descriptor sets), built as Chromium builds it on x86-64: Subzero,
# its defines of src/Vulkan/BUILD.gn. Installed as lib/swiftshader/ (libvk_swiftshader.so and its ICD manifest).
SWIFTSHADER_COMMIT=cddb5c91b23ff70a1f607ea31610aa0d7f4b5ad5
SWIFTSHADER_SHA256=ea162eebba5a021069bc5d4d1c6bcb8eb50befbe4c4d304947cdfc0e8a49db75
SWIFTSHADER="$DEPS/swiftshader"
SWIFTSHADER_STAMP="$(patch_stamp "$SWIFTSHADER_COMMIT")"
if [ "$(cat "$SWIFTSHADER/.done" 2>/dev/null)" != "$SWIFTSHADER_STAMP" ]; then
  rm -rf "$SWIFTSHADER" && mkdir -p "$SWIFTSHADER"
  github_archive google/swiftshader "$SWIFTSHADER_COMMIT" "$SWIFTSHADER/src" "$SWIFTSHADER_SHA256"
  (cd "$SWIFTSHADER/src" && python3 "$HERE/subtree.py" third_party/swiftshader "$HERE"/../chromium/patches/*.patch \
     | patch -s -p1 --fuzz=0 --no-backup-if-mismatch \
   && for p in "$HERE"/swiftshader/*.patch; do patch -s -p1 --fuzz=0 --no-backup-if-mismatch < "$p"; done)
  cmake -G Ninja -S "$SWIFTSHADER/src" -B "$SWIFTSHADER/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DSWIFTSHADER_BUILD_VULKAN=ON -DSWIFTSHADER_BUILD_PVR=OFF \
    -DSWIFTSHADER_BUILD_TESTS=OFF -DSWIFTSHADER_BUILD_BENCHMARKS=OFF -DSWIFTSHADER_WARNINGS_AS_ERRORS=OFF \
    -DREACTOR_BACKEND=Subzero -DSWIFTSHADER_ENABLE_ASTC=ON \
    -DCMAKE_CXX_FLAGS="-DSWIFTSHADER_LEGACY_PRECISION=true -DSWIFTSHADER_ZERO_INITIALIZE_DEVICE_MEMORY -DSWIFTSHADER_HIGH_PRECISION_FILTERING"
  nice -n 10 ninja -C "$SWIFTSHADER/build" -j "$JOBS" vk_swiftshader
  echo "$SWIFTSHADER_STAMP" > "$SWIFTSHADER/.done"
fi
swiftshader_install() {  # $1: the staged prefix; the loader takes the ICD manifest's path relative to the manifest
  mkdir -p "$1/lib/swiftshader" "$1/share/swiftshader"
  cp "$SWIFTSHADER/build/Linux/libvk_swiftshader.so" "$1/lib/swiftshader/"
  printf '%s\n' '{"file_format_version": "1.0.0", "ICD": {"library_path": "./libvk_swiftshader.so", "api_version": "1.0.5"}}' \
    > "$1/lib/swiftshader/vk_swiftshader_icd.json"
  cp "$SWIFTSHADER/src/LICENSE.txt" "$1/share/swiftshader/LICENSE"
}
# The Khronos Vulkan loader (Apache-2.0) at Dawn's DEPS commit on Dawn's Vulkan headers (1.4.368), the Windows port's
# (win/build-webgpu.py reads this pin): lib/libvulkan.so.1, which Dawn (WebGPU) and ANGLE (WebGL, 0071:
# ANGLE_USE_CUSTOM_LIBVULKAN, the loader beside libwebkit2gtk) open, so no loader of this host comes in between. No
# window-system support: nothing here presents to a surface.
VK_LOADER_COMMIT=71833aaa9d5c51329b898d82b2b0194f670c2ff6
VK_LOADER_SHA256=60ffb0cb889d5a932d428d8fe814c2651878b0562f12aae4f1c8a8ab292f6167
VK_LOADER="$DEPS/vulkan-loader"
VK_LOADER_STAMP="$VK_LOADER_COMMIT $DAWN_COMMIT"
if [ "$(cat "$VK_LOADER/.done" 2>/dev/null)" != "$VK_LOADER_STAMP" ]; then
  rm -rf "$VK_LOADER" && mkdir -p "$VK_LOADER"
  github_archive KhronosGroup/Vulkan-Loader "$VK_LOADER_COMMIT" "$VK_LOADER/src" "$VK_LOADER_SHA256"
  cmake -G Ninja -S "$DAWN/src/third_party/vulkan-headers/src" -B "$VK_LOADER/headers-build" \
    -DCMAKE_INSTALL_PREFIX="$VK_LOADER/headers" >/dev/null && cmake --install "$VK_LOADER/headers-build" >/dev/null
  cmake -G Ninja -S "$VK_LOADER/src" -B "$VK_LOADER/build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_PREFIX_PATH="$VK_LOADER/headers" -DBUILD_TESTS=OFF -DUPDATE_DEPS=OFF -DBUILD_WERROR=OFF \
    -DBUILD_WSI_XCB_SUPPORT=OFF -DBUILD_WSI_XLIB_SUPPORT=OFF -DBUILD_WSI_WAYLAND_SUPPORT=OFF >/dev/null
  nice -n 10 ninja -C "$VK_LOADER/build" -j "$JOBS" >/dev/null
  echo "$VK_LOADER_STAMP" > "$VK_LOADER/.done"
fi
vk_loader_install() {  # $1: the staged prefix
  cp -a "$VK_LOADER"/build/loader/libvulkan.so.1* "$1/lib/"
  mkdir -p "$1/share/vulkan-loader" && cp "$VK_LOADER/src/LICENSE.txt" "$1/share/vulkan-loader/LICENSE"
}
# the introspection step runs the build's libraries, whose RUNPATH (DEST/lib) has no Apple ICU before the install
export LD_LIBRARY_PATH="$APPLE_ICU_ROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
apple_icu_install() {  # $1: the staged prefix; lib/ is libwebkit2gtk's RUNPATH (CMAKE_INSTALL_RPATH)
  cp -a "$APPLE_ICU_ROOT"/lib/libicu{uc,i18n,data}apple.so.[0-9]* "$1/lib/"
  mkdir -p "$1/share" && cp -a "$APPLE_ICU_ROOT/share/icuapple" "$1/share/"
  cp "$APPLE_ICU/ICU-$APPLE_ICU_COMMIT/icu/LICENSE" "$1/share/icuapple/LICENSE"
}

python3 "$HERE/../chromium/patchtool.py" --patches "$PATCHES" apply "$SRC"

cd "$SRC"  # debian/rules and dh_auto_configure read the package's debian/
# The package's own flags and options, read from its debian/rules (GTK3 build; clang, -O2 -DNDEBUG: keep them, -O3
# miscompiles and assertions change the GObject ABI), then the prefix and the LDS options, which override.
export DEB_BUILD_MAINT_OPTIONS="hardening=+all optimize=-lto"
rules() { make -s --no-print-directory -f debian/rules --eval 'lds-print-%: ; @echo $($*)' "lds-print-$1"; }
CFLAGS="$(rules CFLAGS)" CXXFLAGS="$(rules CXXFLAGS)" CPPFLAGS="$(rules CPPFLAGS)" LDFLAGS="$(rules LDFLAGS)"
export CFLAGS CXXFLAGS CPPFLAGS LDFLAGS
# as the rules' recipe passes them: through the shell (-DCMAKE_C_FLAGS_RELEASE="" is an empty value)
eval "PACKAGE_OPTIONS=(-DENABLE_DOCUMENTATION=OFF -DUSE_GTK4=OFF $(rules EXTRA_CMAKE_ARGUMENTS))"
# WebKit caches absolute paths independently of CMAKE_INSTALL_PREFIX.
PREFIX_OPTIONS=(-DCMAKE_INSTALL_PREFIX="$DEST" -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_INSTALL_LIBEXECDIR=libexec
                -DCMAKE_INSTALL_RPATH="$DEST/lib"
                -DLIB_INSTALL_DIR="$DEST/lib" -DEXEC_INSTALL_DIR="$DEST/bin"
                -DLIBEXEC_INSTALL_DIR="$DEST/libexec/webkit2gtk-4.1"
                -DGI_GIRDIR="$DEST/share/gir-1.0" -DGI_TYPELIBDIR="$DEST/lib/girepository-1.0")
OPTIONS=("${PACKAGE_OPTIONS[@]}" "${PREFIX_OPTIONS[@]}" "${LDS_OPTIONS[@]}" "${ICU_OPTIONS[@]}" "${DAWN_OPTIONS[@]}" "${ANGLE_VK_OPTIONS[@]}"
         -DCMAKE_MAKE_PROGRAM="$NINJA")
printf '%s\n' "${OPTIONS[@]}" "CFLAGS=$CFLAGS" "CXXFLAGS=$CXXFLAGS" "CPPFLAGS=$CPPFLAGS" "LDFLAGS=$LDFLAGS" > "$BUILD.options.new"
if [ ! -e "$BUILD/build.ninja" ] || ! cmp -s "$BUILD.options.new" "$BUILD/lds-options"; then
  DH_OPTIONS="--buildsystem=cmake+ninja" dh_auto_configure -D"$SRC" -B"$BUILD" -- "${OPTIONS[@]}"
  mv "$BUILD.options.new" "$BUILD/lds-options"
else
  rm "$BUILD.options.new"
fi
if [ "$STAGE" = plan ]; then
  # Refresh CMake first. Its glob verifier always looks dirty under -n. Drop the
  # regeneration edge from a temporary copy so Ninja can inspect actual targets.
  "$NINJA" -C "$BUILD" build.ninja
  plan="$(mktemp "${TMPDIR:-/tmp}/lds-webkit-plan.XXXXXX.ninja")"
  trap 'unlink "$plan"' EXIT
  sed '/^build build\.ninja[ :]/,/^$/d' "$BUILD/build.ninja" > "$plan"
  "$NINJA" -C "$BUILD" -f "$plan" -n
  exit 0
fi
nice -n 10 "$NINJA" -C "$BUILD" -j "$JOBS" ${LDS_NINJA_KEEP_GOING:+-k 0}  # as native/chromium/build.sh
[ "$STAGE" = install ] || exit 0

# Install: the whole prefix, staged and stripped, then moved into place.
STAGE="$BUILD/lds-stage"
rm -rf "$STAGE"
DESTDIR="$STAGE" cmake --install "$BUILD"
ROOT="$STAGE$DEST"
cp -a "$RICE"/root/lib/librice-{proto,io}.so.0* "$ROOT/lib/"
RT_LIB="$(ls -d "$RUNTIME"/root/usr/lib/*-linux-gnu)"
mkdir -p "$ROOT/lib/gstreamer-1.0"
for p in "${RUNTIME_PLUGINS[@]}"; do cp -a "$RT_LIB/gstreamer-1.0/libgst$p.so" "$ROOT/lib/gstreamer-1.0/"; done
install -m 644 "$RSRTP/root/lib/gstreamer-1.0/libgstrsrtp.so" "$BAD"/libgst{sctp,dtls,webrtc}.so "$ROOT/lib/gstreamer-1.0/"
mkdir -p "$ROOT/share/gst-plugins-bad"
cp "$BAD/src/ext/sctp/usrsctp/LICENSE.md" "$ROOT/share/gst-plugins-bad/LICENSE-usrsctp.md"
sed '/\*\//q' "$BAD/src/ext/sctp/sctpassociation.c" > "$ROOT/share/gst-plugins-bad/LICENSE-sctp"
sed '/\*\//q' "$BAD/src/ext/dtls/gstdtlsagent.c" > "$ROOT/share/gst-plugins-bad/LICENSE-dtls"
sed '/\*\//q' "$BAD/src/ext/webrtc/gstwebrtcbin.c" > "$ROOT/share/gst-plugins-bad/LICENSE-webrtc"
mkdir -p "$ROOT/share/gst-plugin-rtp" && cp "$RSRTP/src/LICENSE-MPL-2.0" "$ROOT/share/gst-plugin-rtp/LICENSE"
for l in "${RUNTIME_LIBS[@]}"; do cp -a "$RT_LIB/$l.so".[0-9]* "$ROOT/lib/"; done
mkdir -p "$ROOT/share/hyphen"
cp -a "$HYPHEN"/utf8/hyph_*.dic "$ROOT/share/hyphen/"
# their terms: LibreOffice's dictionaries share one copyright file; the licence texts it names are Debian's copies
for l in en-us pl ru; do install -m 644 "$HYPHEN/root/usr/share/doc/hyphen-$l/copyright" "$ROOT/share/hyphen/COPYRIGHT.$l"; done
install -m 644 "$HYPHEN/root/usr/share/doc/hyphen-de/copyright" "$ROOT/share/hyphen/COPYRIGHT.libreoffice-dictionaries"
cat > "$ROOT/share/hyphen/COPYRIGHT.tex-hyphen" <<EOF
From tex-hyphen, https://github.com/hyphenation/tex-hyphen, commit $HYPHEN_TEX_COMMIT, merged for libhyphen:
hyph_fi_FI.dic: Copyright (C) 1986, 1988, 1989 Kauko Saarinen. Patterns may be freely distributed.
hyph_uk_UA.dic: Copyright (C) 1998-2001 Maksym Polyakov. MIT licence, below.
hyph_el_GR.dic: Copyright (C) 2008-2011 Dimitrios Filippou. MIT licence, below.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
EOF
install -m 644 /usr/share/common-licenses/{GPL-2,GPL-3,LGPL-2.1,LGPL-3,MPL-1.1,MPL-2.0} "$ROOT/share/hyphen/"
mkdir -p "$ROOT/lib/lds-math"  # next to libjavascriptcoregtk, where patch 0028 looks (JSC_ldsMathLibrary)
cp "$CORE_MATH/libcr.so" "$CORE_MATH/libapple.so" "$ROOT/lib/lds-math/"
cp "$CORE_MATH/src/LICENSE" "$ROOT/lib/lds-math/LICENSE.core-math"
cp -a "$ZLIB"/root/lib/libz.so.1* "$ROOT/lib/"  # ahead of the host's (RUNPATH, the runner's LD_LIBRARY_PATH)
mkdir -p "$ROOT/share/zlib" && cp "$ZLIB/src/LICENSE" "$ROOT/share/zlib/LICENSE"
cp -a "$PNG"/root/lib/libpng16.so.16* "$ROOT/lib/"  # ahead of the host's, as zlib
mkdir -p "$ROOT/share/libpng" && cp "$PNG/src/LICENSE" "$ROOT/share/libpng/LICENSE"
cp -a "$HB"/build/libharfbuzz.so.0 "$ROOT/lib/"  # ahead of the host's (RUNPATH, the runner's LD_LIBRARY_PATH)
mkdir -p "$ROOT/share/harfbuzz" && cp "$HB/src/COPYING" "$ROOT/share/harfbuzz/COPYING"
apple_icu_install "$ROOT"
mkdir -p "$ROOT/share/dawn" && cp "$DAWN/src/LICENSE" "$ROOT/share/dawn/LICENSE"  # linked in statically
swiftshader_install "$ROOT"
vk_loader_install "$ROOT"
[ -f "$ROOT/lib/girepository-1.0/WebKit2-4.1.typelib" ] || {
  echo "WebKit2 typelib is missing from the staged prefix: $ROOT" >&2
  exit 1
}
find "$ROOT" -type f | while read -r f; do
  case "$(file -b "$f")" in
    ELF*shared\ object*) strip --remove-section=.comment --remove-section=.note --strip-unneeded "$f" ;;
    ELF*executable*) strip --remove-section=.comment --remove-section=.note "$f" ;;
  esac
done

# the 4.1 API's libtool triple (OptionsGTK.cmake): 24 8 24 is .so.0.24.8 (2.54.5)
read -r CUR REV AGE < <(sed -n 's/.*LIBTOOL_TRIPLE(WEBKIT \([0-9]*\) \([0-9]*\) \([0-9]*\)).*/\1 \2 \3/p' \
  "$SRC/Source/cmake/OptionsGTK.cmake" | head -n 1)
LIB="lib/libwebkit2gtk-4.1.so.$((CUR - AGE)).$AGE.$REV"
[ -f "$ROOT/$LIB" ] || { echo "no $LIB in the staged prefix" >&2; exit 1; }
jstr() { python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1"; }
json_list() { local out="" x; for x in "$@"; do out+="$(jstr "$x"), "; done; echo "[${out%, }]"; }
on() { grep -qx "#define $1 1" "$BUILD/cmakeconfig.h"; }  # the configured value
NAMES=()
for f in "${FEATURES[@]}"; do
  ok=1
  for opt in ${f#*:}; do on "$opt" || ok=0; done
  [ "$ok" = 1 ] && NAMES+=("${f%%:*}")
done
# the applied patches' own features (their LDS-Features lines, 0025 on): engine parameters LDS passes only to a prefix
# whose manifest lists them (lds.runtime.webkit.PATCH_FEATURES)
while read -r _sum name; do
  for f in $(sed -n 's/^LDS-Features: //p' "$SRC/.lds-patches.d/$name"); do NAMES+=("$f"); done
done < "$SRC/.lds-patches"
NAMES+=(apple_icu)
NAMES+=(coretext_marks)  # lib/libharfbuzz.so.0 with native/webkit/harfbuzz (CoreText's Arabic marks)
NAMES+=(webgpu_swiftshader swiftshader_subgroups shader_arithmetic)  # lib/swiftshader, the adapter of 0068 (swiftshader_install)
PATCHES=""
while read -r sum name; do PATCHES+="{\"name\": \"$name\", \"sha256\": \"$sum\"}, "; done < "$SRC/.lds-patches"
BUNDLED=("librice $RICE_VERSION with native/webkit/rice (rice-proto, rice-io)" "CORE-MATH $CORE_MATH_COMMIT (lib/lds-math/libcr.so, libapple.so)")
for d in "$RUNTIME"/debs/*.deb; do BUNDLED+=("$(dpkg-deb -f "$d" Package) $(dpkg-deb -f "$d" Version)"); done
BUNDLED+=("zlib $ZLIB_VERSION (madler's; lib/libz.so.1, share/zlib/LICENSE: every host's canvas PNG bytes the same)")
BUNDLED+=("gst-plugin-rtp $RSRTP_VERSION (MPL-2.0, AV1 elements only; lib/gstreamer-1.0/libgstrsrtp.so, share/gst-plugin-rtp/LICENSE)")
BUNDLED+=("gst-plugins-bad $BAD_VERSION (BSD and LGPL-2.0-or-later, the WebRTC, SCTP and DTLS elements with native/webkit/gstreamer; lib/gstreamer-1.0/libgst{webrtc,sctp,dtls}.so, share/gst-plugins-bad)")
BUNDLED+=("libpng $PNG_VERSION (lib/libpng16.so.16, share/libpng/LICENSE: the Windows port's, win/ports/libpng)")
BUNDLED+=("HarfBuzz $HB_VERSION with native/webkit/harfbuzz $HB_PATCHES_SHA (lib/libharfbuzz.so.0, share/harfbuzz/COPYING: the Windows port's, win/ports/harfbuzz)")
BUNDLED+=("Apple ICU $APPLE_ICU_TAG ($APPLE_ICU_COMMIT; tz $ICU_TZ_VERSION; lib/libicu{uc,i18n,data}apple.so, share/icuapple)")
BUNDLED+=("Dawn $DAWN_COMMIT (built from source, LDS Chromium 0055 and native/webkit/dawn patches; linked into libwebkit2gtk, share/dawn/LICENSE)")
BUNDLED+=("SwiftShader $SWIFTSHADER_COMMIT (LDS Chromium series and native/webkit/swiftshader patches, Subzero; lib/swiftshader, share/swiftshader/LICENSE)")
BUNDLED+=("Vulkan loader $VK_LOADER_COMMIT (Khronos; lib/libvulkan.so.1, share/vulkan-loader/LICENSE: the Windows port's, which Dawn and ANGLE open)")
TARBALL="$(dirname "$SRC")/webkit2gtk_$UPSTREAM.orig.tar.xz"
SOURCE="\"tag\": \"webkitgtk-$UPSTREAM\", \"package\": \"webkit2gtk $PACKAGE\""
TARBALL_SHA=$([ -f "$TARBALL" ] && sha256sum "$TARBALL" | cut -d' ' -f1 || echo "")
cat > "$ROOT/lds-webkit.json" <<JSON
{
  "webkit_version": "$UPSTREAM",
  "source": {$SOURCE, "tarball_sha256": "$TARBALL_SHA"},
  "built_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "prefix": "$DEST",
  "lib": "$LIB",
  "lib_sha256": "$(sha256sum "$ROOT/$LIB" | cut -d' ' -f1)",
  "javascriptcore_sha256": "$(sha256sum "$ROOT"/lib/libjavascriptcoregtk-4.1.so.0.*.* | cut -d' ' -f1)",
  "patches": [${PATCHES%, }],
  "features": $(json_list "${NAMES[@]}"),
  "bundled": $(json_list "${BUNDLED[@]}"),
  "not_built": {
    "apple_pay_passkit": "WebKit's ApplePaySession and its WebCore sources build only for Cocoa (SourcesCocoa.txt): Payment, PaymentMethod, PaymentContact and PaymentMerchantSession wrap PassKit objects, and WebKit's payment coordinator is Cocoa-only; LDS's answer-only ApplePaySession and PaymentRequest method stand in (patch 0043, LDS_APPLE_PAY): no payment sheet, no payment",
    "web_authn": "WebKitGTK has no WebAuthn transport layer: AuthenticatorManager and the local, HID, NFC and CCID services exist only for Cocoa (UIProcess/WebAuthentication/Cocoa)",
    "libwebrtc": "WebRTC is GStreamer's (webrtcbin) with WebKit's own ICE agent on librice; libwebrtc, Safari's, is not in the release tarball (Source/ThirdParty/libwebrtc)",
    "ios_touch_and_gesture_events": "ENABLE_IOS_TOUCH_EVENTS and ENABLE_IOS_GESTURE_EVENTS need Apple-internal sources that are not open source; LDS has its own GestureEvent and ongesture* handlers (patch 0013) and the GTK port's Touch Events",
    "fairplay_playback": "Legacy key system queries and sessions are available without AVFoundation decryption"
  },
  "flags": {
    "cmake": $(json_list "${OPTIONS[@]}"),
    "cflags": $(jstr "$CFLAGS"), "cxxflags": $(jstr "$CXXFLAGS"), "cppflags": $(jstr "$CPPFLAGS"), "ldflags": $(jstr "$LDFLAGS")
  }
}
JSON
python3 -m json.tool "$ROOT/lds-webkit.json" > /dev/null
rm -rf "$DEST.old"
[ -d "$DEST" ] && mv "$DEST" "$DEST.old"
mkdir -p "$(dirname "$DEST")"
mv "$ROOT" "$DEST"
rm -rf "$DEST.old" "$STAGE"
echo "installed $DEST ($LIB sha256 $(sha256sum "$DEST/$LIB" | cut -d' ' -f1))"
echo "LDS uses it with LDS_WEBKIT_PREFIX=$DEST (or finds /opt/lds-webkitgtk-*): native/webkit/README.md"
