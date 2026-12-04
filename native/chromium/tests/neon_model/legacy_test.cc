// SkBlitRow, SkBlitMask, SkBitmapProcState (bilerp filter) and SkSwizzler opts on pseudo-random pixels, hashed.
// AArch64: Skia's own NEON code (namespace neon). x86-64: the same code through the LDS model (lds_a64).

#if defined(__aarch64__)
#define SK_OPTS_NS neon
#else
#include "src/opts/lds_a64/SkOpts_lds_a64.h"
#endif
#include "src/opts/SkBitmapProcState_opts.h"
#include "src/opts/SkBlitMask_opts.h"
#include "src/opts/SkBlitRow_opts.h"
#include "src/opts/SkSwizzler_opts.inc"

#include <cstdio>
#include <cstring>

#define NS SK_OPTS_NS

// Skia's own (src/core/SkColor.cpp), which this test does not link.
SkPMColor SkPreMultiplyColor(SkColor c) {
    return SkPremultiplyARGBInline(SkColorGetA(c), SkColorGetR(c), SkColorGetG(c), SkColorGetB(c));
}

namespace {

uint64_t g_state = 0x13198a2e03707344ull;
uint32_t Rand() {
    g_state ^= g_state >> 12;
    g_state ^= g_state << 25;
    g_state ^= g_state >> 27;
    return static_cast<uint32_t>((g_state * 0x2545f4914f6cdd1dull) >> 32);
}
uint32_t Premul() {  // a premultiplied pixel: no channel above alpha
    uint32_t a = Rand() % 4 == 0 ? 255 : Rand() & 255, px = a << SK_A32_SHIFT;
    for (int s : {SK_R32_SHIFT, SK_G32_SHIFT, SK_B32_SHIFT}) px |= (a ? Rand() % (a + 1) : 0) << s;
    return px;
}
struct Hash {
    uint64_t h = 1469598103934665603ull;
    void Add(const void* p, size_t n) {
        const uint8_t* b = static_cast<const uint8_t*>(p);
        for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 1099511628211ull;
    }
};
void Print(const char* name, const Hash& h) { std::printf("%s %016llx\n", name, (unsigned long long)h.h); }

}  // namespace

int main() {
    constexpr int kRounds = 3000, kMax = 37;
    uint32_t src[kMax], dst[kMax];
    uint8_t mask[kMax * 4];
    {
        Hash h;
        for (int i = 0; i < kRounds; i++) {
            int len = 1 + Rand() % kMax;
            for (int k = 0; k < len; k++) { src[k] = Premul(); dst[k] = Premul(); }
            NS::blit_row_s32a_opaque(dst, src, len, 255);
            h.Add(dst, 4 * len);
        }
        Print("blit_row_s32a_opaque", h);
    }
    {
        Hash h;
        for (int i = 0; i < kRounds; i++) {
            int len = 1 + Rand() % kMax;
            for (int k = 0; k < len; k++) dst[k] = Premul();
            uint32_t color = Premul();
            if ((color >> SK_A32_SHIFT & 255) == 0 || (color >> SK_A32_SHIFT & 255) == 255) continue;
            NS::blit_row_color32(dst, len, color);
            h.Add(dst, 4 * len);
        }
        Print("blit_row_color32", h);
    }
    {
        Hash h;
        for (int i = 0; i < kRounds; i++) {
            int w = 1 + Rand() % 20, rows = 1 + Rand() % 2;
            uint32_t d[2][20];
            for (auto& row : d) for (auto& p : row) p = Premul();
            for (auto& m : mask) m = Rand() % 3 == 0 ? 255 : Rand() & 255;
            SkColor color = Rand() % 3 == 0 ? SK_ColorBLACK : Rand() % 2 ? (Rand() | 0xff000000u) : Rand();
            NS::blit_mask_d32_a8(&d[0][0], sizeof(d[0]), mask, 20, color, w, rows);
            h.Add(d, sizeof(d));
        }
        Print("blit_mask_d32_a8", h);
    }
    {
        Hash h;
        for (int i = 0; i < kRounds * 4; i++) {
            uint32_t out = 0, p[4] = {Premul(), Premul(), Premul(), Premul()};
            unsigned x = Rand() & 15, y = Rand() & 15;
            uint16_t scale = Rand() % 2 ? 256 : Rand() % 257;
            NS::filter_and_scale_by_alpha(x, y, p[0], p[1], p[2], p[3], &out, scale);
            h.Add(&out, 4);
        }
        Print("filter_and_scale_by_alpha", h);
    }
    using Swizzle = void (*)(uint32_t*, const uint32_t*, int);
    struct { const char* name; Swizzle fn; bool premul_in; } swizzles[] = {
        {"RGBA_to_BGRA", NS::RGBA_to_BGRA, false}, {"RGBA_to_rgbA", NS::RGBA_to_rgbA, false},
        {"RGBA_to_bgrA", NS::RGBA_to_bgrA, false}, {"rgbA_to_RGBA", NS::rgbA_to_RGBA, true},
        {"rgbA_to_BGRA", NS::rgbA_to_BGRA, true},  {"inverted_CMYK_to_RGB1", NS::inverted_CMYK_to_RGB1, false},
        {"inverted_CMYK_to_BGR1", NS::inverted_CMYK_to_BGR1, false},
    };
    for (auto& s : swizzles) {
        Hash h;
        for (int i = 0; i < kRounds; i++) {
            int len = 1 + Rand() % kMax;
            for (int k = 0; k < len; k++) src[k] = s.premul_in ? Premul() : Rand();
            s.fn(dst, src, len);
            h.Add(dst, 4 * len);
        }
        Print(s.name, h);
    }
    using Swizzle8 = void (*)(uint32_t*, const uint8_t*, int);
    struct { const char* name; Swizzle8 fn; } swizzles8[] = {
        {"RGB_to_RGB1", NS::RGB_to_RGB1}, {"RGB_to_BGR1", NS::RGB_to_BGR1}, {"gray_to_RGB1", NS::gray_to_RGB1},
        {"grayA_to_RGBA", NS::grayA_to_RGBA}, {"grayA_to_rgbA", NS::grayA_to_rgbA},
    };
    for (auto& s : swizzles8) {
        Hash h;
        for (int i = 0; i < kRounds; i++) {
            int len = 1 + Rand() % kMax;
            for (int k = 0; k < len * 3; k++) mask[k] = static_cast<uint8_t>(Rand());
            s.fn(dst, mask, len);
            h.Add(dst, 4 * len);
        }
        Print(s.name, h);
    }
    return 0;
}
