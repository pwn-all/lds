// Encodes fixed RGBA images the way Skia's SkWebpEncoder does for canvas.toDataURL('image/webp', q)
// (WebPConfigPreset DEFAULT at q*100; lossy: method 3, YUV; lossless at q == 1: method 0, ARGB) and
// prints the SHA-free FNV hash and size of each output. "nosimd" makes libwebp use its C code only.

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

extern "C" {
#include "src/webp/encode.h"
typedef int (*VP8CPUInfo)(int feature);
extern VP8CPUInfo VP8GetCPUInfo;
}

namespace {
struct Writer {
  std::vector<uint8_t> out;
};
int Write(const uint8_t* data, size_t size, const WebPPicture* pic) {
  auto* w = static_cast<Writer*>(pic->custom_ptr);
  w->out.insert(w->out.end(), data, data + size);
  return 1;
}

uint64_t g_state = 0x452821e638d01377ull;
uint32_t Rand() {
  g_state ^= g_state >> 12;
  g_state ^= g_state << 25;
  g_state ^= g_state >> 27;
  return static_cast<uint32_t>((g_state * 0x2545f4914f6cdd1dull) >> 32);
}

// A canvas-like picture: gradients, hard edges, noise and (optionally) partial alpha.
std::vector<uint8_t> Image(int w, int h, bool alpha) {
  std::vector<uint8_t> px(w * h * 4);
  for (int y = 0; y < h; y++) {
    for (int x = 0; x < w; x++) {
      uint8_t* p = &px[(y * w + x) * 4];
      p[0] = static_cast<uint8_t>(x * 255 / w);
      p[1] = static_cast<uint8_t>(y * 255 / h);
      p[2] = static_cast<uint8_t>(((x / 8 + y / 8) & 1) ? 200 : 40);
      if ((x - w / 2) * (x - w / 2) + (y - h / 2) * (y - h / 2) < h * h / 9) {
        p[0] = static_cast<uint8_t>(Rand());
        p[2] = static_cast<uint8_t>(p[2] ^ (Rand() & 31));
      }
      p[3] = alpha ? static_cast<uint8_t>(x < w / 3 ? 255 : (x * 7 + y * 3) & 255) : 255;
    }
  }
  return px;
}

void Encode(const char* name, const std::vector<uint8_t>& px, int w, int h, float quality) {
  WebPConfig config;
  WebPConfigPreset(&config, WEBP_PRESET_DEFAULT, quality * 100);
  WebPPicture pic;
  WebPPictureInit(&pic);
  pic.width = w;
  pic.height = h;
  if (quality < 1) {
    config.lossless = 0;
    config.method = 3;
    pic.use_argb = 0;
  } else {
    config.lossless = 1;
    config.method = 0;
    pic.use_argb = 1;
  }
  WebPPictureImportRGBA(&pic, px.data(), w * 4);
  Writer writer;
  pic.writer = Write;
  pic.custom_ptr = &writer;
  const int ok = WebPEncode(&config, &pic);
  WebPPictureFree(&pic);
  uint64_t hash = 1469598103934665603ull;
  for (uint8_t b : writer.out) hash = (hash ^ b) * 1099511628211ull;
  std::printf("%s ok=%d bytes=%zu fnv=%016llx\n", name, ok, writer.out.size(), (unsigned long long)hash);
}
}  // namespace

int main(int argc, char** argv) {
  if (argc > 1 && !std::strcmp(argv[1], "nosimd")) VP8GetCPUInfo = nullptr;
  const auto opaque = Image(240, 120, false), alpha = Image(240, 120, true), small = Image(37, 23, true);
  for (float q : {0.8f, 0.92f, 0.5f, 0.1f, 1.0f}) {
    char name[64];
    std::snprintf(name, sizeof(name), "opaque-q%.2f", q);
    Encode(name, opaque, 240, 120, q);
    std::snprintf(name, sizeof(name), "alpha-q%.2f", q);
    Encode(name, alpha, 240, 120, q);
    std::snprintf(name, sizeof(name), "small-q%.2f", q);
    Encode(name, small, 37, 23, q);
  }
  return 0;
}
