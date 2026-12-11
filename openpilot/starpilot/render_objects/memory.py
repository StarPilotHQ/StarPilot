"""Detected objects kept on the road after the camera loses them.

Positions live in the car's frame (x forward from the camera, y right) and are moved every frame by the car's own
motion, so a parked car slides past and behind at exactly the car's speed and holds still while the car is stopped.
People, cyclists and moving cars carry a velocity for a short while after they leave the camera, then freeze.
Everything fades out over FADE_S once it is far behind, long unseen, or no longer seen where the camera can see.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE

FADE_S = 1.0
BEHIND_M = 30.0
UNSEEN_MOVING_S = 6.0      # while driving, anything not re-seen this long fades ...
STATIC_AHEAD_MAX_S = 20.0  # ... except fixed things still ahead, until they are passed (or this long)
STOPPED_V = 0.5
STOPPED_AFTER_S = 3.0
UNSEEN_STOPPED_S = 8.0     # at a red light only what is still detected stays
IN_VIEW_UNSEEN_S = 2.0     # gone from where the camera is looking: it was a false box or has left
EXTRAPOLATE_S = 1.5
MAX_OBJECTS = 40
SMOOTHING = 0.5
VELOCITY_SMOOTHING = 0.3
STATIC_SPEED = 1.5         # m/s: a car slower than this is parked or queued, pinned to the road
FIXED = (TRAFFIC_LIGHT, STOP_SIGN, HYDRANT)
MOVERS = (PERSON, CYCLIST, VEHICLE)
# How far a new sighting may be from a remembered one and still be it: grows with range, as the range estimate does.
MATCH_M = {VEHICLE: 2.5, PERSON: 1.5, CYCLIST: 2.0, TRAFFIC_LIGHT: 2.0, STOP_SIGN: 2.0, HYDRANT: 1.5}
MATCH_PER_M = 0.06
VIEW_SLOPE = 0.5           # |y| < 0.5 x: inside the road camera's view
VIEW_RANGE = (6.0, 60.0)
CONFIRM_SIGHTINGS = 2      # one-frame boxes are not drawn unless the detector is sure
CONFIRM_SCORE = 0.6


@dataclass
class Remembered:
  cls: int
  x: float
  y: float
  score: float
  first_seen: float
  last_seen: float
  vx: float = 0.0  # m/s over the ground, in the car's frame
  vy: float = 0.0
  fade_from: float | None = None
  sightings: int = 1
  rx: float = math.nan  # the last sighting itself, unsmoothed, for the velocity
  ry: float = math.nan

  @property
  def moving(self) -> bool:
    return self.cls in MOVERS and math.hypot(self.vx, self.vy) >= STATIC_SPEED


@dataclass(frozen=True)
class Shown:
  cls: int
  x: float
  y: float
  alpha: float
  moving: bool


def in_view(x: float, y: float) -> bool:
  return VIEW_RANGE[0] <= x <= VIEW_RANGE[1] and abs(y) <= VIEW_SLOPE * x


class ObjectMemory:
  def __init__(self):
    self.objects: list[Remembered] = []
    self._clock: float | None = None
    self._stopped_since: float | None = None
    self._frame_id: int | None = None
    self._feed_shed = False

  def clear(self) -> None:
    self.objects.clear()
    self._clock = None
    self._stopped_since = None
    self._frame_id = None

  def advance(self, now: float, v_ego: float | None, yaw_rate: float | None) -> None:
    """Move everything by the car's motion since the last call. yaw_rate is rad/s, positive turning right."""
    dt = 0.0 if self._clock is None else min(max(now - self._clock, 0.0), 0.5)
    self._clock = now
    v = v_ego if v_ego is not None and math.isfinite(v_ego) else 0.0
    if v < STOPPED_V:
      self._stopped_since = now if self._stopped_since is None else self._stopped_since
    else:
      self._stopped_since = None
    if dt <= 0.0:
      return
    turn = (yaw_rate if yaw_rate is not None and math.isfinite(yaw_rate) else 0.0) * dt
    c, s = math.cos(turn), math.sin(turn)
    for o in self.objects:
      if o.moving and now - o.last_seen <= EXTRAPOLATE_S:
        o.x += o.vx * dt
        o.y += o.vy * dt
      x = o.x - v * dt
      o.x, o.y = c * x + s * o.y, -s * x + c * o.y
      rx = o.rx - v * dt
      o.rx, o.ry = c * rx + s * o.ry, -s * rx + c * o.ry
      o.vx, o.vy = c * o.vx + s * o.vy, -s * o.vx + c * o.vy

  def observe(self, now: float, frame_id: int, seen, shed: bool = False) -> None:
    """Take one detector frame (each item has cls, score, x, y); a repeated frame id is ignored."""
    self._feed_shed = shed
    if shed or frame_id == self._frame_id:
      return
    self._frame_id = frame_id
    taken: set[int] = set()
    for item in sorted(seen, key=lambda s: -s.score):
      best, best_d = None, math.inf
      for i, o in enumerate(self.objects):
        if i in taken or not self._same_kind(o.cls, item.cls) or o.fade_from is not None:
          continue
        d = math.hypot(o.x - item.x, o.y - item.y)
        if d < best_d and d <= MATCH_M[item.cls] + MATCH_PER_M * max(item.x, 0.0):
          best, best_d = i, d
      if best is None:
        self.objects.append(Remembered(item.cls, item.x, item.y, item.score, now, now, rx=item.x, ry=item.y))
        taken.add(len(self.objects) - 1)
        continue
      o = self.objects[best]
      taken.add(best)
      dt = now - o.last_seen
      if o.cls in MOVERS and 0.02 < dt < 2.0 and math.isfinite(o.rx):
        vx, vy = (item.x - o.rx) / dt, (item.y - o.ry) / dt
        o.vx += (vx - o.vx) * VELOCITY_SMOOTHING
        o.vy += (vy - o.vy) * VELOCITY_SMOOTHING
      o.x += (item.x - o.x) * SMOOTHING
      o.y += (item.y - o.y) * SMOOTHING
      o.rx, o.ry = item.x, item.y
      o.score = max(o.score * 0.9, item.score)
      o.last_seen = now
      o.sightings += 1
      if o.cls != item.cls and item.cls == CYCLIST:
        o.cls = CYCLIST
    if len(self.objects) > MAX_OBJECTS:
      self.objects.sort(key=lambda o: o.last_seen)
      del self.objects[:len(self.objects) - MAX_OBJECTS]

  @staticmethod
  def _same_kind(a: int, b: int) -> bool:
    return a == b or {a, b} == {PERSON, CYCLIST}

  def _should_fade(self, o: Remembered, now: float) -> bool:
    if self._feed_shed or o.x < -BEHIND_M:
      return True
    unseen = now - o.last_seen
    if self._stopped_since is not None and now - self._stopped_since >= STOPPED_AFTER_S:
      return unseen >= UNSEEN_STOPPED_S
    if self._stopped_since is not None:
      return False
    if unseen >= IN_VIEW_UNSEEN_S and in_view(o.x, o.y):
      return True
    if unseen >= UNSEEN_MOVING_S:
      fixed_ahead = (o.cls in FIXED or not o.moving) and o.x > 0 and unseen < STATIC_AHEAD_MAX_S
      return not fixed_ahead
    return False

  def visible(self, now: float) -> list[Shown]:
    out, kept = [], []
    for o in self.objects:
      if o.fade_from is None and self._should_fade(o, now):
        o.fade_from = now
      alpha = 1.0 if o.fade_from is None else 1.0 - (now - o.fade_from) / FADE_S
      if alpha <= 0.0:
        continue
      kept.append(o)
      if o.sightings < CONFIRM_SIGHTINGS and o.score < CONFIRM_SCORE:
        continue
      out.append(Shown(o.cls, o.x, o.y, max(0.0, min(1.0, alpha)), o.moving))
    self.objects = kept
    return out
