// lds_hvgl.h: outlines of Apple's Hierarchical Variation Fonts ('hvgl' and 'hvpm' tables), as CoreText draws them.
//
// Clean-room implementation. Sources: Apple's TrueType Reference Manual pages for 'hvgl' and 'hvpm' (layout of the
// tables) and the outputs of CoreText's public API on macOS 27.2 (CTFontCreatePathForGlyph, CTFontGetBoundingRectsForGlyphs
// and the variation coordinates CoreText reports through outlines) for PingFangUI.ttc's glyphs.
// No other implementation of the format was consulted.
//
// Rules the manual leaves open, as CoreText applies them (each fitted on PingFang's 47 102 glyphs):
// - an axis value v weighs column 2i (v < 0) by -v and column 2i+1 (v > 0) by v; values are not clamped;
// - a composite's axis values and transforms cover its whole structure tree; a part's values are the sum of what
//   every ancestor gives its rows;
// - one row's transform at one composite: its extremum columns from the last to the first, then its master rotation
//   and translation. A column with a rotation turns by w * angle about the point that column's full rotation keeps
//   fixed, (I - R(angle))^-1 * translation; a column without one moves by w * translation. The transforms an outer
//   composite gives a row act before the inner composite's;
// - a curve segment's on-curve point is its parallel factor, clamped to [0, 1], along the line between the
//   neighbouring off-curve points; a tangent's (types 2 to 4) is its blended point projected onto that line, clamped
//   to the same segment; a corner's is its blended point;
// - a path closes: move to on[0], then quadratics (off[i], on[i + 1]) and (off[n - 1], on[0]);
// - the glyph's box (CTFontGetBoundingRectsForGlyphs) is the box of every point, off-curve ones too, rounded out to
//   whole font units;
// - the font's axis values: (v - default) over the axis' range, |n| < 1.25e-4 is the default, else truncated to 16.16;
//   avar's first segment whose end is at or past it, interpolated in double; rounded half up to F2Dot14.
// Types 3 and 4 (two tangents in a row) occur in no font measured; they are projected as type 2.
#ifndef LDS_HVGL_H_
#define LDS_HVGL_H_

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <vector>

namespace lds_hvgl {

struct Sink {
  virtual ~Sink() = default;
  virtual void moveTo(double x, double y) = 0;
  virtual void quadTo(double cx, double cy, double x, double y) = 0;
  virtual void close() = 0;
};

namespace detail {

inline uint16_t U16(const uint8_t* p) { return uint16_t(p[0] | (p[1] << 8)); }
inline uint32_t U32(const uint8_t* p) {
  return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
}
inline double F32(const uint8_t* p) {
  uint32_t v = U32(p);
  float f;
  std::memcpy(&f, &v, 4);
  return f;
}
inline double F64(const uint8_t* p) {
  uint64_t v = uint64_t(U32(p)) | (uint64_t(U32(p + 4)) << 32);
  double d;
  std::memcpy(&d, &v, 8);
  return d;
}
inline uint16_t BE16(const uint8_t* p) { return uint16_t((p[0] << 8) | p[1]); }
inline uint32_t BE32(const uint8_t* p) {
  return (uint32_t(p[0]) << 24) | (uint32_t(p[1]) << 16) | (uint32_t(p[2]) << 8) | uint32_t(p[3]);
}

struct Pt {
  double x, y;
};

// x' = a x + c y + tx, y' = b x + d y + ty
struct Motion {
  double a, b, c, d, tx, ty;
};

// A contour in its part's coordinates and the transform that takes it to the glyph's.
struct Contour {
  std::vector<Pt> on, off;
  Motion m = {1, 0, 0, 1, 0, 0};
};

inline void Apply(const Motion& m, Pt& p) {
  double x = p.x, y = p.y;
  p.x = m.a * x + m.c * y + m.tx;
  p.y = m.b * x + m.d * y + m.ty;
}

// m, then t (CGAffineTransformConcat's order)
inline Motion Then(const Motion& m, const Motion& t) {
  return {m.a * t.a + m.b * t.c, m.a * t.b + m.b * t.d, m.c * t.a + m.d * t.c,
          m.c * t.b + m.d * t.d, m.tx * t.a + m.ty * t.c + t.tx, m.tx * t.b + m.ty * t.d + t.ty};
}

inline Motion Rotation(double angle, double tx, double ty) {
  double c = std::cos(angle), s = std::sin(angle);
  return {c, s, -s, c, tx, ty};
}

}  // namespace detail

class Font {
 public:
  // hvgl (and hvpm, if the face has one) as the font holds them; they must outlive the object.
  bool init(const uint8_t* hvgl, size_t hvglSize, const uint8_t* hvpm = nullptr, size_t hvpmSize = 0) {
    using namespace detail;
    data_ = hvgl;
    size_ = hvglSize;
    if (!hvgl || hvglSize < 24 || U16(hvgl) != 3)
      return false;
    parts_ = U32(hvgl + 8);
    index_ = U32(hvgl + 12);
    glyphs_ = U32(hvgl + 16);
    if (index_ > hvglSize || (hvglSize - index_) / 4 < size_t(parts_) + 1 || glyphs_ > parts_)
      return false;
    ranges_.clear();
    if (hvpm && hvpmSize >= 8 && U16(hvpm) == 1) {
      uint32_t off = U32(hvpm + 4);
      if (off <= hvpmSize - 4) {
        uint32_t n = U32(hvpm + off);
        if (n <= (hvpmSize - off - 4) / 12) {
          for (uint32_t i = 0; i < n; i++) {
            const uint8_t* r = hvpm + off + 4 + 12 * i;
            ranges_.push_back({U32(r), U32(r + 4), U32(r + 8)});
          }
        }
      }
    }
    return true;
  }

