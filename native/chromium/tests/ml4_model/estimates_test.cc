// VRCP14PS and VRSQRT14PS of this AVX-512 CPU against the x64-ml4 model's (patch 0074, lds_ml4::Rcp14, Rsqrt14)
// over all 2^32 inputs; prints the counts, exits 1 on a difference. Built with AVX-512 (ml4_model/run.sh); the model's
// two functions are plain C++, so they compile here as in the model.

#include <immintrin.h>

#include <cstdint>
#include <cstdio>
#include <cstring>

namespace lds_ml4 {
#define LDS_ML4 static inline __attribute__((always_inline))
#include "src/opts/lds_ml4/lds_ml4_estimates.inc"
}  // namespace lds_ml4

int main() {
  uint64_t diffs[2] = {0, 0};
  for (uint64_t base = 0; base < (1ull << 32); base += 16) {
    uint32_t in[16], r[16], s[16];
    for (int i = 0; i < 16; i++) in[i] = static_cast<uint32_t>(base + i);
    __m512 v;
    std::memcpy(&v, in, 64);
    const __m512 rv = _mm512_rcp14_ps(v), sv = _mm512_rsqrt14_ps(v);
    std::memcpy(r, &rv, 64);
    std::memcpy(s, &sv, 64);
    for (int i = 0; i < 16; i++) {
      if (r[i] != lds_ml4::Rcp14(in[i]) && diffs[0]++ < 5) std::printf("rcp14 %08x: %08x, model %08x\n", in[i], r[i], lds_ml4::Rcp14(in[i]));
      if (s[i] != lds_ml4::Rsqrt14(in[i]) && diffs[1]++ < 5) std::printf("rsqrt14 %08x: %08x, model %08x\n", in[i], s[i], lds_ml4::Rsqrt14(in[i]));
    }
  }
  std::printf("VRCP14PS over 2^32 inputs: %llu differences; VRSQRT14PS: %llu\n", (unsigned long long)diffs[0],
              (unsigned long long)diffs[1]);
  return diffs[0] || diffs[1] ? 1 : 0;
}
