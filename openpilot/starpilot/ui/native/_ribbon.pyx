# distutils: language = c++
# cython: language_level=3
"""Batch the compact road renderer's ribbon assembly and clipping."""
import numpy as np
from libc.math cimport fabsf, isfinite, fminf, fmaxf

def project(lines, widths, Py_ssize_t max_idx, z_offsets, bint invert_last, transform, clip):
  cdef Py_ssize_t n = len(lines), i, j, k, end, total = 0, span, count, dest
  cdef const float[:, :] line
  cdef float[:, :, :] expanded
  cdef const float[:, :, :] proj
  cdef float[:, :] scratch, polygon
  cdef float width, z_offset, x, y, z, zl, zr, lx, ly, rx, ry, ymin
  cdef bint invert
  cdef float xmin, xmax, top, bottom

  if len(widths) != n or (z_offsets is not None and len(z_offsets) != n):
    raise ValueError("Ribbon dimensions must match")
  counts = []
  for i in range(n):
    line = lines[i]
    end = min(max_idx + 1, line.shape[0])
    count = 0
    for j in range(end):
      if line[j, 0] >= 0:
        count += 1
    counts.append(count)
    total += count
  if not total or clip is None:
    return [np.empty((0, 2), dtype=np.float32) for _ in lines]

  points = np.empty((2, total, 3), dtype=np.float32)
  expanded = points
  k = 0
  for i in range(n):
    line = lines[i]
    width = widths[i]
    z_offset = 0 if z_offsets is None else z_offsets[i]
    for j in range(min(max_idx + 1, line.shape[0])):
      x = line[j, 0]
      if not x >= 0:
        continue
      y, z = line[j, 1], line[j, 2] + z_offset
      expanded[0,k,0] = expanded[1,k,0] = x
      expanded[0,k,1] = y - width
      expanded[1,k,1] = y + width
      expanded[0,k,2] = expanded[1,k,2] = z
      k += 1

  # Preserve the renderer's exact matrix multiplication grouping.
  if n > 1 and invert_last and z_offsets is not None:
    count = counts[-1]
    span = total - count
    lanes = (transform @ points[:, :span].reshape(2 * span, 3).T).reshape(3, 2, span)
    path = (transform @ points[:, span:].reshape(2 * count, 3).T).reshape(3, 2, count)
    proj = np.concatenate((lanes, path), axis=2)
  else:
    proj = (transform @ points.reshape(2 * total, 3).T).reshape(3, 2, total)

  xmin, top = clip.x, clip.y
  xmax, bottom = xmin + clip.width, top + clip.height
  scratch = np.empty((max(counts), 4), dtype=np.float32)
  result = []
  k = 0
  for i in range(n):
    count = 0
    ymin = 0
    invert = invert_last and i == n - 1
    end = k + counts[i]
    for j in range(k, end):
      zl, zr = proj[2,0,j], proj[2,1,j]
      if not (fabsf(zl) >= <float>1e-6 and fabsf(zr) >= <float>1e-6):
        continue
      lx, ly = proj[0,0,j] / zl, proj[1,0,j] / zl
      rx, ry = proj[0,1,j] / zr, proj[1,1,j] / zr
      if not (xmin <= lx <= xmax and xmin <= rx <= xmax and top <= ly <= bottom and top <= ry <= bottom):
        continue
      if invert and count and ly > ymin:
        continue
      ymin = ly
      scratch[count,0], scratch[count,1] = lx, ly
      scratch[count,2], scratch[count,3] = rx, ry
      count += 1
    k = end
    output = np.empty((2 * count, 2), dtype=np.float32)
    polygon = output
    for j in range(count):
      dest = 2 * count - 1 - j
      polygon[j,0], polygon[j,1] = scratch[j,0], scratch[j,1]
      polygon[dest,0], polygon[dest,1] = scratch[j,2], scratch[j,3]
    result.append(output)
  return result

