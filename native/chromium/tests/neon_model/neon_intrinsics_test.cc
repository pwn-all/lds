// Every NEON intrinsic of the LDS model (third_party/skia/src/opts/lds_a64/arm_neon.h, patch 0031) on
// edge values and pseudo-random inputs. Built twice from this one file: for AArch64 with the
// compiler's <arm_neon.h> (run under qemu-aarch64) and for x86-64 with the model in front
// (-I.../lds_a64). Prints "<intrinsic> <hash>" lines; the two outputs must be identical. With
// "exhaustive" it hashes FRECPE, FRSQRTE and FCVT (single -> half) over all 2^32 inputs.
//   neon_intrinsics_test [exhaustive|dump NAME]

#include <arm_neon.h>

#if !defined(__aarch64__)
// Helpers the test itself uses that Skia does not (so the model leaves them out): exact by definition.
typedef int16_t lds_test_s16x8 __attribute__((ext_vector_type(8)));
static inline int32x4_t vreinterpretq_s32_f32(float32x4_t v) { return __builtin_bit_cast(int32x4_t, v); }
static inline uint32x4_t vreinterpretq_u32_f32(float32x4_t v) { return __builtin_bit_cast(uint32x4_t, v); }
static inline uint32x4_t vreinterpretq_u32_s32(int32x4_t v) { return __builtin_bit_cast(uint32x4_t, v); }
static inline uint32x4_t vreinterpretq_u32_u8(uint8x16_t v) { return __builtin_bit_cast(uint32x4_t, v); }
static inline uint16x8_t vreinterpretq_u16_u8(uint8x16_t v) { return __builtin_bit_cast(uint16x8_t, v); }
static inline uint8x16_t vreinterpretq_u8_u16(uint16x8_t v) { return __builtin_bit_cast(uint8x16_t, v); }
static inline uint8x8_t vand_u8(uint8x8_t a, uint8x8_t b) { return a & b; }
static inline uint8x16_t vaddq_u8(uint8x16_t a, uint8x16_t b) { return a + b; }
static inline int16x8_t vdupq_n_s16(int16_t v) { return (int16x8_t)v; }
static inline uint32_t vgetq_lane_u32(uint32x4_t v, int i) { return v[i]; }
static inline uint16x4_t vrev64_u16(uint16x4_t v) { return __builtin_shufflevector(v, v, 3, 2, 1, 0); }
#define vshrq_n_u32(a, n) ((a) >> (n))
#endif

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace {

uint64_t g_state = 0x9e3779b97f4a7c15ull;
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
  void Add(const void* p, size_t n) {
    const uint8_t* b = static_cast<const uint8_t*>(p);
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 1099511628211ull;
  }
  template <typename T>
  void Add(const T& v) { Add(&v, sizeof(v)); }
};

const char* g_dump = nullptr;
void Dump3(const char* name, float32x4_t a, float32x4_t b, float32x4_t c, float32x4_t r) {
  if (!g_dump || std::strcmp(g_dump, name)) return;
  for (int i = 0; i < 4; i++) std::printf("%08x %08x %08x -> %08x\n", U(a[i]), U(b[i]), U(c[i]), U(r[i]));
}
template <typename T, typename R>
void Dump(const char* name, const T& in, const R& out) {
  if (!g_dump || std::strcmp(g_dump, name)) return;
  uint32_t a[4], b[4] = {};
  std::memcpy(a, &in, 16);
  std::memcpy(b, &out, sizeof(R) < 16 ? sizeof(R) : 16);
  for (size_t i = 0; i < 4; i++) std::printf("%08x -> %08x\n", a[i], b[i]);
}

// Float lanes: edge values first, then random bit patterns, then random values in [-8, 8].
std::vector<uint32_t> FloatInputs(int random) {
  std::vector<uint32_t> v = {
      0x00000000, 0x80000000, 0x00000001, 0x80000001, 0x001fffff, 0x00200000, 0x00200001, 0x003fffff,
      0x00400000, 0x007fffff, 0x807fffff, 0x00800000, 0x80800000, 0x3f800000, 0xbf800000, 0x3f7fffff,
      0x3f800001, 0x40000000, 0x40400000, 0x40490fdb, 0x3eaaaaab, 0x3f000000, 0x7f7fffff, 0xff7fffff,
      0x7e800000, 0x7e7fffff, 0x7f000000, 0x7f800000, 0xff800000, 0x7fc00000, 0xffc00000, 0x7f800001,
      0xff800001, 0x7fa00000, 0x7fffffff, 0x477fe000, 0x477fefff, 0x477ff000, 0x477fffff, 0x38800000,
      0x387fffff, 0x33000000, 0x33000001, 0x32ffffff, 0x4b000000, 0x4b000001, 0x4f000000, 0x4effffff,
      0xcf000000, 0xcf000001, 0x4f800000, 0x4f7fffff, 0x3f000001, 0x3fc00000, 0xbf000000, 0xbfc00000,
      0x40200000, 0x40600000, 0x437f0000, 0x437f8000, 0x3b808081, 0x3c010204,
  };
  for (int i = 0; i < random; i++) v.push_back(Rand());
  for (int i = 0; i < random; i++) v.push_back(U((static_cast<int32_t>(Rand()) / 268435456.0f)));
  return v;
}

