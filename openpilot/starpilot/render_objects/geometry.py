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

  def display_point(self, box):
    """Range overhead heads along the calibrated ray at the renderer's mounting height."""
    point = self.place(box)
    if point is None or box.cls != TRAFFIC_LIGHT:
      return point
    if box.score < 0.50 or box.y0 <= 3 or box.y1 >= self.height - 3:
      return None
    # Reject incompatible sizes (including low reflections) before intersecting the height plane.
    rx, ry, rz = self.ray((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
    if rx <= 0 or rz >= -0.001 or not 3.0 <= self.height_m - point[0] * rz / rx <= 8.0:
      return None
    scale = (self.height_m - 5.6) / rz
    x, y = float(rx * scale), float(ry * scale)
    if MIN_X <= x <= MAX_X and abs(y) <= MAX_Y:
      return x, y
    return None

  def turn_hint(self, box, point):
    """Height-only fallback for an existing crossing track on a rise."""
    w, h = box.x1 - box.x0, box.y1 - box.y0
    if (box.cls != VEHICLE or box.score < 0.40 or h < 28 or not h <= w <= 2.15 * h
        or box.x0 <= 6 or box.x1 >= self.width - 6 or box.y0 <= 6 or box.y1 <= self.cy or box.y1 >= self.height - 6):
      return None
    pos = self.by_size((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2, h, 1.65)
    if pos is None or not 12 <= pos[0] <= 75 or (point and point[0] < 1.6 * pos[0]):
      return None
    return pos

  def side_view(self, box, point, *, stopped=False):
    """Return a size-based centre for a complete broadside vehicle away from the travel lane."""
    crossing = stopped and box.score >= 0.70
    if box.cls != VEHICLE or box.score < 0.5 or (not crossing and (point is None or abs(point[1]) < 6.0)):
      return None
    w, h = box.x1 - box.x0, box.y1 - box.y0
    ratio_min = 1.75 if crossing and point is not None and point[0] > 1.6 * self.f / max(h, 1.) * 1.5 else 2.1
    # A nearly complete broadside at the frame boundary can seed a track. Confirmation
    # still requires the next observation. Require a full height and a wide silhouette.
    margin = 0 if crossing and w >= 2.4 * h and box.score >= 0.8 else 6
    if (h < 28 or not ratio_min * h <= w <= 3.4 * h or box.x0 <= margin or box.x1 >= self.width - margin
        or box.y0 <= 6 or box.y1 >= self.height - 6):
      return None
    # A sloping driveway invalidates the flat-road contact estimate. Combine two size cues.
    pixels = 0.65 * w / 4.6 + 0.35 * h / 1.65
    if crossing:
      pixels = 0.15 * w / 4.6 + 0.85 * h / 1.65
    centre = self.by_size((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2, pixels, 1.0)
    if centre is None:
      return None
    x, y = centre
    # A car crossing on a rise can have a contact point close to or above our horizon.
    if crossing and 12.0 <= x <= 55.0 and abs(y) <= 24.0 and box.y1 > self.cy:
      return x, y
    if point is not None and 10 <= x <= 80 and 6 <= abs(y) <= MAX_Y and 0.45 * point[0] <= x <= 1.6 * point[0]:
      return x, y
    return None