  uint32_t glyphCount() const { return glyphs_; }

  // coords: the face's normalized axis values (normalize() below), one per fvar axis, in fvar's order.
  // False for a glyph the table has not or malformed data; the sink then got nothing.
  bool draw(uint32_t glyph, const double* coords, size_t count, Sink& sink) const {
    using namespace detail;
    if (glyph >= glyphs_)
      return false;
    std::vector<Contour> out;
    std::vector<double> axes(coords, coords + count);
    int budget = kMaxNodes;  // parts drawn at most: a table whose parts refer to each other ends here
    if (!render(glyph, axes, nullptr, nullptr, 0, budget, out))
      return false;
    for (Contour& k : out) {
      for (Pt& q : k.on)
        Apply(k.m, q);
      for (Pt& q : k.off)
        Apply(k.m, q);
      size_t n = k.on.size();
      sink.moveTo(k.on[0].x, k.on[0].y);
      for (size_t i = 0; i < n; i++)
        sink.quadTo(k.off[i].x, k.off[i].y, k.on[(i + 1) % n].x, k.on[(i + 1) % n].y);
      sink.close();
    }
    return true;
  }

 private:
  static constexpr int kMaxDepth = 64;
  static constexpr int kMaxNodes = 1 << 16;

  struct Range {
    uint32_t start, end, dest;
  };

  struct Part {
    const uint8_t* p = nullptr;
    size_t size = 0;
    bool composite = false;
    uint16_t axes = 0;
    uint16_t tree = 1;      // parts in the structure tree, itself included
    uint16_t treeAxes = 0;  // axes in the structure tree, its own included
  };

  uint32_t map(uint32_t id) const {
    for (const Range& r : ranges_) {
      if (id < r.start)
        break;
      if (id <= r.end)
        return id - r.start + r.dest;
    }
    return id;
  }

  bool part(uint32_t id, Part& out) const {
    using namespace detail;
    id = map(id);
    if (id >= parts_)
      return false;
    const uint8_t* idx = data_ + index_;
    uint32_t a = U32(idx + 4 * size_t(id)), b = U32(idx + 4 * size_t(id) + 4);
    if (a > b || b > size_ - index_ || b - a < 8)
      return false;
    out.p = idx + a;
    out.size = b - a;
    out.composite = U16(out.p) & 1;
    out.axes = U16(out.p + 2);
    if (out.composite) {
      if (out.size < 36)
        return false;
      out.tree = U16(out.p + 6);
      out.treeAxes = U16(out.p + 8);
      if (out.tree < 1 || out.treeAxes < out.axes)
        return false;
    } else {
      out.tree = 1;
      out.treeAxes = out.axes;
    }
    return true;
  }

