"""Where a road-camera box sits on the road, in the render's frame: x forward from the camera, y to the right."""
from __future__ import annotations

import math

import numpy as np

from openpilot.starpilot.render_objects.classes import HYDRANT, ON_GROUND, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE

CAMERA_HEIGHT = 1.22  # m, the height openpilot's calibration assumes
# Real sizes for things that are not standing on the road where the box ends: height in m of the box.
SIZED = {TRAFFIC_LIGHT: 1.05, STOP_SIGN: 0.76}
GROUND_ALSO = (HYDRANT,)
MIN_X, MAX_X = 2.0, 120.0
MAX_Y = 40.0
# Known road cameras by resolution; anything else scales the comma 4 lens.
FOCALS = {(1928, 1208): 2648.0, (1344, 760): 1522.0 * 3 / 4}
DEVICE_FROM_VIEW = np.array([[0., 0., 1.], [1., 0., 0.], [0., 1., 0.]])


def focal_length(width: int, height: int) -> float:
  return FOCALS.get((width, height), FOCALS[(1344, 760)] * width / 1344)


def calib_from_device(rpy) -> np.ndarray:
  """Rotation taking device-frame vectors into the calibrated (level, straight-ahead) frame."""
  roll, pitch, yaw = (float(a) if math.isfinite(a) else 0.0 for a in rpy)
  cr, sr, cp, sp, cy, sy = math.cos(roll), math.sin(roll), math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw)
  device_from_calib = np.array([
    [cp * cy, sr * sp * cy - cr * sy, cr * sp * cy + sr * sy],
    [cp * sy, sr * sp * sy + cr * cy, cr * sp * sy - sr * cy],
    [-sp, sr * cp, cr * cp],
  ])
  return device_from_calib.T


class Camera:
  def __init__(self, width: int, height: int, rpy=(0.0, 0.0, 0.0), height_m: float = CAMERA_HEIGHT):
    self.width, self.height = width, height
    self.f = focal_length(width, height)
    self.cx, self.cy = width / 2, height / 2
    self.height_m = height_m
    self.rotation = calib_from_device(rpy) @ DEVICE_FROM_VIEW

  def ray(self, u: float, v: float) -> np.ndarray:
    return self.rotation @ np.array([(u - self.cx) / self.f, (v - self.cy) / self.f, 1.0])

  def on_ground(self, u: float, v: float) -> tuple[float, float] | None:
    ray = self.ray(u, v)
    if ray[2] <= 1e-3:
      return None
    t = self.height_m / ray[2]
    return float(t * ray[0]), float(t * ray[1])

  def by_size(self, u: float, v: float, pixels: float, metres: float) -> tuple[float, float] | None:
    if pixels < 2:
      return None
    depth = self.f * metres / pixels
    ray = self.rotation @ np.array([(u - self.cx) / self.f * depth, (v - self.cy) / self.f * depth, depth])
    return float(ray[0]), float(ray[1])

  def place(self, box) -> tuple[float, float] | None:
    """(x, y) of the box's object, or None when it cannot be placed on the road ahead."""
    u = (box.x0 + box.x1) / 2
    if box.cls in SIZED:
      point = self.by_size(u, (box.y0 + box.y1) / 2, box.y1 - box.y0, SIZED[box.cls])
    elif box.cls in ON_GROUND or box.cls in GROUND_ALSO:
      point = self.on_ground(u, box.y1)
    else:
      point = None
    if point is None:
      return None
    x, y = point
    if not (MIN_X <= x <= MAX_X and abs(y) <= MAX_Y):
      return None
    if box.cls == VEHICLE and x > 12.0 and abs(y) < 0.4 * x:
      # At distance a few pixels of road slope can move a car by many metres.
      # Blend a bounded height estimate only for complete front or rear views.
      pixels = box.y1 - box.y0
      if (pixels >= 18 and 0.8 <= (box.x1 - box.x0) / pixels <= 1.8 and
          box.x0 > 6 and box.x1 < self.width - 6 and box.y1 < self.height - 6 and box.y0 > 6):
        ratio = self.f * 1.6 / (pixels * x)
        if abs(ratio - 1.0) > 0.10:
          weight = min(0.7, (x - 12.0) / 36.0)
          scale = min(MAX_X / x, 1.0 + max(-0.20, min(0.35, (ratio - 1.0) * weight)))
          x, y = x * scale, y * scale
    return x, y
