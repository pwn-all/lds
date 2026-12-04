// Every NEON intrinsic the WebAudio model adds (third_party/blink/renderer/platform/audio/cpu/lds_a64/arm_neon.h,
// patch 0034) to Skia's (patch 0031, neon_intrinsics_test.cc), on edge values and pseudo-random inputs. Built twice:
// for AArch64 with the compiler's <arm_neon.h> and -ffp-contract=off, as Chromium compiles WebAudio's NEON code
// (run under qemu-aarch64), and for x86-64 with the model in front (-I.../audio/cpu/lds_a64). Prints
// "<intrinsic> <hash>" lines; the two outputs must be identical.

#include <arm_neon.h>

#if !defined(__aarch64__)
// Reinterpretations the test itself uses and WebAudio does not (so the model leaves them out): exact by definition.
static inline uint32x4_t vreinterpretq_u32_f32(float32x4_t v) { return __builtin_bit_cast(uint32x4_t, v); }
static inline int32x4_t vreinterpretq_s32_f32(float32x4_t v) { return __builtin_bit_cast(int32x4_t, v); }
static inline uint32x4_t vreinterpretq_u32_s32(int32x4_t v) { return __builtin_bit_cast(uint32x4_t, v); }
#endif

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

namespace {

uint64_t g_state = 0x243f6a8885a308d3ull;
uint32_t Rand() {  // xorshift64*, the same sequence on both builds
  g_state ^= g_state >> 12;
  g_state ^= g_state << 25;
  g_state ^= g_state >> 27;
  return static_cast<uint32_t>((g_state * 0x2545f4914f6cdd1dull) >> 32);
}
float F(uint32_t u) {
  float f;
  std::memcpy(&f, &u, 4);
  return f;
}
uint32_t U(float f) {
  uint32_t u;
  std::memcpy(&u, &f, 4);
  return u;
}

struct Hash {
  uint64_t h = 1469598103934665603ull;
  template <typename T>
  void Add(const T& v) {
    uint8_t b[sizeof(T)];
    std::memcpy(b, &v, sizeof(T));
    for (uint8_t x : b) h = (h ^ x) * 1099511628211ull;
  }
  void Print(const char* name) const { std::printf("%s %016llx\n", name, static_cast<unsigned long long>(h)); }
};

// Edge values (zeros, denormals, infinities, quiet and signalling NaNs of both signs, rounding boundaries), random
// bit patterns and random values in [-8, 8).
std::vector<uint32_t> Inputs() {
  std::vector<uint32_t> v = {
      0x00000000, 0x80000000, 0x00000001, 0x80000001, 0x007fffff, 0x807fffff, 0x00800000, 0x80800000,
      0x3f800000, 0xbf800000, 0x3f7fffff, 0x3f800001, 0x40000000, 0x7f7fffff, 0xff7fffff, 0x7f800000,
      0xff800000, 0x7fc00000, 0xffc00000, 0x7f800001, 0xff800001, 0x7fa00000, 0xffa00000, 0x7fffffff,
      0x4b000000, 0x4f000000, 0xcf000000, 0x4f800000, 0x3f000000, 0xbf000000, 0x33800000, 0x0c000000,
  };
  for (int i = 0; i < 4000; i++) v.push_back(Rand());
  for (int i = 0; i < 4000; i++) v.push_back(U(static_cast<int32_t>(Rand()) / 268435456.0f));
  return v;
}

float32x4_t Vec(const std::vector<uint32_t>& in, size_t i) {
  const size_t n = in.size();
  float32x4_t r = {F(in[i % n]), F(in[(i + 1) % n]), F(in[(i + 2) % n]), F(in[(i + 3) % n])};
  return r;
}

// One NaN per lane at most: which of two NaN operands FADD or FMUL returns is the order clang gives the
// commutative operation's operands, which the compiled code decides on the device too (native/chromium/README.md).
void OneNaN(float32x4_t& a, float32x4_t& b, float32x4_t& c) {
  for (int i = 0; i < 4; i++) {
    const int nans = (a[i] != a[i]) + (b[i] != b[i]) + (c[i] != c[i]);
    if (nans > 1) {
      if (a[i] != a[i]) {
        b[i] = b[i] != b[i] ? 1.5f : b[i];
        c[i] = c[i] != c[i] ? -2.0f : c[i];
      } else {
        c[i] = -2.0f;
      }
    }
  }
}

// a and b over every pair of edge values and then the random ones; c the third operand.
template <typename Fn>
void Lanes(const char* name, const std::vector<uint32_t>& in, Fn fn, bool one_nan = false) {
  Hash h;
  auto run = [&](float32x4_t a, float32x4_t b, float32x4_t c) {
    if (one_nan) {
      OneNaN(a, b, c);
    }
    h.Add(fn(a, b, c));
  };
  for (size_t i = 0; i < 32; i++) {
    for (size_t j = 0; j < 32; j += 4) {
      float32x4_t a = {F(in[i]), F(in[i]), F(in[i]), F(in[i])};
      run(a, Vec(in, j), Vec(in, 31 - j));
    }
  }
  for (size_t i = 32; i + 4 <= in.size(); i += 4) {
    run(Vec(in, i), Vec(in, i * 7 + 1), Vec(in, i * 13 + 2));
  }
  h.Print(name);
}

}  // namespace

