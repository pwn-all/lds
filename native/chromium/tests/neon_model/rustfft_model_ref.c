// rustfft_model.rs for AArch64 with the compiler's <arm_neon.h>: the same inputs (generator, edge values, one NaN
// per lane), the same intrinsics, the same "<intrinsic> <hash>" lines.
#include <arm_neon.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint64_t st = 0x243f6a8885a308d3ull;
static uint32_t rnd(void) {
  st ^= st >> 12;
  st ^= st << 25;
  st ^= st >> 27;
  return (uint32_t)((st * 0x2545f4914f6cdd1dull) >> 32);
}
static uint64_t rnd64(void) {
  uint64_t hi = rnd();
  uint64_t lo = rnd();
  return (hi << 32) | lo;
}
static float f32b(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }
static double f64b(uint64_t u) { double d; memcpy(&d, &u, 8); return d; }

static uint64_t h;
static void add(const void* p, size_t n) {
  const uint8_t* b = p;
  for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 1099511628211ull;
}

static const uint32_t F32_EDGE[24] = {
    0x00000000, 0x80000000, 0x00000001, 0x80000001, 0x007fffff, 0x00800000, 0x3f800000, 0xbf800000, 0x3f7fffff,
    0x7f7fffff, 0xff7fffff, 0x7f800000, 0xff800000, 0x7fc00000, 0xffc00000, 0x7f800001, 0xff800001, 0x7fa00000,
    0x3f000000, 0x33800000, 0x4b000000, 0x0c000000, 0x40490fdb, 0xc0490fdb};
static const uint64_t F64_EDGE[20] = {
    0, 0x8000000000000000ull, 1, 0x8000000000000001ull, 0x000fffffffffffffull, 0x0010000000000000ull,
    0x3ff0000000000000ull, 0xbff0000000000000ull, 0x7fefffffffffffffull, 0x7ff0000000000000ull,
    0xfff0000000000000ull, 0x7ff8000000000000ull, 0xfff8000000000000ull, 0x7ff0000000000001ull,
    0xfff4000000000000ull, 0x3fe0000000000000ull, 0x3ca0000000000000ull, 0x4330000000000000ull,
    0x400921fb54442d18ull, 0x3fe6a09e667f3bcdull};

#define N32 (24 + 6000)
#define N64 (20 + 6000)
static float v32[N32];
static double v64[N64];
#define T32 (24 * 24 + N32 / 4)
#define T64 (20 * 20 + N64 / 2)
static float32x4_t t32[T32][3];
static float64x2_t t64[T64][3];

static void one_nan32(float* x, int n) {
  int nans = 0;
  for (int i = 0; i < n; i++) nans += isnan(x[i]) != 0;
  if (nans <= 1) return;
  int first = 1;
  for (int i = 0; i < n; i++) {
    if (isnan(x[i])) {
      if (!first) x[i] = 1.5f;
      first = 0;
    }
  }
}
static void one_nan64(double* x, int n) {
  int nans = 0;
  for (int i = 0; i < n; i++) nans += isnan(x[i]) != 0;
  if (nans <= 1) return;
  int first = 1;
  for (int i = 0; i < n; i++) {
    if (isnan(x[i])) {
      if (!first) x[i] = 1.5;
      first = 0;
    }
  }
}
static float32x4_t q32(size_t i) {
  float32x4_t r = {v32[i % N32], v32[(i * 7 + 1) % N32], v32[(i * 13 + 2) % N32], v32[(i * 3 + 3) % N32]};
  return r;
}
static float64x2_t q64(size_t i) {
  float64x2_t r = {v64[i % N64], v64[(i * 11 + 5) % N64]};
  return r;
}

static void setup(void) {
  for (int i = 0; i < 24; i++) v32[i] = f32b(F32_EDGE[i]);
  for (int i = 0; i < 3000; i++) v32[24 + i] = f32b(rnd());
  for (int i = 0; i < 3000; i++) v32[3024 + i] = (float)(int32_t)rnd() / 268435456.0f;
  for (int i = 0; i < 20; i++) v64[i] = f64b(F64_EDGE[i]);
  for (int i = 0; i < 3000; i++) v64[20 + i] = f64b(rnd64());
  for (int i = 0; i < 3000; i++) v64[3020 + i] = (double)(int64_t)rnd64() / 1152921504606846976.0;
  int k = 0;
  for (int i = 0; i < 24; i++) {
    for (int j = 0; j < 24; j++, k++) {
      float32x4_t a = {v32[i], v32[i], v32[i], v32[i]};
      float32x4_t b = {v32[j], v32[(j + 5) % 24], v32[(j + 9) % 24], v32[i]};
      float32x4_t c = {v32[(i + j) % 24], v32[j], v32[(i * j) % 24], v32[(j + 1) % 24]};
      t32[k][0] = a, t32[k][1] = b, t32[k][2] = c;
    }
  }
  for (size_t i = 0; i < N32 / 4; i++, k++) {
    t32[k][0] = q32(i * 4), t32[k][1] = q32(i * 5 + 17), t32[k][2] = q32(i * 9 + 31);
  }
  for (k = 0; k < T32; k++) {
    for (int l = 0; l < 4; l++) {
      float x[3] = {t32[k][0][l], t32[k][1][l], t32[k][2][l]};
      one_nan32(x, 3);
      t32[k][0][l] = x[0], t32[k][1][l] = x[1], t32[k][2][l] = x[2];
    }
  }
  k = 0;
  for (int i = 0; i < 20; i++) {
    for (int j = 0; j < 20; j++, k++) {
      float64x2_t a = {v64[i], v64[i]};
      float64x2_t b = {v64[j], v64[(j + 7) % 20]};
      float64x2_t c = {v64[(i + j) % 20], v64[(i * j + 3) % 20]};
      t64[k][0] = a, t64[k][1] = b, t64[k][2] = c;
    }
  }
  for (size_t i = 0; i < N64 / 2; i++, k++) {
    t64[k][0] = q64(i * 2), t64[k][1] = q64(i * 3 + 13), t64[k][2] = q64(i * 7 + 29);
  }
  for (k = 0; k < T64; k++) {
    for (int l = 0; l < 2; l++) {
      double x[4] = {t64[k][0][l], t64[k][1][l], t64[k][2][0], t64[k][2][1]};
      one_nan64(x, 4);
      t64[k][0][l] = x[0], t64[k][1][l] = x[1], t64[k][2][0] = x[2], t64[k][2][1] = x[3];
    }
  }
}

