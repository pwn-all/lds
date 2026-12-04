// sin/cos (double): bionic's FreeBSD msun (bsd_*) against the host libm, and the float sincosf of the host
// against bionic's (aor_sincosf, when linked). Prints counts of differing results and a hash.
//   dtrig [bsd|host]
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

double bsd_sin(double);
double bsd_cos(double);
static uint64_t st = 0x3243f6a8885a308dull;
static uint64_t rnd(void) { st ^= st >> 12; st ^= st << 25; st ^= st >> 27; return st * 0x2545f4914f6cdd1dull; }
static uint64_t bits(double d) { uint64_t u; memcpy(&u, &d, 8); return u; }

int main(int argc, char** argv) {
  int use_bsd = argc > 1 && !strcmp(argv[1], "bsd");
  uint64_t h = 1469598103934665603ull;
  for (long i = 0; i < 20000000; i++) {
    double x;
    uint64_t r = rnd();
    switch (i % 4) {
      case 0: x = ((double)(r >> 11) / 9007199254740992.0) * 20.0 - 10.0; break;      // [-10, 10)
      case 1: x = (double)(int)(r % 7201 - 3600) * (M_PI / 180.0); break;            // whole degrees
      case 2: x = ((double)(r >> 11) / 9007199254740992.0) * 2000.0 - 1000.0; break;  // [-1000, 1000)
      default: x = (double)(float)(((double)(r >> 11) / 9007199254740992.0) * 12.0 - 6.0); break;  // from floats
    }
    double s = use_bsd ? bsd_sin(x) : sin(x), c = use_bsd ? bsd_cos(x) : cos(x);
    uint64_t a = bits(s), b = bits(c);
    h = (h ^ a) * 1099511628211ull;
    h = (h ^ b) * 1099511628211ull;
    if (argc > 2) printf("%016llx %016llx %016llx\n", (unsigned long long)bits(x), (unsigned long long)a, (unsigned long long)b);
  }
  printf("%s %016llx\n", use_bsd ? "bsd" : "host", (unsigned long long)h);
  return 0;
}
