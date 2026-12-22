#!/usr/bin/env bash
# Reproducible build of Chromium with the LDS patches (Linux x86_64).
#   native/chromium/build.sh [WORKDIR] [INSTALL_DIR]
# Downloads the official source tarball and pinned toolchains, verifies checksums, applies patches,
# builds `chrome` and installs it with lds-build.json, which LDS reads to enable native parameters.
# LDS_VERSION_FILE names another VERSION file (packaging/chromium_autobuild.py writes one per new Stable).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "${LDS_VERSION_FILE:-$HERE/VERSION}"
# A build is of the current Stable: one newer than VERSION is built in its place, and the series must
# apply to it (patchtool stops otherwise: rebase it). LDS_BUILD_PINNED=1 builds VERSION's; the autobuild names its own.
if [ -z "${LDS_VERSION_FILE:-}" ] && [ "${LDS_BUILD_PINNED:-0}" != 1 ]; then
  newer="$(python3 "$HERE/../stable.py" chromium "$CHROMIUM_VERSION")" || {
    echo "LDS_BUILD_PINNED=1 builds $CHROMIUM_VERSION without asking" >&2; exit 1; }
  if [ -n "$newer" ]; then
    eval "$newer"  # KEY=VALUE lines, each value of a strict pattern (chromium_autobuild.pins)
    echo "Chromium $CHROMIUM_VERSION is the current Stable, newer than native/chromium/VERSION: building it"
  fi
fi
source "$HERE/../ninja.sh"
WORK="$(realpath -m -- "${1:-$HOME/chromium-build}")"
DEST="$(realpath -m -- "${2:-/opt/lds-chromium-$CHROMIUM_VERSION}")"
# what this machine can build with: its free disk and memory (native/preflight.py), the jobs its memory feeds
JOBS="$(python3 "$HERE/../preflight.py" chromium "$WORK/chromium-$CHROMIUM_VERSION/out/lds" "${JOBS:-}")" || exit 1
STAGE="${LDS_CHROMIUM_STAGE:-install}"
case "$STAGE" in
  plan|build|install) ;;
  *) echo "LDS_CHROMIUM_STAGE must be plan, build or install" >&2; exit 2 ;;
esac
NINJA="$(command -v "${LDS_NINJA:-ninja}")" || { echo "Ninja executable not found" >&2; exit 1; }
NINJA="$(realpath "$NINJA")"
SRC="$WORK/chromium-$CHROMIUM_VERSION"
# One build on this host at a time: the weekly autobuild (exit 75: "busy, next run") and a manual run would race on the
# downloads and share the CPU and disk. A read-only fd is enough for flock, so any user may take it.
LOCK="${LDS_BUILD_LOCK:-/run/lock/lds-chromium-build.lock}"
[ -e "$LOCK" ] || (umask 022 && : > "$LOCK")
exec 9<"$LOCK"
flock -n 9 || { echo "another build.sh is running ($LOCK)" >&2; exit 75; }
mkdir -p "$WORK"
DL="$(mktemp -d "$WORK/downloads.XXXXXX")"  # toolchain archives: never a fixed /tmp name another user can swap
trap 'rm -rf "$DL"' EXIT
cd "$WORK"

if [ ! -d "$SRC" ]; then
  archive="$TARBALL"
  if [ ! -f "$archive" ]; then
    archive="$DL/$TARBALL"
    curl -fL -o "$archive" "https://commondatastorage.googleapis.com/chromium-browser-official/$TARBALL"
  fi
  echo "$TARBALL_SHA256  $archive" | sha256sum -c -
  [ "$archive" = "$TARBALL" ] || mv "$archive" "$TARBALL"
  tar -xJf "$TARBALL"
fi
cd "$SRC"
OUT=out/lds
check_ninja_cache "$NINJA" "$OUT"

# Toolchains pinned by this Chromium version (clang, rust, Debian sysroot) plus node and Go from DEPS.
[ -x third_party/llvm-build/Release+Asserts/bin/clang ] || python3 tools/clang/scripts/update.py
[ -d third_party/rust-toolchain ] || python3 tools/rust/update_rust.py
[ -d build/linux/debian_bullseye_amd64-sysroot ] || python3 build/linux/sysroot_scripts/install-sysroot.py --arch=amd64
if [ ! -x third_party/node/linux/node-linux-x64/bin/node ]; then
  curl -fL -o "$DL/node-linux-x64.tar.gz" "https://storage.googleapis.com/chromium-nodejs/$NODE_GCS_OBJECT"
  echo "$NODE_SHA256  $DL/node-linux-x64.tar.gz" | sha256sum -c -
  mkdir -p third_party/node/linux && tar -xzf "$DL/node-linux-x64.tar.gz" -C third_party/node/linux
