#!/usr/bin/env bash
# Checks the x64-ml4 model (patch 0074) against AVX-512 itself, outside the build, on a CPU with AVX-512: every
# SkRasterPipeline stage kernel (neon_model/gen_stage_test.py's harness, highp and lowp) built twice, with AVX-512
# (Skia's ML4 code paths, the instructions themselves) and for AVX2 with the model (lds_ml4), and the two outputs
# must be identical; then VRCP14PS and VRSQRT14PS against the model over all 2^32 inputs.
#
#   native/chromium/tests/ml4_model/run.sh SRC
#
# SRC: a Chromium tree with the LDS patches applied and out/lds generated (Chromium's clang and libc++ headers).
set -euo pipefail
SRC=$(cd "$1" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
grep -q avx512f /proc/cpuinfo || { echo "this check needs a CPU with AVX-512" >&2; exit 1; }
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT
LLVM=$SRC/third_party/llvm-build/Release+Asserts/bin
X64SYS=$SRC/build/linux/debian_bullseye_amd64-sysroot
SK=$SRC/third_party/skia
V3="-mavx2 -mfma -mf16c -mbmi -mbmi2"  # skia_opts_lds_ml4's cflags: the model's code is x86-64-v3
V4="$V3 -mavx512f -mavx512dq -mavx512cd -mavx512bw -mavx512vl"  # skia_opts_ml4's
x64() { "$LLVM/clang++" --target=x86_64-linux-gnu --sysroot="$X64SYS" -fuse-ld=lld "$@"; }
same() {  # name, AVX-512 output, model output
  if cmp -s "$2" "$3"; then echo "same: $1 ($(wc -l < "$2") lines)"; else echo "DIFFERENT: $1"; diff "$2" "$3" | head -20; exit 1; fi
}

python3 "$HERE/../neon_model/gen_stage_test.py" "$SK" "$OUT/stage_test.cc" 2> "$OUT/stage_gen.log"
SKF="-O2 -ffp-contract=off -std=c++23 -fno-exceptions -fno-rtti -DNDEBUG -D_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_NONE
 -DSK_USER_CONFIG_HEADER=\"../../skia/config/SkUserConfig.h\" -DSK_ENABLE_SKSL -DSK_ENABLE_AVX512_OPTS
 -I$SK -I$SRC -I$SRC/out/lds/gen -I$SRC/buildtools/third_party/libc++
 -nostdinc++ -isystem$SRC/third_party/libc++/src/include -isystem$SRC/third_party/libc++abi/src/include
 -Wno-unused-function -Wno-c++11-narrowing -Wno-psabi"
# shellcheck disable=SC2086
(cd "$SRC/out/lds" && x64 -nostdlib++ $V4 $SKF -DSTAGE_TEST_HOST_X86 -o "$OUT/stage_avx512" "$OUT/stage_test.cc" &&
  x64 -nostdlib++ $V3 $SKF -DSTAGE_TEST_ML4_MODEL -o "$OUT/stage_model" "$OUT/stage_test.cc")
"$OUT/stage_avx512" > "$OUT/stage_avx512.txt"
"$OUT/stage_model" > "$OUT/stage_model.txt"
grep -q "N=16" "$OUT/stage_avx512.txt" || { echo "the AVX-512 build did not take Skia's ML4 code paths" >&2; exit 1; }
same "stages" "$OUT/stage_avx512.txt" "$OUT/stage_model.txt"

# shellcheck disable=SC2086
x64 -O2 -ffp-contract=off -std=c++20 $V4 -I"$SK" -o "$OUT/estimates" "$HERE/estimates_test.cc"
"$OUT/estimates"
