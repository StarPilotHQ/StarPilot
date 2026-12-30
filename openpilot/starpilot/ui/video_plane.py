"""A camera frame on one of the display engine's video planes: which part of it goes where, and in which colors.

Shared by StarPort's car view (display_engine.py) and the comma's own screen (native/screen_layers.py)."""

import ctypes as C
import math
import struct
from dataclasses import dataclass
from functools import cache

import numpy as np

REFIT_S = 2.0  # the camera's color conversion follows the scene this often


def csc_blob(matrix, offsets) -> C.Array:
  """A plane's YUV-to-RGB conversion (SDE csc_v1): rgb = matrix @ (y, u - 128, v - 128) + offsets, in 8-bit units.

  Coefficients are S31.32. Biases are 16-bit two's complement in 10-bit units (0xfe00 is -128), clamps 10-bit."""
  coefficients = [round(float(v) * (1 << 32)) for v in np.asarray(matrix, np.float64).ravel()]
  pre = (0, -512 & 0xffff, -512 & 0xffff)
  post = [max(-511, min(511, round(float(o) * 4))) & 0xffff for o in offsets]
  values = struct.pack("<9q3I3I6I6I", *coefficients, *pre, *post, *(0, 0x3ff) * 3, *(0, 0x3ff) * 3)
  return C.create_string_buffer(values, len(values))


def _rcpu_index(y, u, v, saturation: int) -> np.ndarray:
  """rl.cpu.nv12's curve index per channel for frame pixels (y, u, v): limited range BT.601 with the chroma scaled."""
  u, v = (u - 128) * saturation, (v - 128) * saturation
  luma = 512 + (((y - 16) * 298) >> 8)
  return np.stack([luma + ((409 * v) >> 16), luma - ((100 * u + 208 * v) >> 16), luma + ((516 * u) >> 16)], -1)


def _rcpu_rgb(y, u, v, curve: np.ndarray, saturation: int) -> np.ndarray:
  """What rl.cpu.nv12 draws for frame pixels (y, u, v): each channel's index through curve."""
  return curve[np.clip(_rcpu_index(y, u, v, saturation), 0, len(curve) - 1)].astype(np.float64)


@cache
def _grid() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
  """Every color a frame can hold, coarsely, and the near-neutral ones a road scene is mostly made of, densely."""
  y, u, v = (g.ravel() for g in np.meshgrid(np.arange(16, 236, 6), np.arange(64, 193, 8), np.arange(64, 193, 8), indexing="ij"))
  ny, nu, nv = (g.ravel() for g in np.meshgrid(np.arange(16, 236, 3), np.arange(112, 145, 4), np.arange(112, 145, 4), indexing="ij"))
  return np.concatenate([y, ny]), np.concatenate([u, nu]), np.concatenate([v, nv])


def fit_csc(curve: np.ndarray, saturation: int, samples: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None):
  """(matrix, offsets) of the plane conversion closest to rl.cpu.nv12 with this curve, over samples (y, u, v arrays
  from the frame itself) or every color. Exact for linear curves; for the camera's
  looks, whose gamma no plane conversion can bend, the scene's own colors decide where the line fits best."""
  y, u, v = (np.asarray(a, np.int64) for a in (samples if samples is not None else _grid()))
  if samples is not None:
    gy, gu, gv = _grid()
    y, u, v = np.concatenate([y, gy[::16]]), np.concatenate([u, gu[::16]]), np.concatenate([v, gv[::16]])  # keeps it sane
  lut = np.ascontiguousarray(curve, np.uint8)
  # Colors past black or white clip on the CPU and in the plane's clamp alike; fitting them would bend the rest.
  target = _rcpu_rgb(y, u, v, lut, saturation)
  inside = ((target > 0) & (target < 255)).all(axis=1)
  if inside.sum() < 16:
    inside[:] = True
  y, u, v, target = y[inside], u[inside], v[inside], target[inside]
  design = np.stack([y, u - 128, v - 128, np.ones_like(y)], -1).astype(np.float64)
  solution, *_ = np.linalg.lstsq(design, target, rcond=None)
  return solution[:3].T, solution[3]