template <typename Fn>
void Unary(const char* name, const std::vector<uint32_t>& in, Fn fn) {
  Hash h;
  for (size_t i = 0; i + 4 <= in.size(); i += 4) {
    float32x4_t a = {F(in[i]), F(in[i + 1]), F(in[i + 2]), F(in[i + 3])};
    auto r = fn(a);
    h.Add(r);
    Dump(name, a, r);
  }
  std::printf("%s %016llx\n", name, static_cast<unsigned long long>(h.h));
}

template <typename Fn>
void Binary(const char* name, const std::vector<uint32_t>& in, Fn fn) {
  Hash h;
  const size_t n = in.size();
  for (size_t i = 0; i < 62; i++) {  // every pair of edge values
    for (size_t j = 0; j + 4 <= 62; j += 4) {
      float32x4_t a = {F(in[i]), F(in[i]), F(in[i]), F(in[i])};
      float32x4_t b = {F(in[j]), F(in[j + 1]), F(in[j + 2]), F(in[j + 3])};
      auto r = fn(a, b);
      h.Add(r);
      Dump3(name, a, b, b, r);
    }
  }
  for (size_t i = 0; i + 4 <= n; i += 4) {
    float32x4_t a = {F(in[i]), F(in[i + 1]), F(in[i + 2]), F(in[i + 3])};
    float32x4_t b = {F(in[n - 1 - i]), F(in[(i * 7 + 1) % n]), F(in[(i * 13 + 2) % n]), F(Rand())};
    auto r = fn(a, b);
    h.Add(r);
    Dump3(name, a, b, b, r);
  }
  std::printf("%s %016llx\n", name, static_cast<unsigned long long>(h.h));
}

template <typename Fn>
void Ternary(const char* name, const std::vector<uint32_t>& in, Fn fn) {
  Hash h;
  const size_t n = in.size();
  for (size_t i = 0; i < 62; i++) {
    for (size_t j = 0; j < 62; j++) {
      for (size_t k = 0; k + 4 <= 62; k += 4) {
        float32x4_t a = {F(in[i]), F(in[i]), F(in[i]), F(in[i])};
        float32x4_t b = {F(in[j]), F(in[j]), F(in[j]), F(in[j])};
        float32x4_t c = {F(in[k]), F(in[k + 1]), F(in[k + 2]), F(in[k + 3])};
        auto r = fn(a, b, c);
        h.Add(r);
        Dump3(name, a, b, c, r);
      }
    }
  }
  for (size_t i = 0; i + 4 <= n; i += 4) {
    float32x4_t a = {F(in[i]), F(in[i + 1]), F(in[i + 2]), F(in[i + 3])};
    float32x4_t b = {F(in[(i * 5 + 3) % n]), F(in[(i * 7 + 1) % n]), F(Rand()), F(in[(i * 11) % n])};
    float32x4_t c = {F(in[(i * 3 + 1) % n]), F(Rand()), F(in[(i * 13 + 2) % n]), F(in[n - 1 - i])};
    auto r = fn(a, b, c);
    h.Add(r);
    Dump3(name, a, b, c, r);
    // near-cancellation: c = -a/b, exercised for both step functions and fused add
    float32x4_t d = {F(in[i]) * 0.75f, -3.0f / F(in[(i * 5 + 3) % n] | 1), 2.0f, F(Rand())};
    h.Add(fn(d, b, c));
    Dump3(name, d, b, c, fn(d, b, c));
  }
  std::printf("%s %016llx\n", name, static_cast<unsigned long long>(h.h));
}