  // Weight of column c for axis values a: column 2i takes -a[i] when a[i] < 0, column 2i + 1 takes a[i] when > 0.
  static double weight(const std::vector<double>& a, size_t c) {
    double v = c / 2 < a.size() ? a[c / 2] : 0.0;
    return (c & 1) ? (v > 0 ? v : 0.0) : (v < 0 ? -v : 0.0);
  }

  bool shape(const Part& s, const std::vector<double>& a, std::vector<detail::Contour>& out) const {
    using namespace detail;
    const uint8_t* p = s.p;
    size_t paths = U16(p + 4), segs = U16(p + 6), axes = s.axes;
    size_t off = 8 + 2 * paths;
    if (off + segs > s.size)
      return false;
    const uint8_t* sizes = p + 8;
    const uint8_t* blend = p + off;
    off += segs;
    // coordinates start on a Float64 boundary of the table
    size_t at = size_t(p - data_) + off;
    off += (8 - at % 8) % 8;
    size_t rows = 4 * segs;
    if (off > s.size || (s.size - off) / 8 / (2 * axes + 1) < rows)
      return false;
    const uint8_t* master = p + off;
    const uint8_t* delta = master + 8 * rows;
    std::vector<double> x(rows);
    for (size_t r = 0; r < rows; r++)
      x[r] = F64(master + 8 * r);
    for (size_t c = 0; c < 2 * axes; c++) {
      double w = weight(a, c);
      if (w == 0)
        continue;
      const uint8_t* col = delta + 8 * rows * c;
      for (size_t r = 0; r < rows; r++)
        x[r] += F64(col + 8 * r) * w;
    }
    size_t first = 0;
    for (size_t k = 0; k < paths; k++) {
      size_t n = U16(sizes + 2 * k);
      if (n > segs - first)
        return false;
      if (n >= 3) {
        Contour ct;
        ct.on.resize(n);
        ct.off.resize(n);
        for (size_t i = 0; i < n; i++)
          ct.off[i] = {x[4 * (first + i) + 2], x[4 * (first + i) + 3]};
        for (size_t i = 0; i < n; i++) {
          const double* seg = &x[4 * (first + i)];
          const Pt& pv = ct.off[(i + n - 1) % n];
          const Pt& nx = ct.off[i];
          double dx = nx.x - pv.x, dy = nx.y - pv.y;
          switch (blend[first + i]) {
            case 0: {  // curve: the parallel factor along the handles' line
              double t = seg[0] < 0 ? 0.0 : (seg[0] > 1 ? 1.0 : seg[0]);
              ct.on[i] = {pv.x + t * dx, pv.y + t * dy};
              break;
            }
            case 2:
            case 3:
            case 4: {  // tangent: projected onto the handles' line
              double den = dx * dx + dy * dy;
              double t = den == 0 ? 0.0 : ((seg[0] - pv.x) * dx + (seg[1] - pv.y) * dy) / den;
              t = t < 0 ? 0.0 : (t > 1 ? 1.0 : t);
              ct.on[i] = {pv.x + t * dx, pv.y + t * dy};
              break;
            }
            default:
              ct.on[i] = {seg[0], seg[1]};
          }
        }
        out.push_back(std::move(ct));
      }
      first += n;
    }
    return true;
  }

