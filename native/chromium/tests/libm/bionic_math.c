// bionic's libm functions of patch 0035 (third_party/skia/src/opts/lds_a64/libm: arm-optimized-routines' exp, exp2,
// log, log2, pow and their float versions, FreeBSD's log10f, acosf, hypot, atan2), built twice: for AArch64 with
// bionic's flags (the reference, run under qemu-aarch64) and for x86-64 with the source sets' flags. Prints one
// "<function> <hash>" line per function over a fixed input set; the two outputs must be identical. NaN results hash
// as one value (their sign is the CPU's default NaN). Built with -DWITH_HOST, each line also counts the
// inputs where this host's glibc differs (only reported).
//   bionic_math [exhaustive] [count]   unary float functions over every 2^32 input with "exhaustive", else over
//                                      2^24 evenly spaced bit patterns; the others over `count` inputs (2^22)
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

float lds_aor_exp2f(float), lds_aor_log2f(float), lds_aor_expf(float), lds_aor_logf(float);
float lds_aor_powf(float, float), lds_bsd_log10f(float), lds_bsd_acosf(float);
double lds_aor_exp(double), lds_aor_exp2(double), lds_aor_log2(double), lds_aor_log(double);
double lds_aor_pow(double, double), lds_bsd_hypot(double, double), lds_bsd_atan2(double, double);

static uint64_t st = 0x9e3779b97f4a7c15ull;
static uint64_t rnd(void) {
  st ^= st >> 12;
  st ^= st << 25;
  st ^= st >> 27;
  return st * 0x2545f4914f6cdd1dull;
}
static uint32_t fb(float f) { uint32_t u; memcpy(&u, &f, 4); return f != f ? 0x7fc00000u : u; }
static uint64_t db(double d) { uint64_t u; memcpy(&u, &d, 8); return d != d ? 0x7ff8000000000000ull : u; }
static float bf(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }
static double bd(uint64_t u) { double d; memcpy(&d, &u, 8); return d; }

// uniform bits, ranges WebAudio uses, values next to powers of two
static double gen_d(long i) {
  uint64_t r = rnd();
  double u = (double)(r >> 11) / 9007199254740992.0;
  switch (i % 6) {
    case 0: return bd(r);
    case 1: return u * 200.0 - 100.0;
    case 2: return u * 2.0 - 1.0;
    case 3: return (double)(float)(u * 40.0 - 20.0);
    case 4: return ldexp(1.0 + (double)((int64_t)(r & 0xff) - 128) * 0x1p-52, (int)((r >> 8) % 60) - 30);
    default: return u * 1e6;
  }
}
static float gen_f(long i) { return (i % 6 == 0) ? bf((uint32_t)rnd()) : (float)gen_d(i); }

#ifdef WITH_HOST
#define CMP(a, b) diff += (a) != (b)
#else
#define CMP(a, b) (void)0
#endif

static uint64_t h, diff;
static void mix(uint64_t v) { h = (h ^ v) * 1099511628211ull; }
static void line(const char* name) {
  printf("%s %016llx", name, (unsigned long long)h);
#ifdef WITH_HOST
  printf(" glibc_differs=%llu", (unsigned long long)diff);
#endif
  printf("\n");
  h = 1469598103934665603ull, diff = 0;
}

int main(int argc, char** argv) {
  int all = argc > 1 && !strcmp(argv[1], "exhaustive");
  long n = argc > 2 ? atol(argv[2]) : (1L << 22);
  uint64_t step = all ? 1 : 256;
  h = 1469598103934665603ull;
#define UNARY_F(fn, host)                                       \
  for (uint64_t u = 0; u < (1ull << 32); u += step) {           \
    float x = bf((uint32_t)u), r = fn(x);                        \
    mix(fb(r));                                                  \
    CMP(fb(r), fb(host(x)));                                     \
  }                                                              \
  line(#host);
#define UNARY_D(fn, host)                                       \
  for (long i = 0; i < n; i++) {                                 \
    double x = gen_d(i), r = fn(x);                              \
    mix(db(r));                                                  \
    CMP(db(r), db(host(x)));                                     \
  }                                                              \
  line(#host);
#define BINARY_D(fn, host)                                      \
  for (long i = 0; i < n; i++) {                                 \
    double x = gen_d(i), y = gen_d(i + 3), r = fn(x, y);         \
    mix(db(r));                                                  \
    CMP(db(r), db(host(x, y)));                                  \
  }                                                              \
  line(#host);
  UNARY_F(lds_aor_exp2f, exp2f)
  UNARY_F(lds_aor_log2f, log2f)
  UNARY_F(lds_aor_expf, expf)
  UNARY_F(lds_aor_logf, logf)
  UNARY_F(lds_bsd_log10f, log10f)
  UNARY_F(lds_bsd_acosf, acosf)
  UNARY_D(lds_aor_exp, exp)
  UNARY_D(lds_aor_exp2, exp2)
  UNARY_D(lds_aor_log, log)
  UNARY_D(lds_aor_log2, log2)
  BINARY_D(lds_aor_pow, pow)
  BINARY_D(lds_bsd_hypot, hypot)
  BINARY_D(lds_bsd_atan2, atan2)
  for (long i = 0; i < n; i++) {  // powf over pairs, and WebAudio's DecibelsToLinear powf(10, 0.05f * dB)
    float x = gen_f(i), y = gen_f(i + 3), r = lds_aor_powf(x, y);
    mix(fb(r));
    CMP(fb(r), fb(powf(x, y)));
  }
  for (uint64_t u = 0; u < (1ull << 32); u += step) {
    float y = 0.05f * bf((uint32_t)u), r = lds_aor_powf(10.0f, y);
    mix(fb(r));
    CMP(fb(r), fb(powf(10.0f, y)));
  }
  line("powf");
  return 0;
}
