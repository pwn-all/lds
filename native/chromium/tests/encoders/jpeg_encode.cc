// Encodes fixed premultiplied RGBA images the way Skia's SkJpegEncoder does for canvas.toDataURL('image/jpeg', q)
// (JCS_EXT_RGBA, jpeg_set_defaults, optimize_coding, jpeg_set_quality(q, TRUE); 4:2:0, 4:4:4 at quality 100)
// and prints an FNV hash and the size of each output.

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

extern "C" {
#include "jpeglib.h"
}

namespace {
uint64_t g_state = 0xa4093822299f31d0ull;
uint32_t Rand() {
  g_state ^= g_state >> 12;
  g_state ^= g_state << 25;
  g_state ^= g_state >> 27;
  return static_cast<uint32_t>((g_state * 0x2545f4914f6cdd1dull) >> 32);
}

std::vector<uint8_t> Image(int w, int h) {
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
      p[3] = 255;
    }
  }
  return px;
}

void Encode(const char* name, const std::vector<uint8_t>& px, int w, int h, int quality) {
  jpeg_compress_struct cinfo;
  jpeg_error_mgr jerr;
  cinfo.err = jpeg_std_error(&jerr);
  jpeg_create_compress(&cinfo);
  unsigned char* out = nullptr;
  unsigned long size = 0;
  jpeg_mem_dest(&cinfo, &out, &size);
  cinfo.image_width = w;
  cinfo.image_height = h;
  cinfo.in_color_space = JCS_EXT_RGBA;
  cinfo.input_components = 4;
  jpeg_set_defaults(&cinfo);
  if (quality == 100) {
    cinfo.comp_info[0].h_samp_factor = 1;
    cinfo.comp_info[0].v_samp_factor = 1;
  }
  cinfo.optimize_coding = TRUE;
  jpeg_set_quality(&cinfo, quality, TRUE);
  jpeg_start_compress(&cinfo, TRUE);
  while (cinfo.next_scanline < cinfo.image_height) {
    JSAMPROW row = const_cast<uint8_t*>(&px[cinfo.next_scanline * w * 4]);
    jpeg_write_scanlines(&cinfo, &row, 1);
  }
  jpeg_finish_compress(&cinfo);
  jpeg_destroy_compress(&cinfo);
  uint64_t hash = 1469598103934665603ull;
  for (unsigned long i = 0; i < size; i++) hash = (hash ^ out[i]) * 1099511628211ull;
  std::printf("%s bytes=%lu fnv=%016llx\n", name, size, (unsigned long long)hash);
  std::free(out);
}
}  // namespace

int main() {
  const auto big = Image(240, 120), odd = Image(37, 23);
  for (int q : {80, 92, 50, 10, 100}) {
    char name[64];
    std::snprintf(name, sizeof(name), "big-q%d", q);
    Encode(name, big, 240, 120, q);
    std::snprintf(name, sizeof(name), "odd-q%d", q);
    Encode(name, odd, 37, 23, q);
  }
  return 0;
}