template <typename V>
V RandVec() {
  V v;
  uint8_t* b = reinterpret_cast<uint8_t*>(&v);
  for (size_t i = 0; i < sizeof(V); i++) b[i] = static_cast<uint8_t>(Rand() >> 7);
  return v;
}
template <typename V>
V EdgeVec(int k) {  // all-zero, all-ones, alternating extremes
  V v;
  uint8_t* b = reinterpret_cast<uint8_t*>(&v);
  for (size_t i = 0; i < sizeof(V); i++) b[i] = k == 0 ? 0 : k == 1 ? 0xff : (i & 1 ? 0x80 : 0x7f);
  return v;
}
template <typename V, typename Fn>
void Int(const char* name, Fn fn, int rounds = 20000) {
  Hash h;
  for (int k = 0; k < 3; k++) h.Add(fn(EdgeVec<V>(k), EdgeVec<V>((k + 1) % 3)));
  for (int i = 0; i < rounds; i++) h.Add(fn(RandVec<V>(), RandVec<V>()));
  std::printf("%s %016llx\n", name, static_cast<unsigned long long>(h.h));
}

void Exhaustive() {
  const char* names[] = {"vrecpeq_f32", "vrsqrteq_f32", "vcvt_f16_f32"};
  for (int op = 0; op < 3; op++) {
    Hash h;
    for (uint64_t x = 0; x < (1ull << 32); x += 4) {
      float32x4_t a = {F(static_cast<uint32_t>(x)), F(static_cast<uint32_t>(x + 1)),
                       F(static_cast<uint32_t>(x + 2)), F(static_cast<uint32_t>(x + 3))};
      if (op == 0) h.Add(vrecpeq_f32(a));
      if (op == 1) h.Add(vrsqrteq_f32(a));
      if (op == 2) h.Add(vcvt_f16_f32(a));
      if ((x & ((1ull << 28) - 1)) == (1ull << 28) - 4) {
        std::printf("%s %llx %016llx\n", names[op], static_cast<unsigned long long>(x >> 28),
                    static_cast<unsigned long long>(h.h));
        std::fflush(stdout);
      }
    }
  }
}

}  // namespace

