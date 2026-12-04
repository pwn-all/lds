#!/bin/bash
# LDS Chromium for macOS (the host's architecture) from setup.sh's tree: the LDS series (native/chromium/patches), then
# the macOS port's (mac/patches), the Linux build's args.gn, `chrome` and `lds_unittests` (a build whose tests fail is
# not installed), as win/build.cmd does on Windows.
#   build.sh [~/cr] [jobs] [install dir]   (~/cr/src; jobs: what the memory feeds, native/preflight.py)
# Apple Silicon only (M-series Macs, no Intel or Rosetta builds).
# LDS_NINJA_KEEP_GOING=1: every step that still can is built, so one run shows every failure (as build.sh);
# LDS_CHROMIUM_STAGE=plan: up to GN's graph only. Needs Xcode (not only the Command Line Tools: Chromium's
# build/mac/find_sdk.py takes the SDK from Xcode.app, and actool compiles the app's assets).
set -euo pipefail
[ "$(uname -m)" = arm64 ] || { echo "LDS for macOS builds on Apple Silicon (arm64) only" >&2; exit 2; }
ROOT=${1:-$HOME/cr}
JOBS=${2:-}
DEST=${3:-}
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$ROOT/src
export PATH="$ROOT/depot_tools:$PATH"
# depot_tools' own Python (3.11): the Command Line Tools' is 3.9
PY="$ROOT/depot_tools/$(cat "$ROOT/depot_tools/python3_bin_reldir.txt")/python3"
cd "$SRC"
JOBS=$("$PY" "$HERE/../../preflight.py" chromium "$SRC/out/lds" ${JOBS:+"$JOBS"})
# what build.sh adds besides the series (zxing-cpp for 0061, DEPS' Linux-only fontconfig), before the patches
"$PY" "$HERE/../win/deps.py" "$SRC"
"$PY" "$HERE/../patchtool.py" --patches "$HERE/../patches" --patches "$HERE/patches" apply "$SRC"

OUT=out/lds
mkdir -p "$OUT"
# the Linux build's args.gn and the macOS additions (mac/args.gn)
cat "$HERE/../args.gn" "$HERE/args.gn" > "$OUT/args.gn.new"
if ! cmp -s "$OUT/args.gn.new" "$OUT/args.gn"; then
  mv "$OUT/args.gn.new" "$OUT/args.gn"
  buildtools/mac/gn gen "$OUT"
elif [ ! -f "$OUT/build.ninja" ]; then
  rm -f "$OUT/args.gn.new"
  buildtools/mac/gn gen "$OUT"
else
  rm -f "$OUT/args.gn.new"
fi
TARGETS="chrome"
[ -f lds/BUILD.gn ] && TARGETS="chrome lds_unittests"
# mac-0033's fontconfig as liblds_fontconfig.dylib, for LDS's fc-list, fc-match and fc-query (manifest.py installs it)
if grep -q lds_fontconfig third_party/fontconfig/BUILD.gn; then TARGETS="$TARGETS liblds_fontconfig.dylib"; fi
if [ "${LDS_CHROMIUM_STAGE:-}" = plan ]; then
  third_party/ninja/ninja -C "$OUT" build.ninja.stamp
  third_party/ninja/ninja -C "$OUT" -n $TARGETS | grep -E "ninja: |FAILED" || true
  exit 0
fi
# an empty array is "unbound" to macOS's bash 3.2 under set -u: expanded only when set
KEEP=()
[ "${LDS_NINJA_KEEP_GOING:-}" = 1 ] && KEEP=(-k 0)
caffeinate -i third_party/ninja/ninja -C "$OUT" -j "$JOBS" ${KEEP[@]+"${KEEP[@]}"} $TARGETS
if [ -f lds/BUILD.gn ]; then
  "$OUT/lds_unittests" --gtest_brief=1
fi
[ -z "$DEST" ] && exit 0
"$PY" "$HERE/manifest.py" "$SRC" "$DEST"
