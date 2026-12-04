#!/usr/bin/env bash
# Checks the arm64 raster mode (patch 0031), the bionic libm (patches 0032, 0035) and the arm64 WebAudio mode (patch
# 0034) against AArch64, outside the build: each
# check is built twice, for AArch64 with the compiler's own <arm_neon.h> (run on qemu-aarch64) and for x86-64 with the
# LDS model, and the two outputs must be identical.
#
#   native/chromium/tests/run.sh SRC
#
# SRC: a Chromium tree with the LDS patches applied and out/lds built (Chromium's clang, Skia, libwebp, and
# out/lds's libjpeg-turbo libraries). The environment names the AArch64 side:
#   QEMU_AARCH64   qemu-aarch64 (Debian/Ubuntu qemu-user, its static binary extracted is enough)
#   SYSROOT_ARM64  a Debian arm64 sysroot to link against (build/linux/sysroot_scripts/install-sysroot.py --arch=arm64)
#   RUNTIME_ARM64  an arm64 root with a working ld.so, libc, libm and libstdc++ for qemu -L (the Chromium sysroot's
#                  ld.so is a stub)
#   AOR_MATH       optional: arm-optimized-routines' math/ directory as bionic has it
#                  (android.googlesource.com/platform/external/arm-optimized-routines): sinf/cosf/sincosf over all
#                  2^32 inputs against this host's glibc (about 15 minutes on qemu)
# Checks: neon_model/neon_intrinsics_test.cc (every intrinsic of the model on edge and random inputs; `exhaustive`:
# FRECPE, FRSQRTE, FCVT single->half over all 2^32 inputs), neon_model/stage_test (every SkRasterPipeline stage kernel
# gen_stage_test.py can drive, highp and lowp), neon_model/legacy_test.cc (SkBlitRow, SkBlitMask, bilinear filter,
# SkSwizzler), encoders/ (libwebp and libjpeg-turbo bytes), libm/dtrig.c (bionic's FreeBSD sin and cos, as vendored in
# patch 0032, AArch64 against x86-64), neon_model/audio_intrinsics_test.cc (the intrinsics WebAudio's model adds),
# neon_model/rustfft_model.rs against rustfft_model_ref.c (RustFFT's model), libm/bionic_math.c (patch 0035's
# functions; EXHAUSTIVE=1: the unary float ones over all 2^32 inputs, about an hour each on qemu). Exit 1 on the first
# difference.
set -euo pipefail
SRC=$(cd "$1" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT
LLVM=$SRC/third_party/llvm-build/Release+Asserts/bin
X64SYS=$SRC/build/linux/debian_bullseye_amd64-sysroot
SK=$SRC/third_party/skia
MODEL=$SK/src/opts/lds_a64
V3="-mavx2 -mfma -mf16c -mbmi -mbmi2"  # skia_opts_lds_a64's cflags
a64() { "$LLVM/clang++" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -fuse-ld=lld -nostdlib++ "$@" -l:libstdc++.so.6; }
x64() { "$LLVM/clang++" --target=x86_64-linux-gnu --sysroot="$X64SYS" -fuse-ld=lld "$@"; }
run_a64() { "$QEMU_AARCH64" -L "$RUNTIME_ARM64" "$@"; }
same() {  # name, aarch64 output, x86-64 output
  if cmp -s "$2" "$3"; then echo "same: $1 ($(wc -l < "$2") lines)"; else echo "DIFFERENT: $1"; diff "$2" "$3" | head -20; exit 1; fi
}

# intrinsics
CF="-O2 -ffp-contract=off -std=c++20"
a64 $CF -o "$OUT/intr_a64" "$HERE/neon_model/neon_intrinsics_test.cc"
x64 $CF $V3 -I"$MODEL" -o "$OUT/intr_x64" "$HERE/neon_model/neon_intrinsics_test.cc"
run_a64 "$OUT/intr_a64" > "$OUT/intr_a64.txt"
"$OUT/intr_x64" > "$OUT/intr_x64.txt"
same intrinsics "$OUT/intr_a64.txt" "$OUT/intr_x64.txt"
if [ "${EXHAUSTIVE:-0}" = 1 ]; then
  run_a64 "$OUT/intr_a64" exhaustive > "$OUT/exh_a64.txt"
  "$OUT/intr_x64" exhaustive > "$OUT/exh_x64.txt"
  same "FRECPE, FRSQRTE, FCVT over 2^32 inputs" "$OUT/exh_a64.txt" "$OUT/exh_x64.txt"
fi

# raster pipeline stages and the legacy opts
python3 "$HERE/neon_model/gen_stage_test.py" "$SK" "$OUT/stage_test.cc" 2> "$OUT/stage_gen.log"
SKF="-O2 -ffp-contract=off -std=c++23 -fno-exceptions -fno-rtti -DNDEBUG -D_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_NONE
 -DSK_USER_CONFIG_HEADER=\"../../skia/config/SkUserConfig.h\" -DSK_ENABLE_SKSL -DSK_ENABLE_AVX512_OPTS
 -I$SK -I$SRC -I$SRC/out/lds/gen -I$SRC/buildtools/third_party/libc++
 -nostdinc++ -isystem$SRC/third_party/libc++/src/include -isystem$SRC/third_party/libc++abi/src/include
 -Wno-unused-function -Wno-c++11-narrowing"
for t in stage legacy; do
  src="$OUT/stage_test.cc"
  [ $t = legacy ] && src="$HERE/neon_model/legacy_test.cc"
  # shellcheck disable=SC2086
  (cd "$SRC/out/lds" && a64 $SKF -o "$OUT/${t}_a64" "$src" && x64 -nostdlib++ $V3 -I"$MODEL" $SKF -o "$OUT/${t}_x64" "$src")
  run_a64 "$OUT/${t}_a64" > "$OUT/${t}_a64.txt"
  "$OUT/${t}_x64" > "$OUT/${t}_x64.txt"
  same "$t" "$OUT/${t}_a64.txt" "$OUT/${t}_x64.txt"
done

# bionic's sin and cos (patch 0032's vendored FreeBSD code) on AArch64 and x86-64
for arch in a64 x64; do
  for f in s_sin s_cos s_sincos k_sin k_cos k_rem_pio2; do
    if [ $arch = a64 ]; then T="--target=aarch64-linux-gnu --sysroot=$SYSROOT_ARM64"; else T="--target=x86_64-linux-gnu --sysroot=$X64SYS"; fi
    # shellcheck disable=SC2086
    "$LLVM/clang" $T -O2 -ffp-contract=off -fno-builtin -I"$MODEL/libm" -c "$MODEL/libm/lds_$f.c" -o "$OUT/msun_${arch}_$f.o"
    "$LLVM/llvm-objcopy" --redefine-sym lds_bsd_sin=bsd_sin --redefine-sym lds_bsd_cos=bsd_cos "$OUT/msun_${arch}_$f.o"
  done
done
"$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -fuse-ld=lld -O2 -ffp-contract=off -fno-builtin \
  -o "$OUT/dtrig_a64" "$HERE/libm/dtrig.c" "$OUT"/msun_a64_*.o -lm
"$LLVM/clang" --target=x86_64-linux-gnu --sysroot="$X64SYS" -fuse-ld=lld -O2 -ffp-contract=off -fno-builtin \
  -o "$OUT/dtrig_x64" "$HERE/libm/dtrig.c" "$OUT"/msun_x64_*.o -lm
run_a64 "$OUT/dtrig_a64" bsd > "$OUT/dtrig_a64.txt"
"$OUT/dtrig_x64" bsd > "$OUT/dtrig_x64.txt"
same "bionic sin/cos (20M inputs)" "$OUT/dtrig_a64.txt" "$OUT/dtrig_x64.txt"
echo "glibc against bionic: $("$OUT/dtrig_x64" host) vs $(cat "$OUT/dtrig_x64.txt")"

# encoders: libwebp (both built here) and libjpeg-turbo (out/lds's x86-64 libraries with their assembly)
W=$SRC/third_party/libwebp/src
mkdir -p "$OUT/webp_o_a64" "$OUT/webp_o_x64"
for s in "$W"/src/dsp/*.c "$W"/src/enc/*.c "$W"/src/utils/*.c "$W"/sharpyuv/*.c; do
  n=$(basename "$(dirname "$s")")_$(basename "$s" .c)
  flags="-msse2"
  case $s in *_sse41.c) flags="-msse4.1" ;; *_avx2.c) flags="-mavx2" ;; esac
  "$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -O2 -ffp-contract=off -I"$W" -I"$W/src" -c "$s" -o "$OUT/webp_o_a64/$n.o"
  # shellcheck disable=SC2086
  "$LLVM/clang" --target=x86_64-linux-gnu --sysroot="$X64SYS" -O2 -ffp-contract=off -DWEBP_HAVE_SSE2 -DWEBP_HAVE_SSE41 \
    $flags -I"$W" -I"$W/src" -c "$s" -o "$OUT/webp_o_x64/$n.o"
done
a64 -O2 -I"$W" -o "$OUT/webp_a64" "$HERE/encoders/webp_encode.cc" "$OUT"/webp_o_a64/*.o -lm -lpthread
x64 -O2 -I"$W" -o "$OUT/webp_x64" "$HERE/encoders/webp_encode.cc" "$OUT"/webp_o_x64/*.o -lm -lpthread
run_a64 "$OUT/webp_a64" > "$OUT/webp_a64.txt"
"$OUT/webp_x64" > "$OUT/webp_x64.txt"
same "WebP encodes" "$OUT/webp_a64.txt" "$OUT/webp_x64.txt"
J=$SRC/third_party/libjpeg_turbo
JX=$SRC/out/lds/obj/third_party/libjpeg_turbo
mkdir -p "$OUT/jpeg"
JF="--target=aarch64-linux-gnu --sysroot=$SYSROOT_ARM64 -O2 -ffp-contract=off -DMANGLE_JPEG_NAMES -DNO_GETENV -DNO_PUTENV -I$J/src -I$J"
L16="jcapistd jccolor jcdiffct jclossls jcmainct jcprepct jcsample jdapistd jdcolor jddiffct jdlossls jdmainct jdpostct jdsample jutils"
L12="$L16 jccoefct jcdctmgr jdcoefct jddctmgr jdmerge jfdctfst jfdctint jidctflt jidctfst jidctint jidctred jquant1 jquant2"
L8="$L12 jcapimin jchuff jcicc jcinit jclhuff jcmarker jcmaster jcomapi jcparam jcphuff jctrans jdapimin jdatadst jdatasrc jdhuff jdicc jdinput jdlhuff jdmarker jdmaster jdphuff jdtrans jerror jfdctflt jmemmgr jmemnobs jpeg_nbits"
# shellcheck disable=SC2086
for f in $L16; do "$LLVM/clang" $JF -DBITS_IN_JSAMPLE=16 -c "$J/src/$f.c" -o "$OUT/jpeg/b16_$f.o"; done
# shellcheck disable=SC2086
for f in $L12; do "$LLVM/clang" $JF -DBITS_IN_JSAMPLE=12 -c "$J/src/$f.c" -o "$OUT/jpeg/b12_$f.o"; done
# shellcheck disable=SC2086
for f in $L8; do "$LLVM/clang" $JF -DWITH_SIMD -DNEON_INTRINSICS -c "$J/src/$f.c" -o "$OUT/jpeg/b8_$f.o"; done
for f in jccolor-neon jcgray-neon jcphuff-neon jcsample-neon jdcolor-neon jdmerge-neon jdsample-neon jfdctfst-neon \
         jfdctint-neon jidctfst-neon jidctint-neon jidctred-neon jquanti-neon aarch64/jchuff-neon aarch64/jsimd; do
  # shellcheck disable=SC2086
  "$LLVM/clang" $JF -DWITH_SIMD -DNEON_INTRINSICS -I"$J/simd/arm" -I"$J/simd" -c "$J/simd/arm/$f.c" -o "$OUT/jpeg/simd_$(basename $f).o"
done
a64 -O2 -DMANGLE_JPEG_NAMES -I"$J/src" -I"$J" -o "$OUT/jpeg_a64" "$HERE/encoders/jpeg_encode.cc" "$OUT"/jpeg/*.o
x64 -O2 -DMANGLE_JPEG_NAMES -I"$J/src" -I"$J" -o "$OUT/jpeg_x64" "$HERE/encoders/jpeg_encode.cc" -Wl,--start-group \
  "$JX/libjpeg.a" "$JX/libjpeg12.a" "$JX/libjpeg16.a" "$JX/libsimd.a" "$JX/libsimd_asm.a" -Wl,--end-group
run_a64 "$OUT/jpeg_a64" > "$OUT/jpeg_a64.txt"
"$OUT/jpeg_x64" > "$OUT/jpeg_x64.txt"
same "JPEG encodes" "$OUT/jpeg_a64.txt" "$OUT/jpeg_x64.txt"

# WebAudio's AArch64 model (patch 0034): the intrinsics Blink's audio NEON code adds to Skia's model, and RustFFT's
# model (Rust, x86-64) against the compiler's NEON for AArch64 (C, the same inputs)
BA=$SRC/third_party/blink/renderer/platform/audio/cpu/lds_a64
a64 $CF -o "$OUT/audio_a64" "$HERE/neon_model/audio_intrinsics_test.cc"
x64 $CF -I"$BA" -I"$SRC" -o "$OUT/audio_x64" "$HERE/neon_model/audio_intrinsics_test.cc"
run_a64 "$OUT/audio_a64" > "$OUT/audio_a64.txt"
"$OUT/audio_x64" > "$OUT/audio_x64.txt"
same "WebAudio intrinsics" "$OUT/audio_a64.txt" "$OUT/audio_x64.txt"
mkdir -p "$OUT/rs"
cp "$HERE/neon_model/rustfft_model.rs" "$OUT/rs/"
cp "$SRC/third_party/rust/chromium_crates_io/vendor/rustfft-v6/src/lds_neon/lds_a64.rs" "$OUT/rs/"
(cd "$OUT/rs" && RUSTC_BOOTSTRAP=1 "$SRC/third_party/rust-toolchain/bin/rustc" --edition=2021 -O \
  -C linker="$LLVM/clang" -C link-arg=-fuse-ld=lld -o rustfft_x64 rustfft_model.rs)
"$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -fuse-ld=lld -O2 -ffp-contract=off \
  -o "$OUT/rustfft_a64" "$HERE/neon_model/rustfft_model_ref.c" -lm
run_a64 "$OUT/rustfft_a64" > "$OUT/rustfft_a64.txt"
"$OUT/rs/rustfft_x64" > "$OUT/rustfft_x64.txt"
same "RustFFT intrinsics" "$OUT/rustfft_a64.txt" "$OUT/rustfft_x64.txt"

# bionic's exp, log, pow, ... (patch 0035's vendored arm-optimized-routines and FreeBSD code): AArch64 built with
# bionic's flags, x86-64 with the source sets' (EXHAUSTIVE=1: unary float functions over every 2^32 input)
LM=$SK/src/opts/lds_a64/libm
mkdir -p "$OUT/lm"
for arch in a64 x64; do
  if [ $arch = a64 ]; then T="--target=aarch64-linux-gnu --sysroot=$SYSROOT_ARM64"; X=""; else T="--target=x86_64-linux-gnu --sysroot=$X64SYS"; X="-mfma"; fi
  for f in "$LM"/aor/lds_*.c; do
    # shellcheck disable=SC2086
    "$LLVM/clang" $T $X -O2 -ffp-contract=fast -fno-math-errno -Wno-everything -I"$LM/aor" -c "$f" -o "$OUT/lm/${arch}_$(basename "$f" .c).o"
  done
  for f in e_log10f e_hypot e_atan2 s_atan e_acosf; do
    # shellcheck disable=SC2086
    "$LLVM/clang" $T -O2 -ffp-contract=off -fno-builtin -Wno-everything -I"$LM" -c "$LM/lds_$f.c" -o "$OUT/lm/${arch}_bsd_$f.o"
  done
done
"$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -fuse-ld=lld -O2 -ffp-contract=off -fno-builtin \
  -o "$OUT/math_a64" "$HERE/libm/bionic_math.c" "$OUT"/lm/a64_*.o -lm
"$LLVM/clang" --target=x86_64-linux-gnu -fuse-ld=lld -O2 -ffp-contract=off -fno-builtin -DWITH_HOST \
  -o "$OUT/math_x64" "$HERE/libm/bionic_math.c" "$OUT"/lm/x64_*.o -lm
MODE=""; [ "${EXHAUSTIVE:-0}" = 1 ] && MODE=exhaustive
run_a64 "$OUT/math_a64" $MODE > "$OUT/math_a64.txt"
"$OUT/math_x64" $MODE > "$OUT/math_host.txt"
sed 's/ glibc_differs=.*//' "$OUT/math_host.txt" > "$OUT/math_x64.txt"
same "bionic exp, log, pow, log10f, acosf, hypot, atan2" "$OUT/math_a64.txt" "$OUT/math_x64.txt"
echo "glibc against bionic: $(tr '\n' ';' < "$OUT/math_host.txt")"

# optional: bionic's sinf/cosf/sincosf (arm-optimized-routines, Android's flags) over every float vs this host's glibc
if [ -n "${AOR_MATH:-}" ]; then
  AF="-O2 -ffp-contract=fast -fno-math-errno -DFLT_EVAL_METHOD=0 -DWANT_ERRNO=0 -DWANT_VMATH=0 -DHAVE_FAST_FMA=1 -fno-builtin -I$AOR_MATH -I$AOR_MATH/include"
  printf '#define TEST_SIG(...)\n#define TEST_ULP(...)\n#define TEST_ULP_NONNEAREST(...)\n#define TEST_INTERVAL(...)\n#define TEST_SYM_INTERVAL(...)\n#define TEST_INTERVAL2(...)\n#define TEST_DISABLE_FENV(...)\n' > "$OUT/test_defs.h"
  : > "$OUT/test_sig.h"
  for f in sinf cosf sincosf sincosf_data math_errf; do
    # shellcheck disable=SC2086
    "$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -I"$OUT" $AF -c "$AOR_MATH/$f.c" -o "$OUT/aor_$f.o"
    "$LLVM/llvm-objcopy" --redefine-sym sinf=aor_sinf --redefine-sym cosf=aor_cosf --redefine-sym sincosf=aor_sincosf "$OUT/aor_$f.o"
  done
  "$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -O2 -DSINF=aor_sinf -DCOSF=aor_cosf \
    -DSINCOSF=aor_sincosf -c "$HERE/libm/trig_hash.c" -o "$OUT/trig_hash_a64.o"
  "$LLVM/clang" --target=aarch64-linux-gnu --sysroot="$SYSROOT_ARM64" -fuse-ld=lld -o "$OUT/trig_a64" "$OUT"/aor_*.o "$OUT/trig_hash_a64.o" -lm
  "$LLVM/clang" --target=x86_64-linux-gnu -O2 -fno-builtin -o "$OUT/trig_glibc" "$HERE/libm/trig_hash.c" -lm
  run_a64 "$OUT/trig_a64" 7 > "$OUT/trig_a64.txt"
  "$OUT/trig_glibc" 7 > "$OUT/trig_glibc.txt"
  same "sinf, cosf, sincosf over 2^32 inputs (bionic AArch64 vs this host's glibc)" "$OUT/trig_a64.txt" "$OUT/trig_glibc.txt"
fi
echo "all checks agree"