  // Renders part id at axis values a; extraAxes / extraRows are what ancestors give this part's tree (rows below
  // the part itself), extraRows[r] the motions ancestors apply to tree row r, outermost first.
  bool render(uint32_t id, const std::vector<double>& a, const double* extraAxes,
              const std::vector<std::vector<detail::Motion>>* extraRows, int depth, int& budget,
              std::vector<detail::Contour>& out) const {
    using namespace detail;
    Part pt;
    if (depth > kMaxDepth || --budget < 0 || !part(id, pt))
      return false;
    if (!pt.composite)
      return shape(pt, a, out);
    const uint8_t* p = pt.p;
    size_t subs = U16(p + 4), maxAxisRows = size_t(pt.treeAxes) - pt.axes, rowsN = size_t(pt.tree) - 1;
    size_t cMA = U16(p + 12), cEA = U16(p + 14), cMT = U16(p + 16), cMR = U16(p + 18), cET = U16(p + 20),
           cER = U16(p + 22);
    size_t oSub = 4 * size_t(U16(p + 24)), oCol = 4 * size_t(U16(p + 26)), oMAD = 4 * size_t(U16(p + 28)),
           oEAD = 4 * size_t(U16(p + 30)), oT = 4 * size_t(U16(p + 32)), oR = 4 * size_t(U16(p + 34));
    size_t cols = 2 * size_t(pt.axes);
    auto fits = [&](size_t o, size_t n) { return o <= pt.size && n <= pt.size - o; };
    if (!fits(oSub, 8 * subs) || !fits(oCol, 2 * (cols + 1 + cMA + cEA)) || !fits(oMAD, 4 * cMA) ||
        !fits(oEAD, 4 * cEA) || !fits(oT, 12 * cET + 10 * cMT) || !fits(oR, 8 * cER + 6 * cMR))
      return false;
    // axis values of the tree
    std::vector<double> av(maxAxisRows, 0.0);
    const uint8_t* colStart = p + oCol;
    const uint8_t* mRow = colStart + 2 * (cols + 1);
    const uint8_t* eRow = mRow + 2 * cMA;
    for (size_t k = 0; k < cMA; k++) {
      size_t r = U16(mRow + 2 * k);
      if (r >= maxAxisRows)
        return false;
      av[r] += F32(p + oMAD + 4 * k);
    }
    for (size_t c = 0; c < cols; c++) {
      size_t s = U16(colStart + 2 * c), e = U16(colStart + 2 * c + 2);
      if (s > e || e > cEA)
        return false;
      double w = weight(a, c);
      if (w == 0)
        continue;
      for (size_t k = s; k < e; k++) {
        size_t r = U16(eRow + 2 * k);
        if (r >= maxAxisRows)
          return false;
        av[r] += F32(p + oEAD + 4 * k) * w;
      }
    }
    if (extraAxes)
      for (size_t r = 0; r < maxAxisRows; r++)
        av[r] += extraAxes[r];
    // transforms of the tree: per row the extremum columns, last first, then the master
    std::vector<double> mRot(rowsN, 0.0);
    std::vector<Pt> mTr(rowsN, Pt{0, 0});
    struct Col {
      size_t row, col;
      double angle;
      Pt t;
    };
    std::vector<Col> ext;
    const uint8_t* tr = p + oT;
    const uint8_t* trEIdx = tr + 8 * cMT + 8 * cET;
    const uint8_t* trMIdx = trEIdx + 4 * cET;
    for (size_t k = 0; k < cMT; k++) {
      size_t r = U16(trMIdx + 2 * k);
      if (r >= rowsN)
        return false;
      mTr[r].x += F32(tr + 8 * k);
      mTr[r].y += F32(tr + 8 * k + 4);
    }
    for (size_t k = 0; k < cET; k++) {
      size_t r = U16(trEIdx + 4 * k), c = U16(trEIdx + 4 * k + 2);
      if (r >= rowsN || c >= cols)
        return false;
      ext.push_back({r, c, 0.0, {F32(tr + 8 * cMT + 8 * k), F32(tr + 8 * cMT + 8 * k + 4)}});
    }
    const uint8_t* ro = p + oR;
    const uint8_t* roEIdx = ro + 4 * cMR + 4 * cER;
    const uint8_t* roMIdx = roEIdx + 4 * cER;
    for (size_t k = 0; k < cMR; k++) {
      size_t r = U16(roMIdx + 2 * k);
      if (r >= rowsN)
        return false;
      mRot[r] += F32(ro + 4 * k);
    }
    for (size_t k = 0; k < cER; k++) {
      size_t r = U16(roEIdx + 4 * k), c = U16(roEIdx + 4 * k + 2);
      if (r >= rowsN || c >= cols)
        return false;
      bool found = false;
      for (Col& e : ext)
        if (e.row == r && e.col == c) {
          e.angle = F32(ro + 4 * cMR + 4 * k);
          found = true;
        }
      if (!found)
        ext.push_back({r, c, F32(ro + 4 * cMR + 4 * k), {0, 0}});
    }
    std::vector<std::vector<Motion>> rows(rowsN);
    if (extraRows)
      for (size_t r = 0; r < rowsN; r++)
        rows[r] = (*extraRows)[r];
    for (size_t r = 0; r < rowsN; r++) {
      for (size_t c = cols; c-- > 0;) {
        double w = weight(a, c);
        if (w == 0)
          continue;
        for (const Col& e : ext) {
          if (e.row != r || e.col != c)
            continue;
          if (e.angle != 0) {
            // the column's rotation about the point its full transform keeps fixed
            double ca = std::cos(e.angle), sa = std::sin(e.angle);
            double det = (1 - ca) * (1 - ca) + sa * sa;
            double cx = ((1 - ca) * e.t.x - sa * e.t.y) / det, cy = (sa * e.t.x + (1 - ca) * e.t.y) / det;
            Motion m = Rotation(e.angle * w, 0, 0);
            m.tx = cx - (m.a * cx + m.c * cy);
            m.ty = cy - (m.b * cx + m.d * cy);
            rows[r].push_back(m);
          } else {
            rows[r].push_back({1, 0, 0, 1, e.t.x * w, e.t.y * w});
          }
        }
      }
      rows[r].push_back(Rotation(mRot[r], mTr[r].x, mTr[r].y));
    }
    for (size_t k = 0; k < subs; k++) {
      const uint8_t* e = p + oSub + 8 * k;
      uint32_t sid = U32(e);
      size_t po = U16(e + 4), ao = U16(e + 6);
      Part sp;
      if (!part(sid, sp) || po + sp.tree > rowsN || ao + sp.treeAxes > maxAxisRows)
        return false;
      std::vector<double> sa(av.begin() + ao, av.begin() + ao + sp.axes);
      std::vector<Contour> sub;
      bool ok;
      if (sp.composite) {
        std::vector<std::vector<Motion>> sr(rows.begin() + po + 1, rows.begin() + po + sp.tree);
        ok = render(sid, sa, av.data() + ao + sp.axes, &sr, depth + 1, budget, sub);
      } else {
        ok = render(sid, sa, nullptr, nullptr, depth + 1, budget, sub);
      }
      if (!ok)
        return false;
      for (Contour& ct : sub) {
        for (const Motion& m : rows[po])
          ct.m = Then(ct.m, m);
        out.push_back(std::move(ct));
      }
    }
    return true;
  }

