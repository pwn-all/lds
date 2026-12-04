// hvgl_dump: prints lds_hvgl.h's outline of glyphs (tests and the CoreText comparison).
//   hvgl_dump FONT FACE V1,V2,... GLYPH...   (user values in fvar's axis order, "-" = the default; FACE: 0 unless a TTC)
// Per glyph: "G glyph" then M/Q/Z elements with %a doubles, then E ("X" for a glyph the decoder refused).
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "lds_hvgl.h"

namespace {

struct Print : lds_hvgl::Sink {
  void moveTo(double x, double y) override { printf("M %a %a\n", x, y); }
  void quadTo(double cx, double cy, double x, double y) override { printf("Q %a %a %a %a\n", cx, cy, x, y); }
  void close() override { printf("Z\n"); }
};

}  // namespace

int main(int argc, char** argv) {
  if (argc < 5) {
    fprintf(stderr, "usage: hvgl_dump FONT FACE WDTH,WGHT,HGHT GLYPH...\n");
    return 2;
  }
  std::ifstream in(argv[1], std::ios::binary);
  std::vector<uint8_t> d((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  lds_hvgl::FaceTables t;
  if (!lds_hvgl::FindFaceTables(d.data(), d.size(), unsigned(atoi(argv[2])), t)) {
    fprintf(stderr, "no hvgl table\n");
    return 1;
  }
  // the table must be Float64-aligned in memory: copy it to an aligned buffer
  std::vector<double> hvgl((t.hvglSize + 7) / 8);
  memcpy(hvgl.data(), t.hvgl, t.hvglSize);
  lds_hvgl::Font font;
  if (!font.init(reinterpret_cast<const uint8_t*>(hvgl.data()), t.hvglSize, t.hvpm, t.hvpmSize)) {
    fprintf(stderr, "no usable hvgl table\n");
    return 1;
  }
  double user[3] = {NAN, NAN, NAN};
  std::string axes = argv[3];
  for (int k = 0, start = 0; k < 3; k++) {
    size_t comma = axes.find(',', start);
    std::string v = axes.substr(start, comma == std::string::npos ? std::string::npos : comma - start);
    if (!v.empty() && v != "-")
      user[k] = strtod(v.c_str(), nullptr);
    if (comma == std::string::npos)
      break;
    start = int(comma) + 1;
  }
  std::vector<double> coords = lds_hvgl::normalize(t.fvar, t.fvarSize, t.avar, t.avarSize, user, 3);
  Print print;
  for (int i = 4; i < argc; i++) {
    uint32_t g = uint32_t(strtoul(argv[i], nullptr, 10));
    printf("G %u\n", g);
    printf(font.draw(g, coords.data(), coords.size(), print) ? "E\n" : "X\n");
  }
  return 0;
}
