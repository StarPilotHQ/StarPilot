"""A drivable-road mask on the ground in front of the car, from a road segmentation model on the phone. Display only.

The mask is a grid of codes on flat ground in the camera's frame (x forward, y right): bit 0 drivable pavement,
bit 1 painted line, UNSEEN outside the camera's view. Lane fusion uses its pavement span as the road edges when the
driving model is unsure of them. Off unless STARPILOT_ROAD_MASK names a source. PhoneGrid turns the phone model's raw
drive_area_seg and lane_line_seg outputs into the same grid.
"""
from __future__ import annotations

import os
import time
from typing import NamedTuple

import numpy as np

DRIVABLE = 1
LINE = 2
UNSEEN = 255
MAX_AGE_NS = 300_000_000
MIN_SPAN_M = 2.5
ROW_BAND_M = 0.8           # rows this close to the asked distance are pooled
FILL = 0.5                 # share of pooled rows that must be pavement for a column to count


class RoadMask(NamedTuple):
  xs: np.ndarray           # (R,) m ahead of the camera for each row
  ys: np.ndarray           # (C,) m to the right for each column
  codes: np.ndarray        # (R, C) uint8
  stamp_ns: int            # capture time of the camera frame it came from
  confidence: float = 1.0


def fresh(mask: RoadMask | None, now_ns: int) -> bool:
  return mask is not None and 0 <= now_ns - mask.stamp_ns <= MAX_AGE_NS


def edges_at(mask: RoadMask, x: float, centre: float) -> tuple[float, float] | None:
  """(left, right) of the pavement band x ahead that contains centre, or None when it is not clearly bounded."""
  rows = np.abs(mask.xs - x) <= ROW_BAND_M
  if not rows.any():
    return None
  band = mask.codes[rows]
  if (band == UNSEEN).mean() > 0.5:
    return None
  road = ((band != UNSEEN) & (band & DRIVABLE).astype(bool)).mean(axis=0) >= FILL
  start = int(np.argmin(np.abs(mask.ys - centre)))
  if not road[start]:
    return None
  lo = start
  while lo > 0 and road[lo - 1]:
    lo -= 1
  hi = start
  while hi < len(road) - 1 and road[hi + 1]:
    hi += 1
  if lo == 0 or hi == len(road) - 1:
    return None  # the pavement runs off the mask: its edge is not seen
  left, right = float(mask.ys[lo]), float(mask.ys[hi])
  return (left, right) if right - left >= MIN_SPAN_M else None


PHONE_SIZES = (320, 640)


def phone_letterbox(frame_w: int, frame_h: int, size: int) -> tuple[float, float, float]:
  """(scale, pad_x, pad_y) of a frame letterboxed into a size x size input: resized to fit, centred, gray 114 around."""
  scale = min(size / frame_w, size / frame_h)
  w, h = int(round(frame_w * scale)), int(round(frame_h * scale))
  return scale, int(round((size - w) / 2 - 0.1)), int(round((size - h) / 2 - 0.1))


def _classes(output, size: int) -> np.ndarray | None:
  a = np.asarray(output, dtype=np.float32)
  if a.size != 2 * size * size:
    return None
  a = a.reshape(2, size, size)
  return a[1] > a[0]


class PhoneGrid:
  """Samples the phone's segmentation outputs (float32 [1, 2, S, S], ch1 > ch0 is road or line) onto the ground grid.

  The phone sees the camera frame letterboxed into S x S, so each ground cell is projected into the camera frame and
  then into the letterbox; cells outside the frame, in the padding or above the horizon are UNSEEN."""

  XS = np.linspace(30., 8., 111)
  YS = np.linspace(-10., 10., 401)

  def __init__(self, camera, size: int):
    if size not in PHONE_SIZES:
      raise ValueError(f'phone mask size {size}')
    self.size = size
    gx, gy = np.meshgrid(self.XS, self.YS, indexing='ij')
    view = np.einsum('ij,rcj->rci', camera.rotation.T, np.stack((gx, gy, np.full_like(gx, camera.height_m)), -1))
    ahead = view[..., 2] > 1e-3
    z = np.where(ahead, view[..., 2], 1.)
    u = camera.cx + camera.f * view[..., 0] / z
    v = camera.cy + camera.f * view[..., 1] / z
    scale, pad_x, pad_y = phone_letterbox(camera.width, camera.height, size)
    self.seen = ahead & (u >= 0) & (u < camera.width) & (v >= 0) & (v < camera.height)
    self.col = np.clip((u * scale + pad_x).astype(np.int64), 0, size - 1)
    self.row = np.clip((v * scale + pad_y).astype(np.int64), 0, size - 1)

  def mask(self, drive_area, lane_line, stamp_ns: int, confidence: float = 1.0) -> RoadMask | None:
    drive, line = _classes(drive_area, self.size), _classes(lane_line, self.size)
    if drive is None or line is None:
      return None
    codes = drive[self.row, self.col].astype(np.uint8) * DRIVABLE | line[self.row, self.col].astype(np.uint8) * LINE
    codes[~self.seen] = UNSEEN
    return RoadMask(self.XS, self.YS, codes, stamp_ns, confidence)


class RecordedMasks:
  """Prototype masks saved as an .npz ('a': (N, 111, 401) codes on x 30..8 m, y -10..10 m), played back at 10 Hz."""

  XS = np.linspace(30., 8., 111)
  YS = np.linspace(-10., 10., 401)

  def __init__(self, path: str, clock=time.monotonic_ns, period_ns: int = 100_000_000):
    with np.load(path, allow_pickle=False) as data:
      self.codes = np.asarray(data['a'], dtype=np.uint8)
    self.clock, self.period_ns = clock, period_ns
    self.start = clock()

  def latest(self) -> RoadMask | None:
    if not len(self.codes):
      return None
    now = self.clock()
    index = int((now - self.start) // self.period_ns) % len(self.codes)
    return RoadMask(self.XS, self.YS, self.codes[index], now, 0.5)


def source(env=os.environ):
  """The configured mask source, or None (the default: no road mask)."""
  value = env.get('STARPILOT_ROAD_MASK', '')
  if value.startswith('recorded:'):
    try:
      return RecordedMasks(value[len('recorded:'):])
    except Exception:
      return None
  return None
