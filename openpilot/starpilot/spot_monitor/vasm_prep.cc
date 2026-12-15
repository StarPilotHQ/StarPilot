// V-ASM image preparation in one pass, giving the same bytes as inference.prepare_image's OpenCV steps:
// cvtColor(NV12 -> RGB), crop to the polygon's bounding box, mask, optional mirror, INTER_AREA shrink.
// Each bounding-box row is converted once; the shrink is OpenCV's area resize with its weights and summation order.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

namespace {
// OpenCV's fixed-point BT.601 NV12 -> RGB (color_yuv.simd.hpp).
constexpr int SHIFT = 20, HALF = 1 << (SHIFT - 1), CY = 1220542, CUB = 2116026, CUG = -409993, CVG = -852492, CVR = 1673527;
inline int clamp255(int v) { return v < 0 ? 0 : (v > 255 ? 255 : v); }

#if defined(__aarch64__)
using f4 = float32x4_t;
inline f4 zero4() { return vdupq_n_f32(0.f); }
// OpenCV's area resize accumulates with fused multiply-adds on this platform (checked against cv2.resize).
inline f4 madd(f4 acc, f4 x, float a) { return vfmaq_n_f32(acc, x, a); }
inline f4 vertical_madd(f4 acc, f4 x, float a) { return madd(acc, x, a); }
inline f4 load4(const float *p) { return vld1q_f32(p); }
inline void store4(float *p, f4 v) { vst1q_f32(p, v); }
#else
struct f4 { float v[4]; };
inline f4 zero4() { return f4{{0.f, 0.f, 0.f, 0.f}}; }
// OpenCV's portable accumulation rounds the product before adding it.
inline f4 vertical_madd(f4 acc, f4 x, float a) {
  for (int i = 0; i < 4; i++) {
    const volatile float product = x.v[i] * a;
    acc.v[i] += product;
  }
  return acc;
}
inline f4 madd(f4 acc, f4 x, float a) {
#if defined(__APPLE__)
  for (int i = 0; i < 4; i++) acc.v[i] = std::fma(x.v[i], a, acc.v[i]);
  return acc;
#else
  return vertical_madd(acc, x, a);
#endif
}
inline f4 load4(const float *p) { return f4{{p[0], p[1], p[2], p[3]}}; }
inline void store4(float *p, f4 v) { for (int i = 0; i < 4; i++) p[i] = v.v[i]; }
#endif
}  // namespace

extern "C" {

int vasm_prep_abi() { return 1; }

// nv12: packed crop, crop_h rows of Y over crop_h / 2 rows of interleaved UV, each crop_w bytes; the crop starts on even
// coordinates. The bounding box is rows [top, top + h) and columns [left, left + w) of the crop; mask is h x w, 0 or 255.
// The x table is OpenCV's area table laid out term by term: xsrc[t * nw + dx] and xw[t * nw + dx] are destination column
// dx's t-th source column and weight in OpenCV's order (columns of the unmirrored row, so a mirror is in the table),
// padded with weight 0 (adding 0 changes no sum). The y table is OpenCV's in its order: source row, destination row,
// weight. Writes nh x nw RGB pixels at (oy, ox) of out; other pixels of out are left alone.
int vasm_prepare(const uint8_t *nv12, int crop_w, int crop_h, int top, int left, int h, int w, const uint8_t *mask,
                 const int32_t *xsrc, const float *xw, int xterms, int nw,
                 const int32_t *ysrc, const int32_t *ydst, const float *yw, int yn, int nh,
                 uint8_t *out, int out_stride, int ox, int oy) {
  if (!nv12 || !mask || !out || w <= 0 || h <= 0 || nw <= 0 || nh <= 0 || xterms <= 0 || yn <= 0 || (crop_w & 1) ||
      (crop_h & 1) || top < 0 || left < 0 || top + h > crop_h || left + w > crop_w) return -1;
  std::vector<float> row(static_cast<size_t>(w) * 4), buf(static_cast<size_t>(nw) * 4), sum(static_cast<size_t>(nw) * 4);
  const uint8_t *uv_plane = nv12 + static_cast<size_t>(crop_h) * crop_w;
  int cached = -1, prev_dy = ydst[0];
  auto store = [&](int dy) {
    uint8_t *d = out + static_cast<size_t>(oy + dy) * out_stride + static_cast<size_t>(ox) * 3;
    for (int dx = 0; dx < nw; dx++) {
      for (int c = 0; c < 3; c++) {
        const long v = std::lrint(sum[static_cast<size_t>(dx) * 4 + c]);  // cvRound: nearest, ties to even
        d[dx * 3 + c] = static_cast<uint8_t>(v < 0 ? 0 : (v > 255 ? 255 : v));
      }
    }
  };
  for (int j = 0; j < yn; j++) {
    const int sy = ysrc[j], dy = ydst[j];
    if (sy < 0 || sy >= h || dy < 0 || dy >= nh) return -1;
    if (sy != cached) {
      const uint8_t *Y = nv12 + static_cast<size_t>(top + sy) * crop_w + left;
      const uint8_t *UV = uv_plane + static_cast<size_t>((top + sy) >> 1) * crop_w;
      const uint8_t *M = mask + static_cast<size_t>(sy) * w;
      int x = 0;
      auto convert = [&](int px) {
        float *r = &row[static_cast<size_t>(px) * 4];
        const int pair = (left + px) & ~1, m = M[px];
        const int u = int(UV[pair]) - 128, v = int(UV[pair + 1]) - 128;
        const int y = std::max(0, int(Y[px]) - 16) * CY;
        r[0] = float(clamp255((y + HALF + CVR * v) >> SHIFT) & m);
        r[1] = float(clamp255((y + HALF + CVG * v + CUG * u) >> SHIFT) & m);
        r[2] = float(clamp255((y + HALF + CUB * u) >> SHIFT) & m);
        r[3] = 0.f;
      };
      if ((left + x) & 1) convert(x++);  // NEON below starts on a chroma pair
#if defined(__aarch64__)
      const int16x8_t k16 = vdupq_n_s16(16), k128 = vdupq_n_s16(128), zero16 = vdupq_n_s16(0);
      const int32x4_t half = vdupq_n_s32(HALF), lo = vdupq_n_s32(0), hi = vdupq_n_s32(255);
      const float32x4_t fzero = vdupq_n_f32(0.f);
      for (; x + 8 <= w; x += 8) {
        const uint8x8_t mm = vld1_u8(M + x);
        if (vget_lane_u64(vreinterpret_u64_u8(mm), 0) == 0) {  // all outside the polygon: black, as the mask makes it
          float32x4x4_t black = {{fzero, fzero, fzero, fzero}};
          vst4q_f32(&row[static_cast<size_t>(x) * 4], black);
          vst4q_f32(&row[static_cast<size_t>(x + 4) * 4], black);
          continue;
        }
        const int16x8_t yy = vmaxq_s16(vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(vld1_u8(Y + x))), k16), zero16);
        const uint8x8x2_t uv = vuzp_u8(vld1_u8(UV + left + x), vld1_u8(UV + left + x));  // u0..u3, v0..v3 (twice)
        const int16x8_t uu = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(vzip_u8(uv.val[0], uv.val[0]).val[0])), k128);
        const int16x8_t vv = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(vzip_u8(uv.val[1], uv.val[1]).val[0])), k128);
        int32x4_t ch[3][2];
        for (int part = 0; part < 2; part++) {
          const int32x4_t y32 = vaddq_s32(vmulq_n_s32(vmovl_s16(part ? vget_high_s16(yy) : vget_low_s16(yy)), CY), half);
          const int32x4_t u32 = vmovl_s16(part ? vget_high_s16(uu) : vget_low_s16(uu));
          const int32x4_t v32 = vmovl_s16(part ? vget_high_s16(vv) : vget_low_s16(vv));
          ch[0][part] = vshrq_n_s32(vmlaq_n_s32(y32, v32, CVR), SHIFT);
          ch[1][part] = vshrq_n_s32(vmlaq_n_s32(vmlaq_n_s32(y32, v32, CVG), u32, CUG), SHIFT);
          ch[2][part] = vshrq_n_s32(vmlaq_n_s32(y32, u32, CUB), SHIFT);
        }
        const uint32x4_t mlo = vmovl_u16(vget_low_u16(vmovl_u8(mm))), mhi = vmovl_u16(vget_high_u16(vmovl_u8(mm)));
        for (int part = 0; part < 2; part++) {
          const uint32x4_t m = part ? mhi : mlo;
          float32x4x4_t px;
          for (int c = 0; c < 3; c++)
            px.val[c] = vcvtq_f32_u32(vandq_u32(vreinterpretq_u32_s32(vminq_s32(vmaxq_s32(ch[c][part], lo), hi)), m));
          px.val[3] = fzero;
          vst4q_f32(&row[static_cast<size_t>(x + part * 4) * 4], px);
        }
      }
