// The pixel and audio rules of LDSNoise.h (native/webkit patch 0006) outside WebKit, with the instruction set of its
// row loops forced by LDS_TEST_ISA (0 baseline, 1 AVX2, 2 AVX-512) instead of the CPU's: built and checked against
// the reference model by tests/integration/test_webkit_noise_loops.py, which writes the header from the patch.
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#if defined(_WIN32)
#include <fcntl.h>
#include <io.h>
#endif

static bool ldsTestSupports(const char* feature)
{
    const char* isa = std::getenv("LDS_TEST_ISA");
    return std::atoi(isa ? isa : "0") >= (std::strncmp(feature, "avx512", 6) ? 1 : 2); // "avx2", or AVX-512 F/BW/DQ/VL
}

#define CPU(feature) CPU_##feature
#if defined(__x86_64__) || defined(_M_X64)
#define CPU_X86_64 1
#define CPU_ARM64 0
#else // an arm64 host: the baseline loops, and ldsNoiseAudio's table (CPU(ARM64))
#define CPU_X86_64 0
#define CPU_ARM64 1
#endif
#define WTF_ALLOW_UNSAFE_BUFFER_USAGE_BEGIN
#define WTF_ALLOW_UNSAFE_BUFFER_USAGE_END
#define dataLogLn(message) std::fprintf(stderr, "%s\n", message)
#define __builtin_cpu_init() (void)0
#define __builtin_cpu_supports(feature) ldsTestSupports(feature)
#include <chrono>
#include <thread>
#include <utility>
inline constexpr const char* operator""_s(const char* s, size_t) { return s; }
namespace WTF {
inline int numberOfProcessorCores() { return 8; }
struct Thread {
    void detach() { }
    Thread* operator->() { return this; }
    template<typename Fn>
    static Thread create(const char*, Fn&& fn)
    {
        std::thread(std::forward<Fn>(fn)).detach();
        return { };
    }
};
}
#include "LDSNoise.h"

