// Chunk hashes of f(x) over every float bit pattern x (2^32), for sinf and cosf. Build with -DSINF=... -DCOSF=...
// to name the implementation. Prints "<fn> <chunk> <hash>" for 1024 chunks of 2^22 inputs; with an argument
// "dump LO HI" prints every differing-candidate value in [LO, HI) instead.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef SINF
#define SINF sinf
#endif
#ifndef COSF
#define COSF cosf
#endif
#ifndef SINCOSF
#define SINCOSF sincosf
#endif
float SINF(float);
float COSF(float);
void SINCOSF(float, float*, float*);

static uint32_t bits(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static float flt(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }

int main(int argc, char** argv) {
  if (argc == 4 && !strcmp(argv[1], "dump")) {
    uint64_t lo = strtoull(argv[2], 0, 0), hi = strtoull(argv[3], 0, 0);
    for (uint64_t i = lo; i < hi; i++) {
      float x = flt((uint32_t)i);
      printf("%08x %08x %08x\n", (uint32_t)i, bits(SINF(x)), bits(COSF(x)));
    }
    return 0;
  }
  int fn_only = argc > 1 ? atoi(argv[1]) : 3;
  for (int fn = 0; fn < 3; fn++) {
    if (!(fn_only & (1 << fn))) continue;
    for (uint64_t c = 0; c < 1024; c++) {
      uint64_t h = 1469598103934665603ull;
      for (uint64_t i = c << 22; i < (c + 1) << 22; i++) {
        float x = flt((uint32_t)i);
        uint32_t r;
        if (fn == 2) {
          float sv, cv;
          SINCOSF(x, &sv, &cv);
          r = bits(sv) * 31 + bits(cv);
        } else {
          r = bits(fn ? COSF(x) : SINF(x));
        }
        if (x != x || (bits(x) & 0x7fffffff) == 0x7f800000) r = 0;  // NaN and inf inputs: a NaN's sign aside
        h = (h ^ r) * 1099511628211ull;
      }
      printf("%s %4llu %016llx\n", fn == 2 ? "sincosf" : fn ? "cosf" : "sinf", (unsigned long long)c, (unsigned long long)h);
    }
  }
  return 0;
}