  const uint8_t* data_ = nullptr;
  size_t size_ = 0;
  uint32_t parts_ = 0, index_ = 0, glyphs_ = 0;
  std::vector<Range> ranges_;
};

// The tables of face `index` of a font file (a TrueType collection or one sfnt) in memory; null where absent.
struct FaceTables {
  const uint8_t *hvgl = nullptr, *hvpm = nullptr, *fvar = nullptr, *avar = nullptr;
  size_t hvglSize = 0, hvpmSize = 0, fvarSize = 0, avarSize = 0;
};

inline bool FindFaceTables(const uint8_t* file, size_t size, unsigned index, FaceTables& out) {
  using namespace detail;
  out = FaceTables();
  size_t at = 0;
  if (size >= 12 && !std::memcmp(file, "ttcf", 4)) {
    if (index >= BE32(file + 8) || size < 16 + 4 * size_t(index))
      return false;
    at = BE32(file + 12 + 4 * size_t(index));
  }
  if (at > size || size - at < 12)
    return false;
  size_t n = BE16(file + at + 4);
  if ((size - at - 12) / 16 < n)
    return false;
  for (size_t i = 0; i < n; i++) {
    const uint8_t* r = file + at + 12 + 16 * i;
    size_t off = BE32(r + 8), len = BE32(r + 12);
    if (off > size || len > size - off)
      continue;
    const uint8_t* p = file + off;
    if (!std::memcmp(r, "hvgl", 4))
      out.hvgl = p, out.hvglSize = len;
    else if (!std::memcmp(r, "hvpm", 4))
      out.hvpm = p, out.hvpmSize = len;
    else if (!std::memcmp(r, "fvar", 4))
      out.fvar = p, out.fvarSize = len;
    else if (!std::memcmp(r, "avar", 4))
      out.avar = p, out.avarSize = len;
  }
  return out.hvgl != nullptr;
}

// fvar's axis tags in its order (big-endian four-byte tags, as SkFourByteTag and FT_Var_Axis::tag spell them).
inline std::vector<uint32_t> AxisTags(const uint8_t* fvar, size_t fvarSize) {
  using namespace detail;
  std::vector<uint32_t> tags;
  if (!fvar || fvarSize < 16)
    return tags;
  size_t axesOff = BE16(fvar + 4), n = BE16(fvar + 8), axisSize = BE16(fvar + 10);
  if (axisSize < 20 || axesOff > fvarSize || n > (fvarSize - axesOff) / axisSize)
    return tags;
  for (size_t i = 0; i < n; i++)
    tags.push_back(BE32(fvar + axesOff + i * axisSize));
  return tags;
}

// The face's normalized coordinates from user values (one per fvar axis; NaN = the axis default), as CoreText
// normalizes them. fvar and avar as the font holds them (big-endian); avar may be null.
inline std::vector<double> normalize(const uint8_t* fvar, size_t fvarSize, const uint8_t* avar, size_t avarSize,
                                     const double* user, size_t count) {
  using namespace detail;
  std::vector<double> out;
  if (!fvar || fvarSize < 16)
    return out;
  size_t axesOff = BE16(fvar + 4), n = BE16(fvar + 8), axisSize = BE16(fvar + 10);
  if (axisSize < 20 || axesOff > fvarSize || n > (fvarSize - axesOff) / axisSize)
    return out;
  const uint8_t* map = nullptr;
  size_t mapLeft = 0;
  if (avar && avarSize >= 8 && BE16(avar + 6) == n) {
    map = avar + 8;
    mapLeft = avarSize - 8;
  }
  for (size_t i = 0; i < n; i++) {
    const uint8_t* ax = fvar + axesOff + i * axisSize;
    double mn = int32_t(BE32(ax + 4)) / 65536.0, df = int32_t(BE32(ax + 8)) / 65536.0,
           mx = int32_t(BE32(ax + 12)) / 65536.0;
    double v = i < count && !std::isnan(user[i]) ? user[i] : df;
    v = v < mn ? mn : (v > mx ? mx : v);
    double nv = v < df ? (v - df) / (df - mn) : (v > df ? (v - df) / (mx - df) : 0.0);
    // this axis' avar segment map
    const uint8_t* pairs = nullptr;
    size_t pairCount = 0;
    if (map) {
      if (mapLeft < 2) {
        map = nullptr;
      } else {
        pairCount = BE16(map);
        if ((mapLeft - 2) / 4 < pairCount) {
          map = nullptr;
          pairCount = 0;
        } else {
          pairs = map + 2;
          map += 2 + 4 * pairCount;
          mapLeft -= 2 + 4 * pairCount;
        }
      }
    }
    if (std::fabs(nv) < 1.25e-4) {
      out.push_back(0.0);
      continue;
    }
    double fixed = std::trunc(nv * 65536.0), y = fixed;
    for (size_t j = 1; pairs && j < pairCount; j++) {
      double x1 = int16_t(BE16(pairs + 4 * j)) * 4.0, y1 = int16_t(BE16(pairs + 4 * j + 2)) * 4.0;
      if (fixed <= x1) {
        double x0 = int16_t(BE16(pairs + 4 * j - 4)) * 4.0, y0 = int16_t(BE16(pairs + 4 * j - 2)) * 4.0;
        y = x1 == x0 ? y1 : y0 + (fixed - x0) * (y1 - y0) / (x1 - x0);
        break;
      }
    }
    out.push_back(std::floor(y / 4.0 + 0.5) / 16384.0);
  }
  return out;
}

}  // namespace lds_hvgl

#endif  // LDS_HVGL_H_