cdef inline double hue_channel(double m1, double m2, double hue):
  if hue < 0.: hue += 1.
  if hue >= 1.: hue -= 1.
  if hue < 1./6.: return m1 + (m2-m1)*hue*6.
  if hue < .5: return m2
  if hue < 2./3.: return m1 + (m2-m1)*(2./3.-hue)*6.
  return m1

def shade(const float[:,:] points, const float[:] acceleration, float y, float height, make_color):
  cdef Py_ssize_t count = min(points.shape[0] // 2, acceleration.shape[0]), i=0
  cdef float track, stop, accel, hue, sat
  cdef double light, alpha, m1, m2
  stops, colors = [], []
  while i < count:
    track = points[i,1] + y
    if not y <= track <= y + height:
      i += 1
      continue
    stop = 1 - (track-y) / height
    accel = acceleration[i]
    if not isfinite(accel):
      return [], []
    hue = min(max(60 + accel*35, 0), 120)/<float>360
    sat = min(fabsf(accel*<float>1.5), <float>1)
    light = .95 + (.62-.95)*sat
    alpha = .4 if stop <= .375 else 0 if stop >= .75 else .4 - (stop-.375)*(.4/.375)
    m2 = light + sat - light*sat
    m1 = 2*light-m2
    colors.append(make_color(<int>(255*hue_channel(m1,m2,hue+1./3.)),
                             <int>(255*hue_channel(m1,m2,hue)),
                             <int>(255*hue_channel(m1,m2,hue-1./3.)), <int>(255*alpha)))
    stops.append(stop)
    i += 2 if i+2 < count else 1
  return colors, stops

def xyz_points(line):
  x, y, z = line.x, line.y, line.z
  cdef Py_ssize_t n=len(x), i
  if len(y) != n or len(z) != n:
    return np.array([x,y,z],dtype=np.float32).T
  out=np.empty((3,n),dtype=np.float32)
  cdef float[:,:] view=out
  for i in range(n):
    view[0,i] = x[i]
    view[1,i] = y[i]
    view[2,i] = z[i]
  return out.T

from libc.math cimport nearbyint

def blend_edge(unsigned char[:, :] pixels, const unsigned char[:, :] origin,
               const unsigned char[:, :] target, const unsigned char[:, :] palette,
               const double[:] heat, const double[:] settle, const double[:] alpha):
  cdef Py_ssize_t i, j, n=pixels.shape[0], k
  cdef double moving, color
  if (origin.shape[0] != n or target.shape[0] != n or heat.shape[0] != n or settle.shape[0] != n or alpha.shape[0] != n
      or pixels.shape[1] < 3 or origin.shape[1] < 3 or target.shape[1] < 3 or palette.shape[1] < 3 or palette.shape[0] != 512):
    raise ValueError("Color buffers must describe the same edge")
  for i in range(n):
    k = <Py_ssize_t>heat[i]
    for j in range(3):
      moving = palette[k,j]
      color = moving + (target[i,j]-moving)*settle[i]
      pixels[i,j] = <unsigned char>nearbyint(origin[i,j] + (color-origin[i,j])*alpha[i])


from cython cimport boundscheck, cdivision, wraparound
from libc.math cimport expf, fmaxf, hypotf, nearbyintf


cdef inline float clamp_unit(float value) noexcept nogil:
  return 0 if value < 0 else 1 if value > 1 else value


cdef inline unsigned char glow_alpha(float distance, float stroke, float spread) noexcept nogil:
  cdef float bezel = clamp_unit(-distance)
  if bezel == 0:
    return 0
  cdef float tail = fmaxf(-distance - stroke, 0) / spread
  return <unsigned char>nearbyintf(<float>(255 * 0.48) * bezel * expf(<float>-0.5 * (tail * tail)))


@boundscheck(False)
@wraparound(False)
@cdivision(True)
def fill_glow(unsigned char[:, :, ::1] pixels, const unsigned char[:, ::1] palette,
              float x0, float y0, float dx, float dy, float width, float height, float radius, float stroke):
  """Fill one large software glow tile, from the same pixel centers as the NumPy renderer."""
  cdef Py_ssize_t rows = pixels.shape[0], cols = pixels.shape[1], x, y, channel
  cdef int stop
  cdef float px, py, qy, y_color
  cdef unsigned char opacity, y_alpha
  cdef double u, mix
  if (pixels.shape[2] != 4 or palette.shape[0] != 4 or palette.shape[1] != 3 or
      not (0 <= x0 <= 1 and 0 <= y0 <= 1 and 0 < dx <= 1 and 0 < dy <= 1 and
           isfinite(width) and isfinite(height) and 0 <= radius <= width and 0 <= stroke <= height and height > 0)):
    raise ValueError("Invalid software glow tile")

  cdef float[::1] offsets = np.empty(cols, dtype=np.float32)
  cdef float[::1] x_colors = np.empty(cols, dtype=np.float32)
  cdef unsigned char[::1] x_alpha = np.empty(cols, dtype=np.uint8)
  cdef float spread = height / 48
  radius += stroke
  with nogil:
    for x in range(cols):
      px = x0 + (x + <float>0.5) * dx - <float>0.5
      offsets[x] = fabsf(px) * width - width / 2 + radius
      x_colors[x] = <float>0.74 * (px + <float>0.5)
      x_alpha[x] = glow_alpha(offsets[x] - radius, stroke, spread)
    for y in range(rows):
      py = y0 + (y + <float>0.5) * dy - <float>0.5
      qy = fabsf(py) * height - height / 2 + radius
      y_color = <float>0.26 * (py + <float>0.5)
      y_alpha = glow_alpha(qy - radius, stroke, spread)
      for x in range(cols):
        if offsets[x] > 0 and qy > 0:
          opacity = glow_alpha(hypotf(offsets[x], qy) - radius, stroke, spread)
        else:
          opacity = y_alpha if qy > offsets[x] else x_alpha[x]
        if opacity == 0:
          continue
        pixels[y, x, 3] = opacity
        u = 3 * clamp_unit(1 - (x_colors[x] + y_color))
        stop = 2 if u >= 3 else <int>u
        mix = u - stop
        for channel in range(3):
          pixels[y, x, channel] = <unsigned char>nearbyint(
            palette[stop, channel] + (palette[stop + 1, channel] - palette[stop, channel]) * mix)


cdef extern from *:
  """
  #if defined(__GNUC__) && !defined(__clang__)
  __attribute__((optimize("fp-contract=off")))
  #endif
  static inline float sp_pip_lerp(float a, float b, float fraction) {
  #ifdef __clang__
  #pragma clang fp contract(off)
  #endif
    return a * (1.0f - fraction) + b * fraction;
  }
  """
  float sp_pip_lerp(float a, float b, float fraction) noexcept nogil


@boundscheck(False)
@wraparound(False)
def sample_camera(const unsigned char[:, ::1] plane, const int[:, ::1] left, const int[:, ::1] top,
                  const int[:, ::1] right, const int[:, ::1] bottom, const float[:, ::1] xf, const float[:, ::1] yf,
                  bint chroma):
  """Compact PiP has one horizontal map for every row. Sample interleaved UV together."""
  cdef Py_ssize_t h = yf.shape[0], w = yf.shape[1], row, col, c
  cdef Py_ssize_t channels = 2 if chroma else 1
  cdef Py_ssize_t width = plane.shape[1] // channels, height = plane.shape[0]
  cdef Py_ssize_t x0, x1, y0, y1
  cdef float fx, fy, upper, lower
  cdef float[:, :, ::1] out
  if (xf.shape[0] != 1 or xf.shape[1] != w or left.shape[0] != 1 or left.shape[1] != w or
      right.shape[0] != 1 or right.shape[1] != w or top.shape[0] != h or top.shape[1] != w or
      bottom.shape[0] != h or bottom.shape[1] != w):
    raise ValueError("Invalid camera sampling map")
  pixels = np.empty((channels, h, w), dtype=np.float32)
  out = pixels
  with nogil:
    for row in range(h):
      for col in range(w):
        x0, x1 = left[0,col], right[0,col]
        y0, y1 = top[row,col], bottom[row,col]
        if not (0 <= x0 < width and 0 <= x1 < width and 0 <= y0 < height and 0 <= y1 < height):
          raise ValueError("Camera tap outside frame")
        x0 *= channels
        x1 *= channels
        fx, fy = xf[0,col], yf[row,col]
        for c in range(channels):
          upper = sp_pip_lerp(plane[y0,x0+c], plane[y0,x1+c], fx)
          lower = sp_pip_lerp(plane[y1,x0+c], plane[y1,x1+c], fx)
          out[c,row,col] = sp_pip_lerp(upper, lower, fy)
  return pixels


@boundscheck(False)
@wraparound(False)
def sample_pip_nv12(const unsigned char[:, ::1] luma, const unsigned char[:, ::1] uv,
                  const int[:, :, ::1] taps, const float[:, :, ::1] fractions):
  """Read all three channels in one pass over the cached PiP map for an NV12 frame."""
  cdef Py_ssize_t h = taps.shape[0], w = taps.shape[1], row, col, c, offset
  cdef Py_ssize_t stride = luma.shape[1], limit = stride * (luma.shape[0] - 1) - 1
  cdef Py_ssize_t uv_limit = stride * (uv.shape[0] - 1) - 3
  cdef float upper, lower, fx, fy
  cdef const unsigned char *src
  if (uv.shape[1] != stride or taps.shape[2] != 2 or fractions.shape[0] != h or
      fractions.shape[1] != w or fractions.shape[2] != 4 or limit <= 0 or uv_limit <= 0):
    raise ValueError("Invalid NV12 PiP sampling map")
  pixels = np.empty((3, h, w), dtype=np.float32)
  cdef float[:, :, ::1] out = pixels
  with nogil:
    for row in range(h):
      for col in range(w):
        offset = taps[row,col,0]
        if not 0 <= offset < limit:
          raise ValueError("Luma tap outside frame")
        src = &luma[0,0] + offset
        fx, fy = fractions[row,col,0], fractions[row,col,1]
        upper = sp_pip_lerp(src[0], src[1], fx)
        lower = sp_pip_lerp(src[stride], src[stride+1], fx)
        out[0,row,col] = sp_pip_lerp(upper, lower, fy)
        offset = taps[row,col,1]
        if not 0 <= offset < uv_limit:
          raise ValueError("Chroma tap outside frame")
        src = &uv[0,0] + offset
        fx, fy = fractions[row,col,2], fractions[row,col,3]
        for c in range(2):
          upper = sp_pip_lerp(src[c], src[c+2], fx)
          lower = sp_pip_lerp(src[stride+c], src[stride+c+2], fx)
          out[c+1,row,col] = sp_pip_lerp(upper, lower, fy)
  return pixels


def sample_plane(const unsigned char[:, :] plane, const int[:, :] left, const int[:, :] top,
                 const int[:, :] right, const int[:, :] bottom, const float[:, :] xf, const float[:, :] yf):
  """Sample a PiP luma or chroma plane with cached bilinear taps."""
  cdef Py_ssize_t h = max(xf.shape[0], yf.shape[0]), w = max(xf.shape[1], yf.shape[1])
  cdef Py_ssize_t row, col, xr, yr, xc, yc
  cdef int x0, x1, y0, y1
  cdef float fx, fy, upper, lower
  cdef float[:, ::1] out
  if (left.shape[0] != xf.shape[0] or left.shape[1] != xf.shape[1] or
      right.shape[0] != xf.shape[0] or right.shape[1] != xf.shape[1] or
      top.shape[0] != yf.shape[0] or top.shape[1] != yf.shape[1] or
      bottom.shape[0] != yf.shape[0] or bottom.shape[1] != yf.shape[1] or
      xf.shape[0] not in (1, h) or yf.shape[0] not in (1, h) or
      xf.shape[1] not in (1, w) or yf.shape[1] not in (1, w)):
    raise ValueError("PiP sampling taps must broadcast to the output size")
  pixels = np.empty((h, w), dtype=np.float32)
  out = pixels
  with nogil:
    for row in range(h):
      xr = 0 if xf.shape[0] == 1 else row
      yr = 0 if yf.shape[0] == 1 else row
      for col in range(w):
        xc = 0 if xf.shape[1] == 1 else col
        yc = 0 if yf.shape[1] == 1 else col
        x0, x1 = left[xr, xc], right[xr, xc]
        y0, y1 = top[yr, yc], bottom[yr, yc]
        fx, fy = xf[xr, xc], yf[yr, yc]
        upper = sp_pip_lerp(plane[y0, x0], plane[y0, x1], fx)
        lower = sp_pip_lerp(plane[y1, x0], plane[y1, x1], fx)
        out[row, col] = sp_pip_lerp(upper, lower, fy)
  return pixels


cdef extern from *:
  """
  // The compact panel uses a uniform highlight and tightly packed rows.
  // Process four pixels together, retaining the scalar path for other layouts.
  #if defined(__AARCH64EL__) && defined(__ARM_NEON)
  #include <arm_neon.h>
  static inline float32x4_t pip_unit(float32x4_t x) {
    return vminnmq_f32(vdupq_n_f32(1), vmaxnmq_f32(vdupq_n_f32(0), x));
  }
  static inline float32x4_t pip_gamma(float32x4_t x, const float *table) {
    uint32x4_t i = vcvtnq_u32_f32(pip_unit(x) * 16384.f);
    return float32x4_t{table[i[0]], table[i[1]], table[i[2]], table[i[3]]};
  }
  #endif
  static inline bool pip_row(size_t width, const float *luma, const float *cb, const float *cr,
                             const float *shade, const float *rim, const float *opacity,
                             const float *gamma, const float *gain, float saturation, unsigned char *out) {
  #if defined(__AARCH64EL__) && defined(__ARM_NEON)
    #ifdef __clang__
    #pragma clang fp contract(off)
    #endif
    const float tint[3] = {.48f, .70f, 1.f};
    for (size_t x = 0; x < width; x += 4) {
      const auto y = vld1q_f32(luma+x) * (1.f/255);
      const auto u = vld1q_f32(cb+x) * (1.f/255) - .5f;
      const auto v = vld1q_f32(cr+x) * (1.f/255) - .5f;
      float32x4_t rgb[] = {pip_gamma(y + 1.402f*v, gamma), pip_gamma(y - .344f*u - .714f*v, gamma),
                           pip_gamma(y + 1.772f*u, gamma)};
      auto p = pip_unit((vmaxq_f32(rgb[0], vmaxq_f32(rgb[1], rgb[2])) - .95f) * 20.f);
      p = p*p*(3.f - 2.f*p);
      for (int c = 0; c < 3; ++c) rgb[c] *= (1.f-p)*gain[c] + p;
      const auto gray = (.299f*rgb[0] + .587f*rgb[1] + .114f*rgb[2]) * (1.f-saturation);
      const auto a = vld1q_f32(opacity+x)*255.f;
      const auto edge = vld1q_f32(rim+x);
      auto rgba = vshlq_n_u32(vcvtnq_u32_f32(a), 24);
      for (int c = 0; c < 3; ++c) {
        const auto value = (rgb[c]*saturation + gray)*vld1q_f32(shade+x);
        const auto color = pip_unit(value*(1.f-edge) + tint[c]*edge);
        rgba |= vshlq_u32(vcvtnq_u32_f32(a*color), vdupq_n_s32(8*c));
      }
      vst1q_u8(out+4*x, vreinterpretq_u8_u32(rgba));
    }
    return true;
  #else
    return false;
  #endif
  }
  """
  bint pip_row(size_t, const float*, const float*, const float*, const float*, const float*, const float*,
               const float*, const float*, float, unsigned char*) noexcept nogil


@boundscheck(False)
@wraparound(False)
def shade_pip(const float[:, :] luma, const float[:, :] cb, const float[:, :] cr,
              const float[:, :] shade, const float[:, :] highlight, const float[:, :] rim,
              const float[:, :] opacity, const float[::1] gamma, gain, float saturation):
  """Fuse NV12 color conversion, white balance and premultiplied PiP shading."""
  cdef Py_ssize_t h = luma.shape[0], w = luma.shape[1], y, x, c
  cdef float rgb[3]
  cdef float tint[3]
  cdef float gains[3]
  cdef float lum, u, v, preserve, gray, a, value
  cdef unsigned char[:, :, ::1] out
  # Compare each plane by name: Cython cannot put memory views in a tuple it types as a C struct.
  if (cb.shape[0] != h or cb.shape[1] != w or cr.shape[0] != h or cr.shape[1] != w or
      shade.shape[0] != h or shade.shape[1] != w or highlight.shape[0] != h or highlight.shape[1] != w or
      rim.shape[0] != h or rim.shape[1] != w or opacity.shape[0] != h or opacity.shape[1] != w):
    raise ValueError("PiP planes must have matching dimensions")
  if gamma.shape[0] != 16385:
    raise ValueError("Invalid PiP gamma table")
  tint[:] = [.48, .70, 1.]
  for c in range(3):
    gains[c] = gain[c] ** (1 / 1.28)
  pixels = np.empty((h, w, 4), dtype=np.uint8)
  out = pixels
  cdef bint packed = (w > 0 and w % 4 == 0 and h > 0 and highlight.strides[1] == 0 and
                      luma.strides[1] == cb.strides[1] == cr.strides[1] == sizeof(float) and
                      shade.strides[1] == rim.strides[1] == opacity.strides[1] == sizeof(float))
  with nogil:
    for y in range(h):
      if packed and highlight[y,0] == 0 and pip_row(w, &luma[y,0], &cb[y,0], &cr[y,0], &shade[y,0], &rim[y,0],
                                                     &opacity[y,0], &gamma[0], gains, saturation, &out[y,0,0]):
        continue
      for x in range(w):
        lum = luma[y,x] * (<float>1 / 255)
        u = cb[y,x] * (<float>1 / 255) - <float>.5
        v = cr[y,x] * (<float>1 / 255) - <float>.5
        rgb[0] = lum + <float>1.402*v
        rgb[1] = lum - <float>.344*u - <float>.714*v
        rgb[2] = lum + <float>1.772*u
        for c in range(3):
          rgb[c] = gamma[<int>nearbyintf(16384 * fminf(1, fmaxf(0, rgb[c])))]
        preserve = fminf(1, fmaxf(0, (fmaxf(rgb[0], fmaxf(rgb[1], rgb[2])) - <float>.95) * 20))
        preserve = preserve * preserve * (3 - 2 * preserve)
        for c in range(3):
          rgb[c] *= (1 - preserve) * gains[c] + preserve
        gray = (<float>.299*rgb[0] + <float>.587*rgb[1] + <float>.114*rgb[2]) * (1 - saturation)
        a = 255 * opacity[y,x]
        for c in range(3):
          value = (rgb[c]*saturation + gray)*shade[y,x] + highlight[y,x]
          value = value*(1-rim[y,x]) + tint[c]*rim[y,x]
          out[y,x,c] = <unsigned char>nearbyintf(a * fminf(1, fmaxf(0, value)))
        out[y,x,3] = <unsigned char>nearbyintf(a)
  return pixels