// argv: 2d|webgl rgba|bgra w h x0 x1 y0 y1. stdin: the w x h bitmap; stdout: columns [x0, x1) of rows [y0, y1) after
// the rule, through ldsNoiseRows in place for the whole bitmap, else through ldsNoiseRect into a separate buffer.
// argv: audio n. stdin and stdout: n float32 samples, through ldsNoiseAudio.
int main(int argc, char** argv)
{
#if defined(_WIN32) // the bitmaps and samples are binary: no text mode's newline translation
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    using namespace WebCore;
    std::fprintf(stderr, "isa %d dense %d\n", ldsNoiseIsa(), lds_noise::loops().dense);
    if (argc == 3 && !std::strcmp(argv[1], "audio")) {
        std::vector<float> samples(std::atoi(argv[2]));
        if (std::fread(samples.data(), 4, samples.size(), stdin) != samples.size())
            return 2;
        ldsNoiseAudio(samples);
        std::fwrite(samples.data(), 4, samples.size(), stdout);
        return 0;
    }
    // argv: chunks 2d|webgl rgba|bgra w h x0 x1 y0 y1 (patch 0081). stdin: the bitmap; stdout: "same N" when ldsNoiseRect
    // (in chunks on 4 threads) gives the bytes of one ldsNoiseRectRows pass, into a separate buffer and in place (N: the
    // bytes the rule changed), else "different".
    if (argc == 10 && !std::strcmp(argv[1], "chunks")) {
        const LDSNoiseRule rule = std::strcmp(argv[2], "webgl") ? LDSNoiseRule::Canvas2D : LDSNoiseRule::WebGL;
        const bool bgra = !std::strcmp(argv[3], "bgra");
        const int w = std::atoi(argv[4]), h = std::atoi(argv[5]), x0 = std::atoi(argv[6]), x1 = std::atoi(argv[7]);
        const int y0 = std::atoi(argv[8]), y1 = std::atoi(argv[9]);
        const size_t stride = size_t { 4 } * w, offset = y0 * stride + size_t { 4 } * x0, run = size_t { 4 } * (x1 - x0);
        std::vector<uint8_t> src(stride * h);
        if (std::fread(src.data(), 1, src.size(), stdin) != src.size())
            return 2;
        std::vector<uint8_t> one(run * (y1 - y0)), chunked(one.size()), clearedOut(one.size()), inPlace(src);
        std::vector<uint8_t> srcOne(src), srcCleared(src);
        ldsNoiseRectRows(rule, srcOne.data(), stride, w, h, bgra, x0, x1, y0, y1, one.data(), run, nullptr, nullptr, srcOne.data());
        ldsNoiseRect(rule, src.data(), stride, w, h, bgra, x0, x1, y0, y1, chunked.data(), run);
        ldsNoiseRect(rule, srcCleared.data(), stride, w, h, bgra, x0, x1, y0, y1, clearedOut.data(), run, srcCleared.data());
        ldsNoiseRect(rule, inPlace.data(), stride, w, h, bgra, x0, x1, y0, y1, inPlace.data() + offset, stride);
        bool same = chunked == one && clearedOut == one && srcCleared == srcOne;
        const int clearStart = std::max(y0 - 1, 0), clearEnd = std::min(y1 + 1, h);
        for (int y = 0; y < h; ++y) {
            if (y >= clearStart && y < clearEnd) {
                for (size_t i = 0; i < stride; ++i)
                    same &= srcCleared[y * stride + i] == 0;
            } else {
                same &= !std::memcmp(srcCleared.data() + y * stride, src.data() + y * stride, stride);
            }
        }
        size_t changed = 0;
        for (int y = y0; y < y1; ++y) {
            same &= !std::memcmp(inPlace.data() + y * stride + size_t { 4 } * x0, one.data() + (y - y0) * run, run);
            for (size_t i = 0; i < run; ++i)
                changed += one[(y - y0) * run + i] != src[y * stride + size_t { 4 } * x0 + i];
        }
        same &= !std::memcmp(inPlace.data(), src.data(), offset); // nothing outside the rect is written
        std::printf(same ? "same %zu\n" : "different\n", changed);
        return 0;
    }
    // argv: concurrent 2d|webgl rgba|bgra w h. Two caller threads run ldsNoiseRect back-to-back to exercise the
    // WorkerPool's reuse and inline-fallback path under concurrent callers.
    if (argc == 6 && !std::strcmp(argv[1], "concurrent")) {
        const LDSNoiseRule rule = std::strcmp(argv[2], "webgl") ? LDSNoiseRule::Canvas2D : LDSNoiseRule::WebGL;
        const bool bgra = !std::strcmp(argv[3], "bgra");
        const int w = std::atoi(argv[4]), h = std::atoi(argv[5]);
        const size_t stride = size_t { 4 } * w;
        std::vector<uint8_t> src(stride * h);
        if (std::fread(src.data(), 1, src.size(), stdin) != src.size())
            return 2;
        std::vector<uint8_t> want(src);
        ldsNoiseRectRows(rule, want.data(), stride, w, h, bgra, 0, w, 0, h, want.data(), stride, nullptr, nullptr);
        std::atomic<bool> ok { true };
        auto runCaller = [&](bool pauseBetween) {
            for (int r = 0; r < 20; ++r) {
                if (pauseBetween && (r & 3) == 0)
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                std::vector<uint8_t> buf(src);
                ldsNoiseRect(rule, buf.data(), stride, w, h, bgra, 0, w, 0, h, buf.data(), stride);
                if (buf != want)
                    ok.store(false, std::memory_order_relaxed);
            }
        };
        std::thread other(runCaller, false);
        runCaller(true);
        other.join();
        std::printf(ok.load() ? "same\n" : "different\n");
        return 0;
    }
    // argv: reuse 2d|webgl rgba|bgra. Exercises thread-local RowScratch reuse across growing, shrinking,
    // and >4096 widths against one-pass ldsNoiseRectRows.
    if (argc == 4 && !std::strcmp(argv[1], "reuse")) {
        const LDSNoiseRule rule = std::strcmp(argv[2], "webgl") ? LDSNoiseRule::Canvas2D : LDSNoiseRule::WebGL;
        const bool bgra = !std::strcmp(argv[3], "bgra");
        const int dims[][2] = { { 1000, 320 }, { 333, 900 }, { 4100, 80 }, { 700, 450 } };
        for (const auto& d : dims) {
            const int w = d[0], h = d[1];
            const size_t stride = size_t { 4 } * w;
            std::vector<uint8_t> src(stride * h);
            for (int y = 0; y < h; ++y)
                for (int x = 0; x < w; ++x) {
                    const size_t i = y * stride + size_t { 4 } * x;
                    src[i] = static_cast<uint8_t>((x * 5 + y * 3) & 0xFF);
                    src[i + 1] = static_cast<uint8_t>((x * 11 ^ y * 7) & 0xFF);
                    src[i + 2] = static_cast<uint8_t>((x + y * 13) & 0xFF);
                    src[i + 3] = (x % 37 == 5) ? 128 : 255;
                }
            std::vector<uint8_t> one(src), par(src);
            ldsNoiseRectRows(rule, one.data(), stride, w, h, bgra, 0, w, 0, h, one.data(), stride, nullptr, nullptr);
            ldsNoiseRect(rule, par.data(), stride, w, h, bgra, 0, w, 0, h, par.data(), stride);
            if (par != one) {
                std::printf("different %dx%d\n", w, h);
                return 0;
            }
        }
        std::printf("same\n");
        return 0;
    }
    if (argc != 9)
        return 2;
    const LDSNoiseRule rule = std::strcmp(argv[1], "webgl") ? LDSNoiseRule::Canvas2D : LDSNoiseRule::WebGL;
    const bool bgra = !std::strcmp(argv[2], "bgra");
    const int w = std::atoi(argv[3]), h = std::atoi(argv[4]), x0 = std::atoi(argv[5]), x1 = std::atoi(argv[6]);
    const int y0 = std::atoi(argv[7]), y1 = std::atoi(argv[8]);
    std::vector<uint8_t> src(size_t { 4 } * w * h);
    if (std::fread(src.data(), 1, src.size(), stdin) != src.size())
        return 2;
    if (x0 == 0 && x1 == w && y0 == 0 && y1 == h) {
        ldsNoiseRows(rule, src.data(), src.data(), size_t { 4 } * w, w, h, bgra, 0, h);
        std::fwrite(src.data(), 1, src.size(), stdout);
        return 0;
    }
    std::vector<uint8_t> dst(size_t { 4 } * (x1 - x0) * (y1 - y0));
    ldsNoiseRect(rule, src.data(), size_t { 4 } * w, w, h, bgra, x0, x1, y0, y1, dst.data(), size_t { 4 } * (x1 - x0));
    std::fwrite(dst.data(), 1, dst.size(), stdout);
    return 0;
}
