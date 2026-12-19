"""A drivable-road mask on the ground in front of the car, from a road segmentation model on the phone. Display only.

The mask is a grid of codes on flat ground in the camera's frame (x forward, y right): bit 0 drivable pavement,
bit 1 painted line, UNSEEN outside the camera's view. Lane fusion uses its pavement span as the road edges when the
driving model is unsure of them. The phone's road model (Galaxy "Road mask (beta)") sends a 2-bit mask over the frame
the comma sent it; render_objectsd projects it onto this grid with SentGrid and hands it to the render through a small
file in RAM, like the detector's objects. No file means no mask. STARPILOT_ROAD_MASK=off turns it off, and
recorded:<npz> replays prototype masks instead.
"""
from __future__ import annotations

import os
import struct
import tempfile
import time
from typing import NamedTuple

import numpy as np

DRIVABLE = 1
LINE = 2
UNSEEN = 255
MAX_AGE_NS = 600_000_000   # the phone runs its road model on every third frame, after the detector reply
MIN_SPAN_M = 2.5
ROW_BAND_M = 0.8           # rows this close to the asked distance are pooled
FILL = 0.5                 # share of pooled rows that must be pavement for a column to count
LINE_BAND_M = 5.0          # m either side of the asked distance searched for paint
LINE_ROWS = 2              # rows of paint that make a column part of a line
LINE_EDGE_M = 0.6          # paint this close to a road edge is the edge line, not a lane divider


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


XS = np.linspace(30., 8., 111)
YS = np.linspace(-10., 10., 401)


def _ground_pixels(camera):
  """Camera-frame pixel (u, v) of every ground cell and whether it is in view ahead of the camera."""
  gx, gy = np.meshgrid(XS, YS, indexing='ij')
  view = np.einsum('ij,rcj->rci', camera.rotation.T, np.stack((gx, gy, np.full_like(gx, camera.height_m)), -1))
  ahead = view[..., 2] > 1e-3
  z = np.where(ahead, view[..., 2], 1.)
  u = camera.cx + camera.f * view[..., 0] / z
  v = camera.cy + camera.f * view[..., 1] / z
  return u, v, ahead & (u >= 0) & (u < camera.width) & (v >= 0) & (v < camera.height)


class SentGrid:
  """Looks up the phone's 2-bit mask over the frame the comma sent it (the camera frame resized to lb at the top left
  of 640x384, sampled every `step` pixels) for every ground cell. Built once per camera and calibration."""

  def __init__(self, camera, lb, mask_w: int, mask_h: int, step: int = 4):
    u, v, seen = _ground_pixels(camera)
    su, sv = u * lb.sx, v * lb.sy
    self.seen = seen & (su < lb.width) & (sv < lb.height)
    self.col = np.clip((su // step).astype(np.int64), 0, mask_w - 1)
    self.row = np.clip((sv // step).astype(np.int64), 0, mask_h - 1)
    self.shape = (mask_h, mask_w)

  def mask(self, codes: np.ndarray, stamp_ns: int, confidence: float = 1.0) -> RoadMask | None:
    if codes.shape != self.shape:
      return None
    out = codes[self.row, self.col] & (DRIVABLE | LINE)
    out[~self.seen] = UNSEEN
    return RoadMask(XS, YS, out.astype(np.uint8), stamp_ns, confidence)


MAGIC = b"SRM1"
HEADER = struct.Struct("<4sqHHfB")


def default_path() -> str:
  env = os.environ.get("STARPILOT_ROAD_MASK_PATH")
  if env:
    return env
  root = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
  return os.path.join(root, f"starpilot_road_mask{os.environ.get('OPENPILOT_PREFIX', '')}.bin")


def publish(mask: RoadMask, wide: bool = False, path: str | None = None) -> None:
  path = path or default_path()
  codes = np.ascontiguousarray(mask.codes, np.uint8)
  tmp = f"{path}.{os.getpid()}.tmp"
  with open(tmp, "wb") as f:
    f.write(HEADER.pack(MAGIC, int(mask.stamp_ns), codes.shape[0], codes.shape[1], float(mask.confidence), int(wide)))
    f.write(codes.tobytes())
  os.replace(tmp, path)


def clear(path: str | None = None) -> None:
  try:
    os.unlink(path or default_path())
  except OSError:
    pass


class PublishedMasks:
  """The render's side: the latest mask render_objectsd wrote, parsed only when the file changes."""

  def __init__(self, path: str | None = None):
    self.path = path or default_path()
    self._key = None
    self._mask = None
    self.wide = False

  def latest(self) -> RoadMask | None:
    try:
      info = os.stat(self.path)
    except OSError:
      self._key = self._mask = None
      return None
    key = (info.st_mtime_ns, info.st_size, info.st_ino)
    if key != self._key:
      self._key, self._mask = key, None
      try:
        with open(self.path, "rb") as f:
          data = f.read(HEADER.size + len(XS) * len(YS) + 1)
        magic, stamp, rows, cols, confidence, wide = HEADER.unpack_from(data)
        if magic == MAGIC and (rows, cols) == (len(XS), len(YS)) and len(data) == HEADER.size + rows * cols:
          codes = np.frombuffer(data, np.uint8, offset=HEADER.size).reshape(rows, cols)
          self._mask, self.wide = RoadMask(XS, YS, codes, stamp, confidence), bool(wide)
      except (OSError, struct.error, ValueError):
        pass
    return self._mask


class PhoneGrid:
  """Samples the phone's segmentation outputs (float32 [1, 2, S, S], ch1 > ch0 is road or line) onto the ground grid.

  The phone sees the camera frame letterboxed into S x S, so each ground cell is projected into the camera frame and
  then into the letterbox; cells outside the frame, in the padding or above the horizon are UNSEEN."""

  XS, YS = XS, YS

  def __init__(self, camera, size: int):
    if size not in PHONE_SIZES:
      raise ValueError(f'phone mask size {size}')
    self.size = size
    u, v, self.seen = _ground_pixels(camera)
    scale, pad_x, pad_y = phone_letterbox(camera.width, camera.height, size)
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

  XS, YS = XS, YS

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
  """The phone's published masks (nothing until the phone sends one), recorded masks, or None when turned off."""
  value = env.get('STARPILOT_ROAD_MASK', '')
  if value == 'off':
    return None
  if value.startswith('recorded:'):
    try:
      return RecordedMasks(value[len('recorded:'):])
    except Exception:
      return None
  return PublishedMasks()


def lines_at(mask: RoadMask, x: float, edges: tuple[float, float]) -> int | None:
  """Painted lines between the road edges around x ahead, or None when that stretch is not clearly seen. The rows
  span LINE_BAND_M either side so a dashed line still shows in its gap."""
  rows = np.abs(mask.xs - x) <= LINE_BAND_M
  inside = (mask.ys > edges[0] + LINE_EDGE_M) & (mask.ys < edges[1] - LINE_EDGE_M)
  band = mask.codes[rows][:, inside]
  if not band.size or (band == UNSEEN).mean() > 0.2:
    return None
  painted = ((band != UNSEEN) & (band & LINE).astype(bool)).sum(axis=0) >= LINE_ROWS
  return int(np.count_nonzero(painted[1:] & ~painted[:-1]) + painted[0])