int main(int argc, char** argv) {
  if (argc > 1 && !std::strcmp(argv[1], "exhaustive")) {
    Exhaustive();
    return 0;
  }
  if (argc > 2 && !std::strcmp(argv[1], "dump")) g_dump = argv[2];
  const std::vector<uint32_t> in = FloatInputs(200000);

  Unary("vrecpeq_f32", in, [](float32x4_t a) { return vrecpeq_f32(a); });
  Unary("vrsqrteq_f32", in, [](float32x4_t a) { return vrsqrteq_f32(a); });
  Unary("vabsq_f32", in, [](float32x4_t a) { return vabsq_f32(a); });
  Unary("vrndmq_f32", in, [](float32x4_t a) { return vrndmq_f32(a); });
  Unary("vrndpq_f32", in, [](float32x4_t a) { return vrndpq_f32(a); });
  Unary("vsqrtq_f32", in, [](float32x4_t a) { return vsqrtq_f32(a); });
  Unary("vrndns_f32", in, [](float32x4_t a) {
    float32x4_t r = {vrndns_f32(a[0]), vrndns_f32(a[1]), vrndns_f32(a[2]), vrndns_f32(a[3])};
    return r;
  });
  Unary("vcvtnq_s32_f32", in, [](float32x4_t a) { return vcvtnq_s32_f32(a); });
  Unary("vcvtnq_u32_f32", in, [](float32x4_t a) { return vcvtnq_u32_f32(a); });
  Unary("vcvtq_s32_f32", in, [](float32x4_t a) { return vcvtq_s32_f32(a); });
  Unary("vcvtq_u32_f32", in, [](float32x4_t a) { return vcvtq_u32_f32(a); });
  Unary("vcvt_f16_f32", in, [](float32x4_t a) { return vcvt_f16_f32(a); });
  Unary("vcvtq_f32_s32", in, [](float32x4_t a) { return vcvtq_f32_s32(vreinterpretq_s32_f32(a)); });
  Unary("vcvtq_f32_u32", in, [](float32x4_t a) { return vcvtq_f32_u32(vreinterpretq_u32_f32(a)); });
  {
    Hash h;
    for (uint32_t x = 0; x < 65536; x += 4) {
      uint16_t b[4] = {static_cast<uint16_t>(x), static_cast<uint16_t>(x + 1), static_cast<uint16_t>(x + 2),
                       static_cast<uint16_t>(x + 3)};
      float16x4_t v;
      std::memcpy(&v, b, 8);
      h.Add(vcvt_f32_f16(v));
    }
    std::printf("vcvt_f32_f16 %016llx\n", static_cast<unsigned long long>(h.h));
  }
  Binary("vminq_f32", in, [](float32x4_t a, float32x4_t b) { return vminq_f32(a, b); });
  Binary("vmaxq_f32", in, [](float32x4_t a, float32x4_t b) { return vmaxq_f32(a, b); });
  Binary("vrecpsq_f32", in, [](float32x4_t a, float32x4_t b) { return vrecpsq_f32(a, b); });
  Binary("vrsqrtsq_f32", in, [](float32x4_t a, float32x4_t b) { return vrsqrtsq_f32(a, b); });
  Binary("vbslq_f32", in, [](float32x4_t a, float32x4_t b) {
    return vbslq_f32(vreinterpretq_u32_f32(b), a, vrecpeq_f32(b));
  });
  Ternary("vfmaq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t c) { return vfmaq_f32(a, b, c); });
  Ternary("vfmsq_f32", in, [](float32x4_t a, float32x4_t b, float32x4_t c) { return vfmsq_f32(a, b, c); });
  // The estimate-and-step idioms of SkRasterPipeline_opts.h. Their plain multiplies are compiled
  // code on both sides: which NaN a multiply of two NaNs returns is the compiler's operand order,
  // so a NaN result counts as just NaN here.
  auto canon = [](float32x4_t r) {
    for (int i = 0; i < 4; i++) {
      if (r[i] != r[i]) r[i] = F(0x7fc00000);
    }
    return r;
  };
  Unary("rcp_precise", in, [&](float32x4_t v) {
    auto e = vrecpeq_f32(v);
    e = vrecpsq_f32(v, e) * e;
    return canon(vrecpsq_f32(v, e) * e);
  });
  Unary("rsqrt_approx", in, [&](float32x4_t v) {
    auto e = vrsqrteq_f32(v);
    return canon(vrsqrtsq_f32(v, e * e) * e);
  });

  Int<int32x4_t>("vminq_s32", [](int32x4_t a, int32x4_t b) { return vminq_s32(a, b); });
  Int<int32x4_t>("vmaxq_s32", [](int32x4_t a, int32x4_t b) { return vmaxq_s32(a, b); });
  Int<uint32x4_t>("vminq_u32", [](uint32x4_t a, uint32x4_t b) { return vminq_u32(a, b); });
  Int<uint32x4_t>("vmaxq_u32", [](uint32x4_t a, uint32x4_t b) { return vmaxq_u32(a, b); });
  Int<uint16x8_t>("vminq_u16", [](uint16x8_t a, uint16x8_t b) { return vminq_u16(a, b); });
  Int<uint16x8_t>("vmaxq_u16", [](uint16x8_t a, uint16x8_t b) { return vmaxq_u16(a, b); });
  Int<int32x4_t>("vabsq_s32", [](int32x4_t a, int32x4_t) { return vabsq_s32(a); });
  Int<int32x4_t>("vbslq_s32", [](int32x4_t a, int32x4_t b) { return vbslq_s32(vreinterpretq_u32_s32(a), b, a); });
  Int<uint32x4_t>("vminvq_u32", [](uint32x4_t a, uint32x4_t) { return vminvq_u32(a); });
  Int<uint32x4_t>("vmaxvq_u32", [](uint32x4_t a, uint32x4_t) { return vmaxvq_u32(a); });
  Int<int16x8_t>("vqrdmulhq_s16", [](int16x8_t a, int16x8_t b) { return vqrdmulhq_s16(a, b); });
  {
    Hash h;
    int16x8_t a = vdupq_n_s16(-32768);
    h.Add(vqrdmulhq_s16(a, a));
    std::printf("vqrdmulhq_s16_min %016llx\n", static_cast<unsigned long long>(h.h));
  }
  Int<uint16x8_t>("vrshrq_n_u16", [](uint16x8_t a, uint16x8_t) { return vrshrq_n_u16(a, 8); });
  Int<uint16x8_t>("vrsraq_n_u16", [](uint16x8_t a, uint16x8_t b) { return vrsraq_n_u16(a, b, 8); });
  Int<uint16x8_t>("vraddhn_u16", [](uint16x8_t a, uint16x8_t b) { return vraddhn_u16(a, b); });
  Int<uint8x8_t>("vqadd_u8", [](uint8x8_t a, uint8x8_t b) { return vqadd_u8(a, b); });
  Int<uint8x8_t>("vmull_u8", [](uint8x8_t a, uint8x8_t b) { return vmull_u8(a, b); });
  Int<uint8x8_t>("vmvn_u8", [](uint8x8_t a, uint8x8_t) { return vmvn_u8(a); });
  Int<uint8x8_t>("vtbl1_u8", [](uint8x8_t a, uint8x8_t b) { return vtbl1_u8(a, vand_u8(b, vdup_n_u8(15))); });
  Int<uint8x8_t>("vmovl_u8", [](uint8x8_t a, uint8x8_t) { return vmovl_u8(a); });
  Int<uint16x4_t>("vmovl_u16", [](uint16x4_t a, uint16x4_t) { return vmovl_u16(a); });
  Int<uint16x8_t>("vaddw_u8", [](uint16x8_t a, uint16x8_t b) { return vaddw_u8(a, vget_low_u8(vreinterpretq_u8_u16(b))); });
  Int<uint16x8_t>("vsubw_u8", [](uint16x8_t a, uint16x8_t b) { return vsubw_u8(a, vget_high_u8(vreinterpretq_u8_u16(b))); });
  Int<uint16x8_t>("vshrn_n_u16", [](uint16x8_t a, uint16x8_t) { return vshrn_n_u16(a, 8); });
  Int<uint16x4_t>("vshr_n_u16", [](uint16x4_t a, uint16x4_t) { return vshr_n_u16(a, 8); });
  Int<uint16x8_t>("vqmovn_u16", [](uint16x8_t a, uint16x8_t) { return vqmovn_u16(a); });
  Int<uint32x4_t>("vqmovn_u32", [](uint32x4_t a, uint32x4_t b) { return vqmovn_u32(b[0] & 1 ? vshrq_n_u32(a, 15) : vshrq_n_u32(a, 3)); });
  Int<uint16x4_t>("vmla_u16", [](uint16x4_t a, uint16x4_t b) { return vmla_u16(a, b, vrev64_u16(b)); });
  Int<uint16x4_t>("vmul_u16", [](uint16x4_t a, uint16x4_t b) { return vmul_u16(a, b); });
  Int<uint16x4_t>("vsub_u16", [](uint16x4_t a, uint16x4_t b) { return vsub_u16(a, b); });
  Int<uint8x8_t>("vsub_u8", [](uint8x8_t a, uint8x8_t b) { return vsub_u8(a, b); });
  Int<uint8x16_t>("lanes", [](uint8x16_t a, uint8x16_t b) {
    uint64_t c;
    std::memcpy(&c, &b, 8);
    uint32x2_t w = vset_lane_u32(vgetq_lane_u32(vreinterpretq_u32_u8(a), 2), vdup_n_u32(c >> 3), 1);
    uint32_t lane;
    vst1_lane_u32(&lane, w, 1);
    uint16x8_t r = vcombine_u16(vget_low_u16(vreinterpretq_u16_u8(a)), vcreate_u16(c));
    uint8x16_t s = vcombine_u8(vget_high_u8(a), vreinterpret_u8_u32(w));
    return vaddq_u8(vreinterpretq_u8_u16(r), vaddq_u8(s, vcombine_u8(vcreate_u8(c), vdup_n_u8(lane & 0xff))));
  });
  {
    Hash h;
    uint8_t buf[64];
    uint16_t buf16[32];
    float buff[16];
    for (int i = 0; i < 2000; i++) {
      for (auto& b : buf) b = static_cast<uint8_t>(Rand());
      for (auto& b : buf16) b = static_cast<uint16_t>(Rand());
      for (auto& b : buff) b = F(Rand());
      uint8_t out[64] = {};
      uint16_t out16[32] = {};
      float outf[16] = {};
      h.Add(vld1_u8(buf));
      h.Add(vld1q_u8(buf));
      vst1_u8(out, vld2_u8(buf).val[1]);
      h.Add(vld3_u8(buf).val[2]);
      vst4_u8(out + 8, vld4_u8(buf));
      h.Add(vld2q_u8(buf).val[0]);
      h.Add(vld3q_u8(buf).val[1]);
      vst4q_u8(out, vld4q_u8(buf));
      vst2_u8(out + 32, vld2_u8(buf + 16));
      vst2_u16(out16, vld2_u16(buf16));
      vst4_u16(out16 + 8, vld4_u16(buf16 + 8));
      vst4q_f32(outf, vld4q_f32(buff));
      h.Add(out);
      h.Add(out16);
      h.Add(outf);
      h.Add(vdup_n_u8(buf[0]));
      h.Add(vmov_n_u8(buf[1]));
      h.Add(vdupq_n_u8(buf[2]));
      h.Add(vdup_n_u16(buf16[0]));
      h.Add(vmov_n_u16(buf16[1]));
      h.Add(vdupq_n_u16(buf16[2]));
      h.Add(vreinterpret_u32_u8(vld1_u8(buf + 3)));
    }
    std::printf("loads_stores %016llx\n", static_cast<unsigned long long>(h.h));
  }
  return 0;
}