int main() {
  const std::vector<uint32_t> in = Inputs();
  Lanes("vaddq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vaddq_f32(a, b); }, true);
  Lanes("vsubq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vsubq_f32(a, b); }, true);
  Lanes("vmulq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vmulq_f32(a, b); }, true);
  Lanes("vmulq_n_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vmulq_n_f32(a, b[1] != b[1] ? 3.0f : b[1]); });
  Lanes("vmlaq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t c) { return vmlaq_f32(a, b, c); }, true);
  Lanes("vmlsq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t c) { return vmlsq_f32(a, b, c); }, true);
  Lanes("vadd_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) {
    return vadd_f32(vget_low_f32(a), vget_high_f32(b));
  }, true);
  Lanes("vmax_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) {
    return vmax_f32(vget_high_f32(a), vget_low_f32(b));
  });
  Lanes("vcltq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vcltq_f32(a, b); });
  Lanes("vcgtq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vcgtq_f32(a, b); });
  Lanes("vcgeq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vcgeq_f32(a, b); });
  Lanes("vceqq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t) { return vceqq_f32(a, b); });
  // integer and bit lanes on the same bits
  auto u = [](float32x4_t v) { return vreinterpretq_u32_f32(v); };
  auto s = [](float32x4_t v) { return vreinterpretq_s32_f32(v); };
  Lanes("vcgeq_s32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vcgeq_s32(s(a), s(b)); });
  Lanes("vaddq_s32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vaddq_s32(s(a), s(b)); });
  Lanes("vsubq_s32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vsubq_s32(s(a), s(b)); });
  Lanes("vaddq_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vaddq_u32(u(a), u(b)); });
  Lanes("vandq_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vandq_u32(u(a), u(b)); });
  Lanes("vandq_s32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vandq_s32(s(a), s(b)); });
  Lanes("vorrq_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vorrq_u32(u(a), u(b)); });
  Lanes("vbicq_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) { return vbicq_u32(u(a), u(b)); });
  Lanes("vreinterpretq_s32_u32", in, [&](float32x4_t a, float32x4_t, float32x4_t) {
    return vreinterpretq_s32_u32(u(a));
  });
  Lanes("vand_vbic_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) {
    return vbic_u32(vand_u32(vget_low_u32(u(a)), vget_high_u32(u(b))), vget_high_u32(u(a)));
  });
  Lanes("vpmin_u32", in, [&](float32x4_t a, float32x4_t b, float32x4_t) {
    const uint32x2_t r = vpmin_u32(vget_low_u32(u(a)), vget_high_u32(u(b)));
    return vget_lane_u32(r, 0) ^ (vget_lane_u32(r, 1) * 3u);
  });
  Lanes("vld1q_vst1q", in, [](float32x4_t a, float32x4_t, float32x4_t) {
    float buf[6] = {};
    std::memcpy(buf + 1, &a, 16);  // unaligned
    const float32x4_t r = vld1q_f32(buf + 1);
    float out[5] = {};
    vst1q_f32(out + 1, r);
    vst1_f32(out, vget_high_f32(r));
    uint32_t w[5];
    vst1q_u32(w + 1, vreinterpretq_u32_f32(r));
    int32_t z[4];
    vst1q_s32(z, vreinterpretq_s32_f32(r));
    uint32_t sum = 0;
    for (int i = 0; i < 5; i++) sum = sum * 31u + U(out[i]) + w[i % 4 + 1];
    for (int i = 0; i < 4; i++) sum = sum * 7u + static_cast<uint32_t>(z[i]);
    return sum;
  });
  Lanes("vdupq_n", in, [](float32x4_t a, float32x4_t b, float32x4_t) {
    const uint32x4_t r = vaddq_u32(vreinterpretq_u32_f32(vdupq_n_f32(a[2])),
                                   vaddq_u32(vdupq_n_u32(U(b[0])), vreinterpretq_u32_s32(vdupq_n_s32(-5))));
    return r;
  });
  return 0;
}