def frame_samples(data, stride: int, uv_offset: int, width: int, height: int, count: int = 3000):
  """About count (y, u, v) pixels spread over an NV12 frame."""
  step = max(2, int((width * height / count) ** 0.5)) & ~1
  rows, cols = np.arange(0, height - 1, step), np.arange(0, width - 1, step)
  frame = np.frombuffer(data, np.uint8)
  y = frame[(rows[:, None] * stride + cols[None, :]).ravel()]
  chroma = (uv_offset + (rows[:, None] // 2) * stride + (cols[None, :] & ~1)).ravel()
  return y, frame[chroma], frame[chroma + 1]


# ---- geometry

@dataclass(frozen=True)
class Rect:
  x: float
  y: float
  width: float
  height: float


@dataclass(frozen=True)
class VideoPlacement:
  source: Rect   # frame pixels to fetch
  pixels: Rect   # where they land in the content, in output pixels
  mirror: bool


def video_placement(frame_width: int, frame_height: int, src: Rect, dst: Rect, clip: Rect | None,
                    scale: float, offset_x: float, offset_y: float, target_width: int, target_height: int,
                    clip_pixels: Rect | None = None) -> VideoPlacement | None:
  """The visible part of a frame drawn from src into dst (drawing units), clipped to clip (drawing units), the
  scissor (clip_pixels, target pixels) and the content."""
  if dst.width <= 0 or dst.height <= 0 or scale <= 0 or src.height <= 0 or src.width == 0:
    return None
  bounds = [Rect(-offset_x / scale, -offset_y / scale, target_width / scale, target_height / scale), dst]
  if clip is not None:
    bounds.append(clip)
  x0, y0 = max(r.x for r in bounds), max(r.y for r in bounds)
  x1, y1 = min(r.x + r.width for r in bounds), min(r.y + r.height for r in bounds)
  px0, py0 = max(0, round(offset_x + x0 * scale)), max(0, round(offset_y + y0 * scale))
  px1, py1 = min(target_width, round(offset_x + x1 * scale)), min(target_height, round(offset_y + y1 * scale))
  if clip_pixels is not None:
    px0, py0 = max(px0, int(clip_pixels.x)), max(py0, int(clip_pixels.y))
    px1, py1 = min(px1, int(clip_pixels.x + clip_pixels.width)), min(py1, int(clip_pixels.y + clip_pixels.height))
  if px1 - px0 < 2 or py1 - py0 < 2:
    return None
  lx0, ly0 = (px0 - offset_x) / scale, (py0 - offset_y) / scale
  lx1, ly1 = (px1 - offset_x) / scale, (py1 - offset_y) / scale
  fx0, fx1 = (lx0 - dst.x) / dst.width, (lx1 - dst.x) / dst.width
  fy0, fy1 = (ly0 - dst.y) / dst.height, (ly1 - dst.y) / dst.height
  mirror = src.width < 0
  src_x, src_width = src.x, abs(src.width)  # Raylib flips a negative width in place
  sx0 = src_x + (1.0 - fx1 if mirror else fx0) * src_width
  source = Rect(max(0.0, sx0), max(0.0, src.y + fy0 * src.height),
                min(float(frame_width), (fx1 - fx0) * src_width), min(float(frame_height), (fy1 - fy0) * src.height))
  return VideoPlacement(source, Rect(px0, py0, px1 - px0, py1 - py0), mirror)


def even_source(placement: VideoPlacement, frame_width: int, frame_height: int, right: int, bottom: int,
                left: int = 0, top: int = 0) -> tuple[Rect, Rect]:
  """(source, target) for a placement on an NV12 plane, whose source must start and end on even pixels.

  The source grows outward to even pixels and the target with it at the same scale, so a frame drawn one pixel per
  pixel stays unscaled (the plane would otherwise resample all of it); the few pixels past the clip lie under the UI
  drawn before the video. Where growing would leave the output (left, top, right, bottom), it shrinks instead."""
  source, pixels = placement.source, placement.pixels

  def axis(start: float, length: float, limit: int, at: float, size: float, low: int, high: int, flip: bool) -> tuple[float, float, float, float]:
    ratio = size / length
    first, last = math.floor(start / 2) * 2, min(limit, math.ceil((start + length) / 2) * 2)
    before, after = (start - first) * ratio, (last - start - length) * ratio
    if flip:
      before, after = after, before
    begin, end = round(at - before), round(at + size + after)
    if begin < low or end > high:
      first, last = math.ceil(start / 2) * 2, math.floor((start + length) / 2) * 2
      return float(first), float(max(0, last - first)), float(round(at)), float(round(size))
    return float(first), float(last - first), float(begin), float(end - begin)

  sx, sw, tx, tw = axis(source.x, source.width, frame_width, pixels.x, pixels.width, left, right, placement.mirror)
  sy, sh, ty, th = axis(source.y, source.height, frame_height, pixels.y, pixels.height, top, bottom, False)
  return Rect(sx, sy, sw, sh), Rect(tx, ty, tw, th)