#define RUN32(name, expr)                                    \
  do {                                                       \
    h = 1469598103934665603ull;                              \
    for (int k = 0; k < T32; k++) {                          \
      float32x4_t a = t32[k][0], b = t32[k][1], c = t32[k][2]; \
      (void)a, (void)b, (void)c;                             \
      __typeof__(expr) r = (expr);                           \
      add(&r, sizeof(r));                                    \
    }                                                        \
    printf("%s %016llx\n", name, (unsigned long long)h);     \
  } while (0)
#define RUN64(name, expr)                                    \
  do {                                                       \
    h = 1469598103934665603ull;                              \
    for (int k = 0; k < T64; k++) {                          \
      float64x2_t a = t64[k][0], b = t64[k][1], c = t64[k][2]; \
      (void)a, (void)b, (void)c;                             \
      __typeof__(expr) r = (expr);                           \
      add(&r, sizeof(r));                                    \
    }                                                        \
    printf("%s %016llx\n", name, (unsigned long long)h);     \
  } while (0)

static float32x4_t ld_st(float32x4_t a) {
  float buf[7] = {0};
  vst1q_f32(buf + 1, a);
  vst1_f32(buf + 5, vld1_f32(buf + 2));
  return vld1q_f32(buf + 3);
}
static uint64x2_t lane_dup(float32x4_t a, float32x4_t b) {
  uint64x2_t src = vreinterpretq_u64_f32(a);
  uint64_t x = vgetq_lane_u64(vreinterpretq_u64_f32(b), 1);
  uint64x2_t lane = vld1q_lane_u64(&x, src, 0);
  return veorq_u64(lane, vld1q_dup_u64(&x));
}
static float32x4_t ld_st64(float64x2_t a) {
  double buf[4] = {0};
  vst1q_f64(buf + 1, a);
  return vreinterpretq_f32_f64(vld1q_f64(buf + 1));
}

int main(void) {
  setup();
  RUN32("vaddq_f32", vaddq_f32(a, b));
  RUN32("vsubq_f32", vsubq_f32(a, b));
  RUN32("vmulq_f32", vmulq_f32(a, b));
  RUN32("vfmaq_f32", vfmaq_f32(a, b, c));
  RUN32("vnegq_f32", vnegq_f32(a));
  RUN32("vadd_f32", vadd_f32(vget_low_f32(a), vget_high_f32(b)));
  RUN32("vsub_f32", vsub_f32(vget_high_f32(a), vget_low_f32(b)));
  RUN32("vneg_f32", vneg_f32(vget_high_f32(a)));
  RUN32("vcombine_f32", vcombine_f32(vget_high_f32(a), vget_low_f32(b)));
  RUN32("vrev64q_f32", vrev64q_f32(a));
  RUN32("vtrn1q_f32", vtrn1q_f32(a, b));
  RUN32("vtrn2q_f32", vtrn2q_f32(a, b));
  RUN32("vmovq_n_f32", vmovq_n_f32(a[2]));
  RUN32("veorq_u32", veorq_u32(vreinterpretq_u32_f32(a), vreinterpretq_u32_f32(b)));
  RUN32("veor_vrev64_u32", vreinterpret_f32_u32(veor_u32(vrev64_u32(vreinterpret_u32_f32(vget_high_f32(a))),
                                                        vreinterpret_u32_f32(vget_low_f32(b)))));
  RUN32("vld1_vst1", ld_st(a));
  RUN32("vld1q_lane_dup_u64", lane_dup(a, b));
  RUN64("vaddq_f64", vaddq_f64(a, b));
  RUN64("vsubq_f64", vsubq_f64(a, b));
  RUN64("vmulq_f64", vmulq_f64(a, b));
  RUN64("vfmaq_f64", vfmaq_f64(a, b, c));
  RUN64("vnegq_f64", vnegq_f64(a));
  RUN64("vmulq_laneq_f64", vmulq_laneq_f64(a, c, 0));
  RUN64("vfmaq_laneq_f64", vfmaq_laneq_f64(a, b, c, 1));
  RUN64("vneg_vcombine_f64", vcombine_f64(vneg_f64(vget_high_f64(a)), vget_low_f64(b)));
  RUN64("vtrn1q_f64", vtrn1q_f64(a, b));
  RUN64("vtrn2q_f64", vtrn2q_f64(a, b));
  RUN64("vmovq_n_f64", vmovq_n_f64(a[1]));
  RUN64("vld1q_vst1q_f64", ld_st64(a));
  RUN64("vreinterpret_f64", vreinterpretq_f64_u64(vreinterpretq_u64_f64(a)));
  return 0;
}
