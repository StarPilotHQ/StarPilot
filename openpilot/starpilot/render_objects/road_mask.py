"""A drivable-road mask on the ground in front of the car, from a road segmentation model on the phone. Display only.

The mask is a grid of codes on flat ground in the camera's frame (x forward, y right): bit 0 drivable pavement,
bit 1 painted line, UNSEEN outside the camera's view. Lane fusion uses its pavement span as the road edges when the
driving model is unsure of them. Off unless STARPILOT_ROAD_MASK names a source; the only source so far replays
recorded prototype masks, so the phone's output can drop in behind the same interface.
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