fi
# The hermetic Python .gn runs scripts with (script_executable): a CIPD package of DEPS that the tarball shipped up to
# 157 and 158's no longer does; the package of DEPS' cpython3_version, as 157 had it.
# shortcut: pinned here, not by chromium_autobuild.pins; a Stable whose DEPS moves cpython3_version needs a new pin
CPYTHON_SHA256=b7b8a0a6d171b8918fda51aee1d6ffeb0c8a14c791fb1d0bc5d7454c8c9d949b
if [ ! -x third_party/cpython3/host/bin/python3 ]; then
  curl -fL -o "$DL/cpython3.zip" \
    "https://chrome-infra-packages.appspot.com/dl/infra/3pp/tools/cpython3/linux-amd64/+/version:3@3.11.9.chromium.38"
  echo "$CPYTHON_SHA256  $DL/cpython3.zip" | sha256sum -c -
  mkdir -p third_party/cpython3/host && python3 -m zipfile -e "$DL/cpython3.zip" third_party/cpython3/host
  chmod +x third_party/cpython3/host/bin/*
fi
# libclang for V8's metagen (object layouts from the C++ headers): a GCS dependency of DEPS since 158 that the tarball
# does not ship; its object and SHA-256 come from the tarball's own DEPS, so a later Stable needs no new pin here.
if [ ! -f third_party/llvm-libclang/lib/libclang.so ] && grep -q "'src/third_party/llvm-libclang'" DEPS; then
  read -r LIBCLANG_OBJECT LIBCLANG_SHA256 < <(python3 - <<'PY'
import re
deps = open("DEPS").read()
block = deps[deps.index("'src/third_party/llvm-libclang'") :]
m = re.search(r"'object_name': '(Linux_x64/[A-Za-z0-9._-]+)',\s*'sha256sum': '([0-9a-f]{64})'", block)
print(*m.groups())
PY
)
  curl -fL -o "$DL/libclang.tar.xz" "https://storage.googleapis.com/chromium-browser-clang/$LIBCLANG_OBJECT"
  echo "$LIBCLANG_SHA256  $DL/libclang.tar.xz" | sha256sum -c -
  mkdir -p third_party/llvm-libclang && tar -xJf "$DL/libclang.tar.xz" -C third_party/llvm-libclang
fi
GO_DIR=third_party/dawn/tools/golang/linux-amd64
if [ ! -x "$GO_DIR/bin/go" ]; then
  curl -fL -o "$DL/go.tar.gz" "https://go.dev/dl/go$GO_VERSION.linux-amd64.tar.gz"
  echo "$GO_SHA256  $DL/go.tar.gz" | sha256sum -c -
  mkdir -p "$GO_DIR" && tar -xzf "$DL/go.tar.gz" -C "$GO_DIR" --strip-components=1
fi
# zxing-cpp's barcode readers for BarcodeDetector.detect() (patch 0061, third_party/lds_zxing/BUILD.gn): the pinned
# release archive, unpacked into the tree again when the pin changes.
ZXING_VERSION=3.1.1
ZXING_SHA256=c3c02c29c0b519de7bd4e25b376e606e87f0761befd1282815642a2246613d14
ZXING_DIR=third_party/lds_zxing/src
if [ "$(cat "$ZXING_DIR/.lds-sha256" 2>/dev/null)" != "$ZXING_SHA256" ]; then
  curl -fL -o "$DL/zxing-cpp.tar.gz" \
    "https://github.com/zxing-cpp/zxing-cpp/releases/download/v$ZXING_VERSION/zxing-cpp-$ZXING_VERSION.tar.gz"
  echo "$ZXING_SHA256  $DL/zxing-cpp.tar.gz" | sha256sum -c -
  rm -rf "$ZXING_DIR" && mkdir -p "$ZXING_DIR"
  tar -xzf "$DL/zxing-cpp.tar.gz" -C "$ZXING_DIR" --strip-components=1
  echo "$ZXING_SHA256" > "$ZXING_DIR/.lds-sha256"
fi
# kvazaar, the HEVC encoder of patch 0196 (third_party/lds_kvazaar/BUILD.gn), the same way.
KVAZAAR_VERSION=2.3.2
KVAZAAR_SHA256=b95d2e20f2b0d8d7ed320055740be2e7a730abe28b153b5a788cfca371cc38b2
KVAZAAR_DIR=third_party/lds_kvazaar/src
if [ "$(cat "$KVAZAAR_DIR/.lds-sha256" 2>/dev/null)" != "$KVAZAAR_SHA256" ]; then
  curl -fL -o "$DL/kvazaar.tar.gz" \
    "https://github.com/ultravideo/kvazaar/releases/download/v$KVAZAAR_VERSION/kvazaar-$KVAZAAR_VERSION.tar.gz"
  echo "$KVAZAAR_SHA256  $DL/kvazaar.tar.gz" | sha256sum -c -
  rm -rf "$KVAZAAR_DIR" && mkdir -p "$KVAZAAR_DIR"
  tar -xzf "$DL/kvazaar.tar.gz" -C "$KVAZAAR_DIR" --strip-components=1
  echo "$KVAZAAR_SHA256" > "$KVAZAAR_DIR/.lds-sha256"
fi
LLVM="$PWD/third_party/llvm-build/Release+Asserts/bin"
if [ ! -x out/gn-bin/gn ]; then
  CC="$LLVM/clang" CXX="$LLVM/clang++" AR="$LLVM/llvm-ar" \
    python3 tools/gn/bootstrap/bootstrap.py -o out/gn-bin/gn --skip-generate-buildfiles || true
  mkdir -p out/gn-bin && cp out/Release/gn_build/gn out/gn-bin/gn
fi

# Patches (patchtool.py apply): in order, never in part and never with fuzz ("rebase needed: <patch>" stops the
# build: rebase and review it). .lds-patches in the tree records each applied patch ("sha256  name") and
# .lds-patches.d keeps its text, so a changed patch is reversed (with every later one) and the new series applied in
# this tree, without extracting the sources again; a file whose content ends as it was keeps its mtime, so ninja
# rebuilds only what the change touched.
STAMP="$SRC/.lds-patches"
python3 "$HERE/patchtool.py" --patches "$HERE/patches" apply "$SRC"

mkdir -p "$OUT"
cp "$HERE/args.gn" "$DL/args.gn"
# LDS_CCACHE=1: compile through ccache (its own CCACHE_DIR and size settings apply); the first build with it compiles
# everything again, as the compile commands change.
if [ "${LDS_CCACHE:-0}" = 1 ]; then
  command -v ccache >/dev/null || { echo "LDS_CCACHE=1 but ccache is not installed" >&2; exit 1; }
  echo 'cc_wrapper = "ccache"' >> "$DL/args.gn"
fi
if ! cmp -s "$DL/args.gn" "$OUT/args.gn"; then
  mv "$DL/args.gn" "$OUT/args.gn"
  out/gn-bin/gn gen "$OUT"
elif [ ! -e "$OUT/build.ninja" ]; then
  out/gn-bin/gn gen "$OUT"
fi
targets=(chrome)
[ ! -e lds/BUILD.gn ] || targets+=(lds_unittests)
if [ "$STAGE" = plan ]; then
  # Let Ninja refresh GN's graph first. With -n alone, a stale graph only lists the regeneration step.
  "$NINJA" -C "$OUT" build.ninja.stamp
  "$NINJA" -C "$OUT" -n "${targets[@]}"
  exit 0
fi
# LDS_NINJA_KEEP_GOING=1: every step that can still build does (one run shows all errors of a long build)
"$NINJA" -C "$OUT" -j "$JOBS" ${LDS_NINJA_KEEP_GOING:+-k 0} "${targets[@]}"
# The parsers and noise kernels of the patches (patch 0017): a build whose tests fail is not installed.
if [ -e lds/BUILD.gn ]; then
  "$OUT/lds_unittests" --gtest_brief=1
fi
[ "$STAGE" = install ] || exit 0

# Patch 0049 builds the extended desktop ICU archive from the same release as the browser.
# Only the Linux recipe installs it. Advertise the feature after a successful install.
if [ -f lds/icu_desktop.py ]; then
  python3 lds/icu_desktop.py third_party/icu "$DL/icudtl-edge.dat" "$JOBS"
fi

# Patch 0151. Build and verify the offline profile dictionaries before replacing any installed files.
if [ -f "$HERE/patches/0151-lds-profile-hyphenation.patch" ]; then
  python3 "$HERE/tools/hyphenation.py" "$WORK/hyphenation" "$DL/hyphen-data"
fi

# Install: the binary, its resources and the metadata LDS checks before using native parameters.
install -d "$DEST/locales"
for f in chrome chrome_crashpad_handler chrome_sandbox icudtl.dat v8_context_snapshot.bin snapshot_blob.bin \
         chrome_100_percent.pak chrome_200_percent.pak resources.pak libEGL.so libGLESv2.so \
         libvk_swiftshader.so vk_swiftshader_icd.json libvulkan.so.1; do
  [ -e "$OUT/$f" ] && install -m "$( [ -x "$OUT/$f" ] && echo 755 || echo 644 )" "$OUT/$f" "$DEST/$f"
done
install -m 644 "$OUT"/locales/*.pak "$DEST/locales/"
# Patch 0144. Chromium’s Minikin dictionaries for offline Mac profiles.
install -d "$DEST/hyphen-data"
install -m 644 third_party/hyphenation-patterns/{hyb/*.hyb,LICENSE} "$DEST/hyphen-data/"
if [ -d "$DL/hyphen-data" ]; then
  for platform in mac android; do
    install -d "$DEST/hyphen-data/$platform"
    # Include source patterns and their notices alongside the compiled dictionaries.
    install -m 644 "$DL/hyphen-data/$platform/"* "$DEST/hyphen-data/$platform/"
  done
  install -m 644 /usr/share/common-licenses/{GPL-2,GPL-3,LGPL-2.1} "$DEST/hyphen-data/mac/"
fi
[ -d "$OUT/MEIPreload" ] && cp -r "$OUT/MEIPreload" "$DEST/"
# Chrome on Android's ICU data (its locales, collation and break dictionaries) for --lds-icu-data=android (patch 0049)
[ -e third_party/icu/android/icudtl.dat ] && install -m 644 third_party/icu/android/icudtl.dat "$DEST/icudtl-android.dat"
# The manifest lists what this tree has applied (.lds-patches) and the features those patches declare on their
# first line ("LDS-Features: ..."); LDS enables a native parameter only when its feature is listed.
SHA=$(sha256sum "$DEST/chrome" | cut -d' ' -f1)
PATCHES="" FEATURES=""
if [ -f "$DL/icudtl-edge.dat" ]; then
  install -m 644 "$DL/icudtl-edge.dat" "$DEST/icudtl-edge.dat"
  FEATURES+='"icu_edge", '
fi
while read -r sum name; do
  PATCHES+="{\"name\":\"$name\",\"sha256\":\"$sum\"},"
  for f in $(sed -n '1s/^LDS-Features://p' "$HERE/patches/$name" 2>/dev/null); do FEATURES+="\"$f\", "; done
done < "$STAMP"
grep -qx 'proprietary_codecs = true' "$HERE/args.gn" && FEATURES+="\"proprietary_codecs\", "
grep -qx 'enable_widevine = true' "$HERE/args.gn" && FEATURES+="\"widevine\", "
# The Blink runtime features stable per platform where their status differs (runtime_enabled_features.json5 of this
# tree): LDS gives a profile the API set of the platform it presents (--enable/--disable-blink-features).
BLINK=$(python3 "$HERE/patchtool.py" blink-features "$SRC")
cat > "$DEST/lds-build.json" <<JSON
{
  "chromium_version": "$CHROMIUM_VERSION",
  "built_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "chrome_sha256": "$SHA",
  "patches": [${PATCHES%,}],
  "features": [${FEATURES%, }],
  "blink_features": $BLINK
}
JSON
echo "installed $DEST (chrome sha256 $SHA)"
case "$DEST" in
  *-candidate) echo "candidate: LDS does not use it; switch by hand after acceptance (native/chromium/README.md, Updates)" ;;
  *) echo "Set chromium_path = \"$DEST/chrome\" in the LDS config or press Refresh in Settings > Browser builds." ;;
esac
echo "On Ubuntu 23.10+ the sandbox needs: lds-helper apparmor.allow_userns for $DEST/chrome (see INSTALL.md)."