#endif
      for (; x < w; x++) convert(x);
      {
      // Term by term, so neighboring columns are independent; each column still adds its sources in OpenCV's order.
      // Four columns at a time in registers; each column still adds its sources in OpenCV's order.
      int dx = 0;
      for (; dx + 4 <= nw; dx += 4) {
        f4 a0 = zero4(), a1 = zero4(), a2 = zero4(), a3 = zero4();
        for (int t = 0; t < xterms; t++) {
          const int32_t *s = xsrc + static_cast<size_t>(t) * nw + dx;
          const float *wt = xw + static_cast<size_t>(t) * nw + dx;
          a0 = madd(a0, load4(&row[static_cast<size_t>(s[0]) * 4]), wt[0]);
          a1 = madd(a1, load4(&row[static_cast<size_t>(s[1]) * 4]), wt[1]);
          a2 = madd(a2, load4(&row[static_cast<size_t>(s[2]) * 4]), wt[2]);
          a3 = madd(a3, load4(&row[static_cast<size_t>(s[3]) * 4]), wt[3]);
        }
        store4(&buf[static_cast<size_t>(dx) * 4], a0); store4(&buf[static_cast<size_t>(dx + 1) * 4], a1);
        store4(&buf[static_cast<size_t>(dx + 2) * 4], a2); store4(&buf[static_cast<size_t>(dx + 3) * 4], a3);
      }
      for (; dx < nw; dx++) {
        f4 a = zero4();
        for (int t = 0; t < xterms; t++)
          a = madd(a, load4(&row[static_cast<size_t>(xsrc[static_cast<size_t>(t) * nw + dx]) * 4]), xw[static_cast<size_t>(t) * nw + dx]);
        store4(&buf[static_cast<size_t>(dx) * 4], a);
      }
      }
      cached = sy;
    }
    const float beta = yw[j];
    if (dy != prev_dy) {
      store(prev_dy);
      for (int dx = 0; dx < nw; dx++) store4(&sum[static_cast<size_t>(dx) * 4], vertical_madd(zero4(), load4(&buf[static_cast<size_t>(dx) * 4]), beta));
      prev_dy = dy;
    } else {
      for (int dx = 0; dx < nw; dx++) {
        float *s = &sum[static_cast<size_t>(dx) * 4];
        store4(s, vertical_madd(load4(s), load4(&buf[static_cast<size_t>(dx) * 4]), beta));
      }
    }
  }
  store(prev_dy);
  return 0;
}

}  // extern "C"
