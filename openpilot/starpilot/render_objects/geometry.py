"""Where a road-camera box sits on the road, in the render's frame: x forward from the camera, y to the right."""
from __future__ import annotations

import math

import numpy as np

from openpilot.starpilot.render_objects.classes import HYDRANT, ON_GROUND, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE

CAMERA_HEIGHT = 1.22  # m, the height openpilot's calibration assumes
# Real sizes for things that are not standing on the road where the box ends: height in m of the box.
SIZED = {TRAFFIC_LIGHT: 1.05, STOP_SIGN: 0.76}
GROUND_ALSO = (HYDRANT,)
MIN_X, MAX_X = 2.0, 120.0
MAX_Y = 40.0
# Known road cameras by resolution; anything else scales the comma 4 lens.
FOCALS = {(1928, 1208): 2648.0, (1344, 760): 1522.0 * 3 / 4}
WIDE_FOCALS = {(1928, 1208): 567.0, (1344, 760): 567.0 * 3 / 4}
OVERLAP_RAD = math.radians(2.)
DEVICE_FROM_VIEW = np.array([[0., 0., 1.], [1., 0., 0.], [0., 1., 0.]])


def focal_length(width: int, height: int, *, wide=False) -> float:
  focals = WIDE_FOCALS if wide else FOCALS
  return focals.get((width, height), focals[(1344, 760)] * width / 1344)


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
  def __init__(self, width: int, height: int, rpy=(0.0, 0.0, 0.0), height_m: float = CAMERA_HEIGHT, *,
               wide=False, wide_from_device=(0.0, 0.0, 0.0)):
    self.width, self.height = width, height
    self.wide = wide
    self.f = focal_length(width, height, wide=wide)
    self.cx, self.cy = width / 2, height / 2
    self.height_m = height_m
    self.device_from_view = DEVICE_FROM_VIEW
    if wide:
      self.device_from_view = calib_from_device(wide_from_device) @ DEVICE_FROM_VIEW
    self.narrow_limit = math.atan(self.cx / focal_length(width, height)) - OVERLAP_RAD
    self.rotation = calib_from_device(rpy) @ self.device_from_view

  def in_narrow_view(self, box) -> bool:
    u, v = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    x, y, _ = self.device_from_view @ np.array([u - self.cx, v - self.cy, self.f])
    return abs(math.atan2(y, x)) < self.narrow_limit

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

  def display_point(self, box, *, candidate=False):
    """Range overhead heads along the calibrated ray at the renderer's mounting height."""
    point = self.place(box)
    if point is None or box.cls != TRAFFIC_LIGHT:
      return point
    if box.score < (0.39 if candidate else 0.50) or box.y0 <= 3 or box.y1 >= self.height - 3:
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

  def passing_fragment(self, box, boxes):
    """A weak wheel or corner detection inside a broadside passing vehicle."""
    if box.cls != VEHICLE or box.score >= .60 or not (box.x0 > .75 * self.width or box.x1 < .25 * self.width):
      return False
    w, h = box.x1 - box.x0, box.y1 - box.y0
    if not 0. < w <= 1.3 * h or box.y1 < .55 * self.height:
      return False
    for other in boxes:
      if other.cls != VEHICLE or other.score < max(.65, box.score + .15) or other.x1 - other.x0 < 2. * w:
        continue
      overlap = min(other.x1, box.x1) - max(other.x0, box.x0)
      if overlap > .7 * w and other.y0 <= box.y0 + .1 * h and other.y1 >= box.y1:
        return True
    return False

  def locate(self, box, speed, *, yaw_rate=None):
    """Use the same depth cues while braking, stopped and pulling away."""
    # A weak corner fragment can steal the track of a passing car. Its
    # bottom is on the dashboard or image border, so it has no usable depth.
    if box.cls == VEHICLE and box.score < .70 and speed is not None and speed > 15.:
      corner = box.x0 > .75 * self.width or box.x1 < .25 * self.width
      if self.wide and box.score < .40 and box.y0 > .45 * self.height and box.y1 > .65 * self.height:
        if box.x0 > .70 * self.width or box.x1 < .30 * self.width:
          return None, False, None
      if corner and self.wide:
        h = box.y1 - box.y0
        pillar = box.y0 > .34 * self.height and box.y1 > .73 * self.height and (h > .36 * self.height or box.y0 > .5 * self.height)
        # A second tall sliver can span the sky and the side of a passing car.
        sliver = box.score < .45 and box.y0 < 0. and box.y1 > .66 * self.height and box.x1 - box.x0 < .6 * h
        if pillar or sliver:
          return None, False, None
      if corner and not self.wide and box.y0 > .85 * self.height and box.y1 > .97 * self.height:
        return None, False, None
    # The hood or its shadow can cover both bottom corners of a road image.
    # A partial car at either edge still has a useful bearing.
    if (box.cls == VEHICLE and box.score < .75 and box.x0 < .10 * self.width and box.x1 > .90 * self.width and
        box.x1 - box.x0 > .90 * self.width and box.y1 > self.height and
        ((box.y0 > .55 * self.height and box.x1 - box.x0 > 3. * (box.y1 - box.y0)) or
         (speed is not None and speed > 5. and box.y0 > .25 * self.height and box.y1 > 1.025 * self.height and box.x1 - box.x0 > .97 * self.width))):
      return None, False, None
    point = self.display_point(box, candidate=True)
    if box.cls == PERSON and point is not None:
      # Near the horizon, foot contact can put a standing person tens of
      # metres beyond their crossing. Bound that estimate by visible height.
      w, h = box.x1 - box.x0, box.y1 - box.y0
      if h >= self.f * .035 and .18 * h < w < .80 * h and box.y0 > 3. and box.y1 < self.height - 3.:
        size = self.f * 1.72 / h
        if point[0] > size:
          x = size + min(.10 * size, .15 * (point[0] - size))
          point = (x, x * point[1] / point[0])
    stopped = speed is not None and abs(speed) < .5
    straight = speed is not None and 1. < speed < 5.5 and yaw_rate is not None and abs(yaw_rate) < .09
    side = self.side_view(box, point, stopped=stopped, approaching=speed is not None and 1. < speed < 14.,
                          straight=straight)
    if side is not None:
      return side, True, None
    hint = self.turn_hint(box, point) if stopped else None
    if stopped and (box.x0 <= 5. or box.x1 >= self.width - 5.):
      return point, False, hint
    return self.vehicle_point(box, point), False, hint

  def vehicle_point(self, box, point):
    """Use the full silhouette on a slope. Ground contact alone can compress multiple lanes into one."""
    if box.cls != VEHICLE or point is None:
      return point
    x, y = point
    h = box.y1 - box.y0
    w = box.x1 - box.x0
    if h < 2 or box.y0 <= 6 or box.y1 >= self.height - 6:
      return point
    ratio = w / h
    clipped = box.x0 <= 5 or box.x1 >= self.width - 5
    # Large clipped facades can be stronger than distant cars. Require
    # clearer visual evidence before placing a tall partial box beside us.
    if clipped and box.score < .60 and w > .20 * self.f and h > .17 * self.f and x * h > 1.75 * self.f:
      return None
    if clipped and x <= 10. and h >= 0.18 * self.f and box.score >= 0.60:
      # A vehicle pacing us can stay partly outside the lens for seconds.
      # The visible inner edge and half a body width give a lower bound.
      inset = (w / 2) * x / self.f
      return x, y + math.copysign(max(0., 0.95 - inset), y)
    if clipped and (ratio < 0.85 or (x > 12. and ratio < 1.20)):
      return None
    if not 0.8 <= ratio <= 2.25:
      return point
    size = self.f * 1.68 / h
    if size > MAX_X and size > x * 1.8:
      return None
    # A level ground intersection is unstable at the horizon. A complete silhouette
    # gives a second depth that works on crests, with its own vehicle-size uncertainty.
    # An elevated driveway can place the contact point near the horizon.
    # Trust a large, complete silhouette over that unstable intersection.
    if (not clipped and box.score >= .75 and h >= 48. and 1. <= ratio < 2.1 and
        12. <= size < 40. and x > 1.8 * size and abs(y / x) < .58):
      return size, y * (size + 2.) / x
    if size / x < 0.45 or (clipped and size < x * 1.35 and x < 12.):
      return point
    confidence = min(1., (2.25 - ratio) / 0.30, max(0., (x - 9.) / 10.),
                     max(0., (abs(size / x - 1.) - 0.05) / 0.25))
    confidence = max(confidence, min(1., max(0., (size / x - 1.25) / 0.20)))
    depth = min(MAX_X, x + 0.95 * confidence * (size - x))
    # A complete off-axis car spans the near face and part of its side.
    lateral = y * (depth + 2.0 * confidence) / x
    if abs(lateral) > MAX_Y:
      return None
    return depth, lateral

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

  def side_view(self, box, point, *, stopped=False, approaching=False, straight=False):
    """Return a size-based centre for a complete broadside vehicle away from the travel lane."""
    # A driver can still be approaching the line while another car
    # crosses it. Keep complete, wide silhouettes through the lane centre.
    near = (straight and point is not None and 8. < point[0] <= 22. and
            box.score >= .78 and box.y1 - box.y0 > self.f * .066 and
            box.x1 - box.x0 >= 2.4 * (box.y1 - box.y0))
    lateral = near or (approaching and point is not None and 22. < point[0] < 85. and
               box.score >= .60 and box.x1 - box.x0 >= 1.94 * (box.y1 - box.y0))
    crossing = (stopped and box.score >= 0.70) or lateral
    if box.cls != VEHICLE or box.score < 0.5 or (not crossing and (point is None or abs(point[1]) < 6.0)):
      return None
    w, h = box.x1 - box.x0, box.y1 - box.y0
    ratio_min = 1.75 if lateral or crossing and point is not None and point[0] > 1.6 * self.f / max(h, 1.) * 1.5 else 2.1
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
    if crossing and (8. if near else 12.) <= x <= 55.0 and abs(y) <= 24.0 and box.y1 > self.cy:
      return x, y
    if point is not None and 10 <= x <= 80 and 6 <= abs(y) <= MAX_Y and 0.45 * point[0] <= x <= 1.6 * point[0]:
      return x, y
    if (not stopped and point is not None and box.score >= 0.55 and w >= 2.25 * h and
        10 <= x <= 75 and 6. <= abs(y) <= MAX_Y and 1.6 * point[0] < x <= 3.5 * point[0]):
      return x, y
    return None
